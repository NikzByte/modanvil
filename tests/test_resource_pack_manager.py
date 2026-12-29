"""Tests for ResourcePackManager, Resource Manager UI, and unified Updates page filter."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from pathlib import Path

import httpx
from PySide6.QtWidgets import QApplication

from core.app_context import AppContext
from core.backup_manager import BackupManager
from core.resource_pack_manager import (
    ResourcePackInfo,
    ResourcePackManager,
    ResourcePackUpdateCandidate,
)
from database.database_manager import DatabaseManager
from database.models import MinecraftInstance, ModLoader, ModMetadata, ModUpdateCandidate
from repositories.modrinth_repository import ModrinthRepository
from ui.main_window import MainWindow
from ui.updates_page import (
    ManualCurseForgeUpdateDialog,
    _UnifiedUpdateItem,
    build_curseforge_search_url,
)


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication([])
    return app


def _make_pack_zip(path: Path, pack_format: int, desc: str, extra: str = "v1") -> bytes:
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(
            "pack.mcmeta",
            json.dumps({"pack": {"pack_format": pack_format, "description": desc}}),
        )
        zf.writestr("assets/minecraft/textures/block/stone.txt", extra)
    return path.read_bytes()


def test_resource_pack_scan_toggle_install_and_quarantine(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "test.db")
    mc_root = tmp_path / "mc"
    rp_dir = mc_root / "resourcepacks"
    rp_dir.mkdir(parents=True)
    inst = db.upsert_instance(
        MinecraftInstance(
            name="RP Test",
            root_dir=str(mc_root),
            mods_dir=str(mc_root / "mods"),
            mc_version="1.21.4",
            loader=ModLoader.FABRIC,
        )
    )

    local_zip = tmp_path / "Faithful32.zip"
    _make_pack_zip(local_zip, 46, "§6Faithful 32x\n§7Classic textures")

    mr = ModrinthRepository(
        client=httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={}))),
        sleep_fn=lambda _: None,
    )
    mgr = ResourcePackManager(
        db, BackupManager(db, backup_root=tmp_path / "bkp"), mr, staging_root=tmp_path / "stg"
    )

    installed = mgr.install_local_pack(inst, local_zip)
    assert installed.name == "Faithful32"
    assert installed.pack_format == 46
    assert installed.supported_mc_range == "MC 1.21.4"
    assert installed.description == "Faithful 32x\nClassic textures"
    assert installed.enabled is True

    # Reversible disable -> enable
    disabled = mgr.toggle_pack(inst, installed)
    assert disabled.enabled is False
    assert disabled.filename.endswith(".zip.disabled")

    reenabled = mgr.toggle_pack(inst, disabled)
    assert reenabled.enabled is True
    assert reenabled.filename == "Faithful32.zip"

    # Quarantine removal backs up file safely
    backup_path = mgr.remove_pack(inst, reenabled)
    assert backup_path.is_file()
    assert mgr.scan_resource_packs(inst) == []


def test_resource_pack_modrinth_update_and_rollback(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "test.db")
    mc_root = tmp_path / "mc"
    rp_dir = mc_root / "resourcepacks"
    rp_dir.mkdir(parents=True)
    inst = db.upsert_instance(
        MinecraftInstance(
            name="RP Update",
            root_dir=str(mc_root),
            mods_dir=str(mc_root / "mods"),
            mc_version="1.21.4",
            loader=ModLoader.FABRIC,
        )
    )

    v1_bytes = _make_pack_zip(rp_dir / "StayTrue-1.0.zip", 46, "Stay True v1", extra="v1")
    v2_bytes = _make_pack_zip(tmp_path / "build" / "StayTrue-2.0.zip", 46, "Stay True v2", extra="v2")
    sha512_v1 = hashlib.sha512(v1_bytes).hexdigest()
    sha512_v2 = hashlib.sha512(v2_bytes).hexdigest()

    def mr_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "/v2/version_files" in url:
            return httpx.Response(
                200,
                json={
                    sha512_v1: {
                        "id": "ver1",
                        "project_id": "proj_rp",
                        "name": "1.0",
                        "version_number": "1.0.0",
                        "game_versions": ["1.21.4"],
                        "loaders": ["minecraft"],
                        "version_type": "release",
                        "date_published": "2025-01-01T00:00:00Z",
                        "files": [
                            {
                                "url": "https://cdn.modrinth.com/data/proj_rp/versions/ver1/StayTrue-1.0.zip",
                                "filename": "StayTrue-1.0.zip",
                                "primary": True,
                                "size": len(v1_bytes),
                                "hashes": {"sha512": sha512_v1},
                            }
                        ],
                    }
                },
            )
        if "/v2/projects" in url:
            return httpx.Response(
                200,
                json=[{"id": "proj_rp", "slug": "stay-true", "title": "Stay True"}],
            )
        if "/v2/project/proj_rp/version" in url:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": "ver2",
                        "project_id": "proj_rp",
                        "name": "2.0",
                        "version_number": "2.0.0",
                        "game_versions": ["1.21.4"],
                        "loaders": ["minecraft"],
                        "version_type": "release",
                        "date_published": "2025-02-01T00:00:00Z",
                        "files": [
                            {
                                "url": "https://cdn.modrinth.com/data/proj_rp/versions/ver2/StayTrue-2.0.zip",
                                "filename": "StayTrue-2.0.zip",
                                "primary": True,
                                "size": len(v2_bytes),
                                "hashes": {"sha512": sha512_v2},
                            }
                        ],
                    }
                ],
            )
        if url.endswith("StayTrue-2.0.zip"):
            return httpx.Response(200, content=v2_bytes)
        return httpx.Response(404)

    mr = ModrinthRepository(
        client=httpx.Client(transport=httpx.MockTransport(mr_handler)),
        sleep_fn=lambda _: None,
    )
    mgr = ResourcePackManager(
        db, BackupManager(db, backup_root=tmp_path / "bkp"), mr, staging_root=tmp_path / "stg"
    )

    cands = mgr.check_updates(inst)
    assert len(cands) == 1
    assert cands[0].status == "update_available"
    assert cands[0].available_version == "2.0.0"

    _batch, backed_up, created = mgr.apply_updates(inst, cands)
    assert len(created) == 1
    assert Path(created[0]).name == "StayTrue-2.0.zip"
    assert not (rp_dir / "StayTrue-1.0.zip").exists()

    # Rollback restores v1.0 and deletes v2.0
    restored = mgr.rollback_update_batch(inst, backed_up, created)
    assert restored == 1
    assert (rp_dir / "StayTrue-1.0.zip").is_file()
    assert not (rp_dir / "StayTrue-2.0.zip").exists()


def test_resource_manager_nav_no_curseforge_and_unified_updates_filter(
    tmp_path: Path, monkeypatch
) -> None:
    _get_qapp()
    monkeypatch.setenv("MODANVIL_DATA_DIR", str(tmp_path))
    ctx = AppContext(db_path=tmp_path / "test.db", backup_dir=tmp_path / "backups")
    win = MainWindow(ctx, auto_startup_scan=False)

    # Sidebar order & naming
    nav_labels = [item[0] for item in win.NAV_ITEMS]
    assert "Resource Manager" in nav_labels
    assert "Resource Packs" not in nav_labels
    assert nav_labels.index("Resource Manager") == nav_labels.index("Mod Manager") + 1

    # Mod Manager & Resource Manager both have clean 2-tab Modrinth-only layout (no CurseForge tab)
    mm_tabs = [
        win.mod_manager_page.tabs.tabText(i) for i in range(win.mod_manager_page.tabs.count())
    ]
    assert mm_tabs == ["Installed Mods", "Browse Modrinth"]

    win.navigate_to(6)
    assert win.stack.currentWidget() is win.resource_packs_page
    rm_tabs = [
        win.resource_packs_page.tabs.tabText(i)
        for i in range(win.resource_packs_page.tabs.count())
    ]
    assert rm_tabs == ["Installed Packs", "Browse Modrinth"]

    # Unified Updates page filter button: Both / Mods Only / Resource Packs
    up = win.updates_page
    mod_meta = ModMetadata(
        mod_id="sodium",
        name="Sodium",
        version="0.6.0",
        loader=ModLoader.FABRIC,
        file_path="sodium.jar",
        original_filename="sodium.jar",
        file_size=1024,
        sha512="a",
        sha1="b",
    )
    rp_info = ResourcePackInfo(
        name="Faithful 32x",
        filename="Faithful.zip",
        file_path="Faithful.zip",
    )
    up._items = [
        _UnifiedUpdateItem(
            kind="mod",
            name="Sodium",
            current_version="0.6.0",
            available_version="0.6.5",
            status="update_available",
            notes="Compatible update",
            checked=True,
            mod_candidate=ModUpdateCandidate(mod=mod_meta, status="update_available", current_version="0.6.0", available_version="0.6.5"),
        ),
        _UnifiedUpdateItem(
            kind="resource_pack",
            name="Faithful 32x",
            current_version="1.0",
            available_version="1.1",
            status="update_available",
            notes="Compatible update",
            checked=True,
            pack_candidate=ResourcePackUpdateCandidate(pack=rp_info, status="update_available", current_version="1.0", available_version="1.1"),
        ),
    ]

    up.set_filter("both")
    assert up.table.rowCount() == 2
    assert "Both" in up.btn_filter.text()

    up.set_filter("mod")
    assert up.table.rowCount() == 1
    assert up.table.item(0, 1).text() == "Sodium"
    assert "Mods Only" in up.btn_filter.text()

    up.set_filter("resource_pack")
    assert up.table.rowCount() == 1
    assert up.table.item(0, 1).text() == "Faithful 32x"
    assert "Resource Packs" in up.btn_filter.text()

    # Manual CurseForge browser URL builder & fallback popup for unmatched/incompatible items
    assert (
        build_curseforge_search_url("Connectible Chains", "mod")
        == "https://www.curseforge.com/minecraft/search?page=1&pageSize=20&sortBy=relevancy&class=mc-mods&search=Connectible+Chains"
    )
    assert (
        build_curseforge_search_url("Faithful 32x", "resource_pack")
        == "https://www.curseforge.com/minecraft/search?page=1&pageSize=20&sortBy=relevancy&class=texture-packs&search=Faithful+32x"
    )

    unmatched_items = [
        _UnifiedUpdateItem(
            kind="mod",
            name="CustomForgeMod",
            current_version="1.0",
            available_version=None,
            status="unmatched",
            notes="Not matched to a Modrinth project.",
        ),
        _UnifiedUpdateItem(
            kind="resource_pack",
            name="Faithful 32x",
            current_version="MC 1.21.4",
            available_version=None,
            status="incompatible",
            notes="No compatible release found on Modrinth.",
        ),
    ]
    dlg = ManualCurseForgeUpdateDialog(
        unmatched_items,
        updated_summary="Updated 1 mod(s) from Modrinth.",
    )
    assert len(dlg._row_buttons) == 2
    assert "class=mc-mods" in dlg._row_buttons[0].toolTip()
    assert "class=texture-packs" in dlg._row_buttons[1].toolTip()
    dlg.close()

    win.close()
