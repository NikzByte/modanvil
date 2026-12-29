"""Rule-based Minecraft log and crash-report analyzer.

Separates confirmed loader/runtime errors from suspected causes, and never blames
a mod solely because its package appears in a Java stack trace.
"""

from __future__ import annotations

import gzip
import json
import logging
import re
from pathlib import Path
from typing import Any, Optional

from core.paths import get_resource_path
from database.models import (
    ConfidenceLevel,
    DiagnosticFinding,
    FindingStatus,
    IssueSeverity,
    MinecraftInstance,
    ModMetadata,
)

logger = logging.getLogger(__name__)

# Cap log reads at 4 MB so gigantic debug logs never stall the desktop app
MAX_LOG_READ_BYTES = 4 * 1024 * 1024

JAVA_CLASS_MAJOR_TO_VERSION = {
    52: "Java 8",
    55: "Java 11",
    60: "Java 16",
    61: "Java 17",
    62: "Java 18",
    63: "Java 19",
    64: "Java 20",
    65: "Java 21",
    66: "Java 22",
    67: "Java 23",
    68: "Java 24",
    69: "Java 25",
}

FABRIC_API_SUBMODULE_PREFIXES = (
    "fabric-api",
    "fabric-lifecycle-",
    "fabric-resource-",
    "fabric-networking-",
    "fabric-rendering-",
    "fabric-item-",
    "fabric-object-",
    "fabric-key-binding-",
    "fabric-events-",
    "fabric-command-",
    "fabric-screen-",
    "fabric-registry-",
)


def _is_fabric_api_id(dep_id: str) -> bool:
    low = dep_id.strip().lower()
    return low in ("fabric", "fabric-api", "fabric_api") or any(
        low.startswith(p) for p in FABRIC_API_SUBMODULE_PREFIXES
    )


