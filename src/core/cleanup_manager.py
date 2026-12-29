"""Dependency cleanup system using reachability analysis over the per-instance dependency graph.

Safety guarantees:
- Never flags mods based on filename keywords ('library', 'core', 'api', etc.).
- Never flags unknown/preexisting mods without tracked installation provenance.
- Never flags explicitly user-installed or pinned/protected mods.
- Protects shared and transitive dependencies still required by any remaining mod.
- Moves removed candidates to ModAnvil quarantine/backup storage (fully reversible).
"""

from __future__ import annotations

import logging
from collections import deque
from pathlib import Path
from typing import Optional

from core.backup_manager import BackupManager
from core.mod_manager import ModManager
from core.mod_scanner import ModScanner
from database.database_manager import DatabaseManager
from database.models import (
    BackupRecord,
    CleanupCandidate,
    DependencyKind,
    InstallOrigin,
    MinecraftInstance,
    ModMetadata,
)

logger = logging.getLogger(__name__)


class CleanupManager:
    """Identifies genuinely unused auto-installed dependencies and removes them reversibly."""

    def __init__(
        self,
        db: DatabaseManager,
        backup_manager: BackupManager,
        mod_manager: ModManager,
        scanner: ModScanner,
    ) -> None:
        self.db = db
        self.backup_manager = backup_manager
        self.mod_manager = mod_manager
        self.scanner = scanner

    def find_unused_dependencies(self, instance: MinecraftInstance) -> list[CleanupCandidate]:
        """Recalculate the instance dependency graph and return unused auto-installed candidates."""
        if instance.id is None:
            return []

        self.scanner.scan_instance(instance, persist=True)
        present_mods = self.db.list_mods(instance.id, include_absent=False)
        if not present_mods:
            return []

        # Index present mods by multiple identifiers (mod_id, provides aliases, project_id, normalized slug)
        by_db_id: dict[int, ModMetadata] = {m.db_id: m for m in present_mods if m.db_id is not None}
        id_lookup: dict[str, set[int]] = {}

        def _register_key(key: Optional[str], db_id: int) -> None:
            if not key:
                return
            low = key.strip().lower()
            if not low:
                return
            id_lookup.setdefault(low, set()).add(db_id)
            id_lookup.setdefault(low.replace("-", "_"), set()).add(db_id)
            id_lookup.setdefault(low.replace("_", "-"), set()).add(db_id)

        for mod in present_mods:
            if mod.db_id is None:
                continue
            _register_key(mod.mod_id, mod.db_id)
            _register_key(mod.project_id, mod.db_id)
            for alias in mod.provides:
                _register_key(alias, mod.db_id)

        # Build directed adjacency list: parent_db_id -> set of required child_db_ids
        adjacency: dict[int, set[int]] = {db_id: set() for db_id in by_db_id}

        # 1. Edges from declared metadata + repository dependency rows in SQLite
        for mod in present_mods:
            if mod.db_id is None:
                continue
            for dep in mod.dependencies:
                if dep.kind != DependencyKind.REQUIRED:
                    continue
                targets: set[int] = set()
                if dep.project_id:
                    targets |= id_lookup.get(dep.project_id.lower(), set())
                if dep.mod_id:
                    targets |= id_lookup.get(dep.mod_id.lower(), set())
                for t_id in targets:
                    if t_id != mod.db_id:
                        adjacency[mod.db_id].add(t_id)

        # 2. Edges from installation_history `required_by` records (captures repo-level links even if JAR omits them)
        history = self.db.get_installation_history(instance.id, limit=500)
        former_parents_by_mod: dict[str, list[str]] = {}
        installed_at_by_mod: dict[str, str] = {}
        removed_mods: set[str] = set()

        for ev in history:
            action = str(ev.get("action") or "")
            mid = str(ev.get("mod_id") or "").lower()
            if action in ("remove", "cleanup_remove"):
                removed_mods.add(mid)
                if ev.get("mod_name"):
                    removed_mods.add(str(ev["mod_name"]).lower())
            if action in ("install_dependency", "install_mod"):
                if mid and mid not in installed_at_by_mod:
                    installed_at_by_mod[mid] = str(ev.get("created_at") or "")
                req_by = ev.get("required_by") or []
                for parent_ref in req_by:
                    p_str = str(parent_ref).strip()
                    if not p_str:
                        continue
                    former_parents_by_mod.setdefault(mid, [])
                    if p_str not in former_parents_by_mod[mid]:
                        former_parents_by_mod[mid].append(p_str)

                    # If the parent is STILL present, add graph edge parent -> child!
                    parent_db_ids = id_lookup.get(p_str.lower(), set())
                    child_db_ids = id_lookup.get(mid, set())
                    if ev.get("project_id"):
                        child_db_ids = child_db_ids | id_lookup.get(str(ev["project_id"]).lower(), set())
                    for p_id in parent_db_ids:
                        for c_id in child_db_ids:
                            if p_id != c_id:
                                adjacency[p_id].add(c_id)

        # Roots: every present mod that is explicitly user-installed, protected/pinned, or preexisting_unknown
        roots: list[int] = [
            mod.db_id
            for mod in present_mods
            if mod.db_id is not None
            and (
                mod.is_protected
                or mod.install_origin in (InstallOrigin.USER_EXPLICIT, InstallOrigin.PREEXISTING_UNKNOWN)
            )
        ]

        # BFS reachability from all roots: any mod reachable is actively needed
        reachable: set[int] = set(roots)
        queue: deque[int] = deque(roots)
        while queue:
            curr = queue.popleft()
            for child_id in adjacency.get(curr, ()):
                if child_id not in reachable:
                    reachable.add(child_id)
                    queue.append(child_id)

        candidates: list[CleanupCandidate] = []
        for mod in present_mods:
            if mod.db_id is None:
                continue
            # Double safety guard: ONLY auto_dependency mods that are not protected and not reachable
            if mod.install_origin != InstallOrigin.AUTO_DEPENDENCY:
                continue
            if mod.is_protected:
                continue
            if mod.db_id in reachable:
                continue

            parents = former_parents_by_mod.get(mod.mod_id.lower(), [])
            installed_at = installed_at_by_mod.get(mod.mod_id.lower())
            if parents:
                parent_desc = ", ".join(parents)
                reason = (
                    f"Automatically installed by ModAnvil as a dependency of: {parent_desc}. "
                    "None of the currently installed mods require it anymore."
                )
            else:
                reason = (
                    "Automatically installed by ModAnvil as a dependency; "
                    "no remaining installed mods depend on it."
                )

            candidates.append(
                CleanupCandidate(
                    mod=mod,
                    reason=reason,
                    former_parents=parents,
                    installed_at=installed_at,
                )
            )

        return candidates

    def quarantine_unused_dependencies(
        self,
        instance: MinecraftInstance,
        candidates: list[CleanupCandidate],
    ) -> tuple[str, list[BackupRecord]]:
        """Move confirmed unused dependencies to ModAnvil quarantine storage (reversible)."""
        if instance.id is None:
            raise ValueError("Instance must be persisted before cleanup.")
        batch_id = self.backup_manager.new_batch_id("cleanup")
        backups: list[BackupRecord] = []

        for cand in candidates:
            mod = cand.mod
            # Re-verify protection flag before touching file
            if mod.is_protected or mod.install_origin != InstallOrigin.AUTO_DEPENDENCY:
                logger.warning("Skipping protected or non-auto-dependency mod during cleanup: %s", mod.mod_id)
                continue
            if not Path(mod.file_path).is_file():
                continue

            rec = self.backup_manager.backup_file(
                instance,
                Path(mod.file_path),
                reason="quarantine",
                batch_id=batch_id,
                mod=mod,
                move_to_quarantine=True,
            )
            backups.append(rec)
            self.db.record_installation_event(
                instance_id=instance.id,
                action="cleanup_remove",
                mod_id=mod.mod_id,
                mod_name=mod.name,
                mod_version=mod.version,
                filename=mod.original_filename,
                sha512=mod.sha512,
                project_id=mod.project_id,
                version_id=mod.version_id,
                install_origin=mod.install_origin,
                details={"reason": cand.reason, "backup_batch_id": batch_id},
            )

        self.scanner.scan_instance(instance, persist=True)
        return batch_id, backups

    def protect_mod(self, mod: ModMetadata, protected: bool = True) -> None:
        """Pin or unpin a mod so cleanup never suggests removing it."""
        self.mod_manager.set_mod_protected(mod, protected)
