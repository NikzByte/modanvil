"""Automated tests for RepairManager: safe predefined repairs, rejection of arbitrary actions, and rollback."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from core.backup_manager import BackupManager
from core.dependency_resolver import DependencyResolver
from core.mod_manager import ModManager
from core.mod_scanner import ModScanner
from core.repair_manager import RepairError, RepairManager
from core.update_manager import UpdateManager
from database.database_manager import DatabaseManager
from database.models import MinecraftInstance, RepairAction
from tests.conftest import make_fabric_jar
from tests.test_dependency_resolver import FakeRepository


def _build_repair_mgr(tmp_path: Path, db: DatabaseManager, repo: FakeRepository) -> RepairManager:
    backup = BackupManager(db, backup_root=tmp_path / "backups")
    scanner = ModScanner(db)
    mod_mgr = ModManager(db, backup)
    resolver = DependencyResolver(db, repo, backup, scanner, staging_root=tmp_path / "staging")
    updater = UpdateManager(db, repo, backup, scanner, staging_root=tmp_path / "staging")
    return RepairManager(db, backup, mod_mgr, scanner, repo, resolver, updater)


def test_disable_quarantine_and_rollback_repairs(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    repo = FakeRepository(tmp_path)
    repair_mgr = _build_repair_mgr(tmp_path, temp_db, repo)
    mods_dir = Path(fabric_instance.mods_dir)

    # Rejects arbitrary non-predefined actions
    with pytest.raises(RepairError):
        repair_mgr.apply_repair(
            fabric_instance,
            RepairAction(action_type="run_shell_command", title="Bad", reason="Never allowed"),
        )

    # 1. Disable mod repair + rollback
    jar = make_fabric_jar(mods_dir / "glitchy.jar", mod_id="glitchy", version="1.0.0")
    res_dis = repair_mgr.apply_repair(
        fabric_instance,
        RepairAction(
            action_type="disable_mod",
            title="Disable glitchy",
            reason="Suspected mixin crash",
            affected_mods=["glitchy"],
            affected_files=[str(jar)],
            parameters={"mod_id": "glitchy", "file_path": str(jar)},
        ),
    )
    assert res_dis.success
    assert not jar.exists()
    assert (mods_dir / "glitchy.jar.disabled").is_file()

    repair_mgr.rollback_repair(fabric_instance, res_dis.repair_record_id)
    assert jar.is_file()
    assert not (mods_dir / "glitchy.jar.disabled").exists()

    # 2. Quarantine duplicate mod (keeps newer v2.0.0, quarantines v1.0.0) + rollback
    dup1 = make_fabric_jar(mods_dir / "dup-1.0.jar", mod_id="dupmod", version="1.0.0")
    dup2 = make_fabric_jar(mods_dir / "dup-2.0.jar", mod_id="dupmod", version="2.0.0")
    res_dup = repair_mgr.apply_repair(
        fabric_instance,
        RepairAction(
            action_type="quarantine_duplicate_mod",
            title="Quarantine duplicate dupmod",
            reason="Duplicate mod ID",
            affected_mods=["dupmod"],
            affected_files=[str(dup1), str(dup2)],
            parameters={"mod_id": "dupmod", "files": [str(dup1), str(dup2)]},
        ),
    )
    assert res_dup.success
    assert dup2.is_file()
    assert not dup1.exists()

    repair_mgr.rollback_repair(fabric_instance, res_dup.repair_record_id)
    assert dup1.is_file()
    assert dup2.is_file()


def test_install_missing_dep_replace_incompatible_and_restore_previous(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    repo = FakeRepository(tmp_path)
    repo.register("p_fapi", "fabric-api", "Fabric API", "vfapi1", "0.92.2")
    repo.register("p_cool", "coolmod", "Cool Mod", "vcool_good", "1.5.0", mc_versions=["1.20.1"])

    repair_mgr = _build_repair_mgr(tmp_path, temp_db, repo)
    mods_dir = Path(fabric_instance.mods_dir)

    # 1. Install missing dependency + rollback
    res_dep = repair_mgr.apply_repair(
        fabric_instance,
        RepairAction(
            action_type="install_missing_dependency",
            title="Install Fabric API",
            reason="Required by installed mod",
            affected_mods=["fabric-api"],
            parameters={"dependency_query": "fabric-api"},
        ),
    )
    assert res_dep.success
    assert (mods_dir / "fabric-api-0.92.2.jar").is_file()
    repair_mgr.rollback_repair(fabric_instance, res_dep.repair_record_id)
    assert not (mods_dir / "fabric-api-0.92.2.jar").exists()

    # 2. Replace incompatible version + restore_previous_version
    bad_jar = make_fabric_jar(mods_dir / "coolmod-old.jar", mod_id="coolmod", version="0.9.0", mc_version="1.19.4")
    res_rep = repair_mgr.apply_repair(
        fabric_instance,
        RepairAction(
            action_type="replace_incompatible_version",
            title="Replace Cool Mod",
            reason="Incompatible MC version",
            affected_mods=["coolmod"],
            affected_files=[str(bad_jar)],
            parameters={"mod_id": "coolmod", "file_path": str(bad_jar)},
        ),
    )
    assert res_rep.success
    assert not bad_jar.exists()
    assert (mods_dir / "coolmod-1.5.0.jar").is_file()

    # Restore previous version from backup
    res_restore = repair_mgr.apply_repair(
        fabric_instance,
        RepairAction(
            action_type="restore_previous_version",
            title="Restore Cool Mod",
            reason="User wants older build back",
            affected_mods=["coolmod"],
            parameters={"mod_id": "coolmod"},
        ),
    )
    assert res_restore.success
    assert bad_jar.is_file()
