"""Minecraft Java Edition instance detection and management.

Designed with a provider abstraction (`BaseInstanceDetector`) so support for
Prism Launcher, Modrinth App, and CurseForge launcher instances can be plugged
in without modifying existing instance management code.
"""

from __future__ import annotations

import json
import logging
import os
import re
import subprocess
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Optional

from database.database_manager import DatabaseManager
from database.models import MinecraftInstance, ModLoader

logger = logging.getLogger(__name__)


_VERSION_ID_PATTERNS: list[tuple[ModLoader, re.Pattern[str]]] = [
    (ModLoader.FABRIC, re.compile(r"fabric-loader-([0-9A-Za-z._+-]+)-([0-9]+\.[0-9]+(?:\.[0-9]+)?(?:[-_a-zA-Z0-9.]*)?)", re.IGNORECASE)),
    (ModLoader.QUILT, re.compile(r"quilt-loader-([0-9A-Za-z._+-]+)-([0-9]+\.[0-9]+(?:\.[0-9]+)?(?:[-_a-zA-Z0-9.]*)?)", re.IGNORECASE)),
    (ModLoader.NEOFORGE, re.compile(r"neoforge-([0-9A-Za-z._+-]+)", re.IGNORECASE)),
    (ModLoader.FORGE, re.compile(r"([0-9]+\.[0-9]+(?:\.[0-9]+)?)-forge-([0-9A-Za-z._+-]+)", re.IGNORECASE)),
    (ModLoader.FORGE, re.compile(r"forge-([0-9]+\.[0-9]+(?:\.[0-9]+)?)-([0-9A-Za-z._+-]+)", re.IGNORECASE)),
]

_MC_VERSION_RE = re.compile(r"\b(1\.\d+(?:\.\d+)?(?:-pre\d+|-rc\d+)?)\b")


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
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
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
    elif "neoforged" in main_class or any("net.neoforged:neoforge" in n or "net.neoforged.fancymodloader" in n for n in lib_names):
        loader = ModLoader.NEOFORGE
        for n in lib_names:
            if "net.neoforged:neoforge:" in n:
                loader_ver = n.split(":")[-1]
    elif "minecraftforge" in main_class or "modlauncher" in main_class or any("net.minecraftforge:forge" in n for n in lib_names):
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
        fg = re.search(r"(?:fml\.forgeVersion[,\s]+|MinecraftForge v)([0-9]+\.[0-9]+\.[0-9A-Za-z._-]+)", head)
        if fg:
            loader, loader_ver = ModLoader.FORGE, fg.group(1)
        mc_arg = re.search(r"--fml\.mcVersion[,\s]+([0-9]+\.[0-9]+(?:\.[0-9]+)?)", head)
        if mc_arg:
            mc_ver = mc_arg.group(1)

    j_match = re.search(r"Java\s+(?:version\s+)?([0-9]+(?:\.[0-9]+)*)", head)
    if j_match:
        java_ver = j_match.group(1)

    return mc_ver, loader, loader_ver, java_ver


class BaseInstanceDetector(ABC):
    """Extension point for launcher-specific Minecraft instance detectors.

    Future detectors (PrismLauncherDetector, ModrinthAppDetector, CurseForgeDetector)
    can subclass this interface and be registered with InstanceManager.
    """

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
        if not self.minecraft_dir.is_dir():
            return []

        versions_dir = self.minecraft_dir / "versions"
        profiles_file = self.minecraft_dir / "launcher_profiles.json"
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
                        root_dir = Path(game_dir_raw).expanduser() if game_dir_raw else self.minecraft_dir
                        mods_dir = root_dir / "mods"
                        mods_key = str(mods_dir.resolve()) if mods_dir.exists() else str(mods_dir)

                        mc_ver, loader, loader_ver, java_ver = inspect_version_json(
                            versions_dir, last_version
                        )

                        # Prefer modded profiles when multiple profiles share the default .minecraft mods dir
                        if mods_key in seen_mods_dirs:
                            if loader in (ModLoader.FABRIC, ModLoader.FORGE, ModLoader.NEOFORGE, ModLoader.QUILT):
                                for idx, existing in enumerate(discovered):
                                    existing_key = (
                                        str(Path(existing.mods_dir).resolve())
                                        if Path(existing.mods_dir).exists()
                                        else existing.mods_dir
                                    )
                                    if existing_key == mods_key and existing.loader in (
                                        ModLoader.VANILLA,
                                        ModLoader.UNKNOWN,
                                    ):
                                        discovered[idx] = MinecraftInstance(
                                            name=str(prof.get("name") or f"Minecraft ({last_version})").strip(),
                                            root_dir=str(root_dir),
                                            mods_dir=str(mods_dir),
                                            mc_version=mc_ver,
                                            loader=loader,
                                            loader_version=loader_ver,
                                            java_version=java_ver,
                                            launcher_type=self.launcher_type,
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
                                launcher_type=self.launcher_type,
                                profile_id=str(profile_key),
                            )
                        )
            except (OSError, json.JSONDecodeError) as exc:
                logger.warning("Failed reading launcher_profiles.json: %s", exc)

        # Fallback: if no profiles were parsed, still register default .minecraft
        if not discovered:
            mc_ver, loader, loader_ver, java_ver = inspect_latest_log_hints(self.minecraft_dir)
            discovered.append(
                MinecraftInstance(
                    name="Default Minecraft (.minecraft)",
                    root_dir=str(self.minecraft_dir),
                    mods_dir=str(self.minecraft_dir / "mods"),
                    mc_version=mc_ver,
                    loader=loader,
                    loader_version=loader_ver,
                    java_version=java_ver,
                    launcher_type=self.launcher_type,
                    profile_id="default",
                )
            )

        return discovered


class InstanceManager:
    """Manages Minecraft instances persisted in SQLite and discovered via detectors."""

    def __init__(
        self,
        db: DatabaseManager,
        detectors: Optional[list[BaseInstanceDetector]] = None,
    ) -> None:
        self.db = db
        self.detectors: list[BaseInstanceDetector] = (
            detectors if detectors is not None else [DefaultMinecraftDetector()]
        )
        self._cached_system_java: Optional[str] = None

    def register_detector(self, detector: BaseInstanceDetector) -> None:
        """Register an additional launcher instance detector (e.g., Prism, Modrinth, CurseForge)."""
        self.detectors.append(detector)

    def get_system_java_version(self) -> str:
        if self._cached_system_java is None:
            self._cached_system_java = detect_system_java_version()
        return self._cached_system_java

    def auto_detect_instances(self) -> list[MinecraftInstance]:
        """Run all registered detectors and upsert discovered instances into SQLite."""
        found: list[MinecraftInstance] = []
        for detector in self.detectors:
            try:
                for inst in detector.detect():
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
