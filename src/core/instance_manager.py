"""Minecraft Java Edition instance detection and management.

Supports:
- Official Minecraft Launcher (.minecraft + launcher_profiles.json + custom gameDirs)
- Modrinth App (profiles + custom_dir from settings)
- CurseForge (Instances + minecraftinstance.json)
- Prism Launcher & MultiMC (instances + mmc-pack.json + InstanceDir config)
- ATLauncher (instances + instance.json)
- Multi-drive scanner across all fixed/removable Windows drives (C:, D:, E:, ...)
  for custom, portable, TLauncher, SKlauncher, or moved .minecraft installations.
"""

from __future__ import annotations

import configparser
import ctypes
import json
import logging
import os
import re
import sqlite3
import string
import subprocess
import time
from abc import ABC, abstractmethod
from collections import deque
from pathlib import Path
from typing import Callable, Optional

from database.database_manager import DatabaseManager
from database.models import MinecraftInstance, ModLoader

logger = logging.getLogger(__name__)


_VERSION_ID_PATTERNS: list[tuple[ModLoader, re.Pattern[str]]] = [
    (
        ModLoader.FABRIC,
        re.compile(
            r"fabric-loader-([0-9A-Za-z._+-]+)-([0-9]+\.[0-9]+(?:\.[0-9]+)?(?:[-_a-zA-Z0-9.]*)?)",
            re.IGNORECASE,
        ),
    ),
    (
        ModLoader.QUILT,
        re.compile(
            r"quilt-loader-([0-9A-Za-z._+-]+)-([0-9]+\.[0-9]+(?:\.[0-9]+)?(?:[-_a-zA-Z0-9.]*)?)",
            re.IGNORECASE,
        ),
    ),
    (ModLoader.NEOFORGE, re.compile(r"neoforge-([0-9A-Za-z._+-]+)", re.IGNORECASE)),
    (ModLoader.FORGE, re.compile(r"([0-9]+\.[0-9]+(?:\.[0-9]+)?)-forge-([0-9A-Za-z._+-]+)", re.IGNORECASE)),
    (ModLoader.FORGE, re.compile(r"forge-([0-9]+\.[0-9]+(?:\.[0-9]+)?)-([0-9A-Za-z._+-]+)", re.IGNORECASE)),
]

_MC_VERSION_RE = re.compile(r"\b(1\.\d+(?:\.\d+)?(?:-pre\d+|-rc\d+)?)\b")

# Directories to skip during bounded multi-drive discovery (lowercase names)
_SKIP_DIR_NAMES: frozenset[str] = frozenset(
    {
        "windows",
        "$recycle.bin",
        "$windows.~bt",
        "$windows.~ws",
        "system volume information",
        "recovery",
        "perflogs",
        "msocache",
        "programdata",
        "intel",
        "amd",
        "nvidia",
        "windowsapps",
        "node_modules",
        ".git",
        ".venv",
        "venv",
        "__pycache__",
        "site-packages",
        ".mypy_cache",
        ".pytest_cache",
        "temp",
        "tmp",
        "cache",
        "caches",
        "crashdumps",
        "modanvil",
        "steamapps",
        "epic games",
        "riot games",
        "xboxgames",
        "adobe",
        "android",
        "drivers",
        "packages",
        "microsoft",
        "google",
        "mozilla",
        "bravesoftware",
        "discord",
        "spotify",
        "steam",
        "steamlibrary",
        "jetbrains",
        "pip",
        "uv",
        "npm",
        "npm-cache",
        "yarn",
        "pnpm",
        "nuget",
        "docker",
        "unity",
        "unrealengine",
        "ubisoft",
        "ea games",
        "origin games",
        "gog games",
        "blizzard",
        "battle.net",
        "roblox",
        "capcut",
        "slack",
        "zoom",
        "whatsapp",
        "telegram desktop",
        "vscode",
        "cursor",
        "antigravity",
        "python",
        "go",
        "rustup",
        "cargo",
        "gradle",
        "m2",
        "conda",
        "miniconda3",
        "anaconda3",
        "appdata",
    }
)

# Folder name hints that should be prioritized first in BFS traversal across drives
_PRIORITY_DIR_KEYWORDS: tuple[str, ...] = (
    "minecraft",
    "modrinth",
    "curseforge",
    "curse",
    "prism",
    "multimc",
    "polymc",
    "atlauncher",
    "gdlauncher",
    "tlauncher",
    "sklauncher",
    "technic",
    "ftb",
    "xmcl",
    "hmcl",
    "pcl",
    "feather",
    "lunar",
    "badlion",
    "launcher",
    "modpack",
    "instances",
    "profiles",
    "games",
    "fabric",
    "forge",
    "neoforge",
    "quilt",
)

# Markers that reliably confirm a directory is a genuine Minecraft instance root
_MC_ROOT_MARKERS: frozenset[str] = frozenset(
    {
        "options.txt",
        "launcher_profiles.json",
        "launcher_profiles_microsoft_store.json",
        "minecraftinstance.json",
        "mmc-pack.json",
        "instance.cfg",
        "servers.dat",
        "versions",
        "saves",
        "resourcepacks",
        "shaderpacks",
        "crash-reports",
    }
)


def _norm_path_key(path: Path | str) -> str:
    """Return a canonical deduplication key for a filesystem path."""
    raw = str(path)
    try:
        resolved = str(Path(raw).expanduser().resolve())
    except OSError:
        resolved = os.path.abspath(raw)
    return os.path.normcase(os.path.normpath(resolved))


def get_available_drives() -> list[Path]:
    """Return all accessible fixed/removable local drives (e.g. C:\\, D:\\, E:\\ on Windows).

    Skips optical drives and network shares so detection never hangs on offline mounts.
    """
    if os.name == "nt":
        drives: list[Path] = []
        try:
            bitmask = ctypes.windll.kernel32.GetLogicalDrives()
            get_drive_type = ctypes.windll.kernel32.GetDriveTypeW
            # 2 = DRIVE_REMOVABLE, 3 = DRIVE_FIXED (skip 4=REMOTE, 5=CDROM)
            for idx, letter in enumerate(string.ascii_uppercase):
                if not (bitmask & (1 << idx)):
                    continue
                root_str = f"{letter}:\\"
                try:
                    dtype = get_drive_type(root_str)
                except OSError:
                    continue
                if dtype in (2, 3):
                    p = Path(root_str)
                    if p.exists():
                        drives.append(p)
        except Exception as exc:
            logger.debug("GetLogicalDrives fallback triggered: %s", exc)
            for letter in string.ascii_uppercase:
                p = Path(f"{letter}:\\")
                if p.exists():
                    drives.append(p)
        return drives

    return [Path.home(), Path("/")]


def get_default_minecraft_dir() -> Path:
    """Return the OS-standard default .minecraft directory."""
    if os.name == "nt":
        appdata = os.getenv("APPDATA")
        if appdata:
            return Path(appdata) / ".minecraft"
        return Path.home() / "AppData" / "Roaming" / ".minecraft"
    if os.uname().sysname.lower() == "darwin":  # pragma: no cover
        return Path.home() / "Library" / "Application Support" / "minecraft"
    return Path.home() / ".minecraft"


