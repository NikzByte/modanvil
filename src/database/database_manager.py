"""SQLite persistence layer for ModAnvil."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator, Optional

from core.paths import get_default_db_path
from database.models import (
    BackupRecord,
    DependencyKind,
    InstallOrigin,
    MinecraftInstance,
    ModDependency,
    ModLoader,
    ModMetadata,
    utc_now_iso,
)


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS instances (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    root_dir TEXT NOT NULL,
    mods_dir TEXT NOT NULL UNIQUE,
    mc_version TEXT NOT NULL DEFAULT '',
    loader TEXT NOT NULL DEFAULT 'unknown',
    loader_version TEXT NOT NULL DEFAULT '',
    java_version TEXT NOT NULL DEFAULT '',
    launcher_type TEXT NOT NULL DEFAULT 'default',
    profile_id TEXT NOT NULL DEFAULT '',
    is_active INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS mods (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL,
    mod_id TEXT NOT NULL,
    name TEXT NOT NULL,
    version TEXT NOT NULL,
    loader TEXT NOT NULL DEFAULT 'unknown',
    mc_version_requirement TEXT NOT NULL DEFAULT '',
    description TEXT NOT NULL DEFAULT '',
    authors_json TEXT NOT NULL DEFAULT '[]',
    file_path TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    file_size INTEGER NOT NULL DEFAULT 0,
    sha512 TEXT NOT NULL DEFAULT '',
    sha1 TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    is_corrupted INTEGER NOT NULL DEFAULT 0,
    parse_error TEXT,
    metadata_format TEXT NOT NULL DEFAULT '',
    provides_json TEXT NOT NULL DEFAULT '[]',
    embedded_json TEXT NOT NULL DEFAULT '[]',
    categories_json TEXT NOT NULL DEFAULT '[]',
    project_id TEXT,
    version_id TEXT,
    source_repository TEXT,
    install_origin TEXT NOT NULL DEFAULT 'preexisting_unknown',
    is_protected INTEGER NOT NULL DEFAULT 0,
    is_present INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    FOREIGN KEY (instance_id) REFERENCES instances(id) ON DELETE CASCADE,
    UNIQUE(instance_id, file_path)
);

CREATE TABLE IF NOT EXISTS mod_dependencies (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL,
    parent_mod_db_id INTEGER NOT NULL,
    parent_mod_id TEXT NOT NULL,
    dependency_mod_id TEXT NOT NULL,
    dependency_project_id TEXT,
    version_range TEXT NOT NULL DEFAULT '*',
    kind TEXT NOT NULL DEFAULT 'required',
    source TEXT NOT NULL DEFAULT 'metadata',
    FOREIGN KEY (instance_id) REFERENCES instances(id) ON DELETE CASCADE,
    FOREIGN KEY (parent_mod_db_id) REFERENCES mods(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS installation_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL,
    action TEXT NOT NULL,
    mod_id TEXT NOT NULL,
    mod_name TEXT NOT NULL DEFAULT '',
    mod_version TEXT NOT NULL DEFAULT '',
    filename TEXT NOT NULL DEFAULT '',
    sha512 TEXT NOT NULL DEFAULT '',
    project_id TEXT,
    version_id TEXT,
    install_origin TEXT NOT NULL DEFAULT 'user_explicit',
    required_by_json TEXT NOT NULL DEFAULT '[]',
    details_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    FOREIGN KEY (instance_id) REFERENCES instances(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS scan_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL,
    total_mods INTEGER NOT NULL DEFAULT 0,
    enabled_mods INTEGER NOT NULL DEFAULT 0,
    issue_count INTEGER NOT NULL DEFAULT 0,
    corrupted_count INTEGER NOT NULL DEFAULT 0,
    summary_json TEXT NOT NULL DEFAULT '{}',
    scanned_at TEXT NOT NULL,
    FOREIGN KEY (instance_id) REFERENCES instances(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS diagnostic_reports (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL,
    user_description TEXT NOT NULL DEFAULT '',
    log_sources_json TEXT NOT NULL DEFAULT '[]',
    confirmed_findings_json TEXT NOT NULL DEFAULT '[]',
    suspected_findings_json TEXT NOT NULL DEFAULT '[]',
    manual_guide_json TEXT NOT NULL DEFAULT '[]',
    ai_response_json TEXT,
    created_at TEXT NOT NULL,
    FOREIGN KEY (instance_id) REFERENCES instances(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS repair_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL,
    action_type TEXT NOT NULL,
    title TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    affected_mods_json TEXT NOT NULL DEFAULT '[]',
    affected_files_json TEXT NOT NULL DEFAULT '[]',
    backup_batch_id TEXT,
    created_files_json TEXT NOT NULL DEFAULT '[]',
    modified_files_json TEXT NOT NULL DEFAULT '[]',
    status TEXT NOT NULL DEFAULT 'applied',
    rolled_back INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (instance_id) REFERENCES instances(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS backup_records (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    instance_id INTEGER NOT NULL,
    batch_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    original_path TEXT NOT NULL,
    backup_path TEXT NOT NULL,
    original_filename TEXT NOT NULL,
    mod_id TEXT NOT NULL DEFAULT '',
    mod_name TEXT NOT NULL DEFAULT '',
    mod_version TEXT NOT NULL DEFAULT '',
    sha512 TEXT NOT NULL DEFAULT '',
    restored INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    FOREIGN KEY (instance_id) REFERENCES instances(id) ON DELETE CASCADE
);

CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_mods_instance ON mods(instance_id, is_present);
CREATE INDEX IF NOT EXISTS idx_mods_mod_id ON mods(instance_id, mod_id);
CREATE INDEX IF NOT EXISTS idx_mods_sha512 ON mods(instance_id, sha512);
CREATE INDEX IF NOT EXISTS idx_deps_instance ON mod_dependencies(instance_id, dependency_mod_id);
CREATE INDEX IF NOT EXISTS idx_install_history_instance ON installation_history(instance_id, created_at);
CREATE INDEX IF NOT EXISTS idx_backups_instance ON backup_records(instance_id, batch_id);
"""


