"""Google Gemini AI troubleshooting provider using the official google-genai SDK."""

from __future__ import annotations

import json
import logging
import re
from typing import Any, Callable, Literal, Optional

from pydantic import BaseModel, Field

from ai.base_provider import (
    AIConfigurationError,
    AINetworkError,
    AIProviderError,
    AIResponseParseError,
    BaseAIProvider,
)
from ai.prompts import SUPPORTED_REPAIR_ACTIONS, SYSTEM_INSTRUCTION, build_diagnostic_prompt
from database.models import (
    AIDiagnosticResponse,
    ConfidenceLevel,
    DiagnosticFinding,
    MinecraftInstance,
    ModMetadata,
)

logger = logging.getLogger(__name__)


class SuspectedCauseSchema(BaseModel):
    title: str = Field(description="Short title of the confirmed or suspected cause.")
    explanation: str = Field(description="Plain-language explanation grounded in evidence.")
    status: Literal["confirmed", "suspected"] = Field(
        description="Whether this cause is confirmed by logs/metadata or suspected."
    )


class RecommendedActionSchema(BaseModel):
    action_type: Literal[
        "disable_mod",
        "install_missing_dependency",
        "replace_incompatible_version",
        "restore_previous_version",
        "quarantine_duplicate_mod",
        "update_mod",
        "manual_step",
    ] = Field(description="One of ModAnvil's predefined safe actions or manual_step.")
    title: str = Field(description="Short action label.")
    description: str = Field(description="Clear user-facing explanation of the step.")
    target_mod_id: str = Field(
        default="", description="Mod ID or dependency slug if applicable, else empty string."
    )


class GeminiDiagnosticSchema(BaseModel):
    """Structured JSON schema matching ModAnvil's required diagnostic response fields."""

    summary: str = Field(description="Concise plain-language summary of the diagnosis.")
    suspected_causes: list[SuspectedCauseSchema] = Field(default_factory=list)
    affected_mods: list[str] = Field(default_factory=list)
    evidence: list[str] = Field(default_factory=list)
    confidence: Literal["low", "medium", "high"] = Field(default="low")
    recommended_actions: list[RecommendedActionSchema] = Field(default_factory=list)
    additional_information_needed: list[str] = Field(default_factory=list)


def parse_ai_response_json(
    raw_text: str,
    *,
    provider_name: str = "gemini",
    model_name: str = "",
) -> AIDiagnosticResponse:
    """Parse and validate a JSON string (tolerating markdown fences) into AIDiagnosticResponse."""
    cleaned = (raw_text or "").strip()
    if not cleaned:
        raise AIResponseParseError("AI returned an empty diagnostic response.")

    # Strip optional ```json ... ``` wrapper
    fence = re.match(r"^```(?:json)?\s*(.*?)\s*```$", cleaned, flags=re.DOTALL | re.IGNORECASE)
    if fence:
        cleaned = fence.group(1).strip()

    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        raise AIResponseParseError(f"AI response was not valid JSON: {exc}") from exc

    if not isinstance(data, dict):
        raise AIResponseParseError("AI response JSON must be an object.")

    summary = str(data.get("summary") or "").strip()
    if not summary:
        raise AIResponseParseError("AI response JSON is missing required 'summary' field.")

    causes_out: list[dict[str, str]] = []
    for item in data.get("suspected_causes") or []:
        if isinstance(item, dict):
            status_raw = str(item.get("status", "suspected")).lower()
            causes_out.append(
                {
                    "title": str(item.get("title") or "Possible cause"),
                    "explanation": str(item.get("explanation") or ""),
                    "status": "confirmed" if status_raw == "confirmed" else "suspected",
                }
            )
        elif isinstance(item, str) and item.strip():
            causes_out.append({"title": item.strip(), "explanation": "", "status": "suspected"})

    actions_out: list[dict[str, Any]] = []
    for act in data.get("recommended_actions") or []:
        if isinstance(act, dict):
            atype = str(act.get("action_type") or "manual_step").strip().lower()
            if atype not in SUPPORTED_REPAIR_ACTIONS:
                atype = "manual_step"
            actions_out.append(
                {
                    "action_type": atype,
                    "title": str(act.get("title") or atype),
                    "description": str(act.get("description") or ""),
                    "target_mod_id": str(act.get("target_mod_id") or ""),
                }
            )
        elif isinstance(act, str) and act.strip():
            actions_out.append(
                {
                    "action_type": "manual_step",
                    "title": "Manual Step",
                    "description": act.strip(),
                    "target_mod_id": "",
                }
            )

    conf_raw = str(data.get("confidence", "low")).strip().lower()
    confidence = (
        ConfidenceLevel(conf_raw)
        if conf_raw in ("low", "medium", "high")
        else ConfidenceLevel.LOW
    )

    return AIDiagnosticResponse(
        summary=summary,
        suspected_causes=causes_out,
        affected_mods=[str(m) for m in (data.get("affected_mods") or []) if str(m).strip()],
        evidence=[str(e) for e in (data.get("evidence") or []) if str(e).strip()],
        confidence=confidence,
        recommended_actions=actions_out,
        additional_information_needed=[
            str(q) for q in (data.get("additional_information_needed") or []) if str(q).strip()
        ],
        raw_provider=provider_name,
        model_name=model_name,
    )


