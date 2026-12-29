"""Tests for multi-drive and multi-launcher Minecraft instance auto-detection."""

from __future__ import annotations

import json
from pathlib import Path

from core.instance_manager import (
    ATLauncherDetector,
    CurseForgeDetector,
    DefaultMinecraftDetector,
    InstanceManager,
    ModrinthAppDetector,
    MultiDriveMinecraftScanner,
    PrismMultiMCDetector,
)
from database.database_manager import DatabaseManager
from database.models import ModLoader


def test_multi_drive_scanner_finds_minecraft_on_secondary_drives(tmp_path: Path) -> None:
    drive_c = tmp_path / "DriveC"
    drive_d = tmp_path / "DriveD"
    drive_e = tmp_path / "DriveE"

    # 1. Custom .minecraft on D:\Games\.minecraft with Fabric version in versions/
    d_mc = drive_d / "Games" / ".minecraft"
    (d_mc / "mods").mkdir(parents=True)
    ver_dir = d_mc / "versions" / "fabric-loader-0.16.5-1.21.1"
    ver_dir.mkdir(parents=True)
    (ver_dir / "fabric-loader-0.16.5-1.21.1.json").write_text(
        json.dumps(
            {
                "id": "fabric-loader-0.16.5-1.21.1",
                "inheritsFrom": "1.21.1",
                "mainClass": "net.fabricmc.loader.impl.launch.knot.KnotClient",
                "libraries": [{"name": "net.fabricmc:fabric-loader:0.16.5"}],
            }
        ),
        encoding="utf-8",
    )

    # 2. CurseForge instance on E:\CurseForge\Instances\BetterMC
    cf_inst = drive_e / "CurseForge" / "Instances" / "BetterMC"
    (cf_inst / "mods").mkdir(parents=True)
    (cf_inst / "minecraftinstance.json").write_text(
        json.dumps(
            {
                "name": "Better MC Forge",
                "gameVersion": "1.20.1",
                "baseModLoader": {"name": "forge-47.2.20", "type": 1},
            }
        ),
        encoding="utf-8",
    )

    # 3. Standalone generic modded folder on E:\Modpacks\CustomPack (mods/*.jar + logs)
    gen_inst = drive_e / "Modpacks" / "CustomPack"
    (gen_inst / "mods").mkdir(parents=True)
    (gen_inst / "mods" / "sodium.jar").write_bytes(b"PK\x03\x04")
    (gen_inst / "logs").mkdir(parents=True)
    (gen_inst / "logs" / "latest.log").write_text(
        "[main/INFO]: Loading Minecraft 1.21.4 with Fabric Loader 0.16.10\n",
        encoding="utf-8",
    )

    # 4. Non-Minecraft game folder with mods/ (should NOT be falsely detected)
    other_game = drive_c / "Games" / "Skyrim"
    (other_game / "mods").mkdir(parents=True)
    (other_game / "mods" / "textures.esp").write_text("not a jar", encoding="utf-8")

    # 5. ModAnvil own backup directory (must be skipped!)
    fake_backup = drive_d / "ModAnvil" / "backups"
    (fake_backup / "mods").mkdir(parents=True)
    (fake_backup / "mods" / "old.jar").write_bytes(b"PK\x03\x04")

    scanner = MultiDriveMinecraftScanner(
        scan_roots_override=[drive_c, drive_d, drive_e],
        max_depth=4,
        time_budget_seconds=5.0,
    )
    found = scanner.detect()
    by_mods = {Path(i.mods_dir).resolve(): i for i in found}

    assert (d_mc / "mods").resolve() in by_mods
    d_found = by_mods[(d_mc / "mods").resolve()]
    assert d_found.mc_version == "1.21.1"
    assert d_found.loader == ModLoader.FABRIC
    assert d_found.loader_version == "0.16.5"

    assert (cf_inst / "mods").resolve() in by_mods
    cf_found = by_mods[(cf_inst / "mods").resolve()]
    assert cf_found.name == "Better MC Forge"
    assert cf_found.mc_version == "1.20.1"
    assert cf_found.loader == ModLoader.FORGE
    assert cf_found.launcher_type == "curseforge"

    assert (gen_inst / "mods").resolve() in by_mods
    gen_found = by_mods[(gen_inst / "mods").resolve()]
    assert gen_found.mc_version == "1.21.4"
    assert gen_found.loader == ModLoader.FABRIC

    assert (other_game / "mods").resolve() not in by_mods
    assert (fake_backup / "mods").resolve() not in by_mods


