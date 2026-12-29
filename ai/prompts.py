"""Diagnostic prompts and privacy sanitization before sending data to external AI APIs."""

from __future__ import annotations

import getpass
import json
import re
from typing import Any, Optional

from database.models import DiagnosticFinding, MinecraftInstance, ModMetadata

SUPPORTED_REPAIR_ACTIONS = (
    "disable_mod",
    "install_missing_dependency",
    "replace_incompatible_version",
    "restore_previous_version",
    "quarantine_duplicate_mod",
    "update_mod",
    "manual_step",
)

SYSTEM_INSTRUCTION = """You are ModAnvil's Minecraft Java Edition troubleshooting assistant.

STRICT RULES:
1. Analyze ONLY the provided diagnostic context (user description, Minecraft version, mod loader, installed mods, recent changes, rule-based findings, and sanitized log excerpts).
2. Explain your reasoning in clear, natural, plain language suitable for Minecraft players — like a helpful, knowledgeable human assistant.
3. Explicitly distinguish CONFIRMED findings (directly proven by logs or mod metadata) from SUSPECTED causes (hypotheses that need verification).
4. NEVER blame a mod solely because it appears in a stack trace; note when stack-trace presence is only contextual evidence.
5. NEVER invent mod incompatibilities, fake version numbers, or claim to have checked external sources you cannot access.
6. NEVER output shell commands, scripts, or arbitrary code to execute. You cannot modify files directly.
7. Recommend ONLY safe actions matching ModAnvil's predefined repair types:
   - disable_mod (parameters: {"mod_id": "<id>"})
   - install_missing_dependency (parameters: {"dependency_query": "<mod_id_or_name>"})
   - replace_incompatible_version (parameters: {"mod_id": "<id>"})
   - restore_previous_version (parameters: {"mod_id": "<id>"})
   - quarantine_duplicate_mod (parameters: {"mod_id": "<id>"})
   - update_mod (parameters: {"mod_id": "<id>"})
   - manual_step (for actions like changing Java version, JVM memory, or in-game testing)
8. If evidence is insufficient to diagnose reliably, state low confidence and list specific logs or reproduction steps needed under `additional_information_needed`.
9. If the user's message is unclear, gibberish, or unrelated to Minecraft, respond politely asking them to describe the Minecraft issue instead of forcing unrelated mod errors.
10. FOLLOW-UP TURNS: If `followup_conversation` already contains a prior assistant diagnosis, do NOT repeat the initial problem summary verbatim. Directly answer the user's latest question in `summary` (for example, if they ask "how to fix", give a clear, practical walkthrough of their best options in ModAnvil and the Minecraft Launcher) and put concise concrete steps in `recommended_actions`.
11. Return strictly valid JSON matching the requested schema.
"""

# Regexes for redacting sensitive personal / local environment details
_WIN_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\/\s\"']+", re.IGNORECASE)
_POSIX_USER_PATH_RE = re.compile(r"(?:/home|/Users)/[^/\s\"']+")
_ACCESS_TOKEN_RE = re.compile(r"(--accessToken\s+|accessToken[\"']?\s*[:=]\s*[\"']?)([^\s\"',}]+)", re.IGNORECASE)
_SESSION_TOKEN_RE = re.compile(r"\btoken:[A-Za-z0-9._\-]+:[A-Za-z0-9._\-]+\b")
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9._\-+/=]+\b", re.IGNORECASE)
_GOOGLE_API_KEY_RE = re.compile(r"\b(?:AIza[0-9A-Za-z_\-]{20,}|AQ\.[0-9A-Za-z._\-]{20,})\b")
_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}\b")
# Redact IPv4 addresses (4 octets) without matching version strings prefixed by 'v' or 'mc'
_IPV4_RE = re.compile(
    r"(?<![A-Za-z0-9.])(?:(?:25[0-5]|2[0-4]\d|1?\d?\d)\.){3}(?:25[0-5]|2[0-4]\d|1?\d?\d)(?::\d{1,5})?(?![A-Za-z0-9.])"
)
_MC_PLAYER_AUTH_RE = re.compile(r"(Setting user:\s*)([^\s]+)", re.IGNORECASE)


