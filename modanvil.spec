# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build specification for ModAnvil standalone Windows executable."""

from pathlib import Path

project_root = Path(SPECPATH)

a = Analysis(
    [str(project_root / "main.py")],
    pathex=[str(project_root), str(project_root / "src")],
    binaries=[],
    datas=[
        (str(project_root / "resources" / "error_patterns.json"), "resources"),
        (str(project_root / "resources" / "anvil_hero.png"), "resources"),
        (str(project_root / "resources" / "grass_block.png"), "resources"),
        (str(project_root / "resources" / "sidebar_bg.png"), "resources"),
        (str(project_root / "resources" / "modanvil_logo.png"), "resources"),
        (str(project_root / "resources" / "modanvil.ico"), "resources"),
        (str(project_root / "resources" / "TERMS.txt"), "resources"),
    ],
    hiddenimports=[
        "PySide6.QtSvg",
        "google.genai",
        "pydantic",
        "psutil",
        "httpx",
        "dotenv",
        "sqlite3",
        "tomllib",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "numpy", "pytest", "uvicorn", "fastapi"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="ModAnvil",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    icon=str(project_root / "resources" / "modanvil.ico"),
)
