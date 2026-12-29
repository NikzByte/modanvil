"""Automated tests for UpdateManager: compatible selection, incompatible skip, bulk update, and rollback."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from core.backup_manager import BackupManager
from core.mod_scanner import ModScanner
from core.update_manager import UpdateError, UpdateManager
from database.database_manager import DatabaseManager
from database.models import MinecraftInstance
from tests.test_dependency_resolver import FakeRepository


def test_update_manager_detects_compatible_and_skips_incompatible(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    repo = FakeRepository(tmp_path)
    # Sodium: 0.5.7 -> 0.5.8 (compatible with MC 1.20.1 Fabric)
    repo.register("p_sod", "sodium", "Sodium", "vsod1", "0.5.7", mc_versions=["1.20.1"], loaders=["fabric"])
    repo.register("p_sod", "sodium", "Sodium", "vsod2", "0.5.8", mc_versions=["1.20.1"], loaders=["fabric"])

    # FutureMod: 1.0.0 installed, newer 2.0.0 only for MC 1.21.1 -> must NOT upgrade to 2.0.0!
    repo.register("p_fut", "futuremod", "Future Mod", "vfut1", "1.0.0", mc_versions=["1.20.1"], loaders=["fabric"])
    repo.register("p_fut", "futuremod", "Future Mod", "vfut2", "2.0.0", mc_versions=["1.21.1"], loaders=["fabric"])

    mods_dir = Path(fabric_instance.mods_dir)
    shutil.copy2(repo.file_paths["sodium-0.5.7.jar"], mods_dir / "sodium-0.5.7.jar")
    shutil.copy2(repo.file_paths["futuremod-1.0.0.jar"], mods_dir / "futuremod-1.0.0.jar")

    backup_mgr = BackupManager(temp_db, backup_root=tmp_path / "backups")
    scanner = ModScanner(temp_db)
    updater = UpdateManager(temp_db, repo, backup_mgr, scanner, staging_root=tmp_path / "staging")

    candidates = {c.mod.mod_id: c for c in updater.check_updates(fabric_instance)}
    assert candidates["sodium"].status == "update_available"
    assert candidates["sodium"].available_version == "0.5.8"
    # FutureMod's latest batch update returns 2.0.0 (MC 1.21.1) which must be rejected as incompatible!
    assert candidates["futuremod"].status in ("incompatible", "up_to_date")
    assert candidates["futuremod"].status != "update_available"

    # Apply compatible update for Sodium
    batch_id, created, count = updater.apply_updates(fabric_instance, [candidates["sodium"]])
    assert count == 1
    assert not (mods_dir / "sodium-0.5.7.jar").exists()
    assert (mods_dir / "sodium-0.5.8.jar").is_file()

    # Rollback restores 0.5.7 and deletes 0.5.8
    updater.rollback_update_batch(fabric_instance, batch_id, created)
    assert (mods_dir / "sodium-0.5.7.jar").is_file()
    assert not (mods_dir / "sodium-0.5.8.jar").exists()


def test_update_manager_rolls_back_on_download_failure(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    repo = FakeRepository(tmp_path)
    repo.register("p_a", "moda", "Mod A", "va1", "1.0.0")
    repo.register("p_a", "moda", "Mod A", "va2", "1.1.0")
    repo.register("p_b", "modb", "Mod B", "vb1", "1.0.0")
    repo.register("p_b", "modb", "Mod B", "vb2", "1.1.0")
    repo.fail_download_filenames.add("modb-1.1.0.jar")

    mods_dir = Path(fabric_instance.mods_dir)
    shutil.copy2(repo.file_paths["moda-1.0.0.jar"], mods_dir / "moda-1.0.0.jar")
    shutil.copy2(repo.file_paths["modb-1.0.0.jar"], mods_dir / "modb-1.0.0.jar")

    backup_mgr = BackupManager(temp_db, backup_root=tmp_path / "backups")
    updater = UpdateManager(temp_db, repo, backup_mgr, ModScanner(temp_db), staging_root=tmp_path / "staging")
    cands = [c for c in updater.check_updates(fabric_instance) if c.status == "update_available"]
    assert len(cands) == 2

    with pytest.raises(UpdateError):
        updater.apply_updates(fabric_instance, cands)

    # Both original versions must remain completely intact!
    assert (mods_dir / "moda-1.0.0.jar").is_file()
    assert (mods_dir / "modb-1.0.0.jar").is_file()
    assert not (mods_dir / "moda-1.1.0.jar").exists()
