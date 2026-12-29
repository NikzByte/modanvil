"""Resource Pack manager and updater for Minecraft Java Edition instances.

Manages `<instance.root_dir>/resourcepacks` safely:
- Scans .zip, .zip.disabled, and extracted folder resource packs without executing code.
- Parses `pack.mcmeta` (pack_format, supported_formats, min/max_format, description) and `pack.png`.
- Supports local ZIP installation, Modrinth & CurseForge installation, reversible enable/disable,
  quarantine removal, hash/fingerprint-matched update checking, and transactional update rollback.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import shutil
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional

from core.backup_manager import BackupManager
from core.paths import get_staging_dir, is_subpath
from core.version_resolver import is_newer_version
from database.database_manager import DatabaseManager
from database.models import MinecraftInstance, RepoFile, RepoProject, RepoVersion
from repositories.base_repository import BaseModRepository, RepositoryError
from repositories.modrinth_repository import ModrinthRepository

logger = logging.getLogger(__name__)

_MC_COLOR_CODE_RE = re.compile(r"§.")

# Official Minecraft Java Edition resource pack_format -> MC version string mapping
_PACK_FORMAT_TO_MC: dict[int, str] = {
    1: "1.6–1.8",
    2: "1.9–1.10",
    3: "1.11–1.12",
    4: "1.13–1.14",
    5: "1.15–1.16.1",
    6: "1.16.2–1.16.5",
    7: "1.17",
    8: "1.18–1.18.2",
    9: "1.19–1.19.2",
    12: "1.19.3",
    13: "1.19.4",
    15: "1.20–1.20.1",
    18: "1.20.2",
    22: "1.20.3–1.20.4",
    32: "1.20.5–1.20.6",
    34: "1.21–1.21.1",
    42: "1.21.2–1.21.3",
    46: "1.21.4",
    55: "1.21.5",
    63: "1.21.6",
    64: "1.21.7–1.21.8",
    69: "1.21.9–1.21.10",
    75: "1.21.11",
}


class ResourcePackError(Exception):
    """Raised when a resource pack operation or update transaction fails."""


@dataclass
class ResourcePackInfo:
    """Metadata parsed from an installed Minecraft resource pack (.zip or folder)."""

    name: str
    filename: str
    file_path: str
    is_directory: bool = False
    enabled: bool = True
    file_size: int = 0
    sha512: str = ""
    sha1: str = ""
    pack_format: Optional[int] = None
    supported_mc_range: str = ""
    description: str = ""
    icon_bytes: Optional[bytes] = None
    is_corrupted: bool = False
    parse_error: Optional[str] = None
    project_id: Optional[str] = None
    version_id: Optional[str] = None
    source_repository: Optional[str] = None


@dataclass
class ResourcePackUpdateCandidate:
    """Update availability record for a single installed resource pack."""

    pack: ResourcePackInfo
    status: str  # update_available | up_to_date | incompatible | unmatched | error
    current_version: str = ""
    available_version: Optional[str] = None
    project: Optional[RepoProject] = None
    target_version: Optional[RepoVersion] = None
    target_file: Optional[RepoFile] = None
    source_repository: str = "modrinth"
    notes: str = ""


def _flatten_mc_text(val: Any) -> str:
    """Convert Minecraft string or JSON text component into clean plain text."""
    if val is None:
        return ""
    if isinstance(val, str):
        return _MC_COLOR_CODE_RE.sub("", val).strip()
    if isinstance(val, list):
        return "".join(_flatten_mc_text(item) for item in val).strip()
    if isinstance(val, dict):
        parts: list[str] = []
        if "text" in val:
            parts.append(_flatten_mc_text(val.get("text")))
        if "translate" in val and not parts:
            parts.append(str(val.get("translate") or ""))
        if "extra" in val:
            parts.append(_flatten_mc_text(val.get("extra")))
        return "".join(parts).strip()
    return _MC_COLOR_CODE_RE.sub("", str(val)).strip()


def format_pack_format_label(
    pack_format: Optional[int],
    supported_formats: Any = None,
    min_format: Any = None,
    max_format: Any = None,
) -> str:
    """Return a clean human-readable Minecraft version label for a pack_format."""
    low_fmt: Optional[int] = None
    high_fmt: Optional[int] = None

    if isinstance(min_format, list) and min_format and isinstance(min_format[0], int):
        low_fmt = min_format[0]
    elif isinstance(min_format, int):
        low_fmt = min_format

    if isinstance(max_format, list) and max_format and isinstance(max_format[0], int):
        high_fmt = max_format[0]
    elif isinstance(max_format, int):
        high_fmt = max_format

    if low_fmt is None and isinstance(supported_formats, list) and len(supported_formats) >= 2:
        if isinstance(supported_formats[0], int) and isinstance(supported_formats[1], int):
            low_fmt, high_fmt = supported_formats[0], supported_formats[1]
    elif low_fmt is None and isinstance(supported_formats, dict):
        mi = supported_formats.get("min_inclusive")
        ma = supported_formats.get("max_inclusive")
        if isinstance(mi, int) and isinstance(ma, int):
            low_fmt, high_fmt = mi, ma

    if low_fmt is not None and high_fmt is not None and low_fmt != high_fmt:
        lo_s = _PACK_FORMAT_TO_MC.get(low_fmt, f"fmt {low_fmt}").split("–")[0]
        hi_s = _PACK_FORMAT_TO_MC.get(high_fmt, f"fmt {high_fmt}").split("–")[-1]
        return f"MC {lo_s}–{hi_s}"

    fmt = pack_format if pack_format is not None else low_fmt
    if fmt is None:
        return "Unknown"
    mc_lbl = _PACK_FORMAT_TO_MC.get(fmt)
    return f"MC {mc_lbl}" if mc_lbl else f"Format {fmt}"


def _clean_pack_display_name(filename: str) -> str:
    name = filename
    if name.lower().endswith(".disabled"):
        name = name[:-9]
    if name.lower().endswith(".zip"):
        name = name[:-4]
    return name or filename


def _select_best_pack_version(
    versions: list[RepoVersion],
    mc_version: Optional[str] = None,
) -> Optional[RepoVersion]:
    """Select the newest compatible resource pack release for the target MC version."""
    candidates: list[RepoVersion] = []
    for v in versions:
        if v.primary_file is None:
            continue
        if mc_version and v.game_versions and mc_version not in v.game_versions:
            continue
        candidates.append(v)

    if not candidates:
        return None

    def _sort_key(v: RepoVersion) -> tuple[int, str]:
        type_rank = {"release": 3, "beta": 2, "alpha": 1}.get(v.version_type.lower(), 0)
        return (type_rank, v.date_published or "")

    candidates.sort(key=_sort_key, reverse=True)
    return candidates[0]


class ResourcePackManager:
    """Scans, installs, toggles, removes, and updates resource packs per Minecraft instance."""

    def __init__(
        self,
        db: DatabaseManager,
        backup_manager: BackupManager,
        modrinth_repository: ModrinthRepository,
        staging_root: Optional[Path] = None,
    ) -> None:
        self.db = db
        self.backup_manager = backup_manager
        self.modrinth_repository = modrinth_repository
        self._staging_root = Path(staging_root) if staging_root is not None else None

    def _get_staging_dir(self) -> Path:
        root = self._staging_root or get_staging_dir()
        root.mkdir(parents=True, exist_ok=True)
        return root

    def get_resourcepacks_dir(self, instance: MinecraftInstance) -> Path:
        return Path(instance.root_dir).expanduser().resolve() / "resourcepacks"

    def _assert_within_resourcepacks(self, instance: MinecraftInstance, target: Path) -> None:
        rp_dir = self.get_resourcepacks_dir(instance)
        if not is_subpath(target, rp_dir):
            raise ResourcePackError(
                f"Refusing file operation outside instance resourcepacks directory: {target}"
            )

    def _provenance_key(self, instance: MinecraftInstance) -> str:
        return f"resourcepack_provenance_{instance.id or 'default'}"

    def _load_provenance(self, instance: MinecraftInstance) -> dict[str, dict[str, str]]:
        raw = self.db.get_setting(self._provenance_key(instance), "") or ""
        if not raw:
            return {}
        try:
            data = json.loads(raw)
            return data if isinstance(data, dict) else {}
        except json.JSONDecodeError:
            return {}

    def _save_provenance_entry(
        self,
        instance: MinecraftInstance,
        filename: str,
        *,
        project_id: Optional[str],
        version_id: Optional[str],
        source_repository: Optional[str],
    ) -> None:
        if not project_id:
            return
        store = self._load_provenance(instance)
        base = filename[:-9] if filename.lower().endswith(".disabled") else filename
        store[base.lower()] = {
            "project_id": project_id,
            "version_id": version_id or "",
            "source_repository": source_repository or "modrinth",
        }
        self.db.set_setting(self._provenance_key(instance), json.dumps(store))

    def parse_pack(
        self,
        path: Path,
        provenance_map: Optional[dict[str, dict[str, str]]] = None,
    ) -> ResourcePackInfo:
        """Inspect a .zip, .zip.disabled, or folder resource pack safely without executing anything."""
        fname = path.name
        is_dir = path.is_dir()
        enabled = not fname.lower().endswith(".disabled")
        base_lower = (fname[:-9] if not enabled else fname).lower()
        prov = (provenance_map or {}).get(base_lower, {})

        info = ResourcePackInfo(
            name=_clean_pack_display_name(fname),
            filename=fname,
            file_path=str(path),
            is_directory=is_dir,
            enabled=enabled,
            project_id=prov.get("project_id") or None,
            version_id=prov.get("version_id") or None,
            source_repository=prov.get("source_repository") or None,
        )

        mcmeta_raw: Optional[bytes] = None
        icon_raw: Optional[bytes] = None

        if is_dir:
            try:
                total_sz = 0
                for child in path.rglob("*"):
                    if child.is_file():
                        total_sz += child.stat().st_size
                info.file_size = total_sz
            except OSError:
                pass
            mcmeta_path = path / "pack.mcmeta"
            if mcmeta_path.is_file():
                try:
                    mcmeta_raw = mcmeta_path.read_bytes()
                except OSError as exc:
                    info.parse_error = f"Unable to read pack.mcmeta: {exc}"
            else:
                info.parse_error = "Missing pack.mcmeta"
            icon_path = path / "pack.png"
            if icon_path.is_file():
                try:
                    raw_ic = icon_path.read_bytes()
                    if len(raw_ic) <= 4 * 1024 * 1024:
                        icon_raw = raw_ic
                except OSError:
                    pass
        else:
            try:
                raw_bytes = path.read_bytes()
                info.file_size = len(raw_bytes)
                info.sha512 = hashlib.sha512(raw_bytes).hexdigest()
                info.sha1 = hashlib.sha1(raw_bytes).hexdigest()
            except OSError as exc:
                info.is_corrupted = True
                info.parse_error = f"Unable to read archive: {exc}"
                return info

            try:
                with zipfile.ZipFile(path, "r") as zf:
                    names = zf.namelist()
                    # Prefer root pack.mcmeta, fallback to single nested top folder
                    mcmeta_member = next(
                        (n for n in names if n.lower() == "pack.mcmeta"),
                        next((n for n in names if n.lower().endswith("/pack.mcmeta") and n.count("/") == 1), None),
                    )
                    if mcmeta_member:
                        mcmeta_raw = zf.read(mcmeta_member)
                    else:
                        info.parse_error = "Missing pack.mcmeta inside archive"

                    icon_member = next(
                        (n for n in names if n.lower() == "pack.png"),
                        next((n for n in names if n.lower().endswith("/pack.png") and n.count("/") == 1), None),
                    )
                    if icon_member:
                        zi = zf.getinfo(icon_member)
                        if zi.file_size <= 4 * 1024 * 1024:
                            icon_raw = zf.read(icon_member)
            except (zipfile.BadZipFile, OSError, RuntimeError) as exc:
                info.is_corrupted = True
                info.parse_error = f"Corrupted ZIP archive: {exc}"
                return info

        info.icon_bytes = icon_raw

        if mcmeta_raw is not None:
            try:
                meta = json.loads(mcmeta_raw.decode("utf-8-sig", errors="replace"))
                pack_obj = meta.get("pack") if isinstance(meta, dict) else None
                if isinstance(pack_obj, dict):
                    raw_fmt = pack_obj.get("pack_format")
                    if isinstance(raw_fmt, int):
                        info.pack_format = raw_fmt
                    info.supported_mc_range = format_pack_format_label(
                        info.pack_format,
                        supported_formats=pack_obj.get("supported_formats"),
                        min_format=pack_obj.get("min_format"),
                        max_format=pack_obj.get("max_format"),
                    )
                    info.description = _flatten_mc_text(pack_obj.get("description"))
            except (ValueError, UnicodeDecodeError) as exc:
                info.parse_error = f"Malformed pack.mcmeta: {exc}"

        return info

    def scan_resource_packs(self, instance: MinecraftInstance) -> list[ResourcePackInfo]:
        """List and parse all resource packs inside the instance's resourcepacks/ folder."""
        rp_dir = self.get_resourcepacks_dir(instance)
        if not rp_dir.is_dir():
            return []

        prov_map = self._load_provenance(instance)
        packs: list[ResourcePackInfo] = []
        try:
            entries = sorted(rp_dir.iterdir(), key=lambda p: p.name.lower())
        except OSError:
            return []

        for entry in entries:
            low = entry.name.lower()
            if entry.is_dir():
                if (entry / "pack.mcmeta").is_file() or (entry / "assets").is_dir():
                    packs.append(self.parse_pack(entry, prov_map))
            elif entry.is_file() and (low.endswith(".zip") or low.endswith(".zip.disabled")):
                packs.append(self.parse_pack(entry, prov_map))

        return packs

    def _backup_pack_file(
        self,
        instance: MinecraftInstance,
        file_path: Path,
        *,
        reason: str,
        batch_id: str,
        move_to_quarantine: bool = True,
    ) -> Path:
        """Back up or quarantine a resource pack file inside ModAnvil's backup root."""
        self._assert_within_resourcepacks(instance, file_path)
        backup_dir = self.backup_manager.backup_root / f"instance_{instance.id or 0}" / batch_id
        backup_dir.mkdir(parents=True, exist_ok=True)
        dest = backup_dir / file_path.name
        if move_to_quarantine:
            shutil.move(str(file_path), str(dest))
        else:
            shutil.copy2(str(file_path), str(dest))
        return dest

    def install_local_pack(self, instance: MinecraftInstance, source_zip: Path) -> ResourcePackInfo:
        """Install a local .zip resource pack into the instance's resourcepacks/ folder."""
        src = Path(source_zip).expanduser().resolve()
        if not src.is_file() or src.suffix.lower() != ".zip":
            raise ResourcePackError(f"Selected file must be a .zip resource pack: {src.name}")
        if not zipfile.is_zipfile(src):
            raise ResourcePackError(f"'{src.name}' is not a valid ZIP archive.")

        rp_dir = self.get_resourcepacks_dir(instance)
        rp_dir.mkdir(parents=True, exist_ok=True)
        dest = (rp_dir / src.name).resolve()
        self._assert_within_resourcepacks(instance, dest)

        if dest.is_file():
            batch_id = self.backup_manager.new_batch_id("rp_replace")
            self._backup_pack_file(
                instance, dest, reason="pre_replace", batch_id=batch_id, move_to_quarantine=True
            )

        shutil.copy2(str(src), str(dest))
        return self.parse_pack(dest, self._load_provenance(instance))

    def install_remote_pack(
        self,
        instance: MinecraftInstance,
        project: RepoProject,
        version: RepoVersion,
        repo_file: RepoFile,
        repository: BaseModRepository,
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> ResourcePackInfo:
        """Download, hash-verify, and install a resource pack from Modrinth or CurseForge."""
        tx_staging = self._get_staging_dir() / f"rp_{uuid.uuid4().hex[:10]}"
        tx_staging.mkdir(parents=True, exist_ok=True)
        try:
            staged = repository.download_file(
                repo_file, tx_staging, progress_callback=progress_callback
            )
            if not zipfile.is_zipfile(staged):
                raise ResourcePackError(
                    f"Downloaded resource pack '{staged.name}' is not a valid ZIP archive."
                )

            rp_dir = self.get_resourcepacks_dir(instance)
            rp_dir.mkdir(parents=True, exist_ok=True)
            dest = (rp_dir / staged.name).resolve()
            self._assert_within_resourcepacks(instance, dest)

            if dest.is_file():
                batch_id = self.backup_manager.new_batch_id("rp_replace")
                self._backup_pack_file(
                    instance, dest, reason="pre_replace", batch_id=batch_id, move_to_quarantine=True
                )

            shutil.move(str(staged), str(dest))
            self._save_provenance_entry(
                instance,
                dest.name,
                project_id=project.project_id,
                version_id=version.version_id,
                source_repository=project.repository,
            )
            return self.parse_pack(dest, self._load_provenance(instance))
        finally:
            shutil.rmtree(tx_staging, ignore_errors=True)

    def toggle_pack(self, instance: MinecraftInstance, pack: ResourcePackInfo) -> ResourcePackInfo:
        """Reversibly enable or disable a .zip resource pack via .zip <-> .zip.disabled."""
        if pack.is_directory:
            raise ResourcePackError(
                "Folder-based resource packs cannot be disabled by renaming; toggle them inside Minecraft or remove them."
            )
        src = Path(pack.file_path).resolve()
        self._assert_within_resourcepacks(instance, src)
        if not src.is_file():
            raise ResourcePackError(f"Resource pack file not found: {src.name}")

        if pack.enabled:
            dest = src.with_name(src.name + ".disabled")
        else:
            dest = src.with_name(src.name[:-9]) if src.name.lower().endswith(".disabled") else src

        self._assert_within_resourcepacks(instance, dest)
        src.rename(dest)
        return self.parse_pack(dest, self._load_provenance(instance))

    def remove_pack(self, instance: MinecraftInstance, pack: ResourcePackInfo) -> Path:
        """Back up / quarantine a resource pack before removing it from resourcepacks/."""
        src = Path(pack.file_path).resolve()
        self._assert_within_resourcepacks(instance, src)
        if not src.exists():
            raise ResourcePackError(f"Resource pack not found: {src.name}")

        batch_id = self.backup_manager.new_batch_id("rp_remove")
        backup_dir = self.backup_manager.backup_root / f"instance_{instance.id or 0}" / batch_id
        backup_dir.mkdir(parents=True, exist_ok=True)
        dest = backup_dir / src.name
        shutil.move(str(src), str(dest))
        return dest

    def check_updates(
        self,
        instance: MinecraftInstance,
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> list[ResourcePackUpdateCandidate]:
        """Match installed ZIP resource packs against Modrinth via SHA-512 and find compatible updates."""
        packs = self.scan_resource_packs(instance)
        zip_packs = [p for p in packs if not p.is_directory and not p.is_corrupted]
        if not zip_packs:
            return []

        mc_ver = instance.mc_version or None

        # Batch match on Modrinth via SHA-512
        mr_hashes = [p.sha512 for p in zip_packs if p.sha512]
        mr_current: dict[str, RepoVersion] = {}
        if mr_hashes:
            if progress_callback:
                progress_callback(0, len(zip_packs), "Matching resource packs on Modrinth...")
            try:
                mr_current = self.modrinth_repository.get_versions_by_hashes(
                    mr_hashes, algorithm="sha512"
                )
            except RepositoryError as exc:
                logger.warning("Modrinth resource pack hash lookup failed: %s", exc)

        # Persist newly matched provenance and batch-fetch project summaries
        mr_pids: list[str] = []
        pack_cur_ver: dict[str, RepoVersion] = {}

        for p in zip_packs:
            matched = mr_current.get(p.sha512)
            if matched is not None:
                pack_cur_ver[p.file_path] = matched
                if not p.project_id:
                    p.project_id = matched.project_id
                if not p.version_id:
                    p.version_id = matched.version_id
                if not p.source_repository:
                    p.source_repository = "modrinth"
                self._save_provenance_entry(
                    instance,
                    p.filename,
                    project_id=p.project_id,
                    version_id=p.version_id,
                    source_repository="modrinth",
                )

            if p.project_id:
                mr_pids.append(p.project_id)

        projects_map: dict[str, RepoProject] = {}
        if mr_pids:
            try:
                projects_map.update(self.modrinth_repository.get_projects(mr_pids))
            except RepositoryError:
                pass

        candidates: list[ResourcePackUpdateCandidate] = []
        for idx, pack in enumerate(zip_packs, start=1):
            if progress_callback:
                progress_callback(idx, len(zip_packs), f"Checking {pack.name}...")

            cur_ver_obj = pack_cur_ver.get(pack.file_path)
            cur_label = (
                cur_ver_obj.version_number
                if cur_ver_obj is not None
                else (pack.supported_mc_range or "Local")
            )

            if not pack.project_id:
                candidates.append(
                    ResourcePackUpdateCandidate(
                        pack=pack,
                        status="unmatched",
                        current_version=cur_label,
                        notes="Not matched to a Modrinth project (local pack).",
                    )
                )
                continue

            project = projects_map.get(pack.project_id)
            try:
                versions = self.modrinth_repository.get_project_versions(
                    pack.project_id, mc_version=mc_ver, loader=None
                )
                latest = _select_best_pack_version(versions, mc_version=mc_ver)
            except RepositoryError as exc:
                candidates.append(
                    ResourcePackUpdateCandidate(
                        pack=pack,
                        status="error",
                        current_version=cur_label,
                        project=project,
                        source_repository="modrinth",
                        notes=f"Repository error: {exc}",
                    )
                )
                continue

            if latest is None or latest.primary_file is None:
                candidates.append(
                    ResourcePackUpdateCandidate(
                        pack=pack,
                        status="incompatible",
                        current_version=cur_label,
                        project=project,
                        source_repository="modrinth",
                        notes=f"No compatible release found for Minecraft {mc_ver or '?'}.",
                    )
                )
                continue

            same_hash = bool(
                latest.primary_file.sha512
                and pack.sha512
                and latest.primary_file.sha512.lower() == pack.sha512.lower()
            )
            same_ver_id = bool(pack.version_id and latest.version_id == pack.version_id)
            newer_by_date = bool(
                cur_ver_obj
                and cur_ver_obj.date_published
                and latest.date_published
                and latest.date_published > cur_ver_obj.date_published
            )
            newer_by_semver = bool(
                cur_ver_obj and is_newer_version(latest.version_number, cur_ver_obj.version_number)
            )

            if same_hash or same_ver_id or (cur_ver_obj is not None and not (newer_by_date or newer_by_semver)):
                candidates.append(
                    ResourcePackUpdateCandidate(
                        pack=pack,
                        status="up_to_date",
                        current_version=cur_label,
                        available_version=latest.version_number,
                        project=project,
                        target_version=latest,
                        target_file=latest.primary_file,
                        source_repository="modrinth",
                        notes="Up to date.",
                    )
                )
                continue

            candidates.append(
                ResourcePackUpdateCandidate(
                    pack=pack,
                    status="update_available",
                    current_version=cur_label,
                    available_version=latest.version_number,
                    project=project,
                    target_version=latest,
                    target_file=latest.primary_file,
                    source_repository="modrinth",
                    notes=f"Compatible update ready for MC {mc_ver or 'any'}.",
                )
            )

        return candidates

    def apply_updates(
        self,
        instance: MinecraftInstance,
        selected: list[ResourcePackUpdateCandidate],
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> tuple[str, list[tuple[str, str]], list[str]]:
        """Transactionally update selected resource packs with backup & rollback support.

        Returns `(batch_id, [(backup_path, original_path), ...], created_files)`.
        """
        eligible = [
            c
            for c in selected
            if c.status == "update_available" and c.target_file is not None and c.target_version is not None
        ]
        if not eligible:
            raise ResourcePackError("No eligible resource pack updates selected.")

        rp_dir = self.get_resourcepacks_dir(instance)
        rp_dir.mkdir(parents=True, exist_ok=True)
        batch_id = self.backup_manager.new_batch_id("rp_update")
        tx_staging = self._get_staging_dir() / f"rp_upd_{uuid.uuid4().hex[:10]}"
        tx_staging.mkdir(parents=True, exist_ok=True)

        staged: list[tuple[ResourcePackUpdateCandidate, Path]] = []
        backed_up_pairs: list[tuple[str, str]] = []
        created_files: list[str] = []

        try:
            total = len(eligible) * 2
            for idx, cand in enumerate(eligible, start=1):
                if progress_callback:
                    progress_callback(idx, total, f"Downloading {cand.pack.name}...")
                staged_path = self.modrinth_repository.download_file(cand.target_file, tx_staging)  # type: ignore[arg-type]
                if not zipfile.is_zipfile(staged_path):
                    raise ResourcePackError(f"Downloaded pack '{staged_path.name}' is corrupted.")
                staged.append((cand, staged_path))

            for idx, (cand, staged_path) in enumerate(staged, start=1):
                if progress_callback:
                    progress_callback(len(eligible) + idx, total, f"Updating {cand.pack.name}...")
                old_path = Path(cand.pack.file_path)
                if old_path.is_file():
                    bkp = self._backup_pack_file(
                        instance, old_path, reason="pre_update", batch_id=batch_id, move_to_quarantine=True
                    )
                    backed_up_pairs.append((str(bkp), str(old_path)))

                dest_name = staged_path.name
                if not cand.pack.enabled and not dest_name.lower().endswith(".disabled"):
                    dest_name += ".disabled"
                dest_path = (rp_dir / dest_name).resolve()
                self._assert_within_resourcepacks(instance, dest_path)

                if dest_path.is_file():
                    bkp = self._backup_pack_file(
                        instance, dest_path, reason="pre_update", batch_id=batch_id, move_to_quarantine=True
                    )
                    backed_up_pairs.append((str(bkp), str(dest_path)))

                shutil.move(str(staged_path), str(dest_path))
                created_files.append(str(dest_path))
                self._save_provenance_entry(
                    instance,
                    dest_path.name,
                    project_id=cand.pack.project_id or (cand.target_version.project_id if cand.target_version else None),
                    version_id=cand.target_version.version_id if cand.target_version else None,
                    source_repository=cand.source_repository,
                )
        except Exception as exc:
            logger.error("Resource pack update failed; rolling back %s: %s", batch_id, exc)
            self.rollback_update_batch(instance, backed_up_pairs, created_files)
            raise ResourcePackError(
                f"Resource pack update failed and previous versions were restored: {exc}"
            ) from exc
        finally:
            shutil.rmtree(tx_staging, ignore_errors=True)

        return batch_id, backed_up_pairs, created_files

    def rollback_update_batch(
        self,
        instance: MinecraftInstance,
        backed_up_pairs: list[tuple[str, str]],
        created_files: list[str],
    ) -> int:
        """Restore backed-up resource packs and remove newly placed update files."""
        for created in created_files:
            try:
                p = Path(created)
                if p.is_file():
                    self._assert_within_resourcepacks(instance, p)
                    p.unlink(missing_ok=True)
            except Exception:
                pass

        restored = 0
        for bkp_str, orig_str in backed_up_pairs:
            bkp = Path(bkp_str)
            orig = Path(orig_str)
            if bkp.is_file():
                self._assert_within_resourcepacks(instance, orig)
                orig.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(str(bkp), str(orig))
                restored += 1
        return restored