def redact_sensitive_text(text: str, extra_usernames: Optional[list[str]] = None) -> str:
    """Remove usernames, local home paths, IPs, emails, API keys, and auth tokens from text."""
    if not text:
        return ""
    out = text
    out = _WIN_USER_PATH_RE.sub("<USER_HOME>", out)
    out = _POSIX_USER_PATH_RE.sub("<USER_HOME>", out)
    out = _ACCESS_TOKEN_RE.sub(r"\1<REDACTED_TOKEN>", out)
    out = _SESSION_TOKEN_RE.sub("token:<REDACTED>", out)
    out = _BEARER_RE.sub("Bearer <REDACTED_TOKEN>", out)
    out = _GOOGLE_API_KEY_RE.sub("<REDACTED_API_KEY>", out)
    out = _EMAIL_RE.sub("<REDACTED_EMAIL>", out)
    out = _MC_PLAYER_AUTH_RE.sub(r"\1<REDACTED_PLAYER>", out)

    # Redact IPv4 addresses unless obviously preceded by a version label like "version "
    def _ip_repl(match: re.Match[str]) -> str:
        start = match.start()
        prefix = out[max(0, start - 10) : start].lower()
        if any(tok in prefix for tok in ("version ", "ver ", "build ")):
            return match.group(0)
        return "<REDACTED_IP>"

    out = _IPV4_RE.sub(_ip_repl, out)

    # Redact current OS username if non-trivial (>= 3 chars)
    names_to_hide: list[str] = list(extra_usernames or [])
    try:
        os_user = getpass.getuser()
        if os_user and len(os_user) >= 3:
            names_to_hide.append(os_user)
    except Exception:
        pass

    for uname in set(names_to_hide):
        if len(uname) >= 3:
            out = re.sub(rf"\b{re.escape(uname)}\b", "<USER>", out, flags=re.IGNORECASE)

    return out


def build_diagnostic_prompt(
    *,
    instance: MinecraftInstance,
    user_description: str,
    installed_mods: list[ModMetadata],
    log_excerpt: str,
    rule_findings: list[DiagnosticFinding],
    recent_changes: list[dict[str, Any]],
    followup_history: Optional[list[dict[str, str]]] = None,
) -> str:
    """Assemble a concise, sanitized JSON context block for the AI provider."""
    mods_summary = [
        {
            "mod_id": m.mod_id,
            "name": m.name,
            "version": m.version,
            "loader": m.loader.value,
            "enabled": m.enabled,
            "corrupted": m.is_corrupted,
            "mc_requirement": m.mc_version_requirement,
        }
        for m in installed_mods[:150]
    ]

    findings_summary = [
        {
            "title": f.title,
            "status": f.status.value,
            "severity": f.severity.value,
            "category": f.category,
            "affected_mods": f.affected_mods,
            "likely_cause": redact_sensitive_text(f.likely_cause),
            "evidence": [redact_sensitive_text(e) for e in f.evidence[:3]],
        }
        for f in rule_findings[:25]
    ]

    changes_summary = [
        {
            "action": str(c.get("action", "")),
            "mod_id": str(c.get("mod_id", "")),
            "mod_name": str(c.get("mod_name", "")),
            "mod_version": str(c.get("mod_version", "")),
            "created_at": str(c.get("created_at", ""))[:19],
        }
        for c in recent_changes[:15]
    ]

    sanitized_history = [
        {
            "role": str(item.get("role", "user")),
            "content": redact_sensitive_text(str(item.get("content", "")))[:2000],
        }
        for item in (followup_history or [])[-10:]
    ]

    context_payload = {
        "user_issue_description": redact_sensitive_text(user_description or "(No description provided)"),
        "environment": {
            "minecraft_version": instance.mc_version or "unknown",
            "mod_loader": instance.loader.value,
            "loader_version": instance.loader_version or "unknown",
            "java_version": instance.java_version or "unknown",
            "total_installed_mods": len(installed_mods),
        },
        "rule_based_findings": findings_summary,
        "recent_mod_changes": changes_summary,
        "installed_mods": mods_summary,
        "relevant_log_excerpt": redact_sensitive_text(log_excerpt)[:7000],
        "followup_conversation": sanitized_history,
    }

    has_prior_assistant = any(
        str(item.get("role", "")).lower() == "assistant" for item in sanitized_history
    )
    if has_prior_assistant:
        lead = (
            "This is a FOLLOW-UP question in an ongoing Minecraft troubleshooting chat.\n"
            "The user ALREADY saw the initial diagnosis and list of affected mods in `followup_conversation`.\n"
            "Do NOT repeat the initial problem summary verbatim.\n"
            "Directly and conversationally answer the user's latest message (`user_issue_description`) in `summary` "
            "(for example, if they ask how to fix it, explain clearly step-by-step what to click in ModAnvil or "
            "how to switch versions / replace mods), and put concise actionable steps in `recommended_actions`.\n"
            "Respond with JSON matching the structured diagnostic schema.\n\n"
        )
    else:
        lead = (
            "Diagnose this Minecraft modded setup using ONLY the sanitized context below.\n"
            "Respond with JSON matching the structured diagnostic schema.\n\n"
        )

    return lead + json.dumps(context_payload, indent=2)
