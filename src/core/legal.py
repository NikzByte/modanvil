"""Terms & Conditions loading and acceptance tracking (SQLite + Windows installer registry)."""

from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Optional

from core.paths import get_resource_path
from database.database_manager import DatabaseManager

TERMS_VERSION = "1.0"
TERMS_SETTING_KEY = "terms_accepted_version"
TERMS_ACCEPTED_AT_KEY = "terms_accepted_at"
TERMS_ACCEPTED_SOURCE_KEY = "terms_accepted_source"
WINDOWS_REG_SUBKEY = r"Software\NikzByte\ModAnvil"
WINDOWS_REG_VALUE = "TermsAcceptedVersion"

_FALLBACK_TERMS_TEXT = (
    "MODANVIL TERMS & CONDITIONS (v1.0)\n\n"
    "ModAnvil is an unofficial Minecraft Java Edition mod manager and troubleshooting tool, "
    "not affiliated with Mojang AB or Microsoft Corporation. Always keep backups of important "
    "worlds and files. ModAnvil is provided 'AS IS' without warranty of any kind."
)


def load_terms_text() -> str:
    """Return the bundled plain-text Terms & Conditions document."""
    path = get_resource_path("resources/TERMS.txt")
    try:
        if path.is_file():
            text = path.read_text(encoding="utf-8").strip()
            if text:
                return text
    except OSError:
        pass
    return _FALLBACK_TERMS_TEXT


def _read_windows_installer_terms_version() -> Optional[str]:
    """Check if the Windows Setup Installer recorded acceptance for this Terms version."""
    if os.name != "nt":
        return None
    # Keep isolated test/custom data directories completely independent of host registry state
    if os.getenv("MODANVIL_DATA_DIR", "").strip():
        return None
    try:
        import winreg
    except ImportError:
        return None

    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, WINDOWS_REG_SUBKEY) as key:
                value, _reg_type = winreg.QueryValueEx(key, WINDOWS_REG_VALUE)
                if isinstance(value, str) and value.strip():
                    return value.strip()
        except OSError:
            continue
    return None


def get_accepted_terms_version(db: DatabaseManager) -> str:
    """Return the accepted Terms version stored in SQLite (or synced from the Windows installer)."""
    stored = (db.get_setting(TERMS_SETTING_KEY, "") or "").strip()
    if stored == TERMS_VERSION:
        return stored

    installer_ver = _read_windows_installer_terms_version()
    if installer_ver == TERMS_VERSION:
        record_terms_acceptance(db, source="installer", version=installer_ver)
        return installer_ver

    return stored


def has_accepted_terms(db: DatabaseManager) -> bool:
    """Return True if the user has accepted the current Terms & Conditions version."""
    return get_accepted_terms_version(db) == TERMS_VERSION


def record_terms_acceptance(
    db: DatabaseManager,
    *,
    source: str = "in_app",
    version: str = TERMS_VERSION,
) -> None:
    """Persist acceptance of the Terms & Conditions in SQLite."""
    db.set_setting(TERMS_SETTING_KEY, version)
    db.set_setting(TERMS_ACCEPTED_SOURCE_KEY, source)
    db.set_setting(TERMS_ACCEPTED_AT_KEY, datetime.now(timezone.utc).isoformat())
