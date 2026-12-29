"""Predefined, safe, reversible automatic repair engine ('Fix it for me').

Never executes shell commands or AI-generated code. Only executes the 6
predefined repair operations with backup, rescan, and one-click rollback.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any, Callable, Optional

from core.backup_manager import BackupManager
from core.dependency_resolver import DependencyResolver, select_best_version
from core.mod_manager import ModManager
from core.mod_scanner import ModScanner
from core.update_manager import UpdateManager
from core.version_resolver import compare_versions
from database.database_manager import DatabaseManager
from database.models import (
    DiagnosticReport,
    MinecraftInstance,
    ModLoader,
    ModMetadata,
    RepairAction,
    RepairResult,
    ScanResult,
)
from repositories.base_repository import BaseModRepository

logger = logging.getLogger(__name__)

ALLOWED_REPAIR_TYPES = frozenset(
    {
        "disable_mod",
        "install_missing_dependency",
        "replace_incompatible_version",
        "restore_previous_version",
        "quarantine_duplicate_mod",
        "update_mod",
    }
)


class RepairError(Exception):
    """Raised when a repair action is unsupported, invalid, or fails execution."""


class RepairManager:
    """Translates diagnostic findings into previewable safe repairs with rollback."""

    def __init__(
        self,
        db: DatabaseManager,
        backup_manager: BackupManager,
        mod_manager: ModManager,
        scanner: ModScanner,
        repository: BaseModRepository,
        dependency_resolver: DependencyResolver,
        update_manager: UpdateManager,
    ) -> None:
        self.db = db
        self.backup_manager = backup_manager
        self.mod_manager = mod_manager
        self.scanner = scanner
        self.repository = repository
        self.dependency_resolver = dependency_resolver
        self.update_manager = update_manager

    def _find_mod(self, mods: list[ModMetadata], identifier: str) -> Optional[ModMetadata]:
        if not identifier:
            return None
        needle = identifier.strip().lower()
        for m in mods:
            if m.mod_id.lower() == needle or m.original_filename.lower() == needle:
                return m
        for m in mods:
            if needle in m.mod_id.lower() or needle in m.name.lower() or needle in m.original_filename.lower():
                return m
        return None

    def propose_repairs(
        self,
        instance: MinecraftInstance,
        report: DiagnosticReport,
        scan_result: Optional[ScanResult] = None,
    ) -> list[RepairAction]:
        """Build a deduplicated list of concrete, previewable RepairAction proposals."""
        scan = scan_result or self.scanner.scan_instance(instance, persist=True)
        mods = scan.mods
        actions: list[RepairAction] = []
        seen_keys: set[tuple[str, str]] = set()

        def _add(action: RepairAction) -> None:
            mods_key = ",".join(sorted(m.strip().lower() for m in action.affected_mods if m.strip()))
            key = (action.action_type, mods_key or action.title.strip().lower())
            if key not in seen_keys:
                seen_keys.add(key)
                actions.append(action)

        # 1. From rule-based confirmed & suspected findings
        for finding in [*report.confirmed_findings, *report.suspected_findings]:
            if not finding.auto_repair_supported or finding.repair_action_type not in ALLOWED_REPAIR_TYPES:
                continue
            atype = finding.repair_action_type
            params = dict(finding.repair_parameters)

            if atype == "disable_mod":
                target_id = str(params.get("mod_id") or params.get("filename") or (finding.affected_mods[0] if finding.affected_mods else ""))
                mod = self._find_mod(mods, target_id)
                if mod and mod.enabled:
                    _add(
                        RepairAction(
                            action_type="disable_mod",
                            title=f"Disable '{mod.name}' ({mod.original_filename})",
                            reason=finding.likely_cause,
                            affected_mods=[mod.mod_id],
                            affected_files=[mod.file_path],
                            parameters={"mod_id": mod.mod_id, "file_path": mod.file_path},
                        )
                    )

            elif atype == "quarantine_duplicate_mod":
                target_id = str(params.get("mod_id") or (finding.affected_mods[0] if finding.affected_mods else ""))
                dup_files = list(params.get("files") or [])
                if not dup_files and target_id:
                    dup_files = [m.file_path for m in mods if m.mod_id.lower() == target_id.lower()]
                if len(dup_files) > 1:
                    _add(
                        RepairAction(
                            action_type="quarantine_duplicate_mod",
                            title=f"Quarantine duplicate files for '{target_id or 'mod'}'",
                            reason=finding.likely_cause,
                            affected_mods=[target_id] if target_id else list(finding.affected_mods),
                            affected_files=dup_files,
                            parameters={"mod_id": target_id, "files": dup_files},
                        )
                    )

            elif atype == "install_missing_dependency":
                dep_query = str(params.get("dependency_query") or (finding.affected_mods[-1] if finding.affected_mods else ""))
                if dep_query:
                    _add(
                        RepairAction(
                            action_type="install_missing_dependency",
                            title=f"Install missing dependency '{dep_query}'",
                            reason=finding.likely_cause,
                            affected_mods=[dep_query],
                            affected_files=[],
                            parameters={"dependency_query": dep_query},
                        )
                    )

            elif atype == "replace_incompatible_version":
                target_id = str(params.get("mod_id") or (finding.affected_mods[0] if finding.affected_mods else ""))
                mod = self._find_mod(mods, target_id)
                if mod:
                    _add(
                        RepairAction(
                            action_type="replace_incompatible_version",
                            title=f"Replace '{mod.name}' with compatible version for MC {instance.mc_version or '?'}",
                            reason=finding.likely_cause,
                            affected_mods=[mod.mod_id],
                            affected_files=[mod.file_path],
                            parameters={"mod_id": mod.mod_id, "file_path": mod.file_path},
                        )
                    )

        # 2. From AI recommendations (strictly filtered to ALLOWED_REPAIR_TYPES!)
        if report.ai_response:
            for rec in report.ai_response.recommended_actions:
                atype = str(rec.get("action_type") or "")
                if atype not in ALLOWED_REPAIR_TYPES:
                    continue
                target = str(rec.get("target_mod_id") or "").strip()
                desc = str(rec.get("description") or rec.get("title") or "Recommended by AI diagnostic analysis.")
                if atype == "install_missing_dependency" and target:
                    _add(
                        RepairAction(
                            action_type=atype,
                            title=f"Install missing dependency '{target}' (AI suggestion)",
                            reason=desc,
                            affected_mods=[target],
                            parameters={"dependency_query": target},
                        )
                    )
                elif target:
                    mod = self._find_mod(mods, target)
                    if atype == "restore_previous_version":
                        backups = (
                            self.backup_manager.list_restore_points(instance.id)
                            if instance.id
                            else []
                        )
                        if any(b.mod_id.lower() == target.lower() for b in backups):
                            _add(
                                RepairAction(
                                    action_type=atype,
                                    title=f"Restore previous backed-up version of '{target}'",
                                    reason=desc,
                                    affected_mods=[target],
                                    affected_files=[mod.file_path] if mod else [],
                                    parameters={"mod_id": target},
                                )
                            )
                    elif mod is not None:
                        _add(
                            RepairAction(
                                action_type=atype,
                                title=f"{rec.get('title') or atype}: {mod.name}",
                                reason=desc,
                                affected_mods=[mod.mod_id],
                                affected_files=[mod.file_path],
                                parameters={"mod_id": mod.mod_id, "file_path": mod.file_path},
                            )
                        )

        return actions

    def apply_repair(
        self,
        instance: MinecraftInstance,
        action: RepairAction,
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> RepairResult:
        """Execute a single predefined safe repair with backup, audit logging, and rescan."""
        if instance.id is None:
            raise RepairError("Instance must be persisted before applying repairs.")
        if action.action_type not in ALLOWED_REPAIR_TYPES:
            raise RepairError(
                f"Refusing unsupported repair action '{action.action_type}'. "
                "Only predefined ModAnvil operations are permitted."
            )

        scan = self.scanner.scan_instance(instance, persist=True)
        mods = scan.mods
        batch_id: Optional[str] = None
        created_files: list[str] = []
        modified_files: list[tuple[str, str]] = []
        message = ""

        if action.action_type == "disable_mod":
            mod = self._resolve_action_mod(mods, action.parameters)
            if mod is None:
                raise RepairError(f"Target mod not found in instance: {action.parameters}")
            old_path = mod.file_path
            new_path = self.mod_manager.disable_mod(instance, mod)
            modified_files.append((old_path, str(new_path)))
            message = f"Disabled '{mod.name}' reversibly ({Path(new_path).name})."

        elif action.action_type == "quarantine_duplicate_mod":
            dup_paths = [Path(p) for p in action.parameters.get("files", []) if Path(p).is_file()]
            if len(dup_paths) < 2:
                mod_id = str(action.parameters.get("mod_id", "")).lower()
                dup_paths = [Path(m.file_path) for m in mods if m.mod_id.lower() == mod_id and Path(m.file_path).is_file()]
            if len(dup_paths) < 2:
                raise RepairError("No duplicate files remain to quarantine.")

            # Keep the highest-version enabled copy; quarantine the rest
            by_path = {str(Path(m.file_path).resolve()): m for m in mods}
            scored: list[tuple[int, str, Path, Optional[ModMetadata]]] = []
            for p in dup_paths:
                m = by_path.get(str(p.resolve()))
                enabled_rank = 1 if (m and m.enabled and not m.is_corrupted) else 0
                ver_str = m.version if m else "0"
                scored.append((enabled_rank, ver_str, p, m))

            # Pick best keeper
            keeper = scored[0]
            for cand in scored[1:]:
                if cand[0] > keeper[0] or (cand[0] == keeper[0] and compare_versions(cand[1], keeper[1]) > 0):
                    keeper = cand

            batch_id = self.backup_manager.new_batch_id("quarantine_dup")
            quarantined_names: list[str] = []
            for _rank, _ver, p, m in scored:
                if p.resolve() == keeper[2].resolve():
                    continue
                self.backup_manager.backup_file(
                    instance,
                    p,
                    reason="quarantine",
                    batch_id=batch_id,
                    mod=m,
                    move_to_quarantine=True,
                )
                quarantined_names.append(p.name)
            message = (
                f"Kept '{keeper[2].name}' and quarantined {len(quarantined_names)} duplicate file(s): "
                + ", ".join(quarantined_names)
            )

        elif action.action_type == "install_missing_dependency":
            dep_query = str(action.parameters.get("dependency_query") or "").strip()
            if not dep_query:
                raise RepairError("Missing dependency query parameter.")
            mc_ver = instance.mc_version or None
            loader_str = (
                instance.loader.value
                if instance.loader not in (ModLoader.UNKNOWN, ModLoader.VANILLA)
                else None
            )
            project = self._lookup_project(dep_query, mc_ver=mc_ver, loader=loader_str)
            versions = self.repository.get_project_versions(
                project.project_id, mc_version=mc_ver, loader=loader_str
            )
            best = select_best_version(versions, mc_version=mc_ver, loader=loader_str)
            if best is None:
                raise RepairError(
                    f"No compatible version of '{project.title}' found for MC {mc_ver or '?'} ({loader_str or '?'})."
                )
            before_files = {str(p.resolve()) for p in Path(instance.mods_dir).glob("*")} if Path(instance.mods_dir).is_dir() else set()
            plan = self.dependency_resolver.build_install_plan(instance, project, best)
            if plan.has_blocking_conflicts:
                raise RepairError(
                    "Cannot auto-install dependency due to conflicts: "
                    + "; ".join(c.message for c in plan.conflicts)
                )
            message = self.dependency_resolver.execute_install_plan(
                instance, plan, progress_callback=progress_callback
            )
            after_files = {str(p.resolve()) for p in Path(instance.mods_dir).glob("*")} if Path(instance.mods_dir).is_dir() else set()
            created_files = sorted(after_files - before_files)

        elif action.action_type == "replace_incompatible_version":
            mod = self._resolve_action_mod(mods, action.parameters)
            if mod is None:
                raise RepairError(f"Mod to replace was not found: {action.parameters}")
            mc_ver = instance.mc_version or None
            loader_str = (
                instance.loader.value
                if instance.loader not in (ModLoader.UNKNOWN, ModLoader.VANILLA)
                else None
            )
            project = (
                self.repository.get_project(mod.project_id)
                if mod.project_id
                else self._lookup_project(mod.mod_id, mc_ver=mc_ver, loader=loader_str)
            )
            versions = self.repository.get_project_versions(
                project.project_id, mc_version=mc_ver, loader=loader_str
            )
            best = select_best_version(versions, mc_version=mc_ver, loader=loader_str)
            if best is None or best.primary_file is None:
                raise RepairError(
                    f"No compatible release of '{project.title}' exists for MC {mc_ver or '?'} ({loader_str or '?'})."
                )
            batch_id = self.backup_manager.new_batch_id("repair_replace")
            self.backup_manager.backup_file(
                instance,
                Path(mod.file_path),
                reason="pre_repair",
                batch_id=batch_id,
                mod=mod,
                move_to_quarantine=True,
            )
            try:
                before_files = {str(p.resolve()) for p in Path(instance.mods_dir).glob("*")}
                plan = self.dependency_resolver.build_install_plan(instance, project, best)
                self.dependency_resolver.execute_install_plan(
                    instance, plan, progress_callback=progress_callback
                )
                after_files = {str(p.resolve()) for p in Path(instance.mods_dir).glob("*")}
                created_files = sorted(after_files - before_files)
            except Exception as exc:
                self.backup_manager.restore_batch(instance, batch_id)
                raise RepairError(f"Replacement failed and original mod was restored: {exc}") from exc
            message = f"Replaced '{mod.name}' (v{mod.version}) with compatible version {best.version_number}."

        elif action.action_type == "restore_previous_version":
            target_id = str(action.parameters.get("mod_id") or "").strip().lower()
            backups = self.backup_manager.list_restore_points(instance.id)
            match_rec = next(
                (b for b in backups if b.mod_id.lower() == target_id or target_id in b.original_filename.lower()),
                None,
            )
            if match_rec is None:
                raise RepairError(f"No previous backup found for mod '{target_id}'.")

            current_mod = self._find_mod(mods, target_id)
            batch_id = self.backup_manager.new_batch_id("pre_restore")
            if current_mod and Path(current_mod.file_path).is_file():
                self.backup_manager.backup_file(
                    instance,
                    Path(current_mod.file_path),
                    reason="pre_repair",
                    batch_id=batch_id,
                    mod=current_mod,
                    move_to_quarantine=True,
                )
            restored_path = self.backup_manager.restore_record(instance, match_rec, overwrite=True)
            created_files.append(str(restored_path))
            message = f"Restored previous backup '{match_rec.original_filename}' (v{match_rec.mod_version or '?'})."

        elif action.action_type == "update_mod":
            mod = self._resolve_action_mod(mods, action.parameters)
            if mod is None:
                raise RepairError(f"Mod to update was not found: {action.parameters}")
            candidates = self.update_manager.check_updates(instance)
            target_cand = next(
                (c for c in candidates if c.mod.mod_id.lower() == mod.mod_id.lower() and c.status == "update_available"),
                None,
            )
            if target_cand is None:
                raise RepairError(f"No compatible update is available for '{mod.name}'.")
            batch_id, created_files, _count = self.update_manager.apply_updates(
                instance, [target_cand], progress_callback=progress_callback
            )
            message = f"Updated '{mod.name}' from {target_cand.current_version} to {target_cand.available_version}."

        # Rescan & record repair audit trail
        self.scanner.scan_instance(instance, persist=True)
        repair_id = self.db.add_repair_record(
            instance_id=instance.id,
            action_type=action.action_type,
            title=action.title,
            reason=action.reason,
            affected_mods=action.affected_mods,
            affected_files=action.affected_files,
            backup_batch_id=batch_id,
            created_files=created_files,
            modified_files=modified_files,
        )

        return RepairResult(
            action=action,
            success=True,
            message=message,
            backup_batch_id=batch_id,
            created_files=created_files,
            modified_files=modified_files,
            repair_record_id=repair_id,
        )

    def rollback_repair(self, instance: MinecraftInstance, repair_id: int) -> str:
        """Undo a previously applied repair operation safely and rescan."""
        record = self.db.get_repair_record(repair_id)
        if record is None:
            raise RepairError(f"Repair record #{repair_id} not found.")
        if record["rolled_back"]:
            raise RepairError(f"Repair #{repair_id} has already been rolled back.")

        # 1. Remove any files newly created by the repair (strictly inside mods/)
        for created in record["created_files"]:
            cpath = Path(created)
            if cpath.exists():
                self.backup_manager.assert_within_instance_mods(instance, cpath)
                cpath.unlink()

        # 2. Revert any rename operations (e.g., disable_mod)
        for old_p, new_p in reversed(record["modified_files"]):
            old_path = Path(old_p)
            new_path = Path(new_p)
            if new_path.exists() and not old_path.exists():
                self.backup_manager.assert_within_instance_mods(instance, new_path)
                self.backup_manager.assert_within_instance_mods(instance, old_path)
                new_path.rename(old_path)

        # 3. Restore backed-up / quarantined files
        if record["backup_batch_id"]:
            self.backup_manager.restore_batch(instance, str(record["backup_batch_id"]))

        self.db.mark_repair_rolled_back(repair_id)
        self.scanner.scan_instance(instance, persist=True)
        return f"Rolled back repair #{repair_id}: {record['title']}."

    def _resolve_action_mod(
        self, mods: list[ModMetadata], params: dict[str, Any]
    ) -> Optional[ModMetadata]:
        fpath = params.get("file_path")
        if fpath:
            for m in mods:
                if Path(m.file_path).resolve() == Path(fpath).resolve():
                    return m
        mod_id = str(params.get("mod_id") or params.get("filename") or "")
        return self._find_mod(mods, mod_id)

    def _lookup_project(
        self,
        query: str,
        *,
        mc_ver: Optional[str],
        loader: Optional[str],
    ):
        # Try direct slug/ID first, then search
        slug_guess = query.strip().lower().replace("_", "-")
        try:
            return self.repository.get_project(slug_guess)
        except Exception:
            pass
        results = self.repository.search_mods(query, mc_version=mc_ver, loader=loader, limit=5)
        if not results:
            results = self.repository.search_mods(query, limit=5)
        if not results:
            raise RepairError(f"Could not find mod '{query}' on Modrinth.")
        # Prefer exact slug match
        for r in results:
            if r.slug.lower() in (query.lower(), slug_guess):
                return r
        return results[0]