class DatabaseManager:
    """Thread-safe SQLite database manager using per-operation connections."""

    def __init__(self, db_path: Optional[Path] = None) -> None:
        self.db_path = Path(db_path) if db_path is not None else get_default_db_path()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def connection(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA journal_mode = WAL;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        with self.connection() as conn:
            conn.executescript(SCHEMA_SQL)

    # --- Settings ---

    def get_setting(self, key: str, default: Optional[str] = None) -> Optional[str]:
        with self.connection() as conn:
            row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
            return str(row["value"]) if row is not None else default

    def set_setting(self, key: str, value: str) -> None:
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO settings (key, value, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                """,
                (key, value, now),
            )

    def get_all_settings(self) -> dict[str, str]:
        with self.connection() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
            return {str(r["key"]): str(r["value"]) for r in rows}

    # --- Instances ---

    def _row_to_instance(self, row: sqlite3.Row) -> MinecraftInstance:
        return MinecraftInstance(
            id=int(row["id"]),
            name=str(row["name"]),
            root_dir=str(row["root_dir"]),
            mods_dir=str(row["mods_dir"]),
            mc_version=str(row["mc_version"]),
            loader=ModLoader.from_str(row["loader"]),
            loader_version=str(row["loader_version"]),
            java_version=str(row["java_version"]),
            launcher_type=str(row["launcher_type"]),
            profile_id=str(row["profile_id"]),
            is_active=bool(row["is_active"]),
            created_at=str(row["created_at"]),
            updated_at=str(row["updated_at"]),
        )

    def upsert_instance(self, instance: MinecraftInstance) -> MinecraftInstance:
        now = utc_now_iso()
        with self.connection() as conn:
            existing = conn.execute(
                """
                SELECT id, name, root_dir, mc_version, loader, loader_version,
                       java_version, launcher_type, profile_id, is_active, created_at
                FROM instances
                WHERE LOWER(mods_dir) = LOWER(?)
                """,
                (instance.mods_dir,),
            ).fetchone()
            if existing is not None:
                # Preserve existing non-empty metadata when a generic re-scan returns blanks
                final_mc = instance.mc_version or str(existing["mc_version"] or "")
                existing_loader = ModLoader.from_str(existing["loader"])
                final_loader = (
                    instance.loader
                    if instance.loader != ModLoader.UNKNOWN
                    else existing_loader
                )
                final_loader_ver = instance.loader_version or str(existing["loader_version"] or "")
                final_java = instance.java_version or str(existing["java_version"] or "")
                # Keep user's custom manual label if already registered manually
                final_name = (
                    str(existing["name"])
                    if str(existing["launcher_type"]) == "manual" and instance.launcher_type != "manual"
                    else instance.name
                )
                final_launcher = (
                    "manual"
                    if str(existing["launcher_type"]) == "manual" and instance.launcher_type == "detected"
                    else instance.launcher_type
                )
                conn.execute(
                    """
                    UPDATE instances
                    SET name = ?, root_dir = ?, mc_version = ?, loader = ?,
                        loader_version = ?, java_version = ?, launcher_type = ?,
                        profile_id = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        final_name,
                        instance.root_dir,
                        final_mc,
                        final_loader.value,
                        final_loader_ver,
                        final_java,
                        final_launcher,
                        instance.profile_id or str(existing["profile_id"] or ""),
                        now,
                        int(existing["id"]),
                    ),
                )
                instance.id = int(existing["id"])
                instance.name = final_name
                instance.mc_version = final_mc
                instance.loader = final_loader
                instance.loader_version = final_loader_ver
                instance.java_version = final_java
                instance.launcher_type = final_launcher
                instance.is_active = bool(existing["is_active"])
                instance.created_at = str(existing["created_at"])
                instance.updated_at = now
            else:
                cur = conn.execute(
                    """
                    INSERT INTO instances (
                        name, root_dir, mods_dir, mc_version, loader, loader_version,
                        java_version, launcher_type, profile_id, is_active, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        instance.name,
                        instance.root_dir,
                        instance.mods_dir,
                        instance.mc_version,
                        instance.loader.value,
                        instance.loader_version,
                        instance.java_version,
                        instance.launcher_type,
                        instance.profile_id,
                        1 if instance.is_active else 0,
                        now,
                        now,
                    ),
                )
                instance.id = int(cur.lastrowid)
                instance.created_at = now
                instance.updated_at = now
        return instance

    def update_instance(self, instance: MinecraftInstance) -> MinecraftInstance:
        if instance.id is None:
            return self.upsert_instance(instance)
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute(
                """
                UPDATE instances
                SET name = ?, root_dir = ?, mods_dir = ?, mc_version = ?, loader = ?,
                    loader_version = ?, java_version = ?, launcher_type = ?,
                    profile_id = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    instance.name,
                    instance.root_dir,
                    instance.mods_dir,
                    instance.mc_version,
                    instance.loader.value,
                    instance.loader_version,
                    instance.java_version,
                    instance.launcher_type,
                    instance.profile_id,
                    now,
                    instance.id,
                ),
            )
            instance.updated_at = now
        return instance

    def list_instances(self) -> list[MinecraftInstance]:
        with self.connection() as conn:
            rows = conn.execute("SELECT * FROM instances ORDER BY is_active DESC, name ASC").fetchall()
            return [self._row_to_instance(r) for r in rows]

    def get_instance(self, instance_id: int) -> Optional[MinecraftInstance]:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM instances WHERE id = ?", (instance_id,)).fetchone()
            return self._row_to_instance(row) if row is not None else None

    def get_active_instance(self) -> Optional[MinecraftInstance]:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM instances WHERE is_active = 1 LIMIT 1").fetchone()
            if row is not None:
                return self._row_to_instance(row)
            first = conn.execute("SELECT * FROM instances ORDER BY id ASC LIMIT 1").fetchone()
            return self._row_to_instance(first) if first is not None else None

    def set_active_instance(self, instance_id: int) -> None:
        now = utc_now_iso()
        with self.connection() as conn:
            conn.execute("UPDATE instances SET is_active = 0")
            conn.execute(
                "UPDATE instances SET is_active = 1, updated_at = ? WHERE id = ?",
                (now, instance_id),
            )

    def delete_instance(self, instance_id: int) -> None:
        with self.connection() as conn:
            conn.execute("DELETE FROM instances WHERE id = ?", (instance_id,))

    # --- Mods & Dependencies ---

    def _row_to_mod(self, row: sqlite3.Row, deps: Optional[list[ModDependency]] = None) -> ModMetadata:
        return ModMetadata(
            db_id=int(row["id"]),
            instance_id=int(row["instance_id"]),
            mod_id=str(row["mod_id"]),
            name=str(row["name"]),
            version=str(row["version"]),
            loader=ModLoader.from_str(row["loader"]),
            mc_version_requirement=str(row["mc_version_requirement"]),
            description=str(row["description"]),
            authors=json.loads(row["authors_json"] or "[]"),
            file_path=str(row["file_path"]),
            original_filename=str(row["original_filename"]),
            file_size=int(row["file_size"]),
            sha512=str(row["sha512"]),
            sha1=str(row["sha1"]),
            enabled=bool(row["enabled"]),
            is_corrupted=bool(row["is_corrupted"]),
            parse_error=row["parse_error"],
            metadata_format=str(row["metadata_format"]),
            provides=json.loads(row["provides_json"] or "[]"),
            embedded_mod_ids=json.loads(row["embedded_json"] or "[]"),
            categories=json.loads(row["categories_json"] or "[]"),
            project_id=row["project_id"],
            version_id=row["version_id"],
            source_repository=row["source_repository"],
            install_origin=InstallOrigin(row["install_origin"] or "preexisting_unknown"),
            is_protected=bool(row["is_protected"]),
            dependencies=deps or [],
        )

    def sync_scanned_mods(self, instance_id: int, mods: list[ModMetadata]) -> list[ModMetadata]:
        """Synchronize scanned mods for an instance while preserving provenance and protection flags."""
        now = utc_now_iso()
        with self.connection() as conn:
            existing_rows = conn.execute(
                "SELECT * FROM mods WHERE instance_id = ?",
                (instance_id,),
            ).fetchall()

            by_path: dict[str, sqlite3.Row] = {str(r["file_path"]): r for r in existing_rows}
            by_hash: dict[str, sqlite3.Row] = {
                str(r["sha512"]): r for r in existing_rows if r["sha512"]
            }
            by_mod_id: dict[str, sqlite3.Row] = {
                str(r["mod_id"]).lower(): r for r in existing_rows if r["mod_id"]
            }

            seen_paths: set[str] = set()
            for mod in mods:
                seen_paths.add(mod.file_path)
                # Try matching existing record by path, then by sha512 (handles enable/disable rename),
                # then by mod_id (handles mod updates preserving origin/protection)
                prev = (
                    by_path.get(mod.file_path)
                    or (by_hash.get(mod.sha512) if mod.sha512 else None)
                    or (by_mod_id.get(mod.mod_id.lower()) if mod.mod_id else None)
                )
                if prev is not None:
                    if not mod.project_id and prev["project_id"]:
                        mod.project_id = prev["project_id"]
                    if not mod.version_id and prev["version_id"] and prev["sha512"] == mod.sha512:
                        mod.version_id = prev["version_id"]
                    if not mod.source_repository and prev["source_repository"]:
                        mod.source_repository = prev["source_repository"]
                    if not mod.categories and prev["categories_json"]:
                        mod.categories = json.loads(prev["categories_json"] or "[]")
                    if mod.install_origin == InstallOrigin.PREEXISTING_UNKNOWN and prev["install_origin"]:
                        mod.install_origin = InstallOrigin(prev["install_origin"])
                    if not mod.is_protected and prev["is_protected"]:
                        mod.is_protected = bool(prev["is_protected"])

                conn.execute(
                    """
                    INSERT INTO mods (
                        instance_id, mod_id, name, version, loader, mc_version_requirement,
                        description, authors_json, file_path, original_filename, file_size,
                        sha512, sha1, enabled, is_corrupted, parse_error, metadata_format,
                        provides_json, embedded_json, categories_json, project_id, version_id,
                        source_repository, install_origin, is_protected, is_present,
                        created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    ON CONFLICT(instance_id, file_path) DO UPDATE SET
                        mod_id = excluded.mod_id,
                        name = excluded.name,
                        version = excluded.version,
                        loader = excluded.loader,
                        mc_version_requirement = excluded.mc_version_requirement,
                        description = excluded.description,
                        authors_json = excluded.authors_json,
                        original_filename = excluded.original_filename,
                        file_size = excluded.file_size,
                        sha512 = excluded.sha512,
                        sha1 = excluded.sha1,
                        enabled = excluded.enabled,
                        is_corrupted = excluded.is_corrupted,
                        parse_error = excluded.parse_error,
                        metadata_format = excluded.metadata_format,
                        provides_json = excluded.provides_json,
                        embedded_json = excluded.embedded_json,
                        categories_json = excluded.categories_json,
                        project_id = COALESCE(excluded.project_id, mods.project_id),
                        version_id = COALESCE(excluded.version_id, mods.version_id),
                        source_repository = COALESCE(excluded.source_repository, mods.source_repository),
                        install_origin = excluded.install_origin,
                        is_protected = excluded.is_protected,
                        is_present = 1,
                        updated_at = excluded.updated_at
                    """,
                    (
                        instance_id,
                        mod.mod_id,
                        mod.name,
                        mod.version,
                        mod.loader.value,
                        mod.mc_version_requirement,
                        mod.description,
                        json.dumps(mod.authors),
                        mod.file_path,
                        mod.original_filename,
                        mod.file_size,
                        mod.sha512,
                        mod.sha1,
                        1 if mod.enabled else 0,
                        1 if mod.is_corrupted else 0,
                        mod.parse_error,
                        mod.metadata_format,
                        json.dumps(mod.provides),
                        json.dumps(mod.embedded_mod_ids),
                        json.dumps(mod.categories),
                        mod.project_id,
                        mod.version_id,
                        mod.source_repository,
                        mod.install_origin.value,
                        1 if mod.is_protected else 0,
                        now,
                        now,
                    ),
                )
                row = conn.execute(
                    "SELECT id FROM mods WHERE instance_id = ? AND file_path = ?",
                    (instance_id, mod.file_path),
                ).fetchone()
                mod.db_id = int(row["id"])
                mod.instance_id = instance_id

                # Replace metadata dependencies for this mod while keeping repo-sourced links if any
                conn.execute(
                    "DELETE FROM mod_dependencies WHERE parent_mod_db_id = ? AND source = 'metadata'",
                    (mod.db_id,),
                )
                for dep in mod.dependencies:
                    conn.execute(
                        """
                        INSERT INTO mod_dependencies (
                            instance_id, parent_mod_db_id, parent_mod_id, dependency_mod_id,
                            dependency_project_id, version_range, kind, source
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'metadata')
                        """,
                        (
                            instance_id,
                            mod.db_id,
                            mod.mod_id,
                            dep.mod_id,
                            dep.project_id,
                            dep.version_range,
                            dep.kind.value,
                        ),
                    )

            # Mark disappeared files as no longer present
            for existing_path, row in by_path.items():
                if existing_path not in seen_paths and row["is_present"]:
                    conn.execute(
                        "UPDATE mods SET is_present = 0, updated_at = ? WHERE id = ?",
                        (now, int(row["id"])),
                    )

        return mods

    def list_mods(self, instance_id: int, include_absent: bool = False) -> list[ModMetadata]:
        with self.connection() as conn:
            if include_absent:
                rows = conn.execute(
                    "SELECT * FROM mods WHERE instance_id = ? ORDER BY name COLLATE NOCASE ASC",
                    (instance_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM mods WHERE instance_id = ? AND is_present = 1 ORDER BY name COLLATE NOCASE ASC",
                    (instance_id,),
                ).fetchall()
            dep_rows = conn.execute(
                "SELECT * FROM mod_dependencies WHERE instance_id = ?",
                (instance_id,),
            ).fetchall()

        deps_by_parent: dict[int, list[ModDependency]] = {}
        for dr in dep_rows:
            parent_id = int(dr["parent_mod_db_id"])
            deps_by_parent.setdefault(parent_id, []).append(
                ModDependency(
                    mod_id=str(dr["dependency_mod_id"]),
                    version_range=str(dr["version_range"]),
                    kind=DependencyKind(dr["kind"]),
                    project_id=dr["dependency_project_id"],
                )
            )
        return [self._row_to_mod(r, deps_by_parent.get(int(r["id"]), [])) for r in rows]

    def update_mod_provenance(
        self,
        instance_id: int,
        file_path: str,
        *,
        project_id: Optional[str] = None,
        version_id: Optional[str] = None,
        source_repository: Optional[str] = None,
        install_origin: Optional[InstallOrigin] = None,
        is_protected: Optional[bool] = None,
        categories: Optional[list[str]] = None,
    ) -> None:
        now = utc_now_iso()
        updates: list[str] = ["updated_at = ?"]
        params: list[Any] = [now]
        if project_id is not None:
            updates.append("project_id = ?")
            params.append(project_id)
        if version_id is not None:
            updates.append("version_id = ?")
            params.append(version_id)
        if source_repository is not None:
            updates.append("source_repository = ?")
            params.append(source_repository)
        if install_origin is not None:
            updates.append("install_origin = ?")
            params.append(install_origin.value)
        if is_protected is not None:
            updates.append("is_protected = ?")
            params.append(1 if is_protected else 0)
        if categories is not None:
            updates.append("categories_json = ?")
            params.append(json.dumps(categories))

        params.extend([instance_id, file_path])
        with self.connection() as conn:
            conn.execute(
                f"UPDATE mods SET {', '.join(updates)} WHERE instance_id = ? AND file_path = ?",
                params,
            )

    def set_mod_protected(self, mod_db_id: int, protected: bool) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE mods SET is_protected = ?, updated_at = ? WHERE id = ?",
                (1 if protected else 0, utc_now_iso(), mod_db_id),
            )

    def add_repo_dependency_link(
        self,
        instance_id: int,
        parent_mod_db_id: int,
        parent_mod_id: str,
        dependency_mod_id: str,
        dependency_project_id: Optional[str],
        kind: DependencyKind = DependencyKind.REQUIRED,
    ) -> None:
        with self.connection() as conn:
            conn.execute(
                """
                INSERT INTO mod_dependencies (
                    instance_id, parent_mod_db_id, parent_mod_id, dependency_mod_id,
                    dependency_project_id, version_range, kind, source
                ) VALUES (?, ?, ?, ?, ?, '*', ?, 'repository')
                """,
                (
                    instance_id,
                    parent_mod_db_id,
                    parent_mod_id,
                    dependency_mod_id,
                    dependency_project_id,
                    kind.value,
                ),
            )

    # --- Installation history ---

    def record_installation_event(
        self,
        instance_id: int,
        action: str,
        mod_id: str,
        mod_name: str = "",
        mod_version: str = "",
        filename: str = "",
        sha512: str = "",
        project_id: Optional[str] = None,
        version_id: Optional[str] = None,
        install_origin: InstallOrigin = InstallOrigin.USER_EXPLICIT,
        required_by: Optional[list[str]] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> int:
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO installation_history (
                    instance_id, action, mod_id, mod_name, mod_version, filename,
                    sha512, project_id, version_id, install_origin, required_by_json,
                    details_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    instance_id,
                    action,
                    mod_id,
                    mod_name,
                    mod_version,
                    filename,
                    sha512,
                    project_id,
                    version_id,
                    install_origin.value,
                    json.dumps(required_by or []),
                    json.dumps(details or {}),
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def get_installation_history(
        self, instance_id: int, limit: int = 100
    ) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                """
                SELECT * FROM installation_history
                WHERE instance_id = ?
                ORDER BY id DESC
                LIMIT ?
                """,
                (instance_id, limit),
            ).fetchall()
            result: list[dict[str, Any]] = []
            for r in rows:
                item = dict(r)
                item["required_by"] = json.loads(item.pop("required_by_json") or "[]")
                item["details"] = json.loads(item.pop("details_json") or "{}")
                result.append(item)
            return result

    # --- Scan history ---

    def record_scan(
        self,
        instance_id: int,
        total_mods: int,
        enabled_mods: int,
        issue_count: int,
        corrupted_count: int,
        summary: dict[str, Any],
    ) -> int:
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO scan_history (
                    instance_id, total_mods, enabled_mods, issue_count,
                    corrupted_count, summary_json, scanned_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    instance_id,
                    total_mods,
                    enabled_mods,
                    issue_count,
                    corrupted_count,
                    json.dumps(summary),
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def get_recent_scans(self, instance_id: int, limit: int = 10) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM scan_history WHERE instance_id = ? ORDER BY id DESC LIMIT ?",
                (instance_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Backup records ---

    def add_backup_record(self, record: BackupRecord) -> BackupRecord:
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO backup_records (
                    instance_id, batch_id, reason, original_path, backup_path,
                    original_filename, mod_id, mod_name, mod_version, sha512,
                    restored, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    record.instance_id,
                    record.batch_id,
                    record.reason,
                    record.original_path,
                    record.backup_path,
                    record.original_filename,
                    record.mod_id,
                    record.mod_name,
                    record.mod_version,
                    record.sha512,
                    1 if record.restored else 0,
                    record.created_at,
                ),
            )
            record.id = int(cur.lastrowid)
        return record

    def list_backup_records(
        self, instance_id: Optional[int] = None, batch_id: Optional[str] = None
    ) -> list[BackupRecord]:
        query = "SELECT * FROM backup_records WHERE 1=1"
        params: list[Any] = []
        if instance_id is not None:
            query += " AND instance_id = ?"
            params.append(instance_id)
        if batch_id is not None:
            query += " AND batch_id = ?"
            params.append(batch_id)
        query += " ORDER BY id DESC"
        with self.connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [
            BackupRecord(
                id=int(r["id"]),
                instance_id=int(r["instance_id"]),
                batch_id=str(r["batch_id"]),
                reason=str(r["reason"]),
                original_path=str(r["original_path"]),
                backup_path=str(r["backup_path"]),
                original_filename=str(r["original_filename"]),
                mod_id=str(r["mod_id"]),
                mod_name=str(r["mod_name"]),
                mod_version=str(r["mod_version"]),
                sha512=str(r["sha512"]),
                restored=bool(r["restored"]),
                created_at=str(r["created_at"]),
            )
            for r in rows
        ]

    def mark_backup_restored(self, record_id: int) -> None:
        with self.connection() as conn:
            conn.execute("UPDATE backup_records SET restored = 1 WHERE id = ?", (record_id,))

    # --- Diagnostic reports ---

    def save_diagnostic_report(
        self,
        instance_id: int,
        user_description: str,
        log_sources: list[str],
        confirmed_findings: list[dict[str, Any]],
        suspected_findings: list[dict[str, Any]],
        manual_guide: list[str],
        ai_response: Optional[dict[str, Any]] = None,
    ) -> int:
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO diagnostic_reports (
                    instance_id, user_description, log_sources_json,
                    confirmed_findings_json, suspected_findings_json,
                    manual_guide_json, ai_response_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    instance_id,
                    user_description,
                    json.dumps(log_sources),
                    json.dumps(confirmed_findings),
                    json.dumps(suspected_findings),
                    json.dumps(manual_guide),
                    json.dumps(ai_response) if ai_response is not None else None,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def get_diagnostic_reports(self, instance_id: int, limit: int = 20) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM diagnostic_reports WHERE instance_id = ? ORDER BY id DESC LIMIT ?",
                (instance_id, limit),
            ).fetchall()
            return [dict(r) for r in rows]

    # --- Repair history ---

    def add_repair_record(
        self,
        instance_id: int,
        action_type: str,
        title: str,
        reason: str,
        affected_mods: list[str],
        affected_files: list[str],
        backup_batch_id: Optional[str],
        created_files: list[str],
        modified_files: list[tuple[str, str]],
        status: str = "applied",
    ) -> int:
        with self.connection() as conn:
            cur = conn.execute(
                """
                INSERT INTO repair_history (
                    instance_id, action_type, title, reason, affected_mods_json,
                    affected_files_json, backup_batch_id, created_files_json,
                    modified_files_json, status, rolled_back, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
                """,
                (
                    instance_id,
                    action_type,
                    title,
                    reason,
                    json.dumps(affected_mods),
                    json.dumps(affected_files),
                    backup_batch_id,
                    json.dumps(created_files),
                    json.dumps(modified_files),
                    status,
                    utc_now_iso(),
                ),
            )
            return int(cur.lastrowid)

    def get_repair_record(self, repair_id: int) -> Optional[dict[str, Any]]:
        with self.connection() as conn:
            row = conn.execute("SELECT * FROM repair_history WHERE id = ?", (repair_id,)).fetchone()
            if row is None:
                return None
            item = dict(row)
            item["affected_mods"] = json.loads(item.pop("affected_mods_json") or "[]")
            item["affected_files"] = json.loads(item.pop("affected_files_json") or "[]")
            item["created_files"] = json.loads(item.pop("created_files_json") or "[]")
            item["modified_files"] = json.loads(item.pop("modified_files_json") or "[]")
            return item

    def list_repair_history(self, instance_id: int, limit: int = 50) -> list[dict[str, Any]]:
        with self.connection() as conn:
            rows = conn.execute(
                "SELECT * FROM repair_history WHERE instance_id = ? ORDER BY id DESC LIMIT ?",
                (instance_id, limit),
            ).fetchall()
            out: list[dict[str, Any]] = []
            for row in rows:
                item = dict(row)
                item["affected_mods"] = json.loads(item.pop("affected_mods_json") or "[]")
                item["affected_files"] = json.loads(item.pop("affected_files_json") or "[]")
                item["created_files"] = json.loads(item.pop("created_files_json") or "[]")
                item["modified_files"] = json.loads(item.pop("modified_files_json") or "[]")
                out.append(item)
            return out

    def mark_repair_rolled_back(self, repair_id: int) -> None:
        with self.connection() as conn:
            conn.execute(
                "UPDATE repair_history SET rolled_back = 1, status = 'rolled_back' WHERE id = ?",
                (repair_id,),
            )
