"""Backup, quarantine, restore-point management, and safety boundary enforcement."""

from __future__ import annotations

import json
import logging
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

import psutil

from core.metadata_parser import compute_file_hashes
from core.paths import get_default_backup_dir, is_subpath
from database.database_manager import DatabaseManager
from database.models import BackupRecord, MinecraftInstance, ModMetadata

logger = logging.getLogger(__name__)


class SafetyBoundaryError(Exception):
    """Raised when a file operation attempts to access a path outside authorized directories."""


def detect_running_minecraft() -> list[str]:
    """Detect running Minecraft Java or Launcher processes without modifying anything.

    Returns a list of human-readable process descriptions (empty if none detected).
    """
    detected: list[str] = []
    for proc in psutil.process_iter(attrs=["pid", "name", "cmdline"]):
        try:
            name = (proc.info.get("name") or "").lower()
            cmdline = proc.info.get("cmdline") or []
            cmd_joined = " ".join(str(part) for part in cmdline).lower()

            if name in ("java.exe", "javaw.exe", "java", "javaw"):
                mc_markers = (
                    "net.minecraft",
                    "net.fabricmc",
                    "cpw.mods.bootstraplauncher",
                    "net.neoforged",
                    "org.quiltmc",
                    ".minecraft",
                    "--assetindex",
                    "--versiontype",
                )
                if any(marker in cmd_joined for marker in mc_markers):
                    detected.append(f"{proc.info['name']} (PID {proc.info['pid']})")
            elif name in ("minecraft.exe", "minecraftlauncher.exe"):
                detected.append(f"{proc.info['name']} (PID {proc.info['pid']})")
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return detected


def is_minecraft_running() -> bool:
    return bool(detect_running_minecraft())


