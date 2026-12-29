"""Centralized path resolution for ModAnvil (development and PyInstaller builds)."""

from __future__ import annotations

import os
import sys
from pathlib import Path


APP_NAME = "ModAnvil"
APP_VERSION = "0.1.0"


def get_resource_root() -> Path:
    """Return the root directory containing bundled read-only resources."""
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        return Path(getattr(sys, "_MEIPASS"))
    return Path(__file__).resolve().parent.parent.parent


def get_resource_path(relative_path: str) -> Path:
    """Resolve a bundled resource file path (e.g. 'resources/error_patterns.json')."""
    return get_resource_root() / relative_path


def get_app_data_dir() -> Path:
    """Return ModAnvil's designated writable storage directory."""
    env_override = os.getenv("MODANVIL_DATA_DIR", "").strip()
    if env_override:
        base = Path(env_override).expanduser().resolve()
    elif os.name == "nt":
        local_app_data = os.getenv("LOCALAPPDATA")
        if local_app_data:
            base = Path(local_app_data) / APP_NAME
        else:
            base = Path.home() / "AppData" / "Local" / APP_NAME
    else:
        xdg = os.getenv("XDG_DATA_HOME")
        base = (Path(xdg) if xdg else Path.home() / ".local" / "share") / APP_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_default_db_path() -> Path:
    """Return the default SQLite database file path."""
    return get_app_data_dir() / "modanvil.db"


def get_default_backup_dir() -> Path:
    """Return the default backup and quarantine storage directory."""
    path = get_app_data_dir() / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_staging_dir() -> Path:
    """Return the staging directory for temporary downloads and transactions."""
    path = get_app_data_dir() / "staging"
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_log_dir() -> Path:
    """Return the application log directory."""
    path = get_app_data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def is_subpath(target: Path, allowed_root: Path) -> bool:
    """Return True if resolved target is strictly within or equal to allowed_root."""
    try:
        resolved_target = target.resolve()
        resolved_root = allowed_root.resolve()
        resolved_target.relative_to(resolved_root)
        return True
    except (ValueError, OSError):
        return False
