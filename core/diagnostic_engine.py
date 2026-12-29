"""Combined diagnostic engine unifying log analysis, mod scan findings, and optional AI insights."""

from __future__ import annotations

import dataclasses
import logging
from pathlib import Path
from typing import Any, Optional

from core.log_analyzer import LogAnalyzer, extract_relevant_log_excerpt, read_log_file
from core.mod_scanner import ModScanner
from database.database_manager import DatabaseManager
from database.models import (
    AIDiagnosticResponse,
    ConfidenceLevel,
    DiagnosticFinding,
    DiagnosticReport,
    FindingStatus,
    IssueSeverity,
    MinecraftInstance,
    ScanIssue,
    ScanResult,
)

logger = logging.getLogger(__name__)


def _scan_issue_to_finding(issue: ScanIssue) -> DiagnosticFinding:
    """Translate a confirmed static ModScanner issue into a DiagnosticFinding."""
    repair_map = {
        "corrupted_jar": ("disable_mod", True),
        "duplicate_jar": ("quarantine_duplicate_mod", True),
        "duplicate_mod_id": ("quarantine_duplicate_mod", True),
        "wrong_loader": ("disable_mod", True),
        "incompatible_mc_version": ("replace_incompatible_version", True),
        "missing_dependency": ("install_missing_dependency", True),
        "incompatible_dependency_version": ("replace_incompatible_version", True),
        "mod_incompatibility": ("disable_mod", True),
    }
    action_type, supported = repair_map.get(issue.code, (None, False))
    params: dict[str, Any] = {}
    if issue.affected_mods:
        params["mod_id"] = issue.affected_mods[0]
    if issue.affected_files:
        params["files"] = list(issue.affected_files)
    if issue.related_mod_id:
        params["dependency_query"] = issue.related_mod_id
        if issue.code == "incompatible_dependency_version":
            params["mod_id"] = issue.related_mod_id

    return DiagnosticFinding(
        title=issue.title,
        severity=issue.severity,
        category=issue.code,
        status=FindingStatus.CONFIRMED,
        confidence=ConfidenceLevel.HIGH,
        likely_cause=issue.description,
        evidence=[f"Static mod scan of instance mods folder ({issue.code})"],
        affected_mods=list(issue.affected_mods),
        suggested_solutions=[issue.suggested_fix] if issue.suggested_fix else [],
        auto_repair_supported=supported,
        repair_action_type=action_type,
        repair_parameters=params,
    )


def generate_manual_guide(
    confirmed: list[DiagnosticFinding],
    suspected: list[DiagnosticFinding],
    ai_response: Optional[AIDiagnosticResponse] = None,
) -> list[str]:
    """Build clear, numbered manual troubleshooting steps ('Guide me')."""
    steps: list[str] = []

    if confirmed:
        steps.append("Close Minecraft and its launcher completely before modifying any mod files.")
        for f in confirmed:
            sol = f.suggested_solutions[0] if f.suggested_solutions else f.likely_cause
            steps.append(f"[Confirmed — {f.title}]: {sol}")

    if suspected:
        for f in suspected:
            sol = f.suggested_solutions[0] if f.suggested_solutions else f.likely_cause
            steps.append(f"[Suspected — {f.title}]: {sol}")

    if ai_response:
        for act in ai_response.recommended_actions:
            desc = act.get("description") or act.get("step") or act.get("title")
            if desc and str(desc) not in steps:
                steps.append(f"[AI Suggestion]: {desc}")
        if ai_response.additional_information_needed:
            steps.append(
                "If the issue persists, collect additional diagnostics: "
                + "; ".join(ai_response.additional_information_needed)
            )

    if not steps:
        steps = [
            "No confirmed errors were detected in the supplied logs or mod scan.",
            "Reproduce the issue in Minecraft, then load the freshly updated 'logs/latest.log' or newest crash report from 'crash-reports/'.",
            "If the crash happens with no explicit mod error, test disabling recently installed mods in small batches (binary search) while keeping backups.",
        ]
    else:
        steps.append(
            "After applying changes, click 'Rescan Mods' in ModAnvil and launch Minecraft to verify the fix."
        )

    return steps