class BackupManager:
    """Manages safe mod backups, quarantine copies, and restore points."""

    def __init__(
        self,
        db: DatabaseManager,
        backup_root: Optional[Path] = None,
    ) -> None:
        self.db = db
        self._explicit_backup_root = Path(backup_root) if backup_root is not None else None

    @property
    def backup_root(self) -> Path:
        if self._explicit_backup_root is not None:
            self._explicit_backup_root.mkdir(parents=True, exist_ok=True)
            return self._explicit_backup_root
        configured = self.db.get_setting("backup_dir")
        if configured:
            p = Path(configured).expanduser()
            p.mkdir(parents=True, exist_ok=True)
            return p
        return get_default_backup_dir()

    def set_backup_root(self, new_root: Path) -> None:
        resolved = Path(new_root).expanduser().resolve()
        resolved.mkdir(parents=True, exist_ok=True)
        self._explicit_backup_root = resolved
        self.db.set_setting("backup_dir", str(resolved))

    def new_batch_id(self, prefix: str = "backup") -> str:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        short_id = uuid.uuid4().hex[:8]
        return f"{stamp}_{prefix}_{short_id}"

    def assert_within_instance_mods(self, instance: MinecraftInstance, file_path: Path) -> Path:
        """Ensure a file operation targets strictly inside the selected instance's mods directory."""
        mods_dir = Path(instance.mods_dir)
        target = Path(file_path)
        if not is_subpath(target, mods_dir):
            raise SafetyBoundaryError(
                f"Refusing file operation outside instance mods folder: {target} (allowed root: {mods_dir})"
            )
        return target.resolve()

    def assert_within_backup_root(self, file_path: Path) -> Path:
        root = self.backup_root
        target = Path(file_path)
        if not is_subpath(target, root):
            raise SafetyBoundaryError(
                f"Refusing backup operation outside ModAnvil backup directory: {target}"
            )
        return target.resolve()

    def backup_file(
        self,
        instance: MinecraftInstance,
        file_path: Path,
        *,
        reason: str,
        batch_id: Optional[str] = None,
        mod: Optional[ModMetadata] = None,
        move_to_quarantine: bool = False,
    ) -> BackupRecord:
        """Back up (or quarantine-move) a single mod file inside the instance's mods folder."""
        if instance.id is None:
            raise ValueError("Instance must be persisted before creating backups.")

        safe_src = self.assert_within_instance_mods(instance, file_path)
        if not safe_src.is_file():
            raise FileNotFoundError(f"Cannot back up missing file: {safe_src}")

        bid = batch_id or self.new_batch_id(reason)
        batch_dir = self.backup_root / f"instance_{instance.id}" / bid
        batch_dir.mkdir(parents=True, exist_ok=True)

        # Ensure unique destination filename within batch dir
        dest_name = safe_src.name
        dest_path = batch_dir / dest_name
        counter = 1
        while dest_path.exists():
            dest_path = batch_dir / f"{safe_src.stem}_{counter}{safe_src.suffix}"
            counter += 1

        sha512 = mod.sha512 if (mod and mod.sha512) else compute_file_hashes(safe_src)[0]

        if move_to_quarantine:
            shutil.move(str(safe_src), str(dest_path))
        else:
            shutil.copy2(str(safe_src), str(dest_path))

        record = BackupRecord(
            instance_id=instance.id,
            batch_id=bid,
            reason=reason,
            original_path=str(safe_src),
            backup_path=str(dest_path),
            original_filename=mod.original_filename if mod else safe_src.name,
            mod_id=mod.mod_id if mod else "",
            mod_name=mod.name if mod else safe_src.name,
            mod_version=mod.version if mod else "",
            sha512=sha512,
        )
        saved = self.db.add_backup_record(record)

        # Update human-readable manifest alongside backup files
        manifest_path = batch_dir / "manifest.json"
        manifest: list[dict[str, str]] = []
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                manifest = []
        manifest.append(
            {
                "record_id": str(saved.id),
                "reason": reason,
                "mod_id": saved.mod_id,
                "mod_name": saved.mod_name,
                "mod_version": saved.mod_version,
                "original_path": saved.original_path,
                "backup_path": saved.backup_path,
                "sha512": saved.sha512,
                "created_at": saved.created_at,
            }
        )
        manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")
        return saved

    def restore_record(
        self,
        instance: MinecraftInstance,
        record: BackupRecord,
        *,
        overwrite: bool = True,
    ) -> Path:
        """Restore a single backed-up file back to its original location in the instance mods folder."""
        backup_file = self.assert_within_backup_root(Path(record.backup_path))
        if not backup_file.is_file():
            raise FileNotFoundError(f"Backup archive file is missing on disk: {backup_file}")

        target_path = Path(record.original_path)
        # Validate destination is strictly inside the instance mods directory
        mods_dir = Path(instance.mods_dir)
        mods_dir.mkdir(parents=True, exist_ok=True)
        if not is_subpath(target_path, mods_dir):
            raise SafetyBoundaryError(
                f"Backup original_path '{target_path}' is outside instance mods directory '{mods_dir}'."
            )

        if target_path.exists() and not overwrite:
            raise FileExistsError(f"Target file already exists: {target_path}")

        shutil.copy2(str(backup_file), str(target_path))
        if record.id is not None:
            self.db.mark_backup_restored(record.id)
        return target_path

    def restore_batch(
        self,
        instance: MinecraftInstance,
        batch_id: str,
        *,
        remove_created_files: Optional[list[str]] = None,
    ) -> list[Path]:
        """Restore every file in a backup batch (and optionally remove files created during a failed op)."""
        # Remove newly placed files from failed/rolled-back operation first (strictly inside mods/)
        for created in remove_created_files or []:
            cpath = Path(created)
            if cpath.exists() and is_subpath(cpath, Path(instance.mods_dir)):
                cpath.unlink()

        records = self.db.list_backup_records(instance_id=instance.id, batch_id=batch_id)
        restored_paths: list[Path] = []
        for rec in reversed(records):
            restored_paths.append(self.restore_record(instance, rec, overwrite=True))
        return restored_paths

    def list_restore_points(self, instance_id: int) -> list[BackupRecord]:
        """Return all backup records for an instance, newest first."""
        return self.db.list_backup_records(instance_id=instance_id)
