"""Modrinth API v2 repository implementation with trusted download & hash verification."""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import urlparse

import httpx

from core.paths import APP_NAME, APP_VERSION
from database.models import DependencyKind, RepoDependency, RepoFile, RepoProject, RepoVersion
from repositories.base_repository import (
    BaseModRepository,
    HashVerificationError,
    NetworkError,
    NotFoundError,
    RateLimitError,
    RepositoryError,
    UntrustedDownloadError,
)

logger = logging.getLogger(__name__)

MODRINTH_API_BASE = "https://api.modrinth.com/v2"
DEFAULT_TRUSTED_HOSTS = frozenset(
    {
        "cdn.modrinth.com",
        "cdn-raw.modrinth.com",
    }
)
_SAFE_FILENAME_RE = re.compile(r"[^A-Za-z0-9._+\- ]+")


def sanitize_filename(filename: str) -> str:
    """Strip any directory traversal segments and disallow unsafe filename characters."""
    base = Path(filename).name
    if not base or base in (".", ".."):
        raise RepositoryError(f"Unsafe filename from repository: {filename!r}")
    cleaned = _SAFE_FILENAME_RE.sub("_", base).strip()
    if not cleaned:
        raise RepositoryError(f"Invalid filename after sanitization: {filename!r}")
    return cleaned


