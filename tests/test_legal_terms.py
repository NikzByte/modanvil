"""Tests for Terms & Conditions loading, persistence, version checks, and dialog gating."""

from __future__ import annotations

import os
from pathlib import Path

from PySide6.QtWidgets import QApplication

from core import legal
from database.database_manager import DatabaseManager
from ui.terms_dialog import TermsDialog


def _get_qapp() -> QApplication:
    app = QApplication.instance()
    if app is None:
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        app = QApplication([])
    return app


def test_load_terms_text_contains_required_sections() -> None:
    text = legal.load_terms_text()
    assert "MODANVIL TERMS & CONDITIONS" in text
    assert "Mojang" in text
    assert "Modrinth" in text
    assert "Disclaimer of Warranty" in text


def test_terms_acceptance_persists_and_invalidates_on_version_mismatch(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("MODANVIL_DATA_DIR", str(tmp_path))
    db = DatabaseManager(tmp_path / "test.db")

    assert legal.has_accepted_terms(db) is False
    legal.record_terms_acceptance(db, source="in_app")
    assert legal.has_accepted_terms(db) is True
    assert db.get_setting(legal.TERMS_ACCEPTED_SOURCE_KEY) == "in_app"
    assert db.get_setting(legal.TERMS_ACCEPTED_AT_KEY)

    # Simulate an older stored version requiring re-acceptance
    db.set_setting(legal.TERMS_SETTING_KEY, "0.9")
    assert legal.has_accepted_terms(db) is False


def test_installer_registry_acceptance_syncs_into_db(
    tmp_path: Path, monkeypatch
) -> None:
    db = DatabaseManager(tmp_path / "test.db")
    monkeypatch.setattr(legal, "_read_windows_installer_terms_version", lambda: legal.TERMS_VERSION)

    assert legal.has_accepted_terms(db) is True
    assert db.get_setting(legal.TERMS_SETTING_KEY) == legal.TERMS_VERSION
    assert db.get_setting(legal.TERMS_ACCEPTED_SOURCE_KEY) == "installer"


def test_terms_dialog_accept_button_requires_checkbox() -> None:
    _get_qapp()
    dlg = TermsDialog(require_acceptance=True)
    assert dlg.chk_accept is not None
    assert dlg.btn_accept is not None
    assert dlg.btn_accept.isEnabled() is False

    dlg.chk_accept.setChecked(True)
    assert dlg.btn_accept.isEnabled() is True

    dlg.chk_accept.setChecked(False)
    assert dlg.btn_accept.isEnabled() is False
    dlg.close()


def test_terms_dialog_readonly_viewer_has_no_accept_controls() -> None:
    _get_qapp()
    dlg = TermsDialog(
        require_acceptance=False,
        accepted_at="2026-12-29T00:00:00+00:00",
        accepted_source="installer",
    )
    assert dlg.chk_accept is None
    assert dlg.btn_accept is None
    assert dlg.btn_decline is None
    assert "MODANVIL TERMS & CONDITIONS" in dlg.terms_view.toPlainText()
    dlg.close()
