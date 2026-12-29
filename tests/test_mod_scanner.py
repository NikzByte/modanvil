"""Automated tests for ModScanner issue detection and InstanceManager."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from core.instance_manager import DefaultMinecraftDetector, InstanceManager
from core.mod_scanner import ModScanner
from database.database_manager import DatabaseManager
from database.models import MinecraftInstance, ModLoader
from tests.conftest import make_fabric_jar, make_forge_jar


def test_scanner_detects_all_issue_types(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    mods_dir = Path(fabric_instance.mods_dir)

    # 1. Valid mod requiring fabric-api >= 0.92.0 and breaking badmod
    make_fabric_jar(
        mods_dir / "sodium.jar",
        mod_id="sodium",
        version="0.5.8",
        mc_version="1.20.1",
        depends={"fabric-api": ">=0.92.0", "missing_lib": ">=1.0.0"},
        breaks={"badmod": "*"},
    )
    # 2. Outdated fabric-api (fails >=0.92.0)
    make_fabric_jar(
        mods_dir / "fabric-api-old.jar",
        mod_id="fabric-api",
        version="0.88.0",
        mc_version="1.20.1",
    )
    # 3. Explicitly incompatible mod
    make_fabric_jar(
        mods_dir / "badmod.jar",
        mod_id="badmod",
        version="1.0.0",
        mc_version="1.20.1",
    )
    # 4. Duplicate JAR (exact byte copy of badmod)
    shutil.copy2(mods_dir / "badmod.jar", mods_dir / "badmod-copy.jar")

    # 5. Duplicate mod ID with different version
    make_fabric_jar(
        mods_dir / "dupmod-v1.jar",
        mod_id="dupmod",
        version="1.0.0",
        mc_version="1.20.1",
    )
    make_fabric_jar(
        mods_dir / "dupmod-v2.jar",
        mod_id="dupmod",
        version="2.0.0",
        mc_version="1.20.1",
    )

    # 6. Wrong loader (Forge mod inside Fabric instance)
    make_forge_jar(
        mods_dir / "forge-only.jar",
        mod_id="forgeonly",
        version="1.0.0",
        mc_range="[1.20.1,1.21)",
    )

    # 7. Wrong Minecraft version
    make_fabric_jar(
        mods_dir / "mc121-mod.jar",
        mod_id="futuremod",
        version="1.0.0",
        mc_version=">=1.21.0",
    )

    # 8. Corrupted JAR
    (mods_dir / "corrupt.jar").write_bytes(b"corrupted data")

    scanner = ModScanner(db=temp_db)
    result = scanner.scan_instance(fabric_instance)

    codes = {issue.code for issue in result.issues}
    assert "corrupted_jar" in codes
    assert "duplicate_jar" in codes
    assert "duplicate_mod_id" in codes
    assert "wrong_loader" in codes
    assert "incompatible_mc_version" in codes
    assert "missing_dependency" in codes
    assert "incompatible_dependency_version" in codes
    assert "mod_incompatibility" in codes
    assert result.corrupted_count == 1
    assert len(temp_db.list_mods(fabric_instance.id)) == 9


def test_default_minecraft_detector_reads_profiles_and_versions(
    tmp_path: Path, temp_db: DatabaseManager
) -> None:
    mc_dir = tmp_path / ".minecraft"
    versions = mc_dir / "versions" / "fabric-loader-0.15.11-1.20.1"
    versions.mkdir(parents=True)
    custom_dir = tmp_path / "custom_profile"
    (custom_dir / "mods").mkdir(parents=True)

    (versions / "fabric-loader-0.15.11-1.20.1.json").write_text(
        json.dumps(
            {
                "id": "fabric-loader-0.15.11-1.20.1",
                "inheritsFrom": "1.20.1",
                "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
                "javaVersion": {"majorVersion": 17},
                "libraries": [{"name": "net.fabricmc:fabric-loader:0.15.11"}],
            }
        ),
        encoding="utf-8",
    )
    (mc_dir / "launcher_profiles.json").write_text(
        json.dumps(
            {
                "profiles": {
                    "fab1": {
                        "name": "Fabric 1.20.1",
                        "lastVersionId": "fabric-loader-0.15.11-1.20.1",
                        "gameDir": str(custom_dir),
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    mgr = InstanceManager(temp_db, detectors=[DefaultMinecraftDetector(mc_dir)])
    instances = mgr.auto_detect_instances()

    assert len(instances) == 1
    inst = instances[0]
    assert inst.name == "Fabric 1.20.1"
    assert inst.mc_version == "1.20.1"
    assert inst.loader == ModLoader.FABRIC
    assert inst.loader_version == "0.15.11"
    assert inst.java_version == "Java 17"
    assert Path(inst.mods_dir) == custom_dir / "mods"
