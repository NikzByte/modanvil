"""Automated tests for CleanupManager: unused detection, shared dep protection, keyword safety, and pin protection."""

from __future__ import annotations

from pathlib import Path

from core.backup_manager import BackupManager
from core.cleanup_manager import CleanupManager
from core.dependency_resolver import DependencyResolver
from core.mod_manager import ModManager
from core.mod_scanner import ModScanner
from database.database_manager import DatabaseManager
from database.models import DependencyKind, MinecraftInstance, RepoDependency
from tests.conftest import make_fabric_jar
from tests.test_dependency_resolver import FakeRepository


def test_unused_dependency_detection_and_shared_dependency_protection(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    repo = FakeRepository(tmp_path)
    # Shared library required by BOTH Mod A and Mod B
    repo.register("p_shared", "shared-api", "Shared API", "vsh1", "1.0.0")
    # Exclusive library chain required ONLY by Mod A: Mod A -> MidLib -> DeepLib
    repo.register("p_deep", "deep-core", "Deep Core", "vdp1", "1.0.0")
    repo.register(
        "p_mid",
        "mid-lib",
        "Mid Lib",
        "vmd1",
        "1.0.0",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_deep")],
        jar_depends={"deep_core": "*"},
    )
    p_a, v_a = repo.register(
        "p_a",
        "mod-a",
        "Mod A",
        "va1",
        "1.0.0",
        dependencies=[
            RepoDependency(DependencyKind.REQUIRED, project_id="p_shared"),
            RepoDependency(DependencyKind.REQUIRED, project_id="p_mid"),
        ],
        jar_depends={"shared_api": "*", "mid_lib": "*"},
    )
    p_b, v_b = repo.register(
        "p_b",
        "mod-b",
        "Mod B",
        "vb1",
        "1.0.0",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_shared")],
        jar_depends={"shared_api": "*"},
    )

    backup = BackupManager(temp_db, backup_root=tmp_path / "backups")
    scanner = ModScanner(temp_db)
    mod_mgr = ModManager(temp_db, backup)
    resolver = DependencyResolver(temp_db, repo, backup, scanner, staging_root=tmp_path / "staging")
    cleanup = CleanupManager(temp_db, backup, mod_mgr, scanner)

    # Preexisting unknown mod whose filename contains "library", "core", AND "api" -> MUST NEVER be flagged!
    make_fabric_jar(
        Path(fabric_instance.mods_dir) / "mysterious-core-api-library.jar",
        mod_id="mysterious_core_api_library",
        version="1.0.0",
    )

    # Install Mod A and Mod B via DependencyResolver
    plan_a = resolver.build_install_plan(fabric_instance, p_a, v_a)
    resolver.execute_install_plan(fabric_instance, plan_a)
    plan_b = resolver.build_install_plan(fabric_instance, p_b, v_b)
    resolver.execute_install_plan(fabric_instance, plan_b)

    # Nothing should be unused while both Mod A and Mod B are installed
    assert cleanup.find_unused_dependencies(fabric_instance) == []

    # Now remove Mod A
    mods_by_id = {m.mod_id: m for m in temp_db.list_mods(fabric_instance.id)}
    mod_mgr.remove_mod(fabric_instance, mods_by_id["mod_a"])

    # Unused candidates must contain BOTH mid_lib AND deep_core (transitive),
    # while protecting shared_api (still required by Mod B), mod_b (explicit), and mysterious_core_api_library (unknown)!
    candidates = cleanup.find_unused_dependencies(fabric_instance)
    cand_ids = {c.mod.mod_id for c in candidates}
    assert cand_ids == {"mid_lib", "deep_core"}
    assert "shared_api" not in cand_ids
    assert "mysterious_core_api_library" not in cand_ids
    assert "mod_b" not in cand_ids

    # Pinning mid_lib protects BOTH mid_lib AND its required child deep_core!
    mid_cand = next(c for c in candidates if c.mod.mod_id == "mid_lib")
    cleanup.protect_mod(mid_cand.mod, True)
    assert cleanup.find_unused_dependencies(fabric_instance) == []

    # Unpin mid_lib and quarantine unused dependencies reversibly
    cleanup.protect_mod(mid_cand.mod, False)
    final_cands = cleanup.find_unused_dependencies(fabric_instance)
    assert {c.mod.mod_id for c in final_cands} == {"mid_lib", "deep_core"}

    batch_id, backups = cleanup.quarantine_unused_dependencies(fabric_instance, final_cands)
    assert len(backups) == 2
    assert not (Path(fabric_instance.mods_dir) / "mid-lib-1.0.0.jar").exists()
    assert not (Path(fabric_instance.mods_dir) / "deep-core-1.0.0.jar").exists()
    assert (Path(fabric_instance.mods_dir) / "shared-api-1.0.0.jar").is_file()

    # Restoring cleanup batch puts files back!
    backup.restore_batch(fabric_instance, batch_id)
    assert (Path(fabric_instance.mods_dir) / "mid-lib-1.0.0.jar").is_file()
    assert (Path(fabric_instance.mods_dir) / "deep-core-1.0.0.jar").is_file()
