"""Automatic dependency graph resolution and transactional installation with rollback."""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path
from typing import Callable, Optional

from core.backup_manager import BackupManager
from core.metadata_parser import MetadataParser
from core.mod_scanner import ModScanner
from core.paths import get_staging_dir
from database.database_manager import DatabaseManager
from database.models import (
    DependencyConflict,
    DependencyKind,
    InstallOrigin,
    InstallPlan,
    MinecraftInstance,
    ModLoader,
    ModMetadata,
    PlannedModInstall,
    RepoProject,
    RepoVersion,
)
from repositories.base_repository import BaseModRepository, RepositoryError

logger = logging.getLogger(__name__)


class DependencyResolutionError(Exception):
    """Raised when installing or rolling back a dependency plan fails."""


def select_best_version(
    versions: list[RepoVersion],
    *,
    mc_version: Optional[str] = None,
    loader: Optional[str] = None,
    prefer_release: bool = True,
) -> Optional[RepoVersion]:
    """Select the most suitable compatible version from a repository version list."""
    candidates: list[RepoVersion] = []
    loader_low = loader.lower() if loader and loader.lower() not in ("unknown", "vanilla") else None

    for v in versions:
        if v.primary_file is None:
            continue
        if mc_version and v.game_versions and mc_version not in v.game_versions:
            continue
        if loader_low and v.loaders:
            allowed = {loader_low}
            # Quilt can load Fabric mods if no explicit Quilt build exists
            if loader_low == ModLoader.QUILT.value:
                allowed.add(ModLoader.FABRIC.value)
            if not any(l.lower() in allowed for l in v.loaders):
                continue
        candidates.append(v)

    if not candidates:
        return None

    def _sort_key(v: RepoVersion) -> tuple[int, int, str]:
        exact_loader = 1 if (loader_low and loader_low in [l.lower() for l in v.loaders]) else 0
        type_rank = {"release": 3, "beta": 2, "alpha": 1}.get(v.version_type.lower(), 0)
        if not prefer_release:
            type_rank = 1
        return (exact_loader, type_rank, v.date_published or "")

    candidates.sort(key=_sort_key, reverse=True)
    return candidates[0]