def detect_system_java_version(java_executable: Optional[str] = None) -> str:
    """Probe Java version safely (no shell=True, short timeout)."""
    cmd = [java_executable or "java", "-version"]
    try:
        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
            creationflags=creationflags,
        )
        output = (proc.stderr or "") + "\n" + (proc.stdout or "")
        match = re.search(r'version\s+"([^"]+)"', output)
        if match:
            return match.group(1)
    except (OSError, subprocess.SubprocessError):
        pass
    return ""


def parse_version_id_metadata(version_id: str) -> tuple[str, ModLoader, str]:
    """Infer (mc_version, loader, loader_version) from a launcher version ID string."""
    if not version_id:
        return "", ModLoader.UNKNOWN, ""

    for loader, pattern in _VERSION_ID_PATTERNS:
        match = pattern.search(version_id)
        if not match:
            continue
        if loader in (ModLoader.FABRIC, ModLoader.QUILT):
            return match.group(2), loader, match.group(1)
        if loader == ModLoader.FORGE:
            return match.group(1), loader, match.group(2)
        if loader == ModLoader.NEOFORGE:
            nf_ver = match.group(1)
            # NeoForge version 21.1.x maps to MC 1.21.1; 20.4.x -> 1.20.4
            mc_match = re.match(r"^(\d+)\.(\d+)\.", nf_ver)
            mc_guess = f"1.{mc_match.group(1)}.{mc_match.group(2)}" if mc_match else ""
            if mc_guess.endswith(".0"):
                mc_guess = mc_guess[:-2]
            return mc_guess, loader, nf_ver

    mc_match = _MC_VERSION_RE.search(version_id)
    if mc_match:
        return mc_match.group(1), ModLoader.VANILLA, ""
    return "", ModLoader.UNKNOWN, ""


