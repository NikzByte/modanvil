"""Automated tests for Fabric, Forge, NeoForge, Quilt, and corrupted JAR parsing."""

from __future__ import annotations

import zipfile
from pathlib import Path

from core.metadata_parser import MetadataParser
from database.models import DependencyKind, ModLoader
from tests.conftest import make_fabric_jar, make_forge_jar, make_quilt_jar


def test_parse_fabric_mod_with_nested_jars(tmp_path: Path) -> None:
    jar = make_fabric_jar(
        tmp_path / "sodium-0.5.8.jar",
        mod_id="sodium",
        version="0.5.8+mc1.20.1",
        name="Sodium",
        mc_version="1.20.1",
        depends={"fabric-api": ">=0.91.0"},
        recommends={"iris": "*"},
        breaks={"optifabric": "*"},
        authors=[{"name": "jellysquid3"}, "IMS"],
        nested_jars={"bundled-lib.jar": {"id": "bundled_lib", "version": "1.0.0"}},
    )
    parser = MetadataParser()
    meta = parser.parse_jar(jar)

    assert not meta.is_corrupted
    assert meta.loader == ModLoader.FABRIC
    assert meta.mod_id == "sodium"
    assert meta.name == "Sodium"
    assert meta.version == "0.5.8+mc1.20.1"
    assert meta.mc_version_requirement == "1.20.1"
    assert meta.authors == ["jellysquid3", "IMS"]
    assert meta.enabled is True
    assert meta.sha512 and len(meta.sha512) == 128
    assert meta.sha1 and len(meta.sha1) == 40
    assert "bundled_lib" in meta.embedded_mod_ids

    dep_map = {d.mod_id: d for d in meta.dependencies}
    assert dep_map["fabric-api"].kind == DependencyKind.REQUIRED
    assert dep_map["iris"].kind == DependencyKind.RECOMMENDED
    assert dep_map["optifabric"].kind == DependencyKind.INCOMPATIBLE


def test_parse_forge_mod_and_manifest_version(tmp_path: Path) -> None:
    jar = make_forge_jar(
        tmp_path / "jei-1.20.1.jar",
        mod_id="jei",
        version="${file.jarVersion}",
        display_name="Just Enough Items",
        mc_range="[1.20.1,1.21)",
        manifest_version="15.2.0.27",
        dependencies=[
            {"modId": "cloth_config", "mandatory": False, "versionRange": "[11.0,)"},
        ],
    )
    meta = MetadataParser().parse_jar(jar)

    assert not meta.is_corrupted
    assert meta.loader == ModLoader.FORGE
    assert meta.mod_id == "jei"
    assert meta.name == "Just Enough Items"
    assert meta.version == "15.2.0.27"
    assert meta.mc_version_requirement == "[1.20.1,1.21)"
    assert any(d.mod_id == "cloth_config" and d.kind == DependencyKind.OPTIONAL for d in meta.dependencies)


def test_parse_neoforge_mod(tmp_path: Path) -> None:
    jar = make_forge_jar(
        tmp_path / "mekanism-neoforge.jar",
        mod_id="mekanism",
        version="10.7.0",
        display_name="Mekanism",
        mc_range="[1.21.1,1.22)",
        forge_range="[4,)",
        neoforge=True,
        dependencies=[
            {"modId": "curios", "type": "optional", "versionRange": "[9.0,)"},
            {"modId": "badmod", "type": "incompatible", "versionRange": "*"},
        ],
    )
    meta = MetadataParser().parse_jar(jar)

    assert not meta.is_corrupted
    assert meta.loader == ModLoader.NEOFORGE
    assert meta.mod_id == "mekanism"
    assert meta.version == "10.7.0"
    assert any(d.mod_id == "badmod" and d.kind == DependencyKind.INCOMPATIBLE for d in meta.dependencies)


def test_parse_quilt_mod_and_disabled_filename(tmp_path: Path) -> None:
    jar = make_quilt_jar(
        tmp_path / "qmod-1.2.jar.disabled",
        mod_id="qmod",
        version="1.2.0",
        name="Quilt Mod",
        depends=[{"id": "qsl", "versions": ">=6.0.0"}],
    )
    meta = MetadataParser().parse_jar(jar)

    assert not meta.is_corrupted
    assert meta.loader == ModLoader.QUILT
    assert meta.mod_id == "qmod"
    assert meta.enabled is False
    assert meta.original_filename == "qmod-1.2.jar"
    assert any(d.mod_id == "qsl" and d.kind == DependencyKind.REQUIRED for d in meta.dependencies)


def test_corrupted_and_malformed_jars_handled_gracefully(tmp_path: Path) -> None:
    parser = MetadataParser()

    # Non-zip garbage bytes
    corrupt = tmp_path / "broken.jar"
    corrupt.write_bytes(b"not a zip archive at all")
    meta_corrupt = parser.parse_jar(corrupt)
    assert meta_corrupt.is_corrupted is True
    assert meta_corrupt.parse_error is not None

    # Empty 0-byte file
    empty = tmp_path / "empty.jar"
    empty.write_bytes(b"")
    meta_empty = parser.parse_jar(empty)
    assert meta_empty.is_corrupted is True

    # Valid zip with invalid fabric.mod.json
    malformed = tmp_path / "malformed.jar"
    with zipfile.ZipFile(malformed, "w") as zf:
        zf.writestr("fabric.mod.json", "{ broken json")
    meta_malformed = parser.parse_jar(malformed)
    assert meta_malformed.is_corrupted is True
    assert "fabric.mod.json" in (meta_malformed.parse_error or "")
