"""High-level mod management operations (enable, disable, remove, local JAR install, protect)."""

from __future__ import annotations

import logging
import shutil
from pathlib import Path
from typing import Optional

from core.backup_manager import BackupManager
from core.metadata_parser import MetadataParser
from database.database_manager import DatabaseManager
from database.models import (
    BackupRecord,
    InstallOrigin,
    MinecraftInstance,
    ModMetadata,
)

logger = logging.getLogger(__name__)


class ModManagerError(Exception):
    """Raised when a mod management operation fails validation or execution."""


class ModManager:
    """Performs safe, reversible mod operations scoped to a Minecraft instance."""

    def __init__(
        self,
        db: DatabaseManager,
        backup_manager: BackupManager,
        parser: Optional[MetadataParser] = None,
    ) -> None:
        self.db = db
        self.backup_manager = backup_manager
        self.parser = parser or MetadataParser()

    def enable_mod(self, instance: MinecraftInstance, mod: ModMetadata) -> Path:
        """Re-enable a disabled mod by removing the '.disabled' suffix."""
        src = self.backup_manager.assert_within_instance_mods(instance, Path(mod.file_path))
        if not src.is_file():
            raise ModManagerError(f"Mod file not found: {src}")
        if not src.name.lower().endswith(".disabled"):
            return src

        dest = src.with_name(src.name[: -len(".disabled")])
        if dest.exists():
            raise ModManagerError(
                f"Cannot enable '{src.name}': an enabled file '{dest.name}' already exists."
            )
        src.rename(dest)
        if instance.id is not None:
            self.db.record_installation_event(
                instance_id=instance.id,
                action="enable",
                mod_id=mod.mod_id,
                mod_name=mod.name,
                mod_version=mod.version,
                filename=dest.name,
                sha512=mod.sha512,
                project_id=mod.project_id,
                version_id=mod.version_id,
                install_origin=mod.install_origin,
            )
        return dest

    def disable_mod(self, instance: MinecraftInstance, mod: ModMetadata) -> Path:
        """Disable a mod reversibly by appending '.disabled' to its filename."""
        src = self.backup_manager.assert_within_instance_mods(instance, Path(mod.file_path))
        if not src.is_file():
            raise ModManagerError(f"Mod file not found: {src}")
        if src.name.lower().endswith(".disabled"):
            return src

        dest = src.with_name(src.name + ".disabled")
        if dest.exists():
            raise ModManagerError(
                f"Cannot disable '{src.name}': '{dest.name}' already exists."
            )
        src.rename(dest)
        if instance.id is not None:
            self.db.record_installation_event(
                instance_id=instance.id,
                action="disable",
                mod_id=mod.mod_id,
                mod_name=mod.name,
                mod_version=mod.version,
                filename=dest.name,
                sha512=mod.sha512,
                project_id=mod.project_id,
                version_id=mod.version_id,
                install_origin=mod.install_origin,
            )
        return dest

    def toggle_mod_enabled(self, instance: MinecraftInstance, mod: ModMetadata) -> Path:
        if mod.enabled:
            return self.disable_mod(instance, mod)
        return self.enable_mod(instance, mod)

    def remove_mod(
        self,
        instance: MinecraftInstance,
        mod: ModMetadata,
        *,
        reason: str = "pre_remove",
        batch_id: Optional[str] = None,
    ) -> BackupRecord:
        """Safely remove a mod by moving it to ModAnvil's quarantine/backup storage."""
        src = self.backup_manager.assert_within_instance_mods(instance, Path(mod.file_path))
        if not src.is_file():
            raise ModManagerError(f"Mod file not found: {src}")

        backup_rec = self.backup_manager.backup_file(
            instance,
            src,
            reason=reason,
            batch_id=batch_id,
            mod=mod,
            move_to_quarantine=True,
        )
        if instance.id is not None:
            self.db.record_installation_event(
                instance_id=instance.id,
                action="remove",
                mod_id=mod.mod_id,
                mod_name=mod.name,
                mod_version=mod.version,
                filename=mod.original_filename,
                sha512=mod.sha512,
                project_id=mod.project_id,
                version_id=mod.version_id,
                install_origin=mod.install_origin,
                details={"backup_batch_id": backup_rec.batch_id, "reason": reason},
            )
        return backup_rec

    def install_local_jar(
        self,
        instance: MinecraftInstance,
        jar_path: Path,
        *,
        allow_overwrite: bool = True,
    ) -> tuple[ModMetadata, Optional[BackupRecord]]:
        """Validate and install a local .jar file into the selected instance's mods directory."""
        source = Path(jar_path).expanduser().resolve()
        if not source.is_file():
            raise ModManagerError(f"Selected JAR file does not exist: {source}")
        if source.suffix.lower() != ".jar":
            raise ModManagerError("Only .jar mod files can be installed.")

        parsed = self.parser.parse_jar(source)
        if parsed.is_corrupted:
            raise ModManagerError(
                f"Refusing to install corrupted JAR '{source.name}': {parsed.parse_error}"
            )

        mods_dir = Path(instance.mods_dir)
        mods_dir.mkdir(parents=True, exist_ok=True)
        dest = mods_dir / source.name
        self.backup_manager.assert_within_instance_mods(instance, dest)

        backup_rec: Optional[BackupRecord] = None
        if dest.exists():
            if not allow_overwrite:
                raise ModManagerError(f"A file named '{dest.name}' already exists in mods/.")
            if dest.resolve() == source:
                raise ModManagerError("Selected JAR is already inside this instance's mods folder.")
            backup_rec = self.backup_manager.backup_file(
                instance, dest, reason="pre_install_replace"
            )

        shutil.copy2(str(source), str(dest))
        installed_meta = self.parser.parse_jar(dest)
        installed_meta.install_origin = InstallOrigin.USER_EXPLICIT
        installed_meta.instance_id = instance.id

        if instance.id is not None:
            existing_mods = [
                m for m in self.db.list_mods(instance.id) if m.file_path != str(dest)
            ]
            self.db.sync_scanned_mods(instance.id, existing_mods + [installed_meta])
            self.db.update_mod_provenance(
                instance.id,
                str(dest),
                install_origin=InstallOrigin.USER_EXPLICIT,
                source_repository="local",
            )
            self.db.record_installation_event(
                instance_id=instance.id,
                action="install_local",
                mod_id=installed_meta.mod_id,
                mod_name=installed_meta.name,
                mod_version=installed_meta.version,
                filename=dest.name,
                sha512=installed_meta.sha512,
                install_origin=InstallOrigin.USER_EXPLICIT,
            )

        return installed_meta, backup_rec

    def set_mod_protected(self, mod: ModMetadata, protected: bool) -> None:
        if mod.db_id is None:
            raise ModManagerError("Mod must be scanned into the database before changing protection.")
        self.db.set_mod_protected(mod.db_id, protected)
        mod.is_protected = protected