class DiagnosticEngine:
    """Orchestrates rule-based log/scan diagnostics and optional AI investigation."""

    def __init__(
        self,
        db: DatabaseManager,
        scanner: ModScanner,
        log_analyzer: Optional[LogAnalyzer] = None,
        ai_provider: Any = None,
    ) -> None:
        self.db = db
        self.scanner = scanner
        self.log_analyzer = log_analyzer or LogAnalyzer()
        self.ai_provider = ai_provider

    def set_ai_provider(self, provider: Any) -> None:
        self.ai_provider = provider

    def run_diagnosis(
        self,
        instance: MinecraftInstance,
        *,
        user_description: str = "",
        log_files: Optional[list[Path]] = None,
        pasted_log_text: str = "",
        scan_result: Optional[ScanResult] = None,
        use_ai: bool = False,
        followup_history: Optional[list[dict[str, str]]] = None,
        persist: bool = True,
    ) -> DiagnosticReport:
        """Run rule-based log + static scan diagnostics and optionally invoke AI assistant."""
        scan = scan_result or self.scanner.scan_instance(instance, persist=True)
        log_sources: list[str] = []
        combined_log_chunks: list[str] = []

        for path in log_files or []:
            p = Path(path)
            if p.is_file():
                try:
                    content = read_log_file(p)
                    log_sources.append(str(p))
                    combined_log_chunks.append(f"=== LOG FILE: {p.name} ===\n{content}")
                except OSError as exc:
                    logger.warning("Could not read log file %s: %s", p, exc)

        if pasted_log_text and pasted_log_text.strip():
            log_sources.append("pasted_user_log")
            combined_log_chunks.append(f"=== PASTED LOG ===\n{pasted_log_text.strip()}")

        combined_logs = "\n\n".join(combined_log_chunks)
        log_findings = self.log_analyzer.analyze_text(combined_logs, installed_mods=scan.mods)

        # Merge confirmed static scan issues (avoiding missing_mods_dir info noise unless relevant)
        all_findings: list[DiagnosticFinding] = list(log_findings)
        seen_titles = {f.title.lower() for f in all_findings}
        for issue in scan.issues:
            if issue.code == "missing_mods_dir":
                continue
            finding = _scan_issue_to_finding(issue)
            if finding.title.lower() not in seen_titles:
                seen_titles.add(finding.title.lower())
                all_findings.append(finding)

        confirmed = [f for f in all_findings if f.status == FindingStatus.CONFIRMED]
        suspected = [f for f in all_findings if f.status == FindingStatus.SUSPECTED]

        ai_response: Optional[AIDiagnosticResponse] = None
        ai_error: Optional[str] = None

        if use_ai:
            if self.ai_provider is None or not self.ai_provider.is_configured():
                ai_error = (
                    "AI troubleshooting is currently unavailable in Settings. "
                    "Rule-based diagnostics remain fully functional."
                )
            else:
                try:
                    recent_changes = (
                        self.db.get_installation_history(instance.id, limit=15)
                        if instance.id is not None
                        else []
                    )
                    log_excerpt = extract_relevant_log_excerpt(combined_logs) if combined_logs else ""
                    ai_response = self.ai_provider.diagnose(
                        instance=instance,
                        user_description=user_description,
                        installed_mods=scan.mods,
                        log_excerpt=log_excerpt,
                        rule_findings=all_findings,
                        recent_changes=recent_changes,
                        followup_history=followup_history,
                    )
                except Exception as exc:
                    logger.warning("AI diagnostic request failed: %s", exc)
                    ai_error = str(exc)

        manual_steps = generate_manual_guide(confirmed, suspected, ai_response)

        report = DiagnosticReport(
            instance_id=instance.id or 0,
            user_description=user_description,
            log_sources=log_sources,
            confirmed_findings=confirmed,
            suspected_findings=suspected,
            manual_guide_steps=manual_steps,
            ai_response=ai_response,
            ai_error=ai_error,
        )

        if persist and instance.id is not None:
            report.id = self.db.save_diagnostic_report(
                instance_id=instance.id,
                user_description=user_description,
                log_sources=log_sources,
                confirmed_findings=[dataclasses.asdict(f) for f in confirmed],
                suspected_findings=[dataclasses.asdict(f) for f in suspected],
                manual_guide=manual_steps,
                ai_response=dataclasses.asdict(ai_response) if ai_response else None,
            )

        return report