def discover_instance_logs(instance: MinecraftInstance, max_files: int = 20) -> list[Path]:
    """Return discovered log and crash-report files in the instance, most recent first."""
    root = Path(instance.root_dir)
    candidates: list[Path] = []

    latest = root / "logs" / "latest.log"
    if latest.is_file():
        candidates.append(latest)

    crash_dir = root / "crash-reports"
    if crash_dir.is_dir():
        crashes = sorted(
            [p for p in crash_dir.iterdir() if p.is_file() and p.suffix.lower() in (".txt", ".log")],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        candidates.extend(crashes[:10])

    logs_dir = root / "logs"
    if logs_dir.is_dir():
        others = sorted(
            [
                p
                for p in logs_dir.iterdir()
                if p.is_file()
                and p.name.lower() != "latest.log"
                and (p.name.lower().endswith(".log") or p.name.lower().endswith(".log.gz"))
            ],
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
        candidates.extend(others[:10])

    return candidates[:max_files]


def read_log_file(path: Path, max_bytes: int = MAX_LOG_READ_BYTES) -> str:
    """Safely read a .log, .txt, or .log.gz file with a strict memory cap."""
    file_path = Path(path)
    if not file_path.is_file():
        raise FileNotFoundError(f"Log file not found: {file_path}")

    if file_path.name.lower().endswith(".gz"):
        with gzip.open(file_path, "rb") as fh:
            raw = fh.read(max_bytes)
        return raw.decode("utf-8", errors="replace")

    size = file_path.stat().st_size
    with file_path.open("rb") as fh:
        if size > max_bytes:
            # Read the first 1 MB (startup banner + mod loading) and last 3 MB (crash / tail)
            head = fh.read(1024 * 1024)
            fh.seek(max(0, size - (max_bytes - 1024 * 1024)))
            tail = fh.read()
            raw = head + b"\n... [truncated middle of large log] ...\n" + tail
        else:
            raw = fh.read()
    return raw.decode("utf-8", errors="replace")


def extract_relevant_log_excerpt(text: str, max_chars: int = 8000) -> str:
    """Extract high-signal error lines & surrounding context from a log for AI/UI display."""
    lines = text.splitlines()
    keywords = (
        "error",
        "exception",
        "fatal",
        "crash",
        "caused by",
        "mixin",
        "modresolutionexception",
        "modloadingexception",
        "requires",
        "incompatible",
        "outofmemoryerror",
        "unsupportedclassversionerror",
        "noclassdeffounderror",
        "duplicate",
        "missing",
    )
    selected_indices: set[int] = set()
    # Always include first 12 lines for MC/loader header
    for i in range(min(12, len(lines))):
        selected_indices.add(i)

    for idx, line in enumerate(lines):
        low = line.lower()
        if any(k in low for k in keywords):
            for neighbor in range(max(0, idx - 1), min(len(lines), idx + 4)):
                selected_indices.add(neighbor)

    if len(selected_indices) <= 12:
        # Fallback: take tail of log
        for idx in range(max(0, len(lines) - 80), len(lines)):
            selected_indices.add(idx)

    ordered = sorted(selected_indices)
    parts: list[str] = []
    prev = -1
    total = 0
    for idx in ordered:
        if prev != -1 and idx > prev + 1:
            parts.append("...")
        line = lines[idx]
        if total + len(line) + 1 > max_chars:
            parts.append("... [excerpt truncated]")
            break
        parts.append(line)
        total += len(line) + 1
        prev = idx
    return "\n".join(parts)


class LogAnalyzer:
    """Rule-based diagnostic analyzer for Minecraft logs and crash reports."""

    def __init__(self, patterns_path: Optional[Path] = None) -> None:
        self.patterns_path = patterns_path or get_resource_path("resources/error_patterns.json")
        self.patterns = self._load_patterns()

    def _load_patterns(self) -> list[dict[str, Any]]:
        try:
            raw = json.loads(self.patterns_path.read_text(encoding="utf-8"))
            items = raw.get("patterns", [])
            compiled: list[dict[str, Any]] = []
            for p in items:
                entry = dict(p)
                entry["_compiled"] = re.compile(p["regex"], re.IGNORECASE)
                compiled.append(entry)
            return compiled
        except Exception as exc:
            logger.error("Failed loading error patterns from %s: %s", self.patterns_path, exc)
            return []

    def analyze_text(
        self,
        log_text: str,
        installed_mods: Optional[list[ModMetadata]] = None,
    ) -> list[DiagnosticFinding]:
        """Analyze raw Minecraft log/crash text and return structured findings."""
        if not log_text or not log_text.strip():
            return []

        findings: list[DiagnosticFinding] = []
        seen_keys: set[tuple[str, str]] = set()
        known_mods = installed_mods or []

        def _add(finding: DiagnosticFinding) -> None:
            key = (finding.category, finding.title.lower())
            if key not in seen_keys:
                seen_keys.add(key)
                findings.append(finding)

        # 1. Structured Fabric ModResolutionException parser (high precision, CONFIRMED)
        for f in self._parse_fabric_resolution_errors(log_text):
            _add(f)

        # 2. Structured Forge / NeoForge dependency & mod loading errors (high precision, CONFIRMED)
        for f in self._parse_forge_dependency_errors(log_text):
            _add(f)

        # 3. Pattern-based rules from error_patterns.json
        for f in self._apply_json_patterns(log_text, known_mods):
            _add(f)

        # Sort confirmed critical/error first, then suspected
        sev_order = {
            IssueSeverity.CRITICAL: 0,
            IssueSeverity.ERROR: 1,
            IssueSeverity.WARNING: 2,
            IssueSeverity.INFO: 3,
        }
        findings.sort(
            key=lambda x: (
                0 if x.status == FindingStatus.CONFIRMED else 1,
                sev_order.get(x.severity, 9),
                x.title,
            )
        )
        return findings

    def analyze_file(
        self,
        log_path: Path,
        installed_mods: Optional[list[ModMetadata]] = None,
    ) -> list[DiagnosticFinding]:
        return self.analyze_text(read_log_file(log_path), installed_mods=installed_mods)

    # --- Structured parsers ---

    def _parse_fabric_resolution_errors(self, text: str) -> list[DiagnosticFinding]:
        findings: list[DiagnosticFinding] = []

        # Pattern A: "Mod 'Sodium Extra' (sodium-extra) 0.5.4 requires version 0.5.8 or later of mod 'Sodium' (sodium), which is missing!"
        # Pattern B: "Mod 'X' (x) 1.0 requires any version of fabric-api, which is missing!"
        # Pattern C: "Mod 'X' (x) 1.0 requires version 1.20.4 of 'Minecraft' (minecraft), but only the wrong version is present: 1.20.1!"
        req_re = re.compile(
            r"Mod\s+'([^']+)'\s+\(([^)]+)\)\s+[^\n]*?requires\s+([^\n,]+?)\s+of\s+(?:mod\s+)?(?:'[^']+'\s+\()?([a-zA-Z0-9_\-]+)\)?,\s*(which is missing|but only the wrong version is present:\s*[^\n!]+)",
            re.IGNORECASE,
        )
        for match in req_re.finditer(text):
            mod_name, mod_id, req_ver, dep_id, problem = (g.strip() for g in match.groups())
            evidence = [match.group(0).strip()]
            dep_low = dep_id.lower()
            is_missing = "missing" in problem.lower()

            if dep_low == "minecraft":
                findings.append(
                    DiagnosticFinding(
                        title=f"Incorrect Minecraft version for {mod_name} ({mod_id})",
                        severity=IssueSeverity.CRITICAL,
                        category="incorrect_minecraft_version",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"'{mod_name}' requires Minecraft {req_ver}, which does not match the instance.",
                        evidence=evidence,
                        affected_mods=[mod_id],
                        suggested_solutions=[
                            f"Replace '{mod_name}' with a build compatible with your Minecraft version.",
                            f"Or disable '{mod_name}' if no compatible release exists.",
                        ],
                        auto_repair_supported=True,
                        repair_action_type="replace_incompatible_version",
                        repair_parameters={"mod_id": mod_id},
                    )
                )
            elif dep_low in ("fabricloader", "quilt_loader"):
                findings.append(
                    DiagnosticFinding(
                        title=f"Incorrect mod loader version required by {mod_name}",
                        severity=IssueSeverity.CRITICAL,
                        category="incorrect_loader_version",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"'{mod_name}' requires {dep_id} ({req_ver}), which is not satisfied by your current loader.",
                        evidence=evidence,
                        affected_mods=[mod_id],
                        suggested_solutions=[
                            f"Update your {dep_id} installation in your Minecraft launcher to satisfy {req_ver}."
                        ],
                        auto_repair_supported=False,
                    )
                )
            elif dep_low == "java":
                findings.append(
                    DiagnosticFinding(
                        title=f"Unsupported Java version required by {mod_name}",
                        severity=IssueSeverity.CRITICAL,
                        category="unsupported_java_version",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"'{mod_name}' requires Java {req_ver}, which does not match your current Java runtime.",
                        evidence=evidence,
                        affected_mods=[mod_id],
                        suggested_solutions=[
                            f"Configure your launcher profile to use Java matching {req_ver}."
                        ],
                        auto_repair_supported=False,
                    )
                )
            elif _is_fabric_api_id(dep_low) and is_missing:
                findings.append(
                    DiagnosticFinding(
                        title="Missing Fabric API",
                        severity=IssueSeverity.CRITICAL,
                        category="missing_fabric_api",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"'{mod_name}' requires Fabric API ('{dep_id}'), which is not installed.",
                        evidence=evidence,
                        affected_mods=[mod_id, "fabric-api"],
                        suggested_solutions=[
                            "Install Fabric API matching your exact Minecraft version from Modrinth."
                        ],
                        auto_repair_supported=True,
                        repair_action_type="install_missing_dependency",
                        repair_parameters={"dependency_query": "fabric-api", "required_by": mod_id},
                    )
                )
            elif is_missing:
                findings.append(
                    DiagnosticFinding(
                        title=f"Missing required dependency '{dep_id}' for {mod_name}",
                        severity=IssueSeverity.CRITICAL,
                        category="missing_dependency",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"'{mod_name}' cannot load because required dependency '{dep_id}' ({req_ver}) is not installed.",
                        evidence=evidence,
                        affected_mods=[mod_id, dep_id],
                        suggested_solutions=[
                            f"Install '{dep_id}' ({req_ver}) compatible with your Minecraft version and loader."
                        ],
                        auto_repair_supported=True,
                        repair_action_type="install_missing_dependency",
                        repair_parameters={"dependency_query": dep_id, "required_by": mod_id},
                    )
                )
            else:
                findings.append(
                    DiagnosticFinding(
                        title=f"Dependency version mismatch: '{dep_id}' required by {mod_name}",
                        severity=IssueSeverity.CRITICAL,
                        category="dependency_version_mismatch",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"'{mod_name}' requires '{dep_id}' ({req_ver}), {problem}.",
                        evidence=evidence,
                        affected_mods=[mod_id, dep_id],
                        suggested_solutions=[
                            f"Update or replace '{dep_id}' to match {req_ver}.",
                            f"Or use a version of '{mod_name}' compatible with your installed '{dep_id}'.",
                        ],
                        auto_repair_supported=True,
                        repair_action_type="replace_incompatible_version",
                        repair_parameters={"mod_id": dep_id},
                    )
                )

        # Fabric explicit incompatibility: "Mod 'A' (a) is incompatible with any version of mod 'B' (b)"
        incompat_re = re.compile(
            r"Mod\s+'([^']+)'\s+\(([^)]+)\)\s+[^\n]*?(?:is incompatible with|breaks)\s+[^\n]*?mod\s+'([^']+)'\s+\(([^)]+)\)",
            re.IGNORECASE,
        )
        for match in incompat_re.finditer(text):
            m1_name, m1_id, m2_name, m2_id = (g.strip() for g in match.groups())
            findings.append(
                DiagnosticFinding(
                    title=f"Mod incompatibility: {m1_name} conflicts with {m2_name}",
                    severity=IssueSeverity.CRITICAL,
                    category="mod_incompatibility",
                    status=FindingStatus.CONFIRMED,
                    confidence=ConfidenceLevel.HIGH,
                    likely_cause=f"Fabric Loader explicitly rejected loading '{m1_name}' alongside '{m2_name}'.",
                    evidence=[match.group(0).strip()],
                    affected_mods=[m1_id, m2_id],
                    suggested_solutions=[
                        f"Disable or remove either '{m1_name}' or '{m2_name}'."
                    ],
                    auto_repair_supported=True,
                    repair_action_type="disable_mod",
                    repair_parameters={"mod_id": m2_id},
                )
            )

        return findings

    def _parse_forge_dependency_errors(self, text: str) -> list[DiagnosticFinding]:
        findings: list[DiagnosticFinding] = []
        # Forge / NeoForge: "Mod ID: 'jei', Requested by: 'create', Expected range: '[15.2,)', Actual version: '[MISSING]'"
        forge_dep_re = re.compile(
            r"Mod ID:\s*'([^']+)',\s*Requested by:\s*'([^']+)',\s*Expected range:\s*'([^']+)',\s*Actual version:\s*'([^']+)'",
            re.IGNORECASE,
        )
        for match in forge_dep_re.finditer(text):
            dep_id, req_by, expected, actual = (g.strip() for g in match.groups())
            dep_low = dep_id.lower()
            is_missing = "missing" in actual.lower()
            evidence = [match.group(0).strip()]

            if dep_low == "minecraft":
                findings.append(
                    DiagnosticFinding(
                        title=f"Incorrect Minecraft version for '{req_by}'",
                        severity=IssueSeverity.CRITICAL,
                        category="incorrect_minecraft_version",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"Mod '{req_by}' expects Minecraft {expected}, but found {actual}.",
                        evidence=evidence,
                        affected_mods=[req_by],
                        suggested_solutions=[
                            f"Install a version of '{req_by}' built for Minecraft {actual}, or disable '{req_by}'."
                        ],
                        auto_repair_supported=True,
                        repair_action_type="replace_incompatible_version",
                        repair_parameters={"mod_id": req_by},
                    )
                )
            elif dep_low in ("forge", "neoforge"):
                findings.append(
                    DiagnosticFinding(
                        title=f"Incorrect {dep_id} loader version for '{req_by}'",
                        severity=IssueSeverity.CRITICAL,
                        category="incorrect_loader_version",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"Mod '{req_by}' requires {dep_id} {expected}, but {actual} is installed.",
                        evidence=evidence,
                        affected_mods=[req_by],
                        suggested_solutions=[
                            f"Update {dep_id} to a version inside {expected}."
                        ],
                        auto_repair_supported=False,
                    )
                )
            elif is_missing:
                findings.append(
                    DiagnosticFinding(
                        title=f"Missing required dependency '{dep_id}' for '{req_by}'",
                        severity=IssueSeverity.CRITICAL,
                        category="missing_dependency",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"Mod '{req_by}' requires '{dep_id}' ({expected}), which is missing.",
                        evidence=evidence,
                        affected_mods=[req_by, dep_id],
                        suggested_solutions=[
                            f"Install '{dep_id}' matching version range {expected}."
                        ],
                        auto_repair_supported=True,
                        repair_action_type="install_missing_dependency",
                        repair_parameters={"dependency_query": dep_id, "required_by": req_by},
                    )
                )
            else:
                findings.append(
                    DiagnosticFinding(
                        title=f"Dependency version mismatch: '{dep_id}' ({actual} vs {expected})",
                        severity=IssueSeverity.CRITICAL,
                        category="dependency_version_mismatch",
                        status=FindingStatus.CONFIRMED,
                        confidence=ConfidenceLevel.HIGH,
                        likely_cause=f"Mod '{req_by}' requires '{dep_id}' {expected}, but {actual} is installed.",
                        evidence=evidence,
                        affected_mods=[req_by, dep_id],
                        suggested_solutions=[
                            f"Update or replace '{dep_id}' to satisfy {expected}."
                        ],
                        auto_repair_supported=True,
                        repair_action_type="replace_incompatible_version",
                        repair_parameters={"mod_id": dep_id},
                    )
                )

        # Also handle simpler Forge phrasing: "Mod create requires flywheel 0.6.10 or above"
        simple_forge_re = re.compile(
            r"Mod\s+([a-zA-Z0-9_\-]+)\s+requires\s+([a-zA-Z0-9_\-]+)\s+([^\n]+?)\s*(?:Currently,\s*([a-zA-Z0-9_\-]+)\s+is\s+not installed|Currently,\s*([a-zA-Z0-9_\-]+)\s+is\s+([^\n]+))",
            re.IGNORECASE,
        )
        for match in simple_forge_re.finditer(text):
            req_by = match.group(1).strip()
            dep_id = match.group(2).strip()
            expected = match.group(3).strip().rstrip(".")
            not_installed = match.group(4) is not None
            findings.append(
                DiagnosticFinding(
                    title=(
                        f"Missing required dependency '{dep_id}' for '{req_by}'"
                        if not_installed
                        else f"Dependency version mismatch: '{dep_id}' required by '{req_by}'"
                    ),
                    severity=IssueSeverity.CRITICAL,
                    category="missing_dependency" if not_installed else "dependency_version_mismatch",
                    status=FindingStatus.CONFIRMED,
                    confidence=ConfidenceLevel.HIGH,
                    likely_cause=match.group(0).strip(),
                    evidence=[match.group(0).strip()],
                    affected_mods=[req_by, dep_id],
                    suggested_solutions=[
                        f"Install or update '{dep_id}' ({expected})."
                    ],
                    auto_repair_supported=True,
                    repair_action_type=(
                        "install_missing_dependency" if not_installed else "replace_incompatible_version"
                    ),
                    repair_parameters={
                        "dependency_query": dep_id,
                        "mod_id": dep_id,
                        "required_by": req_by,
                    },
                )
            )

        return findings

    def _apply_json_patterns(
        self, text: str, installed_mods: list[ModMetadata]
    ) -> list[DiagnosticFinding]:
        findings: list[DiagnosticFinding] = []
        lines = text.splitlines()

        for pattern in self.patterns:
            compiled: re.Pattern[str] = pattern["_compiled"]
            matched_lines: list[str] = []
            first_match: Optional[re.Match[str]] = None
            first_line_idx = -1

            for idx, line in enumerate(lines):
                m = compiled.search(line)
                if m:
                    if first_match is None:
                        first_match = m
                        first_line_idx = idx
                    matched_lines.append(line.strip())
                    if len(matched_lines) >= 5:
                        break

            if first_match is None:
                continue

            category = str(pattern["category"])
            title = str(pattern["title"])
            likely_cause = str(pattern["likely_cause"])
            status = FindingStatus(pattern.get("status", "suspected"))
            confidence = ConfidenceLevel(pattern.get("confidence", "medium"))
            affected_mods: list[str] = []
            repair_params: dict[str, Any] = {}

            # Enrich UnsupportedClassVersionError with exact Java version mapping
            if pattern["id"] == "unsupported_java_class_version" and first_match.lastindex and first_match.lastindex >= 2:
                req_major = int(first_match.group(1))
                cur_major = int(first_match.group(2))
                req_java = JAVA_CLASS_MAJOR_TO_VERSION.get(req_major, f"class version {req_major}")
                cur_java = JAVA_CLASS_MAJOR_TO_VERSION.get(cur_major, f"class version {cur_major}")
                title = f"Unsupported Java version: requires {req_java}, running {cur_java}"
                likely_cause = (
                    f"A mod or Minecraft component requires {req_java} (class version {req_major}), "
                    f"but the game was launched with {cur_java} (class version {cur_major})."
                )

            # Enrich Mixin errors with mixin config identifier (still marked SUSPECTED unless explicit!)
            if category == "mixin_error":
                window = "\n".join(lines[max(0, first_line_idx - 2) : min(len(lines), first_line_idx + 8)])
                mixin_cfg = re.search(r"([a-zA-Z0-9_\-]+(?:\.mixins?|-mixins?)\.json)", window)
                if mixin_cfg:
                    cfg_name = mixin_cfg.group(1)
                    mod_hint = re.sub(r"(?:\.mixins?|-mixins?)\.json$", "", cfg_name, flags=re.IGNORECASE)
                    affected_mods.append(mod_hint)
                    repair_params["mod_id"] = mod_hint
                    likely_cause += f" Mixin config '{cfg_name}' failed to apply (suspected mod: '{mod_hint}')."

            # Enrich corrupted JAR with explicit filename if present in log line
            if category == "corrupted_mod_file":
                window = "\n".join(lines[max(0, first_line_idx - 2) : min(len(lines), first_line_idx + 4)])
                jar_m = re.search(r"([A-Za-z0-9_.+\-]+\.jar)", window)
                if jar_m:
                    jar_name = jar_m.group(1)
                    title = f"Corrupted mod JAR file: {jar_name}"
                    affected_mods.append(jar_name)
                    repair_params["filename"] = jar_name

            # Enrich mod init error with explicit mod id ONLY when explicitly named (not random stack frames!)
            if category == "mod_initialization_error":
                window = "\n".join(lines[max(0, first_line_idx) : min(len(lines), first_line_idx + 5)])
                explicit_mod = re.search(
                    r"(?:Mod\s+'?([a-z0-9_\-]+)'?\s+failed|Caught exception from\s+([a-z0-9_\-]+)|mod\s+([a-z0-9_\-]+)\s+encountered an error)",
                    window,
                    re.IGNORECASE,
                )
                if explicit_mod:
                    mid = next(g for g in explicit_mod.groups() if g)
                    affected_mods.append(mid)
                    repair_params["mod_id"] = mid

            # For missing_class / stack-trace errors: check installed mod names in nearby stack trace
            # strictly as LOW-confidence contextual leads — NEVER blame solely from stack trace!
            if category == "missing_class" and installed_mods:
                window = "\n".join(lines[first_line_idx : min(len(lines), first_line_idx + 15)]).lower()
                contextual_leads = [
                    m.mod_id
                    for m in installed_mods
                    if len(m.mod_id) >= 4 and m.mod_id.lower() in window
                ][:3]
                if contextual_leads:
                    affected_mods.extend(contextual_leads)
                    status = FindingStatus.SUSPECTED
                    confidence = ConfidenceLevel.LOW
                    likely_cause += (
                        " Stack trace mentions related identifier(s): "
                        + ", ".join(contextual_leads)
                        + " (treated strictly as suspected context, not confirmed blame)."
                    )

            findings.append(
                DiagnosticFinding(
                    title=title,
                    severity=IssueSeverity(pattern.get("severity", "error")),
                    category=category,
                    status=status,
                    confidence=confidence,
                    likely_cause=likely_cause,
                    evidence=matched_lines,
                    affected_mods=affected_mods,
                    suggested_solutions=list(pattern.get("suggested_solutions", [])),
                    auto_repair_supported=bool(pattern.get("auto_repair_supported", False)),
                    repair_action_type=pattern.get("repair_action_type"),
                    repair_parameters=repair_params,
                )
            )

        return findings
