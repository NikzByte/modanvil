"""Compatible mod updater with hash-based project matching, preview, backup, and rollback."""

from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path
from typing import Callable, Optional

from core.backup_manager import BackupManager
from core.dependency_resolver import select_best_version
from core.metadata_parser import MetadataParser
from core.mod_scanner import ModScanner
from core.paths import get_staging_dir
from core.version_resolver import is_newer_version
from database.database_manager import DatabaseManager
from database.models import (
    DependencyKind,
    MinecraftInstance,
    ModLoader,
    ModMetadata,
    ModUpdateCandidate,
    RepoProject,
    RepoVersion,
)
from repositories.base_repository import BaseModRepository, RepositoryError

logger = logging.getLogger(__name__)


class UpdateError(Exception):
    """Raised when applying mod updates fails (after rollback)."""


class UpdateManager:
    """Scans installed mods for compatible updates and applies them safely with rollback."""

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

    def check_updates(
        self,
        instance: MinecraftInstance,
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> list[ModUpdateCandidate]:
        """Match installed mods against repository projects and find compatible newer versions."""
        scan = self.scanner.scan_instance(instance, persist=True)
        mods = [m for m in scan.mods if not m.is_corrupted]
        if not mods:
            return []

        mc_ver = instance.mc_version or None
        loader_str = (
            instance.loader.value
            if instance.loader not in (ModLoader.UNKNOWN, ModLoader.VANILLA)
            else None
        )

        # 1. Batch-identify mods on Modrinth via SHA-512 hash lookup
        hashes = [m.sha512 for m in mods if m.sha512]
        hash_to_current_ver: dict[str, RepoVersion] = {}
        hash_to_latest_ver: dict[str, RepoVersion] = {}

        if hashes:
            if progress_callback:
                progress_callback(0, len(mods), "Matching installed mods via file hashes...")
            try:
                hash_to_current_ver = self.repository.get_versions_by_hashes(hashes, algorithm="sha512")
            except RepositoryError as exc:
                logger.warning("Batch hash lookup failed: %s", exc)

            if mc_ver and loader_str:
                try:
                    hash_to_latest_ver = self.repository.get_latest_updates_by_hashes(
                        hashes,
                        loaders=[loader_str],
                        game_versions=[mc_ver],
                        algorithm="sha512",
                    )
                except RepositoryError as exc:
                    logger.warning("Batch update lookup failed: %s", exc)

        # Persist newly discovered project_ids / version_ids in SQLite
        installed_project_ids: set[str] = set()
        installed_mod_ids: set[str] = set()
        project_ids_to_fetch: list[str] = []

        for mod in mods:
            installed_mod_ids.add(mod.mod_id.lower())
            matched_ver = hash_to_current_ver.get(mod.sha512)
            if matched_ver is not None:
                if not mod.project_id:
                    mod.project_id = matched_ver.project_id
                if not mod.version_id:
                    mod.version_id = matched_ver.version_id
                if instance.id is not None:
                    self.db.update_mod_provenance(
                        instance.id,
                        mod.file_path,
                        project_id=mod.project_id,
                        version_id=mod.version_id,
                        source_repository=self.repository.name,
                    )
            if mod.project_id:
                installed_project_ids.add(mod.project_id)
                project_ids_to_fetch.append(mod.project_id)

        projects_map: dict[str, RepoProject] = {}
        if project_ids_to_fetch:
            try:
                projects_map = self.repository.get_projects(project_ids_to_fetch)
            except RepositoryError as exc:
                logger.warning("Batch project fetch failed: %s", exc)

        candidates: list[ModUpdateCandidate] = []
        for idx, mod in enumerate(mods, start=1):
            if progress_callback:
                progress_callback(idx, len(mods), f"Checking {mod.name}...")

            if not mod.project_id:
                candidates.append(
                    ModUpdateCandidate(
                        mod=mod,
                        status="unmatched",
                        current_version=mod.version,
                        notes="Not matched to a Modrinth project (local or third-party mod).",
                    )
                )
                continue

            project = projects_map.get(mod.project_id)
            latest = hash_to_latest_ver.get(mod.sha512)

            # Fallback to querying project versions directly if batch update had no result
            if latest is None:
                try:
                    versions = self.repository.get_project_versions(
                        mod.project_id, mc_version=mc_ver, loader=loader_str
                    )
                    latest = select_best_version(
                        versions, mc_version=mc_ver, loader=loader_str
                    )
                except RepositoryError as exc:
                    candidates.append(
                        ModUpdateCandidate(
                            mod=mod,
                            status="error",
                            current_version=mod.version,
                            project=project,
                            notes=f"Repository error: {exc}",
                        )
                    )
                    continue

            if latest is None or latest.primary_file is None:
                candidates.append(
                    ModUpdateCandidate(
                        mod=mod,
                        status="incompatible",
                        current_version=mod.version,
                        project=project,
                        notes=(
                            f"No compatible release found for Minecraft {mc_ver or '?'} "
                            f"({loader_str or 'any loader'})."
                        ),
                    )
                )
                continue

            # Double-check target loader & MC version strictly
            if mc_ver and latest.game_versions and mc_ver not in latest.game_versions:
                candidates.append(
                    ModUpdateCandidate(
                        mod=mod,
                        status="incompatible",
                        current_version=mod.version,
                        available_version=latest.version_number,
                        project=project,
                        notes=f"Latest release does not support Minecraft {mc_ver}.",
                    )
                )
                continue

            if loader_str and latest.loaders:
                allowed_loaders = {loader_str}
                if loader_str == ModLoader.QUILT.value:
                    allowed_loaders.add(ModLoader.FABRIC.value)
                if not any(l.lower() in allowed_loaders for l in latest.loaders):
                    candidates.append(
                        ModUpdateCandidate(
                            mod=mod,
                            status="incompatible",
                            current_version=mod.version,
                            available_version=latest.version_number,
                            project=project,
                            notes=f"Latest release does not support loader {loader_str}.",
                        )
                    )
                    continue

            # Check if already on the latest version
            same_file = bool(
                latest.primary_file.sha512
                and mod.sha512
                and latest.primary_file.sha512.lower() == mod.sha512.lower()
            )
            same_ver_id = bool(mod.version_id and latest.version_id == mod.version_id)
            if same_file or same_ver_id or not is_newer_version(latest.version_number, mod.version):
                candidates.append(
                    ModUpdateCandidate(
                        mod=mod,
                        status="up_to_date",
                        current_version=mod.version,
                        available_version=latest.version_number,
                        project=project,
                        target_version=latest,
                        target_file=latest.primary_file,
                        notes="Up to date.",
                    )
                )
                continue

            # Check dependency compatibility of candidate update
            incompatible_dep = False
            missing_deps: list[str] = []
            for dep in latest.dependencies:
                if dep.dependency_type == DependencyKind.INCOMPATIBLE and dep.project_id:
                    if dep.project_id in installed_project_ids:
                        incompatible_dep = True
                        break
                elif dep.dependency_type == DependencyKind.REQUIRED and dep.project_id:
                    if dep.project_id not in installed_project_ids:
                        # Check if a compatible version exists on repository
                        try:
                            dep_vers = self.repository.get_project_versions(
                                dep.project_id, mc_version=mc_ver, loader=loader_str
                            )
                            if select_best_version(dep_vers, mc_version=mc_ver, loader=loader_str) is None:
                                incompatible_dep = True
                                break
                            missing_deps.append(dep.project_id)
                        except RepositoryError:
                            missing_deps.append(dep.project_id)

            if incompatible_dep:
                candidates.append(
                    ModUpdateCandidate(
                        mod=mod,
                        status="incompatible",
                        current_version=mod.version,
                        available_version=latest.version_number,
                        project=project,
                        notes="Skipped: candidate update conflicts with an installed mod or lacks compatible dependencies.",
                    )
                )
                continue

            note = "Compatible update available."
            if missing_deps:
                note += f" Note: requires {len(missing_deps)} additional dependency project(s)."

            candidates.append(
                ModUpdateCandidate(
                    mod=mod,
                    status="update_available",
                    current_version=mod.version,
                    available_version=latest.version_number,
                    project=project,
                    target_version=latest,
                    target_file=latest.primary_file,
                    notes=note,
                    missing_dependencies=missing_deps,
                )
            )

        return candidates

    def apply_updates(
        self,
        instance: MinecraftInstance,
        selected: list[ModUpdateCandidate],
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> tuple[str, list[str], int]:
        """Apply one or more compatible updates atomically with backup and automatic rollback on failure.

        Returns `(backup_batch_id, created_files, updated_count)`.
        """
        if instance.id is None:
            raise UpdateError("Instance must be persisted before applying updates.")

        eligible = [
            c
            for c in selected
            if c.status == "update_available" and c.target_version and c.target_file
        ]
        if not eligible:
            raise UpdateError("No eligible updates selected.")

        mods_dir = Path(instance.mods_dir)
        mods_dir.mkdir(parents=True, exist_ok=True)
        batch_id = self.backup_manager.new_batch_id("update")
        tx_staging = self._get_staging_dir() / f"upd_{uuid.uuid4().hex[:10]}"
        tx_staging.mkdir(parents=True, exist_ok=True)

        staged: list[tuple[ModUpdateCandidate, Path, ModMetadata]] = []
        created_files: list[str] = []
        backed_up = False

        try:
            total = len(eligible) * 2
            # Phase A: Download & validate every update file before touching mods/
            for idx, cand in enumerate(eligible, start=1):
                if progress_callback:
                    progress_callback(idx, total, f"Downloading {cand.mod.name} {cand.available_version}...")
                staged_path = self.repository.download_file(cand.target_file, tx_staging)  # type: ignore[arg-type]
                parsed = self.parser.parse_jar(staged_path)
                if parsed.is_corrupted:
                    raise UpdateError(
                        f"Downloaded update '{staged_path.name}' for '{cand.mod.name}' is corrupted."
                    )
                staged.append((cand, staged_path, parsed))

            # Phase B: Backup & remove old versions, then place new versions
            for idx, (cand, staged_path, parsed) in enumerate(staged, start=1):
                if progress_callback:
                    progress_callback(len(eligible) + idx, total, f"Updating {cand.mod.name}...")
                old_path = Path(cand.mod.file_path)
                if old_path.is_file():
                    self.backup_manager.backup_file(
                        instance,
                        old_path,
                        reason="pre_update",
                        batch_id=batch_id,
                        mod=cand.mod,
                        move_to_quarantine=True,
                    )
                    backed_up = True

                dest_name = staged_path.name
                if not cand.mod.enabled and not dest_name.endswith(".disabled"):
                    dest_name += ".disabled"
                dest_path = mods_dir / dest_name
                self.backup_manager.assert_within_instance_mods(instance, dest_path)

                if dest_path.is_file():
                    self.backup_manager.backup_file(
                        instance,
                        dest_path,
                        reason="pre_update",
                        batch_id=batch_id,
                        move_to_quarantine=True,
                    )
                    backed_up = True

                shutil.move(str(staged_path), str(dest_path))
                created_files.append(str(dest_path))

        except Exception as exc:
            logger.error("Mod update transaction failed; rolling back batch %s: %s", batch_id, exc)
            for cf in created_files:
                try:
                    Path(cf).unlink(missing_ok=True)
                except OSError:
                    pass
            if backed_up:
                try:
                    self.backup_manager.restore_batch(instance, batch_id)
                except Exception:
                    logger.exception("Rollback restore failed for batch %s", batch_id)
            shutil.rmtree(tx_staging, ignore_errors=True)
            raise UpdateError(f"Update failed and previous versions were restored: {exc}") from exc
        finally:
            shutil.rmtree(tx_staging, ignore_errors=True)

        # Phase C: Rescan and preserve provenance & update history
        self.scanner.scan_instance(instance, persist=True)
        for (cand, _staged, parsed), dest_str in zip(staged, created_files):
            self.db.update_mod_provenance(
                instance.id,
                dest_str,
                project_id=cand.mod.project_id or (cand.target_version.project_id if cand.target_version else None),
                version_id=cand.target_version.version_id if cand.target_version else None,
                source_repository=self.repository.name,
                install_origin=cand.mod.install_origin,
                is_protected=cand.mod.is_protected,
            )
            self.db.record_installation_event(
                instance_id=instance.id,
                action="update_mod",
                mod_id=cand.mod.mod_id,
                mod_name=cand.mod.name,
                mod_version=cand.available_version or parsed.version,
                filename=Path(dest_str).name,
                sha512=parsed.sha512,
                project_id=cand.mod.project_id,
                version_id=cand.target_version.version_id if cand.target_version else None,
                install_origin=cand.mod.install_origin,
                details={
                    "previous_version": cand.current_version,
                    "backup_batch_id": batch_id,
                },
            )

        return batch_id, created_files, len(staged)

    def rollback_update_batch(
        self,
        instance: MinecraftInstance,
        batch_id: str,
        created_files: Optional[list[str]] = None,
    ) -> list[Path]:
        """Roll back a previously applied update batch and rescan."""
        restored = self.backup_manager.restore_batch(
            instance, batch_id, remove_created_files=created_files
        )
        self.scanner.scan_instance(instance, persist=True)
        return restored