def inspect_version_json(versions_dir: Path, version_id: str) -> tuple[str, ModLoader, str, str]:
    """Inspect versions/<id>/<id>.json for MC version, loader, loader version, and Java version."""
    mc_ver, loader, loader_ver = parse_version_id_metadata(version_id)
    java_ver = ""

    json_path = versions_dir / version_id / f"{version_id}.json"
    if not json_path.is_file():
        return mc_ver, loader, loader_ver, java_ver

    try:
        data = json.loads(json_path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return mc_ver, loader, loader_ver, java_ver

    inherits = str(data.get("inheritsFrom", "")).strip()
    if inherits:
        mc_ver = inherits

    java_info = data.get("javaVersion")
    if isinstance(java_info, dict) and java_info.get("majorVersion"):
        java_ver = f"Java {java_info['majorVersion']}"

    main_class = str(data.get("mainClass", "")).lower()
    libraries = data.get("libraries") or []
    lib_names = [
        str(lib.get("name", "")) for lib in libraries if isinstance(lib, dict) and lib.get("name")
    ]

    if "quilt" in main_class or any("org.quiltmc:quilt-loader" in n for n in lib_names):
        loader = ModLoader.QUILT
        for n in lib_names:
            if "org.quiltmc:quilt-loader:" in n:
                loader_ver = n.split(":")[-1]
    elif "fabric" in main_class or any("net.fabricmc:fabric-loader" in n for n in lib_names):
        loader = ModLoader.FABRIC
        for n in lib_names:
            if "net.fabricmc:fabric-loader:" in n:
                loader_ver = n.split(":")[-1]
    elif "neoforged" in main_class or any(
        "net.neoforged:neoforge" in n or "net.neoforged.fancymodloader" in n for n in lib_names
    ):
        loader = ModLoader.NEOFORGE
        for n in lib_names:
            if "net.neoforged:neoforge:" in n:
                loader_ver = n.split(":")[-1]
    elif (
        "minecraftforge" in main_class
        or "modlauncher" in main_class
        or any("net.minecraftforge:forge" in n for n in lib_names)
    ):
        if loader != ModLoader.NEOFORGE:
            loader = ModLoader.FORGE
            for n in lib_names:
                if "net.minecraftforge:forge:" in n:
                    parts = n.split(":")[-1].split("-")
                    loader_ver = parts[-1] if parts else loader_ver

    # Also check parent vanilla version JSON for Java requirement if missing
    if not java_ver and inherits:
        parent_json = versions_dir / inherits / f"{inherits}.json"
        if parent_json.is_file():
            try:
                pdata = json.loads(parent_json.read_text(encoding="utf-8", errors="replace"))
                pjava = pdata.get("javaVersion")
                if isinstance(pjava, dict) and pjava.get("majorVersion"):
                    java_ver = f"Java {pjava['majorVersion']}"
            except (OSError, json.JSONDecodeError):
                pass

    return mc_ver, loader, loader_ver, java_ver


def inspect_versions_folder_best_hint(versions_dir: Path) -> tuple[str, ModLoader, str, str]:
    """Infer best-effort metadata from the most recently modified modded/vanilla folder in versions/."""
    if not versions_dir.is_dir():
        return "", ModLoader.UNKNOWN, "", ""

    candidates: list[tuple[int, float, str, ModLoader, str, str]] = []
    try:
        with os.scandir(versions_dir) as entries:
            for entry in entries:
                if not entry.is_dir(follow_symlinks=False):
                    continue
                mc_ver, loader, loader_ver, java_ver = inspect_version_json(versions_dir, entry.name)
                if not mc_ver and loader == ModLoader.UNKNOWN:
                    continue
                try:
                    mtime = entry.stat().st_mtime
                except OSError:
                    mtime = 0.0
                is_modded = 1 if loader in (
                    ModLoader.FABRIC,
                    ModLoader.FORGE,
                    ModLoader.NEOFORGE,
                    ModLoader.QUILT,
                ) else 0
                candidates.append((is_modded, mtime, mc_ver, loader, loader_ver, java_ver))
    except OSError:
        return "", ModLoader.UNKNOWN, "", ""

    if not candidates:
        return "", ModLoader.UNKNOWN, "", ""
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    _, _, mc_ver, loader, loader_ver, java_ver = candidates[0]
    return mc_ver, loader, loader_ver, java_ver


def inspect_latest_log_hints(root_dir: Path) -> tuple[str, ModLoader, str, str]:
    """Best-effort hint extraction from logs/latest.log for standalone/manual directories."""
    log_path = root_dir / "logs" / "latest.log"
    if not log_path.is_file():
        return "", ModLoader.UNKNOWN, "", ""

    try:
        # Read only the first 64 KB where loader startup banner appears
        with log_path.open("r", encoding="utf-8", errors="replace") as fh:
            head = fh.read(65536)
    except OSError:
        return "", ModLoader.UNKNOWN, "", ""

    mc_ver = ""
    loader = ModLoader.UNKNOWN
    loader_ver = ""
    java_ver = ""

    # Fabric: "Loading Minecraft 1.20.1 with Fabric Loader 0.15.11"
    m = re.search(r"Loading Minecraft\s+([^\s]+)\s+with Fabric Loader\s+([^\s]+)", head)
    if m:
        mc_ver, loader, loader_ver = m.group(1), ModLoader.FABRIC, m.group(2)

    # Quilt: "Loading Minecraft 1.20.1 with Quilt Loader 0.25.0"
    if loader == ModLoader.UNKNOWN:
        m = re.search(r"Loading Minecraft\s+([^\s]+)\s+with Quilt Loader\s+([^\s]+)", head)
        if m:
            mc_ver, loader, loader_ver = m.group(1), ModLoader.QUILT, m.group(2)

    # NeoForge: "NeoForge 21.1.42" / "--fml.mcVersion, 1.21.1"
    if loader == ModLoader.UNKNOWN:
        nf = re.search(r"NeoForge\s+([0-9]+\.[0-9]+\.[0-9A-Za-z._-]+)", head)
        if nf:
            loader, loader_ver = ModLoader.NEOFORGE, nf.group(1)
        mc_arg = re.search(r"--fml\.mcVersion[,\s]+([0-9]+\.[0-9]+(?:\.[0-9]+)?)", head)
        if mc_arg:
            mc_ver = mc_arg.group(1)

    # Forge: "Forge 47.2.0" or "fml.forgeVersion, 47.2.0"
    if loader == ModLoader.UNKNOWN:
        fg = re.search(
            r"(?:fml\.forgeVersion[,\s]+|MinecraftForge v)([0-9]+\.[0-9]+\.[0-9A-Za-z._-]+)", head
        )
        if fg:
            loader, loader_ver = ModLoader.FORGE, fg.group(1)
        mc_arg = re.search(r"--fml\.mcVersion[,\s]+([0-9]+\.[0-9]+(?:\.[0-9]+)?)", head)
        if mc_arg:
            mc_ver = mc_arg.group(1)

    j_match = re.search(r"Java\s+(?:version\s+)?([0-9]+(?:\.[0-9]+)*)", head)
    if j_match:
        java_ver = j_match.group(1)

    return mc_ver, loader, loader_ver, java_ver


def inspect_curseforge_instance_dir(instance_dir: Path) -> Optional[MinecraftInstance]:
    """Parse a CurseForge instance directory containing minecraftinstance.json."""
    meta_file = instance_dir / "minecraftinstance.json"
    if not meta_file.is_file():
        return None
    try:
        data = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None

    name = str(data.get("name") or instance_dir.name).strip()
    mc_ver = str(data.get("gameVersion") or "").strip()
    loader = ModLoader.UNKNOWN
    loader_ver = ""

    base_loader = data.get("baseModLoader")
    if isinstance(base_loader, dict):
        bl_name = str(base_loader.get("name") or "").strip()
        bl_type = base_loader.get("type")
        parsed_mc, parsed_loader, parsed_lver = parse_version_id_metadata(bl_name)
        if parsed_loader != ModLoader.UNKNOWN:
            loader = parsed_loader
            loader_ver = parsed_lver
            if not mc_ver and parsed_mc:
                mc_ver = parsed_mc
        elif bl_name:
            lower = bl_name.lower()
            if "neoforge" in lower:
                loader = ModLoader.NEOFORGE
                loader_ver = bl_name.split("-", 1)[-1]
            elif "forge" in lower:
                loader = ModLoader.FORGE
                loader_ver = bl_name.split("-", 1)[-1]
            elif "fabric" in lower:
                loader = ModLoader.FABRIC
                loader_ver = bl_name.split("-", 1)[-1]
            elif "quilt" in lower:
                loader = ModLoader.QUILT
                loader_ver = bl_name.split("-", 1)[-1]
        if loader == ModLoader.UNKNOWN and isinstance(bl_type, int):
            # CurseForge ModLoaderType enum: 1=Forge, 4=Fabric, 5=Quilt, 6=NeoForge
            loader = {
                1: ModLoader.FORGE,
                4: ModLoader.FABRIC,
                5: ModLoader.QUILT,
                6: ModLoader.NEOFORGE,
            }.get(bl_type, ModLoader.UNKNOWN)

    if not mc_ver or loader == ModLoader.UNKNOWN:
        h_mc, h_loader, h_lver, h_java = inspect_latest_log_hints(instance_dir)
        mc_ver = mc_ver or h_mc
        if loader == ModLoader.UNKNOWN:
            loader = h_loader
            loader_ver = loader_ver or h_lver
        java_ver = h_java
    else:
        java_ver = ""

    return MinecraftInstance(
        name=name,
        root_dir=str(instance_dir),
        mods_dir=str(instance_dir / "mods"),
        mc_version=mc_ver,
        loader=loader,
        loader_version=loader_ver,
        java_version=java_ver,
        launcher_type="curseforge",
        profile_id=instance_dir.name,
    )


def inspect_prism_instance_dir(
    instance_dir: Path,
    launcher_type: str = "prism",
) -> Optional[MinecraftInstance]:
    """Parse a Prism Launcher / MultiMC instance directory (mmc-pack.json + instance.cfg)."""
    mmc_pack = instance_dir / "mmc-pack.json"
    inst_cfg = instance_dir / "instance.cfg"
    if not mmc_pack.is_file() and not inst_cfg.is_file():
        return None

    # Prism / MultiMC stores game files in either `.minecraft` or `minecraft`
    game_dir = instance_dir / ".minecraft"
    if not game_dir.is_dir():
        alt = instance_dir / "minecraft"
        if alt.is_dir():
            game_dir = alt
        else:
            game_dir = instance_dir / ".minecraft"

    name = instance_dir.name
    if inst_cfg.is_file():
        try:
            for line in inst_cfg.read_text(encoding="utf-8", errors="replace").splitlines():
                if line.startswith("name="):
                    parsed_name = line.split("=", 1)[1].strip()
                    if parsed_name:
                        name = parsed_name
                    break
        except OSError:
            pass

    mc_ver = ""
    loader = ModLoader.VANILLA
    loader_ver = ""
    if mmc_pack.is_file():
        try:
            pack = json.loads(mmc_pack.read_text(encoding="utf-8", errors="replace"))
            for comp in pack.get("components") or []:
                if not isinstance(comp, dict):
                    continue
                uid = str(comp.get("uid") or "").strip().lower()
                ver = str(comp.get("version") or "").strip()
                if uid == "net.minecraft":
                    mc_ver = ver
                elif uid == "net.fabricmc.fabric-loader":
                    loader, loader_ver = ModLoader.FABRIC, ver
                elif uid == "org.quiltmc.quilt-loader":
                    loader, loader_ver = ModLoader.QUILT, ver
                elif uid == "net.neoforged":
                    loader, loader_ver = ModLoader.NEOFORGE, ver
                elif uid == "net.minecraftforge":
                    loader, loader_ver = ModLoader.FORGE, ver
        except (OSError, json.JSONDecodeError):
            pass

    h_mc, h_loader, h_lver, java_ver = inspect_latest_log_hints(game_dir)
    if not mc_ver:
        mc_ver = h_mc
    if loader == ModLoader.VANILLA and h_loader != ModLoader.UNKNOWN:
        loader, loader_ver = h_loader, h_lver

    return MinecraftInstance(
        name=name,
        root_dir=str(game_dir),
        mods_dir=str(game_dir / "mods"),
        mc_version=mc_ver,
        loader=loader,
        loader_version=loader_ver,
        java_version=java_ver,
        launcher_type=launcher_type,
        profile_id=instance_dir.name,
    )


def inspect_modrinth_profile_dir(profile_dir: Path) -> Optional[MinecraftInstance]:
    """Parse a Modrinth App profile directory (profile.json or mods + logs)."""
    profile_json = profile_dir / "profile.json"
    mods_dir = profile_dir / "mods"
    if not profile_json.is_file() and not mods_dir.is_dir():
        return None

    name = profile_dir.name
    mc_ver = ""
    loader = ModLoader.UNKNOWN
    loader_ver = ""

    if profile_json.is_file():
        try:
            data = json.loads(profile_json.read_text(encoding="utf-8", errors="replace"))
            name = str(data.get("name") or data.get("metadata", {}).get("name") or name).strip()
            mc_ver = str(
                data.get("game_version") or data.get("metadata", {}).get("game_version") or ""
            ).strip()
            raw_loader = str(
                data.get("loader") or data.get("metadata", {}).get("loader") or ""
            ).strip()
            if raw_loader:
                loader = ModLoader.from_str(raw_loader)
            loader_ver = str(
                data.get("loader_version")
                or data.get("metadata", {}).get("loader_version")
                or ""
            ).strip()
        except (OSError, json.JSONDecodeError):
            pass

    h_mc, h_loader, h_lver, java_ver = inspect_latest_log_hints(profile_dir)
    mc_ver = mc_ver or h_mc
    if loader == ModLoader.UNKNOWN:
        loader = h_loader
        loader_ver = loader_ver or h_lver

    return MinecraftInstance(
        name=name,
        root_dir=str(profile_dir),
        mods_dir=str(mods_dir),
        mc_version=mc_ver,
        loader=loader,
        loader_version=loader_ver,
        java_version=java_ver,
        launcher_type="modrinth",
        profile_id=profile_dir.name,
    )


def inspect_atlauncher_instance_dir(instance_dir: Path) -> Optional[MinecraftInstance]:
    """Parse an ATLauncher instance directory (instance.json)."""
    meta_file = instance_dir / "instance.json"
    if not meta_file.is_file():
        return None
    try:
        data = json.loads(meta_file.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        return None

    launcher_meta = data.get("launcher")
    if not isinstance(launcher_meta, dict):
        return None

    name = str(launcher_meta.get("name") or instance_dir.name).strip()
    mc_ver = str(data.get("id") or "").strip()
    loader = ModLoader.VANILLA
    loader_ver = ""
    lv = launcher_meta.get("loaderVersion")
    if isinstance(lv, dict):
        ltype = str(lv.get("type") or "").strip()
        if ltype:
            loader = ModLoader.from_str(ltype)
        loader_ver = str(lv.get("version") or "").strip()

    h_mc, h_loader, h_lver, java_ver = inspect_latest_log_hints(instance_dir)
    mc_ver = mc_ver or h_mc
    if loader == ModLoader.VANILLA and h_loader != ModLoader.UNKNOWN:
        loader, loader_ver = h_loader, h_lver

    return MinecraftInstance(
        name=name,
        root_dir=str(instance_dir),
        mods_dir=str(instance_dir / "mods"),
        mc_version=mc_ver,
        loader=loader,
        loader_version=loader_ver,
        java_version=java_ver,
        launcher_type="atlauncher",
        profile_id=instance_dir.name,
    )


def detect_minecraft_root_dir(
    minecraft_dir: Path,
    launcher_type: str = "default",
) -> list[MinecraftInstance]:
    """Inspect any .minecraft-style directory (launcher_profiles.json, versions/, logs/)."""
    if not minecraft_dir.is_dir():
        return []

    versions_dir = minecraft_dir / "versions"
    profiles_file = minecraft_dir / "launcher_profiles.json"
    if not profiles_file.is_file():
        alt = minecraft_dir / "launcher_profiles_microsoft_store.json"
        if alt.is_file():
            profiles_file = alt

    discovered: list[MinecraftInstance] = []
    seen_mods_dirs: set[str] = set()

    if profiles_file.is_file():
        try:
            raw = json.loads(profiles_file.read_text(encoding="utf-8", errors="replace"))
            profiles = raw.get("profiles", {})
            if isinstance(profiles, dict):
                for profile_key, prof in profiles.items():
                    if not isinstance(prof, dict):
                        continue
                    last_version = str(prof.get("lastVersionId", "")).strip()
                    if last_version in ("latest-release", "latest-snapshot"):
                        continue
                    game_dir_raw = str(prof.get("gameDir", "")).strip()
                    root_dir = Path(game_dir_raw).expanduser() if game_dir_raw else minecraft_dir
                    mods_dir = root_dir / "mods"
                    mods_key = _norm_path_key(mods_dir)

                    mc_ver, loader, loader_ver, java_ver = inspect_version_json(
                        versions_dir, last_version
                    )

                    # Prefer modded profiles when multiple profiles share the same mods dir
                    if mods_key in seen_mods_dirs:
                        if loader in (
                            ModLoader.FABRIC,
                            ModLoader.FORGE,
                            ModLoader.NEOFORGE,
                            ModLoader.QUILT,
                        ):
                            for idx, existing in enumerate(discovered):
                                if _norm_path_key(existing.mods_dir) == mods_key and existing.loader in (
                                    ModLoader.VANILLA,
                                    ModLoader.UNKNOWN,
                                ):
                                    discovered[idx] = MinecraftInstance(
                                        name=str(
                                            prof.get("name") or f"Minecraft ({last_version})"
                                        ).strip(),
                                        root_dir=str(root_dir),
                                        mods_dir=str(mods_dir),
                                        mc_version=mc_ver,
                                        loader=loader,
                                        loader_version=loader_ver,
                                        java_version=java_ver,
                                        launcher_type=launcher_type,
                                        profile_id=str(profile_key),
                                    )
                                    break
                        continue

                    seen_mods_dirs.add(mods_key)
                    name = str(prof.get("name") or last_version or "Default Minecraft").strip()
                    discovered.append(
                        MinecraftInstance(
                            name=name,
                            root_dir=str(root_dir),
                            mods_dir=str(mods_dir),
                            mc_version=mc_ver,
                            loader=loader,
                            loader_version=loader_ver,
                            java_version=java_ver,
                            launcher_type=launcher_type,
                            profile_id=str(profile_key),
                        )
                    )
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Failed reading %s: %s", profiles_file, exc)

    # Fallback: if no usable profiles were parsed, inspect versions/ and logs/latest.log
    if not discovered:
        mc_ver, loader, loader_ver, java_ver = inspect_latest_log_hints(minecraft_dir)
        if not mc_ver or loader == ModLoader.UNKNOWN:
            v_mc, v_loader, v_lver, v_java = inspect_versions_folder_best_hint(versions_dir)
            mc_ver = mc_ver or v_mc
            if loader == ModLoader.UNKNOWN:
                loader = v_loader
                loader_ver = loader_ver or v_lver
            java_ver = java_ver or v_java

        if launcher_type == "default":
            label = "Default Minecraft (.minecraft)"
        else:
            path_low = str(minecraft_dir).lower()
            if ".tlauncher" in path_low or "tlauncher" in path_low:
                label = "TLauncher Minecraft"
            elif minecraft_dir.name.lower() in (".minecraft", "minecraft", "game"):
                drive_or_parent = minecraft_dir.drive or minecraft_dir.parent.name
                label = f"Minecraft ({drive_or_parent})" if drive_or_parent else "Minecraft"
            else:
                label = minecraft_dir.name
        discovered.append(
            MinecraftInstance(
                name=label,
                root_dir=str(minecraft_dir),
                mods_dir=str(minecraft_dir / "mods"),
                mc_version=mc_ver,
                loader=loader,
                loader_version=loader_ver,
                java_version=java_ver,
                launcher_type=launcher_type,
                profile_id="default",
            )
        )

    return discovered


class BaseInstanceDetector(ABC):
    """Extension point for launcher-specific Minecraft instance detectors."""

    launcher_type: str = "generic"

    @abstractmethod
    def detect(self) -> list[MinecraftInstance]:
        """Discover Minecraft instances managed by this launcher."""


class DefaultMinecraftDetector(BaseInstanceDetector):
    """Detects instances and custom-gameDir profiles in the official .minecraft folder."""

    launcher_type = "default"

    def __init__(self, minecraft_dir: Optional[Path] = None) -> None:
        self.minecraft_dir = Path(minecraft_dir) if minecraft_dir else get_default_minecraft_dir()

    def detect(self) -> list[MinecraftInstance]:
        return detect_minecraft_root_dir(self.minecraft_dir, launcher_type=self.launcher_type)


class ModrinthAppDetector(BaseInstanceDetector):
    """Detects Minecraft profiles managed by Modrinth App (including custom directories)."""

    launcher_type = "modrinth"

    def __init__(
        self,
        roots: Optional[list[Path]] = None,
        drives_provider: Callable[[], list[Path]] = get_available_drives,
    ) -> None:
        self._explicit_roots = roots
        self._drives_provider = drives_provider

    def _candidate_base_dirs(self) -> list[Path]:
        if self._explicit_roots is not None:
            return list(self._explicit_roots)

        bases: list[Path] = []
        if os.name == "nt":
            appdata = os.getenv("APPDATA")
            local_appdata = os.getenv("LOCALAPPDATA")
            if appdata:
                bases.append(Path(appdata) / "ModrinthApp")
                bases.append(Path(appdata) / "com.modrinth.theseus")
            if local_appdata:
                bases.append(Path(local_appdata) / "ModrinthApp")
            for drive in self._drives_provider():
                for rel in ("ModrinthApp", "Games\\ModrinthApp", "Minecraft\\ModrinthApp"):
                    bases.append(drive / rel)
        else:
            bases.append(Path.home() / ".config" / "com.modrinth.theseus")
            bases.append(Path.home() / ".local" / "share" / "ModrinthApp")
        return bases

    def _read_custom_profile_root(self, base_dir: Path) -> Optional[Path]:
        # Modrinth App v0.8+ stores custom_dir in app.db -> settings table
        app_db = base_dir / "app.db"
        if app_db.is_file():
            try:
                conn = sqlite3.connect(f"file:{app_db}?mode=ro", uri=True, timeout=2.0)
                try:
                    row = conn.execute("SELECT custom_dir FROM settings LIMIT 1").fetchone()
                    if row and row[0]:
                        p = Path(str(row[0])).expanduser()
                        if p.is_dir():
                            return p
                finally:
                    conn.close()
            except sqlite3.Error:
                pass
        # Older Modrinth App versions stored settings.json
        settings_json = base_dir / "settings.json"
        if settings_json.is_file():
            try:
                data = json.loads(settings_json.read_text(encoding="utf-8", errors="replace"))
                custom = str(data.get("custom_dir") or "").strip()
                if custom:
                    p = Path(custom).expanduser()
                    if p.is_dir():
                        return p
            except (OSError, json.JSONDecodeError):
                pass
        return None

    def detect(self) -> list[MinecraftInstance]:
        profile_roots: list[Path] = []
        seen_roots: set[str] = set()

        for base in self._candidate_base_dirs():
            if not base.is_dir():
                continue
            for cand in (base / "profiles", base):
                if cand.is_dir() and cand.name.lower() == "profiles":
                    key = _norm_path_key(cand)
                    if key not in seen_roots:
                        seen_roots.add(key)
                        profile_roots.append(cand)
            custom_base = self._read_custom_profile_root(base)
            if custom_base is not None:
                for cand in (custom_base / "profiles", custom_base):
                    if cand.is_dir() and cand.name.lower() == "profiles":
                        key = _norm_path_key(cand)
                        if key not in seen_roots:
                            seen_roots.add(key)
                            profile_roots.append(cand)

        discovered: list[MinecraftInstance] = []
        for prof_root in profile_roots:
            try:
                with os.scandir(prof_root) as entries:
                    for entry in entries:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        inst = inspect_modrinth_profile_dir(Path(entry.path))
                        if inst is not None:
                            discovered.append(inst)
            except OSError:
                continue
        return discovered


class CurseForgeDetector(BaseInstanceDetector):
    """Detects Minecraft instances managed by CurseForge across user profile and all drives."""

    launcher_type = "curseforge"

    def __init__(
        self,
        instances_roots: Optional[list[Path]] = None,
        drives_provider: Callable[[], list[Path]] = get_available_drives,
    ) -> None:
        self._explicit_roots = instances_roots
        self._drives_provider = drives_provider

    def _candidate_instances_dirs(self) -> list[Path]:
        if self._explicit_roots is not None:
            return list(self._explicit_roots)

        roots: list[Path] = [Path.home() / "curseforge" / "minecraft" / "Instances"]
        if os.name == "nt":
            for drive in self._drives_provider():
                for rel in (
                    "curseforge\\minecraft\\Instances",
                    "CurseForge\\Instances",
                    "Games\\curseforge\\minecraft\\Instances",
                    "Games\\CurseForge\\Instances",
                    "Minecraft\\CurseForge\\Instances",
                ):
                    roots.append(drive / rel)
        return roots

    def detect(self) -> list[MinecraftInstance]:
        discovered: list[MinecraftInstance] = []
        seen_roots: set[str] = set()
        for inst_root in self._candidate_instances_dirs():
            if not inst_root.is_dir():
                continue
            key = _norm_path_key(inst_root)
            if key in seen_roots:
                continue
            seen_roots.add(key)
            try:
                with os.scandir(inst_root) as entries:
                    for entry in entries:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        inst = inspect_curseforge_instance_dir(Path(entry.path))
                        if inst is not None:
                            discovered.append(inst)
            except OSError:
                continue
        return discovered


class PrismMultiMCDetector(BaseInstanceDetector):
    """Detects instances managed by Prism Launcher and MultiMC (including custom InstanceDir)."""

    launcher_type = "prism"

    def __init__(
        self,
        base_dirs: Optional[list[tuple[Path, str]]] = None,
        drives_provider: Callable[[], list[Path]] = get_available_drives,
    ) -> None:
        self._explicit_bases = base_dirs
        self._drives_provider = drives_provider

    def _candidate_bases(self) -> list[tuple[Path, str]]:
        if self._explicit_bases is not None:
            return list(self._explicit_bases)

        bases: list[tuple[Path, str]] = []
        if os.name == "nt":
            appdata = os.getenv("APPDATA")
            local_appdata = os.getenv("LOCALAPPDATA")
            if appdata:
                bases.append((Path(appdata) / "PrismLauncher", "prism"))
                bases.append((Path(appdata) / "PolyMC", "polymc"))
                bases.append((Path(appdata) / "MultiMC", "multimc"))
            if local_appdata:
                bases.append((Path(local_appdata) / "Programs" / "PrismLauncher", "prism"))
            for drive in self._drives_provider():
                for rel, ltype in (
                    ("PrismLauncher", "prism"),
                    ("Games\\PrismLauncher", "prism"),
                    ("Minecraft\\PrismLauncher", "prism"),
                    ("PolyMC", "polymc"),
                    ("Games\\PolyMC", "polymc"),
                    ("MultiMC", "multimc"),
                    ("Games\\MultiMC", "multimc"),
                ):
                    bases.append((drive / rel, ltype))
        else:
            bases.append((Path.home() / ".local" / "share" / "PrismLauncher", "prism"))
            bases.append((Path.home() / ".local" / "share" / "multimc", "multimc"))
        return bases

    def _resolve_instances_dir(self, base: Path, ltype: str) -> list[Path]:
        found: list[Path] = []
        default_inst = base / "instances"
        if default_inst.is_dir():
            found.append(default_inst)

        cfg_name = {
            "prism": "prismlauncher.cfg",
            "polymc": "polymc.cfg",
            "multimc": "multimc.cfg",
        }.get(ltype, "prismlauncher.cfg")
        cfg_file = base / cfg_name
        if cfg_file.is_file():
            try:
                parser = configparser.ConfigParser(interpolation=None)
                parser.read_string(cfg_file.read_text(encoding="utf-8", errors="replace"))
                raw_dir = parser.get("General", "InstanceDir", fallback="").strip()
                if raw_dir:
                    cand = Path(raw_dir).expanduser()
                    if not cand.is_absolute():
                        cand = (base / cand).resolve()
                    if cand.is_dir() and _norm_path_key(cand) != _norm_path_key(default_inst):
                        found.append(cand)
            except (OSError, configparser.Error):
                pass
        return found

    def detect(self) -> list[MinecraftInstance]:
        discovered: list[MinecraftInstance] = []
        seen_roots: set[str] = set()
        for base, ltype in self._candidate_bases():
            if not base.is_dir():
                continue
            for inst_root in self._resolve_instances_dir(base, ltype):
                key = _norm_path_key(inst_root)
                if key in seen_roots:
                    continue
                seen_roots.add(key)
                try:
                    with os.scandir(inst_root) as entries:
                        for entry in entries:
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            inst = inspect_prism_instance_dir(Path(entry.path), launcher_type=ltype)
                            if inst is not None:
                                discovered.append(inst)
                except OSError:
                    continue
        return discovered


class ATLauncherDetector(BaseInstanceDetector):
    """Detects instances managed by ATLauncher across user profile and all drives."""

    launcher_type = "atlauncher"

    def __init__(
        self,
        instances_roots: Optional[list[Path]] = None,
        drives_provider: Callable[[], list[Path]] = get_available_drives,
    ) -> None:
        self._explicit_roots = instances_roots
        self._drives_provider = drives_provider

    def _candidate_instances_dirs(self) -> list[Path]:
        if self._explicit_roots is not None:
            return list(self._explicit_roots)

        roots: list[Path] = []
        if os.name == "nt":
            appdata = os.getenv("APPDATA")
            if appdata:
                roots.append(Path(appdata) / "ATLauncher" / "instances")
            for drive in self._drives_provider():
                for rel in ("ATLauncher\\instances", "Games\\ATLauncher\\instances"):
                    roots.append(drive / rel)
        else:
            roots.append(Path.home() / ".local" / "share" / "ATLauncher" / "instances")
        return roots

    def detect(self) -> list[MinecraftInstance]:
        discovered: list[MinecraftInstance] = []
        seen_roots: set[str] = set()
        for inst_root in self._candidate_instances_dirs():
            if not inst_root.is_dir():
                continue
            key = _norm_path_key(inst_root)
            if key in seen_roots:
                continue
            seen_roots.add(key)
            try:
                with os.scandir(inst_root) as entries:
                    for entry in entries:
                        if not entry.is_dir(follow_symlinks=False):
                            continue
                        inst = inspect_atlauncher_instance_dir(Path(entry.path))
                        if inst is not None:
                            discovered.append(inst)
            except OSError:
                continue
        return discovered


class MultiDriveMinecraftScanner(BaseInstanceDetector):
    """Bounded scanner across all fixed/removable drives (C:, D:, E:, ...) for custom/moved installs.

    Catches installations that live on secondary drives (e.g. D:\\.minecraft, D:\\Games\\Minecraft,
    E:\\Modpacks\\MyPack, portable Prism/CurseForge/Modrinth/TLauncher/SKlauncher folders)
    while skipping OS/dev directories and staying within a strict time budget.
    """

    launcher_type = "detected"

    def __init__(
        self,
        drives_provider: Callable[[], list[Path]] = get_available_drives,
        max_depth: int = 4,
        time_budget_seconds: float = 5.0,
        max_visited_dirs: int = 6000,
        scan_roots_override: Optional[list[Path]] = None,
    ) -> None:
        self._drives_provider = drives_provider
        self.max_depth = max_depth
        self.time_budget_seconds = time_budget_seconds
        self.max_visited_dirs = max_visited_dirs
        self._scan_roots_override = scan_roots_override
        self.last_scanned_drives: list[str] = []

    def _build_scan_roots(self) -> list[tuple[Path, int]]:
        if self._scan_roots_override is not None:
            self.last_scanned_drives = [str(p) for p in self._scan_roots_override]
            return [(p, self.max_depth) for p in self._scan_roots_override if p.is_dir()]

        secondary_roots: list[tuple[Path, int]] = []
        primary_roots: list[tuple[Path, int]] = []
        drives = self._drives_provider()
        self.last_scanned_drives = [str(d) for d in drives]

        system_drive = os.path.normcase(os.getenv("SystemDrive", "C:") + "\\")
        home = Path.home()

        for drive in drives:
            d_norm = os.path.normcase(str(drive))
            if os.name == "nt" and d_norm == system_drive:
                # Check common launcher folders inside AppData Roaming/Local (keyword-filtered, fast)
                for app_root in (home / "AppData" / "Roaming", home / "AppData" / "Local"):
                    if not app_root.is_dir():
                        continue
                    try:
                        with os.scandir(app_root) as entries:
                            for entry in entries:
                                if not entry.is_dir(follow_symlinks=False):
                                    continue
                                low = entry.name.lower()
                                if any(kw in low for kw in _PRIORITY_DIR_KEYWORDS):
                                    primary_roots.append((Path(entry.path), 3))
                    except OSError:
                        pass

                # Check user home folders (Desktop, Documents, Downloads, Games, curseforge, etc.)
                # Note: AppData is skipped via _SKIP_DIR_NAMES since we already scanned MC folders in it above
                if home.is_dir():
                    primary_roots.append((home, 3))

                # Also inspect top-level custom folders on C:\ (e.g. C:\Games, C:\Minecraft, C:\.minecraft)
                try:
                    with os.scandir(drive) as entries:
                        for entry in entries:
                            if not entry.is_dir(follow_symlinks=False):
                                continue
                            low = entry.name.lower()
                            if low in _SKIP_DIR_NAMES or low in (
                                "users",
                                "program files",
                                "program files (x86)",
                            ):
                                continue
                            primary_roots.append((Path(entry.path), self.max_depth - 1))
                except OSError:
                    pass
            else:
                # Secondary drives (D:\, E:\, F:\, ...): scan FIRST so non-C: installs are never starved!
                secondary_roots.append((drive, self.max_depth))

        return secondary_roots + primary_roots

    def _has_jar_files(self, mods_dir: Path) -> bool:
        try:
            with os.scandir(mods_dir) as entries:
                for entry in entries:
                    if entry.is_file(follow_symlinks=False):
                        low = entry.name.lower()
                        if low.endswith(".jar") or low.endswith(".jar.disabled"):
                            return True
        except OSError:
            pass
        return False

    def _inspect_directory_if_minecraft(
        self,
        directory: Path,
        child_names_lower: set[str],
    ) -> list[MinecraftInstance]:
        # 1. Launcher-specific metadata files anywhere on any drive
        if "minecraftinstance.json" in child_names_lower:
            inst = inspect_curseforge_instance_dir(directory)
            if inst is not None:
                return [inst]

        if "mmc-pack.json" in child_names_lower or "instance.cfg" in child_names_lower:
            inst = inspect_prism_instance_dir(directory, launcher_type="prism")
            if inst is not None:
                return [inst]

        if "instance.json" in child_names_lower:
            inst = inspect_atlauncher_instance_dir(directory)
            if inst is not None:
                return [inst]

        if "profile.json" in child_names_lower and "mods" in child_names_lower:
            inst = inspect_modrinth_profile_dir(directory)
            if inst is not None:
                return [inst]

        # 2. Official / custom / TLauncher / SKlauncher .minecraft directory
        if (
            "launcher_profiles.json" in child_names_lower
            or "launcher_profiles_microsoft_store.json" in child_names_lower
            or (
                directory.name.lower() == ".minecraft"
                and bool(child_names_lower & (_MC_ROOT_MARKERS | {"mods"}))
            )
        ):
            return detect_minecraft_root_dir(directory, launcher_type="detected")

        # 3. Generic Minecraft instance folder: has `mods/` + MC marker or .jar mod files
        if "mods" in child_names_lower:
            mods_path = directory / "mods"
            if mods_path.is_dir():
                has_marker = bool(child_names_lower & _MC_ROOT_MARKERS)
                if has_marker or self._has_jar_files(mods_path):
                    mc_ver, loader, loader_ver, java_ver = inspect_latest_log_hints(directory)
                    if not mc_ver or loader == ModLoader.UNKNOWN:
                        v_mc, v_loader, v_lver, v_java = inspect_versions_folder_best_hint(
                            directory / "versions"
                        )
                        mc_ver = mc_ver or v_mc
                        if loader == ModLoader.UNKNOWN:
                            loader = v_loader
                            loader_ver = loader_ver or v_lver
                        java_ver = java_ver or v_java
                    path_low = str(directory).lower()
                    if ".tlauncher" in path_low or "tlauncher" in path_low:
                        gen_name = "TLauncher Minecraft"
                    elif directory.name.lower() in ("game", ".minecraft", "minecraft"):
                        drive_or_parent = directory.parent.name or directory.drive
                        gen_name = f"Minecraft ({drive_or_parent})" if drive_or_parent else "Minecraft"
                    else:
                        gen_name = directory.name or "Minecraft Instance"
                    return [
                        MinecraftInstance(
                            name=gen_name,
                            root_dir=str(directory),
                            mods_dir=str(mods_path),
                            mc_version=mc_ver,
                            loader=loader,
                            loader_version=loader_ver,
                            java_version=java_ver,
                            launcher_type="detected",
                        )
                    ]

        return []

    def detect(self, time_budget_override: Optional[float] = None) -> list[MinecraftInstance]:
        budget = time_budget_override if time_budget_override is not None else self.time_budget_seconds
        deadline = time.monotonic() + max(0.5, budget)
        discovered: list[MinecraftInstance] = []
        visited_dirs: set[str] = set()

        # BFS queue ensures shallow folders across EVERY drive (D:, E:, C:, ...) are scanned evenly
        queue: deque[tuple[Path, int]] = deque(self._build_scan_roots())

        while queue and time.monotonic() < deadline and len(visited_dirs) < self.max_visited_dirs:
            current_dir, depth_left = queue.popleft()
            key = _norm_path_key(current_dir)
            if key in visited_dirs:
                continue
            visited_dirs.add(key)

            try:
                priority_subdirs: list[Path] = []
                normal_subdirs: list[Path] = []
                child_names_lower: set[str] = set()
                with os.scandir(current_dir) as entries:
                    for entry in entries:
                        low = entry.name.lower()
                        child_names_lower.add(low)
                        if entry.is_dir(follow_symlinks=False):
                            if low in _SKIP_DIR_NAMES:
                                continue
                            # Skip hidden dot-directories EXCEPT known Minecraft launcher folders
                            if low.startswith(".") and low not in (
                                ".minecraft",
                                ".modrinth",
                                ".prismlauncher",
                                ".technic",
                                ".ftba",
                                ".tlauncher",
                            ):
                                continue
                            p = Path(entry.path)
                            if any(kw in low for kw in _PRIORITY_DIR_KEYWORDS):
                                priority_subdirs.append(p)
                            else:
                                normal_subdirs.append(p)
            except OSError:
                continue

            found_here = self._inspect_directory_if_minecraft(current_dir, child_names_lower)
            if found_here:
                discovered.extend(found_here)
                # No need to descend into saves/mods/versions/assets inside an already-matched instance
                continue

            if depth_left > 0:
                for sub in priority_subdirs:
                    queue.appendleft((sub, depth_left - 1))
                for sub in normal_subdirs:
                    queue.append((sub, depth_left - 1))

        return discovered


class InstanceManager:
    """Manages Minecraft instances persisted in SQLite and discovered via detectors."""

    def __init__(
        self,
        db: DatabaseManager,
        detectors: Optional[list[BaseInstanceDetector]] = None,
    ) -> None:
        self.db = db
        self._multi_drive_scanner = MultiDriveMinecraftScanner()
        self.detectors: list[BaseInstanceDetector] = (
            detectors
            if detectors is not None
            else [
                DefaultMinecraftDetector(),
                ModrinthAppDetector(),
                CurseForgeDetector(),
                PrismMultiMCDetector(),
                ATLauncherDetector(),
                self._multi_drive_scanner,
            ]
        )
        self._cached_system_java: Optional[str] = None
        self.last_scanned_drives: list[str] = []

    def register_detector(self, detector: BaseInstanceDetector) -> None:
        """Register an additional launcher instance detector."""
        self.detectors.append(detector)

    def get_system_java_version(self) -> str:
        if self._cached_system_java is None:
            self._cached_system_java = detect_system_java_version()
        return self._cached_system_java

    def auto_detect_instances(
        self,
        *,
        time_budget_seconds: Optional[float] = None,
    ) -> list[MinecraftInstance]:
        """Run all registered detectors across all available drives and upsert discovered instances."""
        found: list[MinecraftInstance] = []
        seen_mods_keys: set[str] = set()
        self.last_scanned_drives = [str(d) for d in get_available_drives()]

        for detector in self.detectors:
            try:
                if isinstance(detector, MultiDriveMinecraftScanner) and time_budget_seconds is not None:
                    detected_batch = detector.detect(time_budget_override=time_budget_seconds)
                else:
                    detected_batch = detector.detect()

                if isinstance(detector, MultiDriveMinecraftScanner) and detector.last_scanned_drives:
                    self.last_scanned_drives = list(detector.last_scanned_drives)

                for inst in detected_batch:
                    mods_key = _norm_path_key(inst.mods_dir)
                    if mods_key in seen_mods_keys:
                        continue
                    seen_mods_keys.add(mods_key)

                    if not inst.java_version:
                        sys_java = self.get_system_java_version()
                        if sys_java:
                            inst.java_version = sys_java
                    saved = self.db.upsert_instance(inst)
                    found.append(saved)
            except Exception as exc:
                logger.warning("Detector %s failed: %s", detector.launcher_type, exc)

        # Ensure an active instance is selected if any exist
        if found and self.db.get_active_instance() is None:
            if found[0].id is not None:
                self.db.set_active_instance(found[0].id)
                found[0].is_active = True

        return self.db.list_instances()

    def add_manual_instance(
        self,
        directory: Path,
        name: Optional[str] = None,
        mc_version: str = "",
        loader: ModLoader = ModLoader.UNKNOWN,
        loader_version: str = "",
        java_version: str = "",
    ) -> MinecraftInstance:
        """Register a user-selected Minecraft instance directory or mods folder."""
        path = Path(directory).expanduser().resolve()
        if not path.exists() or not path.is_dir():
            raise FileNotFoundError(f"Selected directory does not exist: {path}")

        # Accept either a Minecraft root dir or a direct `mods` directory
        if path.name.lower() == "mods":
            mods_dir = path
            root_dir = path.parent
        else:
            root_dir = path
            mods_dir = root_dir / "mods"

        # Best-effort auto-inference if caller left fields blank
        hint_mc, hint_loader, hint_loader_ver, hint_java = inspect_latest_log_hints(root_dir)
        if not hint_mc or hint_loader == ModLoader.UNKNOWN:
            v_mc, v_loader, v_lver, v_java = inspect_versions_folder_best_hint(root_dir / "versions")
            hint_mc = hint_mc or v_mc
            if hint_loader == ModLoader.UNKNOWN:
                hint_loader = v_loader
                hint_loader_ver = hint_loader_ver or v_lver
            hint_java = hint_java or v_java

        final_mc = mc_version.strip() or hint_mc
        final_loader = loader if loader != ModLoader.UNKNOWN else hint_loader
        final_loader_ver = loader_version.strip() or hint_loader_ver
        final_java = java_version.strip() or hint_java or self.get_system_java_version()

        inst = MinecraftInstance(
            name=(name or root_dir.name or "Custom Minecraft Instance").strip(),
            root_dir=str(root_dir),
            mods_dir=str(mods_dir),
            mc_version=final_mc,
            loader=final_loader,
            loader_version=final_loader_ver,
            java_version=final_java,
            launcher_type="manual",
        )
        saved = self.db.upsert_instance(inst)
        if self.db.get_active_instance() is None and saved.id is not None:
            self.db.set_active_instance(saved.id)
            saved.is_active = True
        return saved

    def list_instances(self) -> list[MinecraftInstance]:
        return self.db.list_instances()

    def get_instance(self, instance_id: int) -> Optional[MinecraftInstance]:
        return self.db.get_instance(instance_id)

    def get_active_instance(self) -> Optional[MinecraftInstance]:
        return self.db.get_active_instance()

    def switch_instance(self, instance_id: int) -> MinecraftInstance:
        inst = self.db.get_instance(instance_id)
        if inst is None:
            raise ValueError(f"Instance {instance_id} not found")
        self.db.set_active_instance(instance_id)
        inst.is_active = True
        return inst

    def update_instance_metadata(
        self,
        instance_id: int,
        *,
        name: Optional[str] = None,
        mc_version: Optional[str] = None,
        loader: Optional[ModLoader] = None,
        loader_version: Optional[str] = None,
        java_version: Optional[str] = None,
    ) -> MinecraftInstance:
        inst = self.db.get_instance(instance_id)
        if inst is None:
            raise ValueError(f"Instance {instance_id} not found")
        if name is not None and name.strip():
            inst.name = name.strip()
        if mc_version is not None:
            inst.mc_version = mc_version.strip()
        if loader is not None:
            inst.loader = loader
        if loader_version is not None:
            inst.loader_version = loader_version.strip()
        if java_version is not None:
            inst.java_version = java_version.strip()
        return self.db.update_instance(inst)

    def remove_instance(self, instance_id: int) -> None:
        """Remove an instance entry from ModAnvil's database without deleting disk files."""
        self.db.delete_instance(instance_id)
        remaining = self.db.list_instances()
        if remaining and self.db.get_active_instance() is None and remaining[0].id is not None:
            self.db.set_active_instance(remaining[0].id)