class GeminiProvider(BaseAIProvider):
    """Gemini diagnostic provider using google-genai structured JSON output."""

    provider_name = "gemini"

    def __init__(
        self,
        api_key_getter: Callable[[], str],
        model_getter: Optional[Callable[[], str]] = None,
        client_factory: Optional[Callable[[str], Any]] = None,
    ) -> None:
        self._get_api_key = api_key_getter
        self._get_model = model_getter or (lambda: "gemini-3.5-flash-lite")
        self._client_factory = client_factory

    def is_configured(self) -> bool:
        return bool((self._get_api_key() or "").strip())

    def diagnose(
        self,
        *,
        instance: MinecraftInstance,
        user_description: str,
        installed_mods: list[ModMetadata],
        log_excerpt: str,
        rule_findings: list[DiagnosticFinding],
        recent_changes: list[dict[str, Any]],
        followup_history: Optional[list[dict[str, str]]] = None,
    ) -> AIDiagnosticResponse:
        api_key = (self._get_api_key() or "").strip()
        if not api_key:
            raise AIConfigurationError("ModAnvil AI is not configured.")

        model_name = (self._get_model() or "gemini-3.5-flash-lite").strip()
        prompt = build_diagnostic_prompt(
            instance=instance,
            user_description=user_description,
            installed_mods=installed_mods,
            log_excerpt=log_excerpt,
            rule_findings=rule_findings,
            recent_changes=recent_changes,
            followup_history=followup_history,
        )

        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise AIProviderError(
                "The 'google-genai' package is not installed. Run: pip install google-genai"
            ) from exc

        client = (
            self._client_factory(api_key)
            if self._client_factory is not None
            else genai.Client(api_key=api_key)
        )
        cfg = types.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            response_mime_type="application/json",
            response_schema=GeminiDiagnosticSchema,
            temperature=0.1,
        )

        # Try configured model first; if experiencing temporary 503 demand spike, try fallback Flash models
        fallback_candidates = [model_name]
        if self._client_factory is None:
            for alt in ("gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.6-flash", "gemini-3.7-flash"):
                if alt not in fallback_candidates:
                    fallback_candidates.append(alt)

        response = None
        used_model = model_name
        last_exc: Optional[Exception] = None
        for candidate_model in fallback_candidates:
            try:
                response = client.models.generate_content(
                    model=candidate_model,
                    contents=prompt,
                    config=cfg,
                )
                used_model = candidate_model
                break
            except Exception as exc:
                last_exc = exc
                msg = str(exc)
                low = msg.lower()
                if any(k in low for k in ("api key", "permission", "unauthenticated", "401", "403")):
                    raise AIConfigurationError(
                        "ModAnvil AI authentication failed. Please check your configuration."
                    ) from exc
                if ("503" in msg or "unavailable" in low or "overloaded" in low) and candidate_model != fallback_candidates[-1]:
                    logger.warning("Model %s temporarily unavailable (503); trying fallback model.", candidate_model)
                    continue
                if "503" in msg or "unavailable" in low:
                    raise AINetworkError(
                        "ModAnvil AI is temporarily busy due to high demand. Rule-based diagnostics ran above; please retry in a moment."
                    ) from exc
                raise AINetworkError(f"Failed to contact ModAnvil AI: {msg[:200]}") from exc

        if response is None:
            raise AINetworkError(f"Failed to contact ModAnvil AI: {str(last_exc)[:200]}")

        # Prefer structured `.parsed` when populated by google-genai, else parse `.text`
        parsed_obj = getattr(response, "parsed", None)
        if isinstance(parsed_obj, GeminiDiagnosticSchema):
            raw_json = parsed_obj.model_dump_json()
        else:
            raw_json = str(getattr(response, "text", "") or "")

        return parse_ai_response_json(
            raw_json, provider_name=self.provider_name, model_name=used_model
        )