class DependencyResolver:
    """Recursively resolves required dependencies, detects conflicts/cycles, and installs atomically."""

    def __init__(
        self,
        db: DatabaseManager,
        repository: BaseModRepository,
        backup_manager: BackupManager,
        scanner: ModScanner,
        parser: Optional[MetadataParser] = None,
        staging_root: Optional[Path] = None,
    ) -> None:
        self.db = db
        self.repository = repository
        self.backup_manager = backup_manager
        self.scanner = scanner
        self.parser = parser or MetadataParser()
        self._staging_root = Path(staging_root) if staging_root is not None else None

    def _get_staging_dir(self) -> Path:
        root = self._staging_root or get_staging_dir()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def _index_installed(
        self, instance: MinecraftInstance
    ) -> tuple[dict[str, ModMetadata], dict[str, ModMetadata], set[str]]:
        """Return (by_project_id, by_mod_id, embedded_ids) for enabled mods in the instance."""
        scan = self.scanner.scan_instance(instance, persist=True)
        by_project: dict[str, ModMetadata] = {}
        by_mod_id: dict[str, ModMetadata] = {}
        embedded: set[str] = set()
        for mod in scan.enabled_mods:
            if mod.project_id:
                by_project[mod.project_id] = mod
            by_mod_id[mod.mod_id.lower()] = mod
            for p in mod.provides:
                by_mod_id[p.lower()] = mod
            for emb in mod.embedded_mod_ids:
                embedded.add(emb.lower())
        return by_project, by_mod_id, embedded

    def build_install_plan(
        self,
        instance: MinecraftInstance,
        target_project: RepoProject,
        target_version: RepoVersion,
    ) -> InstallPlan:
        """Build a previewable InstallPlan recursively resolving required dependencies."""
        plan = InstallPlan(target_project=target_project, target_version=target_version)

        target_file = target_version.primary_file
        if target_file is None:
            plan.conflicts.append(
                DependencyConflict(
                    conflict_type="missing_compatible_version",
                    subject=target_project.title,
                    message=f"Selected version '{target_version.version_number}' has no downloadable JAR file.",
                    involved_mods=[target_project.slug],
                )
            )
            return plan

        installed_by_project, installed_by_mod_id, embedded_ids = self._index_installed(instance)

        # Map project_id -> PlannedModInstall for deduplication & conflict checking
        planned_by_project: dict[str, PlannedModInstall] = {}
        # Map project_id -> set of pinned version_ids demanded by parents
        pinned_versions: dict[str, list[tuple[str, str]]] = {}  # proj_id -> [(parent_title, ver_id)]
        optional_seen: set[str] = set()
        project_cache: dict[str, RepoProject] = {target_project.project_id: target_project}

        mc_ver = instance.mc_version or None
        loader_str = (
            instance.loader.value
            if instance.loader not in (ModLoader.UNKNOWN, ModLoader.VANILLA)
            else None
        )

        def _get_project_cached(project_id: str) -> RepoProject:
            if project_id not in project_cache:
                project_cache[project_id] = self.repository.get_project(project_id)
            return project_cache[project_id]

        def _find_installed(proj: RepoProject) -> Optional[ModMetadata]:
            if proj.project_id in installed_by_project:
                return installed_by_project[proj.project_id]
            slug_low = proj.slug.lower()
            if slug_low in installed_by_mod_id:
                return installed_by_mod_id[slug_low]
            alt_slug = slug_low.replace("-", "_")
            if alt_slug in installed_by_mod_id:
                return installed_by_mod_id[alt_slug]
            return None

        # Queue the explicitly requested target mod first
        existing_target = _find_installed(target_project)
        target_plan_item = PlannedModInstall(
            project=target_project,
            version=target_version,
            file=target_file,
            origin=InstallOrigin.USER_EXPLICIT,
            required_by=[],
            replaces_file=existing_target.file_path if existing_target else None,
            replaces_version=existing_target.version if existing_target else None,
            reason="Requested by user",
        )
        planned_by_project[target_project.project_id] = target_plan_item

        def _resolve_node(
            parent_project: RepoProject,
            parent_version: RepoVersion,
            visiting_stack: list[str],
        ) -> None:
            for dep in parent_version.dependencies:
                if dep.dependency_type == DependencyKind.EMBEDDED:
                    continue

                dep_project_id = dep.project_id
                dep_pinned_ver: Optional[RepoVersion] = None
                if not dep_project_id and dep.version_id:
                    try:
                        dep_pinned_ver = self.repository.get_version(dep.version_id)
                        dep_project_id = dep_pinned_ver.project_id
                    except RepositoryError as exc:
                        plan.warnings.append(
                            f"Could not resolve version '{dep.version_id}' required by {parent_project.title}: {exc}"
                        )
                        continue
                if not dep_project_id:
                    continue

                # Fetch dependency project metadata
                try:
                    dep_project = _get_project_cached(dep_project_id)
                except RepositoryError as exc:
                    if dep.dependency_type == DependencyKind.REQUIRED:
                        plan.conflicts.append(
                            DependencyConflict(
                                conflict_type="missing_compatible_version",
                                subject=dep_project_id,
                                message=f"Failed to retrieve required dependency '{dep_project_id}' for {parent_project.title}: {exc}",
                                involved_mods=[parent_project.slug, dep_project_id],
                            )
                        )
                    continue

                # 1. Handle INCOMPATIBLE declarations
                if dep.dependency_type == DependencyKind.INCOMPATIBLE:
                    existing_inc = _find_installed(dep_project)
                    if existing_inc or dep_project.project_id in planned_by_project:
                        plan.conflicts.append(
                            DependencyConflict(
                                conflict_type="incompatible",
                                subject=dep_project.title,
                                message=(
                                    f"'{parent_project.title}' is incompatible with '{dep_project.title}', "
                                    "which is already installed or included in this installation plan."
                                ),
                                involved_mods=[parent_project.slug, dep_project.slug],
                            )
                        )
                    continue

                # 2. Handle OPTIONAL / RECOMMENDED dependencies (never auto-install!)
                if dep.dependency_type in (DependencyKind.OPTIONAL, DependencyKind.RECOMMENDED):
                    if dep_project.project_id not in optional_seen and not _find_installed(dep_project):
                        optional_seen.add(dep_project.project_id)
                        opt_ver: Optional[RepoVersion] = None
                        try:
                            if dep.version_id:
                                opt_ver = dep_pinned_ver or self.repository.get_version(dep.version_id)
                            else:
                                opt_versions = self.repository.get_project_versions(
                                    dep_project.project_id, mc_version=mc_ver, loader=loader_str
                                )
                                opt_ver = select_best_version(
                                    opt_versions, mc_version=mc_ver, loader=loader_str
                                )
                        except RepositoryError:
                            opt_ver = None
                        plan.optional_dependencies.append((dep_project, opt_ver, dep.dependency_type))
                    continue

                # 3. Handle REQUIRED dependencies
                # 3a. Circular dependency detection
                if dep_project.project_id in visiting_stack:
                    cycle_start = visiting_stack.index(dep_project.project_id)
                    cycle_ids = visiting_stack[cycle_start:] + [dep_project.project_id]
                    cycle_names = [
                        project_cache[cid].title if cid in project_cache else cid
                        for cid in cycle_ids
                    ]
                    plan.conflicts.append(
                        DependencyConflict(
                            conflict_type="circular",
                            subject=dep_project.title,
                            message="Circular dependency detected: " + " -> ".join(cycle_names),
                            involved_mods=cycle_names,
                        )
                    )
                    plan.warnings.append("Circular dependency broken safely: " + " -> ".join(cycle_names))
                    continue

                # Track pinned version requirements for conflict detection
                if dep.version_id:
                    prior_pins = pinned_versions.setdefault(dep_project.project_id, [])
                    for other_parent, other_ver_id in prior_pins:
                        if other_ver_id != dep.version_id:
                            plan.conflicts.append(
                                DependencyConflict(
                                    conflict_type="version_conflict",
                                    subject=dep_project.title,
                                    message=(
                                        f"Version conflict for '{dep_project.title}': "
                                        f"'{other_parent}' requires version {other_ver_id}, "
                                        f"but '{parent_project.title}' requires version {dep.version_id}."
                                    ),
                                    involved_mods=[other_parent, parent_project.title, dep_project.title],
                                )
                            )
                    prior_pins.append((parent_project.title, dep.version_id))

                # Already scheduled in this plan?
                if dep_project.project_id in planned_by_project:
                    existing_plan = planned_by_project[dep_project.project_id]
                    if parent_project.slug not in existing_plan.required_by:
                        existing_plan.required_by.append(parent_project.slug)
                    if dep.version_id and existing_plan.version.version_id != dep.version_id:
                        plan.conflicts.append(
                            DependencyConflict(
                                conflict_type="version_conflict",
                                subject=dep_project.title,
                                message=(
                                    f"'{parent_project.title}' requires '{dep_project.title}' version "
                                    f"{dep.version_id}, conflicting with planned version {existing_plan.version.version_id}."
                                ),
                                involved_mods=[parent_project.title, dep_project.title],
                            )
                        )
                    continue

                # Embedded inside an already installed mod?
                if dep_project.slug.lower() in embedded_ids:
                    entry = f"{dep_project.title} (embedded in existing mod)"
                    if entry not in plan.already_satisfied:
                        plan.already_satisfied.append(entry)
                    continue

                # Check if already installed
                existing_inst = _find_installed(dep_project)
                needs_replacement = False
                if existing_inst is not None:
                    # Check pinned version mismatch or incompatible MC version on installed dep
                    if dep.version_id and existing_inst.version_id and existing_inst.version_id != dep.version_id:
                        needs_replacement = True
                    else:
                        entry = f"{dep_project.title} (installed v{existing_inst.version})"
                        if entry not in plan.already_satisfied:
                            plan.already_satisfied.append(entry)
                        continue

                # Resolve compatible version from repository
                resolved_ver: Optional[RepoVersion] = None
                try:
                    if dep.version_id:
                        resolved_ver = dep_pinned_ver or self.repository.get_version(dep.version_id)
                        # Verify pinned version supports this instance's MC version / loader when known
                        if mc_ver and resolved_ver.game_versions and mc_ver not in resolved_ver.game_versions:
                            plan.conflicts.append(
                                DependencyConflict(
                                    conflict_type="version_conflict",
                                    subject=dep_project.title,
                                    message=(
                                        f"Pinned dependency '{dep_project.title}' ({resolved_ver.version_number}) "
                                        f"does not support Minecraft {mc_ver}."
                                    ),
                                    involved_mods=[parent_project.title, dep_project.title],
                                )
                            )
                    else:
                        avail = self.repository.get_project_versions(
                            dep_project.project_id, mc_version=mc_ver, loader=loader_str
                        )
                        resolved_ver = select_best_version(
                            avail, mc_version=mc_ver, loader=loader_str
                        )
                except RepositoryError as exc:
                    plan.conflicts.append(
                        DependencyConflict(
                            conflict_type="missing_compatible_version",
                            subject=dep_project.title,
                            message=f"Could not find versions for required dependency '{dep_project.title}': {exc}",
                            involved_mods=[parent_project.title, dep_project.title],
                        )
                    )
                    continue

                if resolved_ver is None or resolved_ver.primary_file is None:
                    plan.conflicts.append(
                        DependencyConflict(
                            conflict_type="missing_compatible_version",
                            subject=dep_project.title,
                            message=(
                                f"No compatible version of required dependency '{dep_project.title}' found "
                                f"for Minecraft {mc_ver or '?'} ({loader_str or 'any loader'})."
                            ),
                            involved_mods=[parent_project.title, dep_project.title],
                        )
                    )
                    continue

                planned_item = PlannedModInstall(
                    project=dep_project,
                    version=resolved_ver,
                    file=resolved_ver.primary_file,
                    origin=InstallOrigin.AUTO_DEPENDENCY,
                    required_by=[parent_project.slug],
                    replaces_file=existing_inst.file_path if (needs_replacement and existing_inst) else None,
                    replaces_version=existing_inst.version if (needs_replacement and existing_inst) else None,
                    reason=(
                        f"Required by {parent_project.title}"
                        + (" (replacing incompatible version)" if needs_replacement else "")
                    ),
                )
                planned_by_project[dep_project.project_id] = planned_item

                # Recurse into dependency's own dependencies
                _resolve_node(
                    dep_project,
                    resolved_ver,
                    visiting_stack + [dep_project.project_id],
                )

        _resolve_node(target_project, target_version, [target_project.project_id])

        # Order plan: dependencies first, target mod last (or target first for readability — keep deps clearly labeled)
        plan.to_install = list(planned_by_project.values())
        return plan

    def execute_install_plan(
        self,
        instance: MinecraftInstance,
        plan: InstallPlan,
        *,
        include_optional: Optional[list[tuple[RepoProject, RepoVersion]]] = None,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> str:
        """Execute an InstallPlan atomically: stage+verify all files, back up replaced files, move, rescan; rollback on failure."""
        if instance.id is None:
            raise DependencyResolutionError("Instance must be saved before installing mods.")

        items: list[PlannedModInstall] = list(plan.to_install)
        seen_proj_ids = {item.project.project_id for item in items}

        for opt_proj, opt_ver in include_optional or []:
            if opt_proj.project_id in seen_proj_ids or opt_ver.primary_file is None:
                continue
            items.append(
                PlannedModInstall(
                    project=opt_proj,
                    version=opt_ver,
                    file=opt_ver.primary_file,
                    origin=InstallOrigin.USER_EXPLICIT,
                    required_by=[],
                    reason=f"Optional dependency approved by user for {plan.target_project.title}",
                )
            )
            seen_proj_ids.add(opt_proj.project_id)

        if not items:
            return "Nothing to install."

        mods_dir = Path(instance.mods_dir)
        mods_dir.mkdir(parents=True, exist_ok=True)

        tx_id = uuid.uuid4().hex[:10]
        tx_staging = self._get_staging_dir() / f"tx_{tx_id}"
        tx_staging.mkdir(parents=True, exist_ok=True)
        batch_id = self.backup_manager.new_batch_id("install")

        staged_files: list[tuple[PlannedModInstall, Path, ModMetadata]] = []
        placed_paths: list[Path] = []
        backed_up_any = False

        try:
            # Phase A: Download & validate every file in staging BEFORE modifying mods/
            total_steps = len(items) * 2
            for idx, item in enumerate(items, start=1):
                if progress_callback:
                    progress_callback(idx, total_steps, f"Downloading {item.project.title}...")
                staged_path = self.repository.download_file(item.file, tx_staging)
                parsed = self.parser.parse_jar(staged_path)
                if parsed.is_corrupted:
                    raise DependencyResolutionError(
                        f"Downloaded file '{staged_path.name}' for '{item.project.title}' is corrupted: {parsed.parse_error}"
                    )
                staged_files.append((item, staged_path, parsed))

            # Phase B: Back up replaced/conflicting files in mods/
            for item, staged_path, _parsed in staged_files:
                files_to_backup: list[Path] = []
                if item.replaces_file and Path(item.replaces_file).is_file():
                    files_to_backup.append(Path(item.replaces_file))
                dest_candidate = mods_dir / staged_path.name
                if dest_candidate.is_file() and dest_candidate not in files_to_backup:
                    files_to_backup.append(dest_candidate)

                for old_file in files_to_backup:
                    self.backup_manager.backup_file(
                        instance,
                        old_file,
                        reason="pre_install_replace",
                        batch_id=batch_id,
                        move_to_quarantine=True,
                    )
                    backed_up_any = True

            # Phase C: Move staged files into mods/
            installed_records: list[tuple[PlannedModInstall, Path, ModMetadata]] = []
            for idx, (item, staged_path, parsed) in enumerate(staged_files, start=1):
                if progress_callback:
                    progress_callback(
                        len(items) + idx, total_steps, f"Installing {item.project.title}..."
                    )
                dest_path = mods_dir / staged_path.name
                self.backup_manager.assert_within_instance_mods(instance, dest_path)
                shutil.move(str(staged_path), str(dest_path))
                placed_paths.append(dest_path)
                installed_records.append((item, dest_path, parsed))

        except Exception as exc:
            # Roll back ALL newly placed files and restore backed-up replaced files!
            logger.error("Install transaction %s failed; rolling back: %s", tx_id, exc)
            for placed in placed_paths:
                try:
                    if placed.exists():
                        placed.unlink()
                except OSError:
                    logger.exception("Failed removing rolled-back file %s", placed)
            if backed_up_any:
                try:
                    self.backup_manager.restore_batch(instance, batch_id)
                except Exception:
                    logger.exception("Failed restoring backup batch %s during rollback", batch_id)
            shutil.rmtree(tx_staging, ignore_errors=True)
            raise DependencyResolutionError(
                f"Installation failed and was rolled back safely: {exc}"
            ) from exc
        finally:
            shutil.rmtree(tx_staging, ignore_errors=True)

        # Phase D: Rescan instance and persist provenance + dependency relationships
        scan = self.scanner.scan_instance(instance, persist=True)
        scanned_by_path = {str(Path(m.file_path).resolve()): m for m in scan.mods}

        installed_mod_id_by_project: dict[str, tuple[str, Optional[int]]] = {}
        for item, dest_path, parsed in installed_records:
            resolved_dest = str(dest_path.resolve())
            scanned_mod = scanned_by_path.get(resolved_dest)
            db_id = scanned_mod.db_id if scanned_mod else None
            mod_id = scanned_mod.mod_id if scanned_mod else parsed.mod_id
            installed_mod_id_by_project[item.project.project_id] = (mod_id, db_id)

            self.db.update_mod_provenance(
                instance.id,
                str(dest_path),
                project_id=item.project.project_id,
                version_id=item.version.version_id,
                source_repository=item.project.repository,
                install_origin=item.origin,
                categories=item.project.categories,
            )
            self.db.record_installation_event(
                instance_id=instance.id,
                action="install_dependency" if item.origin == InstallOrigin.AUTO_DEPENDENCY else "install_mod",
                mod_id=mod_id,
                mod_name=item.project.title,
                mod_version=item.version.version_number,
                filename=dest_path.name,
                sha512=parsed.sha512,
                project_id=item.project.project_id,
                version_id=item.version.version_id,
                install_origin=item.origin,
                required_by=item.required_by,
                details={"reason": item.reason, "backup_batch_id": batch_id if backed_up_any else None},
            )

        # Record explicit repo-level dependency links for cleanup graph accuracy
        for item, _dest_path, _parsed in installed_records:
            parent_info = installed_mod_id_by_project.get(item.project.project_id)
            if not parent_info or parent_info[1] is None:
                continue
            parent_mod_id, parent_db_id = parent_info
            for dep in item.version.dependencies:
                if dep.dependency_type == DependencyKind.REQUIRED and dep.project_id:
                    dep_mod_id = installed_mod_id_by_project.get(dep.project_id, (dep.project_id, None))[0]
                    self.db.add_repo_dependency_link(
                        instance_id=instance.id,
                        parent_mod_db_id=parent_db_id,
                        parent_mod_id=parent_mod_id,
                        dependency_mod_id=dep_mod_id,
                        dependency_project_id=dep.project_id,
                        kind=DependencyKind.REQUIRED,
                    )

        dep_count = sum(1 for item, _, _ in installed_records if item.origin == InstallOrigin.AUTO_DEPENDENCY)
        return (
            f"Installed {len(installed_records)} mod(s) "
            f"({plan.target_project.title}"
            + (f" + {dep_count} required dependency(ies)" if dep_count else "")
            + "). Instance rescanned successfully."
        )
