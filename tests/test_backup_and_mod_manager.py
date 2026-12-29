"""Automated tests for BackupManager safety boundaries and ModManager lifecycle."""

from __future__ import annotations

from pathlib import Path

import pytest

from core.backup_manager import BackupManager, SafetyBoundaryError
from core.mod_manager import ModManager, ModManagerError
from core.mod_scanner import ModScanner
from database.database_manager import DatabaseManager
from database.models import InstallOrigin, MinecraftInstance
from tests.conftest import make_fabric_jar


def test_backup_creation_quarantine_and_restore(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    mods_dir = Path(fabric_instance.mods_dir)
    jar = make_fabric_jar(mods_dir / "sodium.jar", mod_id="sodium", version="0.5.8")
    backup_mgr = BackupManager(temp_db, backup_root=tmp_path / "backups")

    # Quarantine-move removes original and creates backup record
    rec = backup_mgr.backup_file(
        fabric_instance, jar, reason="quarantine", move_to_quarantine=True
    )
    assert not jar.exists()
    assert Path(rec.backup_path).is_file()
    assert len(backup_mgr.list_restore_points(fabric_instance.id)) == 1

    # Restoring puts exact file back in mods/
    restored = backup_mgr.restore_record(fabric_instance, rec)
    assert restored == jar.resolve()
    assert jar.is_file()


def test_safety_boundary_blocks_world_saves_and_external_paths(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    saves_dir = Path(fabric_instance.root_dir) / "saves" / "MyWorld"
    saves_dir.mkdir(parents=True)
    level_dat = saves_dir / "level.dat"
    level_dat.write_bytes(b"important world data")

    backup_mgr = BackupManager(temp_db, backup_root=tmp_path / "backups")
    with pytest.raises(SafetyBoundaryError):
        backup_mgr.backup_file(fabric_instance, level_dat, reason="pre_remove")
    assert level_dat.is_file()


def test_mod_manager_enable_disable_remove_and_local_install(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    backup_mgr = BackupManager(temp_db, backup_root=tmp_path / "backups")
    mod_mgr = ModManager(temp_db, backup_mgr)
    scanner = ModScanner(temp_db)

    # Install a valid local JAR
    external_jar = make_fabric_jar(tmp_path / "downloads" / "lithium.jar", mod_id="lithium", version="0.11.2")
    installed, prev_backup = mod_mgr.install_local_jar(fabric_instance, external_jar)
    assert prev_backup is None
    assert installed.mod_id == "lithium"
    assert (Path(fabric_instance.mods_dir) / "lithium.jar").is_file()

    # Refuses corrupted local JAR
    corrupt_jar = tmp_path / "downloads" / "corrupt.jar"
    corrupt_jar.write_bytes(b"not a jar")
    with pytest.raises(ModManagerError):
        mod_mgr.install_local_jar(fabric_instance, corrupt_jar)

    # Scan and verify origin is user_explicit
    scan = scanner.scan_instance(fabric_instance)
    lithium = scan.mods[0]
    assert lithium.install_origin == InstallOrigin.USER_EXPLICIT
    assert lithium.enabled is True

    # Disable reversibly
    disabled_path = mod_mgr.disable_mod(fabric_instance, lithium)
    assert disabled_path.name == "lithium.jar.disabled"
    scan2 = scanner.scan_instance(fabric_instance)
    assert scan2.mods[0].enabled is False
    assert scan2.mods[0].original_filename == "lithium.jar"

    # Re-enable reversibly
    enabled_path = mod_mgr.enable_mod(fabric_instance, scan2.mods[0])
    assert enabled_path.name == "lithium.jar"
    scan3 = scanner.scan_instance(fabric_instance)
    assert scan3.mods[0].enabled is True

    # Remove creates backup and moves file out
    backup_rec = mod_mgr.remove_mod(fabric_instance, scan3.mods[0])
    assert not enabled_path.exists()
    assert Path(backup_rec.backup_path).is_file()

    # Restore from backup recovers file
    backup_mgr.restore_record(fabric_instance, backup_rec)
    assert enabled_path.is_file()