def test_prism_modrinth_curseforge_atlauncher_detectors_and_dedup(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "test.db")

    # Prism Launcher with custom InstanceDir pointing to another drive folder
    prism_base = tmp_path / "C_AppData" / "PrismLauncher"
    prism_custom_instances = tmp_path / "D_Games" / "PrismInstances"
    prism_inst = prism_custom_instances / "FabricSMP"
    (prism_inst / ".minecraft" / "mods").mkdir(parents=True)
    prism_base.mkdir(parents=True)
    (prism_base / "prismlauncher.cfg").write_text(
        f"[General]\nInstanceDir={prism_custom_instances}\n",
        encoding="utf-8",
    )
    (prism_inst / "instance.cfg").write_text("name=My Prism SMP\n", encoding="utf-8")
    (prism_inst / "mmc-pack.json").write_text(
        json.dumps(
            {
                "components": [
                    {"uid": "net.minecraft", "version": "1.21.1"},
                    {"uid": "net.fabricmc.fabric-loader", "version": "0.16.9"},
                ]
            }
        ),
        encoding="utf-8",
    )

    # Modrinth App with custom_dir in settings.json pointing to another drive folder
    mr_base = tmp_path / "C_AppData" / "ModrinthApp"
    mr_custom = tmp_path / "E_Modrinth"
    mr_prof = mr_custom / "profiles" / "Optimized"
    (mr_prof / "mods").mkdir(parents=True)
    mr_base.mkdir(parents=True)
    (mr_base / "settings.json").write_text(
        json.dumps({"custom_dir": str(mr_custom)}),
        encoding="utf-8",
    )
    (mr_prof / "profile.json").write_text(
        json.dumps(
            {
                "name": "Optimized 1.21.4",
                "game_version": "1.21.4",
                "loader": "neoforge",
                "loader_version": "21.4.80",
            }
        ),
        encoding="utf-8",
    )

    # ATLauncher instance
    at_root = tmp_path / "D_Games" / "ATLauncher" / "instances"
    at_inst = at_root / "SkyFactory"
    (at_inst / "mods").mkdir(parents=True)
    (at_inst / "instance.json").write_text(
        json.dumps(
            {
                "id": "1.20.1",
                "launcher": {
                    "name": "SkyFactory Custom",
                    "loaderVersion": {"type": "Forge", "version": "47.3.0"},
                },
            }
        ),
        encoding="utf-8",
    )

    # Run BOTH specific detectors AND MultiDriveMinecraftScanner over the same folders to verify deduplication
    manager = InstanceManager(
        db,
        detectors=[
            DefaultMinecraftDetector(tmp_path / "nonexistent"),
            ModrinthAppDetector(roots=[mr_base]),
            CurseForgeDetector(instances_roots=[]),
            PrismMultiMCDetector(base_dirs=[(prism_base, "prism")]),
            ATLauncherDetector(instances_roots=[at_root]),
            MultiDriveMinecraftScanner(scan_roots_override=[tmp_path / "D_Games", tmp_path / "E_Modrinth"]),
        ],
    )

    instances = manager.auto_detect_instances()
    assert len(instances) == 3

    by_name = {i.name: i for i in instances}
    assert by_name["My Prism SMP"].launcher_type == "prism"
    assert by_name["My Prism SMP"].loader == ModLoader.FABRIC
    assert by_name["My Prism SMP"].mc_version == "1.21.1"

    assert by_name["Optimized 1.21.4"].launcher_type == "modrinth"
    assert by_name["Optimized 1.21.4"].loader == ModLoader.NEOFORGE
    assert by_name["Optimized 1.21.4"].loader_version == "21.4.80"

    assert by_name["SkyFactory Custom"].launcher_type == "atlauncher"
    assert by_name["SkyFactory Custom"].loader == ModLoader.FORGE
    assert by_name["SkyFactory Custom"].mc_version == "1.20.1"

    # Running auto-detect a second time must NOT duplicate rows
    instances_again = manager.auto_detect_instances()
    assert len(instances_again) == 3