class ModrinthRepository(BaseModRepository):
    """Modrinth v2 API client with rate-limit backoff, retries, and SHA-512 verification."""

    name = "modrinth"

    def __init__(
        self,
        *,
        base_url: str = MODRINTH_API_BASE,
        timeout: float = 20.0,
        max_retries: int = 3,
        trusted_hosts: frozenset[str] = DEFAULT_TRUSTED_HOSTS,
        client: Optional[httpx.Client] = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.max_retries = max_retries
        self.trusted_hosts = trusted_hosts
        self._sleep = sleep_fn
        self._image_cache: dict[str, bytes] = {}
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=httpx.Timeout(timeout),
            headers={
                "User-Agent": f"{APP_NAME}/{APP_VERSION} (desktop-mod-manager)",
                "Accept": "application/json",
            },
            follow_redirects=False,
        )

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _request_json(
        self,
        method: str,
        endpoint: str,
        *,
        params: Optional[dict[str, Any]] = None,
        json_body: Optional[dict[str, Any]] = None,
    ) -> Any:
        url = f"{self.base_url}{endpoint}"
        last_exc: Optional[Exception] = None

        for attempt in range(1, self.max_retries + 1):
            try:
                resp = self._client.request(method, url, params=params, json=json_body)
            except httpx.TimeoutException as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    self._sleep(min(2.0 * attempt, 5.0))
                    continue
                raise NetworkError(f"Modrinth request timed out: {endpoint}") from exc
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    self._sleep(min(1.5 * attempt, 5.0))
                    continue
                raise NetworkError(f"Unable to reach Modrinth API: {exc}") from exc

            if resp.status_code == 404:
                raise NotFoundError(f"Modrinth resource not found: {endpoint}")

            if resp.status_code == 429:
                retry_after = resp.headers.get("X-Ratelimit-Reset") or resp.headers.get("Retry-After")
                wait_s = 2.0 * attempt
                if retry_after:
                    try:
                        wait_s = min(max(float(retry_after), 0.5), 15.0)
                    except ValueError:
                        pass
                if attempt < self.max_retries:
                    logger.warning("Modrinth rate limit hit (429); retrying in %.1fs", wait_s)
                    self._sleep(wait_s)
                    continue
                raise RateLimitError("Modrinth API rate limit exceeded. Please wait a moment and try again.")

            if resp.status_code >= 500:
                if attempt < self.max_retries:
                    self._sleep(min(2.0 * attempt, 6.0))
                    continue
                raise RepositoryError(f"Modrinth server error ({resp.status_code}) for {endpoint}")

            if resp.status_code >= 400:
                raise RepositoryError(f"Modrinth API error ({resp.status_code}): {resp.text[:250]}")

            try:
                return resp.json()
            except ValueError as exc:
                raise RepositoryError(f"Invalid JSON returned by Modrinth for {endpoint}") from exc

        raise NetworkError(f"Modrinth request failed after {self.max_retries} attempts: {last_exc}")

    # --- Parsers ---

    def _parse_project(self, data: dict[str, Any]) -> RepoProject:
        project_id = str(data.get("project_id") or data.get("id") or "")
        featured_gallery = str(data.get("featured_gallery") or "").strip()
        gallery_urls: list[str] = []
        if featured_gallery:
            gallery_urls.append(featured_gallery)

        raw_gallery = data.get("gallery") or []
        if isinstance(raw_gallery, list):
            # Support both `/search` (list of URL strings) and `/project` (list of gallery objects)
            featured_entries: list[str] = []
            normal_entries: list[str] = []
            for entry in raw_gallery:
                if isinstance(entry, str) and entry.strip():
                    normal_entries.append(entry.strip())
                elif isinstance(entry, dict):
                    u = str(entry.get("url") or entry.get("raw_url") or "").strip()
                    if u:
                        if entry.get("featured"):
                            featured_entries.append(u)
                        else:
                            normal_entries.append(u)
            for u in [*featured_entries, *normal_entries]:
                if u not in gallery_urls:
                    gallery_urls.append(u)

        return RepoProject(
            project_id=project_id,
            slug=str(data.get("slug") or project_id),
            title=str(data.get("title") or data.get("slug") or project_id),
            description=str(data.get("description") or ""),
            body=str(data.get("body") or ""),
            author=str(data.get("author") or ""),
            categories=[str(c) for c in (data.get("categories") or [])],
            loaders=[str(l) for l in (data.get("loaders") or [])],
            game_versions=[
                str(v) for v in (data.get("game_versions") or data.get("versions") or [])
            ],
            downloads=int(data.get("downloads") or 0),
            icon_url=str(data.get("icon_url") or ""),
            featured_gallery=featured_gallery,
            gallery_urls=gallery_urls,
            source_url=str(data.get("source_url") or ""),
            repository=self.name,
        )

    def _parse_version(self, data: dict[str, Any]) -> RepoVersion:
        files: list[RepoFile] = []
        for f in data.get("files") or []:
            if not isinstance(f, dict):
                continue
            hashes = f.get("hashes") if isinstance(f.get("hashes"), dict) else {}
            files.append(
                RepoFile(
                    url=str(f.get("url") or ""),
                    filename=str(f.get("filename") or ""),
                    primary=bool(f.get("primary", False)),
                    size=int(f.get("size") or 0),
                    sha512=str(hashes.get("sha512")) if hashes.get("sha512") else None,
                    sha1=str(hashes.get("sha1")) if hashes.get("sha1") else None,
                )
            )

        deps: list[RepoDependency] = []
        dep_type_map = {
            "required": DependencyKind.REQUIRED,
            "optional": DependencyKind.OPTIONAL,
            "incompatible": DependencyKind.INCOMPATIBLE,
            "embedded": DependencyKind.EMBEDDED,
        }
        for d in data.get("dependencies") or []:
            if not isinstance(d, dict):
                continue
            kind = dep_type_map.get(
                str(d.get("dependency_type", "")).lower(), DependencyKind.OPTIONAL
            )
            deps.append(
                RepoDependency(
                    dependency_type=kind,
                    project_id=d.get("project_id"),
                    version_id=d.get("version_id"),
                    file_name=d.get("file_name"),
                )
            )

        return RepoVersion(
            version_id=str(data.get("id") or ""),
            project_id=str(data.get("project_id") or ""),
            name=str(data.get("name") or data.get("version_number") or ""),
            version_number=str(data.get("version_number") or ""),
            game_versions=[str(v) for v in (data.get("game_versions") or [])],
            loaders=[str(l).lower() for l in (data.get("loaders") or [])],
            version_type=str(data.get("version_type") or "release"),
            date_published=str(data.get("date_published") or ""),
            files=files,
            dependencies=deps,
            repository=self.name,
        )

    # --- API methods ---

    def search_mods(
        self,
        query: str,
        *,
        mc_version: Optional[str] = None,
        loader: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[RepoProject]:
        facets: list[list[str]] = [["project_type:mod"]]
        if mc_version:
            facets.append([f"versions:{mc_version}"])
        if loader and loader.lower() not in ("unknown", "vanilla", "all"):
            facets.append([f"categories:{loader.lower()}"])

        params: dict[str, Any] = {
            "query": query.strip(),
            "facets": json.dumps(facets),
            "limit": max(1, min(limit, 100)),
            "offset": max(0, offset),
        }
        payload = self._request_json("GET", "/search", params=params)
        hits = payload.get("hits") if isinstance(payload, dict) else []
        return [self._parse_project(h) for h in hits if isinstance(h, dict)]

    def search_resource_packs(
        self,
        query: str,
        *,
        mc_version: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[RepoProject]:
        """Search Modrinth resource packs (project_type:resourcepack)."""
        facets: list[list[str]] = [["project_type:resourcepack"]]
        if mc_version:
            facets.append([f"versions:{mc_version}"])

        params: dict[str, Any] = {
            "query": query.strip(),
            "facets": json.dumps(facets),
            "limit": max(1, min(limit, 100)),
            "offset": max(0, offset),
        }
        payload = self._request_json("GET", "/search", params=params)
        hits = payload.get("hits") if isinstance(payload, dict) else []
        return [self._parse_project(h) for h in hits if isinstance(h, dict)]

    def get_project(self, project_id_or_slug: str) -> RepoProject:
        data = self._request_json("GET", f"/project/{project_id_or_slug}")
        return self._parse_project(data)

    def get_projects(self, project_ids: list[str]) -> dict[str, RepoProject]:
        unique_ids = [pid for pid in dict.fromkeys(project_ids) if pid]
        if not unique_ids:
            return {}
        data = self._request_json("GET", "/projects", params={"ids": json.dumps(unique_ids)})
        out: dict[str, RepoProject] = {}
        if isinstance(data, list):
            for entry in data:
                if isinstance(entry, dict):
                    proj = self._parse_project(entry)
                    out[proj.project_id] = proj
        return out

    def get_project_versions(
        self,
        project_id_or_slug: str,
        *,
        mc_version: Optional[str] = None,
        loader: Optional[str] = None,
    ) -> list[RepoVersion]:
        params: dict[str, Any] = {}
        if loader and loader.lower() not in ("unknown", "vanilla", "all"):
            params["loaders"] = json.dumps([loader.lower()])
        if mc_version:
            params["game_versions"] = json.dumps([mc_version])
        data = self._request_json("GET", f"/project/{project_id_or_slug}/version", params=params)
        if not isinstance(data, list):
            return []
        return [self._parse_version(v) for v in data if isinstance(v, dict)]

    def get_version(self, version_id: str) -> RepoVersion:
        data = self._request_json("GET", f"/version/{version_id}")
        return self._parse_version(data)

    def get_version_by_hash(self, file_hash: str, algorithm: str = "sha512") -> Optional[RepoVersion]:
        if not file_hash:
            return None
        try:
            data = self._request_json(
                "GET", f"/version_file/{file_hash}", params={"algorithm": algorithm}
            )
            return self._parse_version(data)
        except NotFoundError:
            return None

    def get_versions_by_hashes(
        self, hashes: list[str], algorithm: str = "sha512"
    ) -> dict[str, RepoVersion]:
        clean = [h for h in dict.fromkeys(hashes) if h]
        if not clean:
            return {}
        data = self._request_json(
            "POST",
            "/version_files",
            json_body={"hashes": clean, "algorithm": algorithm},
        )
        out: dict[str, RepoVersion] = {}
        if isinstance(data, dict):
            for h, v_data in data.items():
                if isinstance(v_data, dict):
                    out[str(h)] = self._parse_version(v_data)
        return out

    def get_latest_updates_by_hashes(
        self,
        hashes: list[str],
        *,
        loaders: list[str],
        game_versions: list[str],
        algorithm: str = "sha512",
    ) -> dict[str, RepoVersion]:
        clean = [h for h in dict.fromkeys(hashes) if h]
        if not clean:
            return {}
        data = self._request_json(
            "POST",
            "/version_files/update",
            json_body={
                "hashes": clean,
                "algorithm": algorithm,
                "loaders": [l.lower() for l in loaders if l],
                "game_versions": [g for g in game_versions if g],
            },
        )
        out: dict[str, RepoVersion] = {}
        if isinstance(data, dict):
            for h, v_data in data.items():
                if isinstance(v_data, dict):
                    out[str(h)] = self._parse_version(v_data)
        return out

    def validate_download_url(self, url: str) -> None:
        """Verify URL uses HTTPS and points to an allowlisted Modrinth CDN host."""
        parsed = urlparse(url)
        if parsed.scheme.lower() != "https":
            raise UntrustedDownloadError(f"Refusing non-HTTPS download URL: {url}")
        host = (parsed.hostname or "").lower()
        if host not in self.trusted_hosts:
            raise UntrustedDownloadError(
                f"Refusing download from untrusted host '{host}'. Allowed: {sorted(self.trusted_hosts)}"
            )

    def fetch_image_bytes(self, url: str, *, max_bytes: int = 8 * 1024 * 1024) -> Optional[bytes]:
        """Download preview image bytes safely from trusted Modrinth CDN hosts with in-memory caching."""
        clean_url = (url or "").strip()
        if not clean_url:
            return None
        cached = self._image_cache.get(clean_url)
        if cached is not None:
            return cached
        try:
            self.validate_download_url(clean_url)
        except UntrustedDownloadError:
            logger.debug("Skipping non-allowlisted preview image URL: %s", clean_url)
            return None

        chunks: list[bytes] = []
        total = 0
        try:
            with self._client.stream(
                "GET",
                clean_url,
                headers={"Accept": "image/webp,image/png,image/jpeg,image/*,*/*;q=0.8"},
            ) as resp:
                if resp.status_code != 200:
                    return None
                for chunk in resp.iter_bytes(chunk_size=32768):
                    if not chunk:
                        continue
                    total += len(chunk)
                    if total > max_bytes:
                        return None
                    chunks.append(chunk)
        except httpx.HTTPError as exc:
            logger.debug("Preview image fetch failed for %s: %s", clean_url, exc)
            return None

        data = b"".join(chunks)
        if not data:
            return None
        if len(self._image_cache) >= 80:
            # Evict oldest entry to keep memory bounded
            oldest = next(iter(self._image_cache))
            self._image_cache.pop(oldest, None)
        self._image_cache[clean_url] = data
        return data

    def download_file(
        self,
        repo_file: RepoFile,
        dest_dir: Path,
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        """Download a mod file safely to `dest_dir` and verify SHA-512 / SHA-1 hashes."""
        self.validate_download_url(repo_file.url)
        safe_name = sanitize_filename(repo_file.filename)
        dest_dir.mkdir(parents=True, exist_ok=True)
        final_path = dest_dir / safe_name
        part_path = dest_dir / f".{safe_name}.part"

        h512 = hashlib.sha512()
        h1 = hashlib.sha1()
        bytes_read = 0
        total_bytes = repo_file.size

        try:
            with self._client.stream("GET", repo_file.url) as resp:
                if resp.status_code >= 400:
                    raise RepositoryError(
                        f"Download failed with HTTP {resp.status_code} for {safe_name}"
                    )
                if not total_bytes and resp.headers.get("Content-Length"):
                    try:
                        total_bytes = int(resp.headers["Content-Length"])
                    except ValueError:
                        total_bytes = 0

                with part_path.open("wb") as fh:
                    for chunk in resp.iter_bytes(chunk_size=65536):
                        if not chunk:
                            continue
                        fh.write(chunk)
                        h512.update(chunk)
                        h1.update(chunk)
                        bytes_read += len(chunk)
                        if progress_callback:
                            progress_callback(bytes_read, total_bytes, f"Downloading {safe_name}")
        except httpx.HTTPError as exc:
            part_path.unlink(missing_ok=True)
            raise NetworkError(f"Network error downloading {safe_name}: {exc}") from exc
        except Exception:
            part_path.unlink(missing_ok=True)
            raise

        # Verify cryptographic hashes whenever published by repository
        actual_sha512 = h512.hexdigest().lower()
        actual_sha1 = h1.hexdigest().lower()
        if repo_file.sha512 and actual_sha512 != repo_file.sha512.lower():
            part_path.unlink(missing_ok=True)
            raise HashVerificationError(
                f"SHA-512 verification failed for {safe_name} "
                f"(expected {repo_file.sha512[:16]}..., got {actual_sha512[:16]}...)."
            )
        if repo_file.sha1 and actual_sha1 != repo_file.sha1.lower():
            part_path.unlink(missing_ok=True)
            raise HashVerificationError(
                f"SHA-1 verification failed for {safe_name}."
            )

        part_path.replace(final_path)
        return final_path
