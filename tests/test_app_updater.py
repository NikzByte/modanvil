"""Tests for ModAnvil self-updater (version compare, GitHub API parsing, SHA-256 verification, UI)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import httpx
import pytest
from PySide6.QtWidgets import QApplication

from core.app_updater import (
    AppUpdateInfo,
    AppUpdater,
    is_newer_version,
    is_trusted_download_url,
)
from ui.app_update_dialog import AppUpdateDialog


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication([])
    return app


def test_version_comparison() -> None:
    assert is_newer_version("v0.1.1", "0.1.0") is True
    assert is_newer_version("0.2.0", "0.1.9") is True
    assert is_newer_version("1.0.0", "0.9.9") is True
    assert is_newer_version("0.2.0", "0.2.0-beta.1") is True
    assert is_newer_version("v0.1.1", "0.1.1") is False
    assert is_newer_version("0.1.0", "0.1.1") is False


def test_trusted_download_url_allowlist() -> None:
    assert is_trusted_download_url(
        "https://github.com/NikzByte/modanvil/releases/download/v0.1.2/ModAnvil-Setup-0.1.2.exe"
    )
    assert is_trusted_download_url("https://objects.githubusercontent.com/some/asset.exe")
    assert not is_trusted_download_url("http://github.com/NikzByte/modanvil/ModAnvil-Setup.exe")
    assert not is_trusted_download_url("https://evil.example.com/ModAnvil-Setup.exe")


def test_check_for_update_prefers_setup_installer_and_reads_digest() -> None:
    sha = "a" * 64
    payload = {
        "tag_name": "v0.2.0",
        "name": "ModAnvil v0.2.0",
        "body": "## Changes\n- Better scanning",
        "html_url": "https://github.com/NikzByte/modanvil/releases/tag/v0.2.0",
        "draft": False,
        "prerelease": False,
        "assets": [
            {
                "name": "ModAnvil.exe",
                "size": 65000000,
                "browser_download_url": "https://github.com/NikzByte/modanvil/releases/download/v0.2.0/ModAnvil.exe",
            },
            {
                "name": "ModAnvil-Setup-0.2.0.exe",
                "size": 67000000,
                "digest": f"sha256:{sha}",
                "browser_download_url": "https://github.com/NikzByte/modanvil/releases/download/v0.2.0/ModAnvil-Setup-0.2.0.exe",
            },
        ],
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=payload)

    updater = AppUpdater(
        current_version="0.1.1",
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    info = updater.check_for_update(raise_on_error=True)
    assert info is not None
    assert info.is_update_available is True
    assert info.latest_version == "0.2.0"
    assert info.asset_name == "ModAnvil-Setup-0.2.0.exe"
    assert info.expected_sha256 == sha


def test_download_installer_verifies_sha256_and_rejects_corruption(tmp_path: Path) -> None:
    fake_exe_bytes = b"MZ" + (b"modanvil-installer-data" * 500)
    good_sha = hashlib.sha256(fake_exe_bytes).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=fake_exe_bytes,
            headers={"Content-Length": str(len(fake_exe_bytes))},
        )

    updater = AppUpdater(
        current_version="0.1.1",
        staging_dir=tmp_path,
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    good_info = AppUpdateInfo(
        current_version="0.1.1",
        latest_version="0.2.0",
        tag_name="v0.2.0",
        release_name="ModAnvil v0.2.0",
        release_notes="",
        release_url="https://github.com/NikzByte/modanvil/releases/tag/v0.2.0",
        asset_name="ModAnvil-Setup-0.2.0.exe",
        download_url="https://github.com/NikzByte/modanvil/releases/download/v0.2.0/ModAnvil-Setup-0.2.0.exe",
        asset_size=len(fake_exe_bytes),
        expected_sha256=good_sha,
        is_update_available=True,
    )

    progress_calls: list[tuple[int, int]] = []
    dest = updater.download_installer(
        good_info,
        progress_callback=lambda d, t: progress_calls.append((d, t)),
    )
    assert dest.is_file()
    assert dest.read_bytes() == fake_exe_bytes
    assert progress_calls and progress_calls[-1][0] == len(fake_exe_bytes)

    # Corrupted SHA-256 must fail and leave no partial/corrupt file behind
    bad_info = AppUpdateInfo(
        current_version="0.1.1",
        latest_version="0.2.0",
        tag_name="v0.2.0",
        release_name="ModAnvil v0.2.0",
        release_notes="",
        release_url="https://github.com/NikzByte/modanvil/releases/tag/v0.2.0",
        asset_name="ModAnvil-Setup-bad.exe",
        download_url="https://github.com/NikzByte/modanvil/releases/download/v0.2.0/ModAnvil-Setup-bad.exe",
        asset_size=len(fake_exe_bytes),
        expected_sha256="0" * 64,
        is_update_available=True,
    )
    with pytest.raises(ValueError, match="SHA-256"):
        updater.download_installer(bad_info)
    assert not (tmp_path / "app_updates" / "ModAnvil-Setup-bad.exe").exists()


def test_app_update_dialog_renders_release_info(tmp_path: Path) -> None:
    _get_qapp()
    info = AppUpdateInfo(
        current_version="0.1.1",
        latest_version="0.2.0",
        tag_name="v0.2.0",
        release_name="ModAnvil v0.2.0",
        release_notes="- Added new features",
        release_url="https://github.com/NikzByte/modanvil/releases/tag/v0.2.0",
        asset_name="ModAnvil-Setup-0.2.0.exe",
        download_url="https://github.com/NikzByte/modanvil/releases/download/v0.2.0/ModAnvil-Setup-0.2.0.exe",
        asset_size=67_000_000,
        expected_sha256="b" * 64,
        is_update_available=True,
    )
    dlg = AppUpdateDialog(info, AppUpdater(staging_dir=tmp_path))
    assert dlg.btn_download.isEnabled() is True
    assert "Added new features" in dlg.notes_view.toPlainText()
    dlg.close()


def test_silent_update_check_does_not_leak_active_workers_or_stick_toast(
    tmp_path: Path, monkeypatch
) -> None:
    import time

    from PySide6.QtCore import QThreadPool

    from core.app_context import AppContext
    from ui.main_window import MainWindow

    app = _get_qapp()
    monkeypatch.setenv("MODANVIL_DATA_DIR", str(tmp_path))
    ctx = AppContext(db_path=tmp_path / "test.db", backup_dir=tmp_path / "backups")
    monkeypatch.setattr(ctx.app_updater, "check_for_update", lambda **kw: None)

    win = MainWindow(ctx, auto_startup_scan=False)
    win.show()
    app.processEvents()

    # Run silent startup check + a toast-bearing background task and verify both clean up completely
    win._check_app_update_silently()
    results: list[int] = []
    win.run_background("Scanning unused dependencies", lambda: 42, on_result=results.append)

    deadline = time.monotonic() + 3.0
    while time.monotonic() < deadline:
        QThreadPool.globalInstance().waitForDone(50)
        app.processEvents()
        if results and not win._active_workers and not win._silent_workers:
            break

    assert results == [42]
    assert win._active_workers == []
    assert win._silent_workers == []
    assert win._toast._hiding is True or not win._toast.isVisible()
    win.close()


def test_app_update_dialog_full_download_and_launch_flow(tmp_path: Path, monkeypatch) -> None:
    import time

    from PySide6.QtCore import QThreadPool

    app = _get_qapp()
    fake_installer = b"MZ" + (b"modanvil-setup-payload" * 400)
    sha = hashlib.sha256(fake_installer).hexdigest()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=fake_installer,
            headers={"Content-Length": str(len(fake_installer))},
        )

    updater = AppUpdater(
        current_version="0.1.3",
        staging_dir=tmp_path,
        client_factory=lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )
    launched: list[Path] = []
    quit_called: list[bool] = []
    monkeypatch.setattr(updater, "launch_installer", lambda p: launched.append(p))
    monkeypatch.setattr(app, "quit", lambda: quit_called.append(True))

    info = AppUpdateInfo(
        current_version="0.1.3",
        latest_version="0.1.4",
        tag_name="v0.1.4",
        release_name="ModAnvil v0.1.4",
        release_notes="- Separated App Updates card",
        release_url="https://github.com/NikzByte/modanvil/releases/tag/v0.1.4",
        asset_name="ModAnvil-Setup-0.1.4.exe",
        download_url="https://github.com/NikzByte/modanvil/releases/download/v0.1.4/ModAnvil-Setup-0.1.4.exe",
        asset_size=len(fake_installer),
        expected_sha256=sha,
        is_update_available=True,
    )

    dlg = AppUpdateDialog(info, updater)
    dlg._start_download()

    deadline = time.monotonic() + 5.0
    while time.monotonic() < deadline:
        QThreadPool.globalInstance().waitForDone(50)
        app.processEvents()
        if launched:
            break

    assert len(launched) == 1
    assert launched[0].is_file()
    assert launched[0].name == "ModAnvil-Setup-0.1.4.exe"
    assert launched[0].read_bytes() == fake_installer
    assert quit_called == [True]
    dlg.close()


