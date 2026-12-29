"""ModAnvil self-update checker and verified installer downloader backed by GitHub Releases."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import urlparse

import httpx

from core.paths import APP_NAME, APP_VERSION, get_staging_dir, is_subpath

logger = logging.getLogger(__name__)

GITHUB_OWNER = "NikzByte"
GITHUB_REPO = "modanvil"
GITHUB_LATEST_RELEASE_API = (
    f"https://api.github.com/repos/{GITHUB_OWNER}/{GITHUB_REPO}/releases/latest"
)
GITHUB_RELEASES_WEB_URL = f"https://github.com/{GITHUB_OWNER}/{GITHUB_REPO}/releases"

ALLOWED_DOWNLOAD_HOSTS: frozenset[str] = frozenset(
    {
        "github.com",
        "objects.githubusercontent.com",
        "release-assets.githubusercontent.com",
        "github-releases.githubusercontent.com",
    }
)

_SEMVER_RE = re.compile(r"^[vV]?(\d+(?:\.\d+)*)(?:-([0-9A-Za-z.-]+))?")
_SHA256_HEX_RE = re.compile(r"\b([a-fA-F0-9]{64})\b")


@dataclass(slots=True)
class AppUpdateInfo:
    """Metadata describing the latest ModAnvil release on GitHub."""

    current_version: str
    latest_version: str
    tag_name: str
    release_name: str
    release_notes: str
    release_url: str
    asset_name: str = ""
    download_url: str = ""
    asset_size: int = 0
    expected_sha256: str = ""
    is_update_available: bool = False


def normalize_version_string(raw: str) -> str:
    """Normalize a tag like 'v0.1.1' into '0.1.1'."""
    text = (raw or "").strip()
    if text.lower().startswith("v"):
        text = text[1:]
    return text.strip()


def _version_sort_key(raw: str) -> tuple[tuple[int, ...], int, str]:
    """Return a comparable sort key where final releases outrank prereleases of the same base."""
    text = (raw or "").strip()
    match = _SEMVER_RE.match(text)
    if not match:
        return ((0,), 0, text.lower())
    nums = tuple(int(part) for part in match.group(1).split("."))
    prerelease = match.group(2) or ""
    # Final release gets 1, prerelease gets 0 so 1.0.0 > 1.0.0-beta
    is_final = 0 if prerelease else 1
    return (nums, is_final, prerelease.lower())


def is_newer_version(latest: str, current: str) -> bool:
    """Return True if `latest` is strictly newer than `current`."""
    l_nums, l_final, l_pre = _version_sort_key(latest)
    c_nums, c_final, c_pre = _version_sort_key(current)
    max_len = max(len(l_nums), len(c_nums))
    l_pad = l_nums + (0,) * (max_len - len(l_nums))
    c_pad = c_nums + (0,) * (max_len - len(c_nums))
    return (l_pad, l_final, l_pre) > (c_pad, c_final, c_pre)


def is_trusted_download_url(url: str) -> bool:
    """Verify the download URL uses HTTPS and points to an allowed GitHub release host."""
    if not url:
        return False
    parsed = urlparse(url)
    if parsed.scheme.lower() != "https":
        return False
    host = (parsed.hostname or "").lower()
    return host in ALLOWED_DOWNLOAD_HOSTS


def _extract_sha256_for_asset(asset: dict, release_notes: str, asset_name: str) -> str:
    """Extract expected SHA-256 hex digest from GitHub API asset metadata or release notes."""
    digest = str(asset.get("digest") or "").strip()
    if digest.lower().startswith("sha256:"):
        candidate = digest.split(":", 1)[1].strip().lower()
        if len(candidate) == 64 and all(c in "0123456789abcdef" for c in candidate):
            return candidate

    # Fallback: check release notes line mentioning the exact asset filename
    if release_notes and asset_name:
        for line in release_notes.splitlines():
            if asset_name.lower() in line.lower():
                m = _SHA256_HEX_RE.search(line)
                if m:
                    return m.group(1).lower()
    return ""


def _pick_windows_installer_asset(assets: list[dict]) -> Optional[dict]:
    """Select the preferred Windows Setup installer .exe asset from a GitHub Release."""
    exe_assets = [
        a
        for a in assets
        if isinstance(a, dict)
        and str(a.get("name") or "").lower().endswith(".exe")
        and str(a.get("browser_download_url") or "").strip()
    ]
    if not exe_assets:
        return None
    # Prefer the Inno Setup installer (ModAnvil-Setup-*.exe) over any standalone portable .exe
    for a in exe_assets:
        name = str(a.get("name") or "").lower()
        if "setup" in name or "installer" in name:
            return a
    return exe_assets[0]


def _sanitize_filename(name: str) -> str:
    base = Path(name).name
    cleaned = re.sub(r"[^A-Za-z0-9._-]", "_", base)
    return cleaned or "ModAnvil-Setup.exe"


class AppUpdater:
    """Checks GitHub Releases for newer ModAnvil versions and safely downloads/launches updates."""

    def __init__(
        self,
        *,
        api_url: str = GITHUB_LATEST_RELEASE_API,
        current_version: str = APP_VERSION,
        staging_dir: Optional[Path] = None,
        client_factory: Optional[Callable[[], httpx.Client]] = None,
    ) -> None:
        self.api_url = api_url
        self.current_version = current_version
        self._staging_dir = staging_dir
        self._client_factory = client_factory

    def _get_update_dir(self) -> Path:
        base = self._staging_dir if self._staging_dir is not None else get_staging_dir()
        target = (base / "app_updates").resolve()
        target.mkdir(parents=True, exist_ok=True)
        return target

    def _make_client(self, timeout: float = 12.0) -> httpx.Client:
        if self._client_factory is not None:
            return self._client_factory()
        return httpx.Client(
            timeout=timeout,
            follow_redirects=True,
            headers={
                "Accept": "application/vnd.github+json",
                "User-Agent": f"{APP_NAME}/{self.current_version}",
            },
        )

    def check_for_update(self, *, raise_on_error: bool = False) -> Optional[AppUpdateInfo]:
        """Query GitHub Releases for the latest stable ModAnvil release."""
        try:
            with self._make_client(timeout=12.0) as client:
                resp = client.get(self.api_url)
                if resp.status_code == 404:
                    return None
                resp.raise_for_status()
                data = resp.json()
        except Exception as exc:
            logger.info("App update check skipped/failed: %s", exc)
            if raise_on_error:
                raise RuntimeError(f"Could not check for ModAnvil updates: {exc}") from exc
            return None

        if not isinstance(data, dict):
            return None
        if data.get("draft") or data.get("prerelease"):
            return None

        tag_name = str(data.get("tag_name") or "").strip()
        if not tag_name:
            return None

        latest_version = normalize_version_string(tag_name)
        release_name = str(data.get("name") or f"{APP_NAME} {tag_name}").strip()
        release_notes = str(data.get("body") or "").strip()
        release_url = str(data.get("html_url") or GITHUB_RELEASES_WEB_URL).strip()

        assets = data.get("assets") or []
        chosen = _pick_windows_installer_asset(assets) if isinstance(assets, list) else None

        asset_name = ""
        download_url = ""
        asset_size = 0
        expected_sha256 = ""
        if chosen is not None:
            asset_name = str(chosen.get("name") or "").strip()
            candidate_url = str(chosen.get("browser_download_url") or "").strip()
            if is_trusted_download_url(candidate_url):
                download_url = candidate_url
            asset_size = int(chosen.get("size") or 0)
            expected_sha256 = _extract_sha256_for_asset(chosen, release_notes, asset_name)

        return AppUpdateInfo(
            current_version=self.current_version,
            latest_version=latest_version,
            tag_name=tag_name,
            release_name=release_name,
            release_notes=release_notes,
            release_url=release_url,
            asset_name=asset_name,
            download_url=download_url,
            asset_size=asset_size,
            expected_sha256=expected_sha256,
            is_update_available=is_newer_version(latest_version, self.current_version),
        )

    def download_installer(
        self,
        update: AppUpdateInfo,
        *,
        progress_callback: Optional[Callable[[int, int], None]] = None,
        cancel_check: Optional[Callable[[], bool]] = None,
    ) -> Path:
        """Download the Windows installer from GitHub Releases and verify its SHA-256 hash."""
        if not update.download_url or not is_trusted_download_url(update.download_url):
            raise ValueError("Update download URL is missing or points to an untrusted host.")

        update_dir = self._get_update_dir()
        safe_name = _sanitize_filename(update.asset_name or f"ModAnvil-Setup-{update.latest_version}.exe")
        if not safe_name.lower().endswith(".exe"):
            raise ValueError("Refusing to download non-executable update installer.")

        dest_path = (update_dir / safe_name).resolve()
        if not is_subpath(dest_path, update_dir):
            raise ValueError("Unsafe update destination path detected.")
        part_path = dest_path.with_suffix(dest_path.suffix + ".part")

        hasher = hashlib.sha256()
        downloaded = 0

        try:
            with self._make_client(timeout=60.0) as client:
                with client.stream("GET", update.download_url) as resp:
                    resp.raise_for_status()
                    final_url = str(resp.url)
                    if not is_trusted_download_url(final_url):
                        raise ValueError(f"Redirected to untrusted download host: {final_url}")

                    total = int(resp.headers.get("Content-Length") or update.asset_size or 0)
                    with part_path.open("wb") as fh:
                        for chunk in resp.iter_bytes(chunk_size=131072):
                            if cancel_check and cancel_check():
                                raise RuntimeError("Update download cancelled.")
                            if not chunk:
                                continue
                            fh.write(chunk)
                            hasher.update(chunk)
                            downloaded += len(chunk)
                            if progress_callback:
                                progress_callback(downloaded, total)
        except Exception:
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

        actual_sha256 = hasher.hexdigest().lower()
        if update.expected_sha256 and actual_sha256 != update.expected_sha256.lower():
            try:
                part_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise ValueError(
                "Downloaded installer failed SHA-256 integrity verification. "
                "Please try again or download directly from GitHub Releases."
            )

        os.replace(part_path, dest_path)
        return dest_path

    def launch_installer(self, installer_path: Path) -> None:
        """Launch the verified downloaded installer safely (Windows only, no shell=True)."""
        resolved = installer_path.resolve()
        update_dir = self._get_update_dir()
        if not is_subpath(resolved, update_dir):
            raise ValueError("Installer path is outside ModAnvil's update staging directory.")
        if not resolved.is_file() or resolved.suffix.lower() != ".exe":
            raise FileNotFoundError(f"Verified installer not found: {resolved}")

        subprocess.Popen([str(resolved)], close_fds=True)
