# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller build specification for ModAnvil (Windows desktop executable)."""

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
    ],
    hiddenimports=[
        "google.genai",
        "pydantic",
        "psutil",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "scipy", "numpy"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="ModAnvil",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="ModAnvil",
)
