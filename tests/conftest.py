"""Shared pytest fixtures for building temporary synthetic Minecraft instances and mod JARs."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any, Optional

import pytest

from database.database_manager import DatabaseManager
from database.models import MinecraftInstance, ModLoader


def make_fabric_jar(
    dest: Path,
    mod_id: str,
    version: str = "1.0.0",
    name: Optional[str] = None,
    mc_version: str = ">=1.20.1",
    depends: Optional[dict[str, Any]] = None,
    recommends: Optional[dict[str, Any]] = None,
    suggests: Optional[dict[str, Any]] = None,
    breaks: Optional[dict[str, Any]] = None,
    provides: Optional[list[str]] = None,
    authors: Optional[list[Any]] = None,
    description: str = "Test Fabric mod",
    nested_jars: Optional[dict[str, dict[str, Any]]] = None,
) -> Path:
    """Create a valid synthetic Fabric mod JAR in `dest`."""
    dep_map: dict[str, Any] = {"minecraft": mc_version, "fabricloader": ">=0.15.0"}
    if depends:
        dep_map.update(depends)
    payload: dict[str, Any] = {
        "schemaVersion": 1,
        "id": mod_id,
        "version": version,
        "name": name or mod_id.title(),
        "description": description,
        "authors": authors or ["TestAuthor"],
        "depends": dep_map,
    }
    if recommends:
        payload["recommends"] = recommends
    if suggests:
        payload["suggests"] = suggests
    if breaks:
        payload["breaks"] = breaks
    if provides:
        payload["provides"] = provides

    jar_refs: list[dict[str, str]] = []
    if nested_jars:
        for jar_name in nested_jars:
            jar_refs.append({"file": f"META-INF/jars/{jar_name}"})
        payload["jars"] = jar_refs

    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("fabric.mod.json", json.dumps(payload, indent=2))
        if nested_jars:
            import io

            for jar_name, nested_meta in nested_jars.items():
                buf = io.BytesIO()
                with zipfile.ZipFile(buf, "w") as nzf:
                    nzf.writestr("fabric.mod.json", json.dumps(nested_meta))
                zf.writestr(f"META-INF/jars/{jar_name}", buf.getvalue())
    return dest


def make_forge_jar(
    dest: Path,
    mod_id: str,
    version: str = "1.0.0",
    display_name: Optional[str] = None,
    mc_range: str = "[1.20.1,1.21)",
    forge_range: str = "[47,)",
    dependencies: Optional[list[dict[str, Any]]] = None,
    manifest_version: Optional[str] = None,
    neoforge: bool = False,
) -> Path:
    """Create a valid synthetic Forge or NeoForge mod JAR."""
    toml_lines = [
        'modLoader="javafml"',
        f'loaderVersion="{forge_range}"',
        'license="MIT"',
        "",
        "[[mods]]",
        f'modId="{mod_id}"',
        f'version="{version}"',
        f'displayName="{display_name or mod_id.title()}"',
        'authors="TestAuthor"',
        'description="Test Forge/NeoForge mod"',
        "",
        f"[[dependencies.{mod_id}]]",
        'modId="minecraft"',
        'type="required"' if neoforge else "mandatory=true",
        f'versionRange="{mc_range}"',
        'ordering="NONE"',
        'side="BOTH"',
    ]

    for dep in dependencies or []:
        toml_lines.extend(["", f"[[dependencies.{mod_id}]]", f'modId="{dep["modId"]}"'])
        if neoforge:
            toml_lines.append(f'type="{dep.get("type", "required")}"')
        else:
            mandatory = "true" if dep.get("mandatory", True) else "false"
            toml_lines.append(f"mandatory={mandatory}")
            if "type" in dep:
                toml_lines.append(f'type="{dep["type"]}"')
        toml_lines.append(f'versionRange="{dep.get("versionRange", "*")}"')

    toml_path = "META-INF/neoforge.mods.toml" if neoforge else "META-INF/mods.toml"
    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(toml_path, "\n".join(toml_lines))
        if manifest_version:
            zf.writestr(
                "META-INF/MANIFEST.MF",
                f"Manifest-Version: 1.0\nImplementation-Version: {manifest_version}\n",
            )
    return dest


def make_quilt_jar(
    dest: Path,
    mod_id: str,
    version: str = "1.0.0",
    name: Optional[str] = None,
    mc_version: str = ">=1.20.1",
    depends: Optional[list[Any]] = None,
    breaks: Optional[list[Any]] = None,
) -> Path:
    """Create a valid synthetic Quilt mod JAR."""
    dep_list: list[Any] = [
        {"id": "minecraft", "versions": mc_version},
        {"id": "quilt_loader", "versions": ">=0.24.0"},
    ]
    if depends:
        dep_list.extend(depends)
    payload: dict[str, Any] = {
        "schema_version": 1,
        "quilt_loader": {
            "group": "com.example",
            "id": mod_id,
            "version": version,
            "metadata": {
                "name": name or mod_id.title(),
                "description": "Test Quilt mod",
                "contributors": {"QuiltDev": "Author"},
            },
            "depends": dep_list,
        },
    }
    if breaks:
        payload["quilt_loader"]["breaks"] = breaks

    dest.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(dest, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("quilt.mod.json", json.dumps(payload, indent=2))
    return dest


@pytest.fixture
def temp_db(tmp_path: Path) -> DatabaseManager:
    return DatabaseManager(tmp_path / "test_modanvil.db")


@pytest.fixture
def fabric_instance(tmp_path: Path, temp_db: DatabaseManager) -> MinecraftInstance:
    root = tmp_path / "mc_fabric"
    mods = root / "mods"
    mods.mkdir(parents=True)
    (root / "logs").mkdir(parents=True)
    (root / "crash-reports").mkdir(parents=True)
    inst = MinecraftInstance(
        name="Fabric 1.20.1 Test",
        root_dir=str(root),
        mods_dir=str(mods),
        mc_version="1.20.1",
        loader=ModLoader.FABRIC,
        loader_version="0.15.11",
        java_version="17.0.10",
        launcher_type="manual",
        is_active=True,
    )
    return temp_db.upsert_instance(inst)
