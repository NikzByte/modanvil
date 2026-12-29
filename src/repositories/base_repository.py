"""Abstract mod repository interface and error hierarchy.

Allows integrating Modrinth initially and plugging in additional repositories
(such as CurseForge or Hangar) later without altering core resolution or UI logic.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path
from typing import Callable, Optional

from database.models import RepoFile, RepoProject, RepoVersion


class RepositoryError(Exception):
    """Base exception for mod repository operations."""


class NetworkError(RepositoryError):
    """Raised when the repository cannot be reached or times out."""


class RateLimitError(RepositoryError):
    """Raised when the repository rate limit is exceeded even after retries."""


class NotFoundError(RepositoryError):
    """Raised when a requested project, version, or file hash is not found."""


class UntrustedDownloadError(RepositoryError):
    """Raised when a download URL does not belong to an allowlisted repository host."""


class HashVerificationError(RepositoryError):
    """Raised when a downloaded file fails cryptographic hash verification."""


class BaseModRepository(ABC):
    """Abstract repository provider contract."""

    name: str = "base"

    @abstractmethod
    def search_mods(
        self,
        query: str,
        *,
        mc_version: Optional[str] = None,
        loader: Optional[str] = None,
        limit: int = 20,
        offset: int = 0,
    ) -> list[RepoProject]:
        """Search for mod projects matching query and optional filters."""

    @abstractmethod
    def get_project(self, project_id_or_slug: str) -> RepoProject:
        """Fetch full project metadata by ID or slug."""

    @abstractmethod
    def get_projects(self, project_ids: list[str]) -> dict[str, RepoProject]:
        """Batch-fetch multiple projects keyed by project_id."""

    @abstractmethod
    def get_project_versions(
        self,
        project_id_or_slug: str,
        *,
        mc_version: Optional[str] = None,
        loader: Optional[str] = None,
    ) -> list[RepoVersion]:
        """List release versions for a project filtered by MC version and loader."""

    @abstractmethod
    def get_version(self, version_id: str) -> RepoVersion:
        """Fetch a single version by version ID."""

    @abstractmethod
    def get_version_by_hash(self, file_hash: str, algorithm: str = "sha512") -> Optional[RepoVersion]:
        """Look up a version matching a local file hash."""

    @abstractmethod
    def get_versions_by_hashes(
        self, hashes: list[str], algorithm: str = "sha512"
    ) -> dict[str, RepoVersion]:
        """Batch look up versions matching multiple local file hashes."""

    @abstractmethod
    def get_latest_updates_by_hashes(
        self,
        hashes: list[str],
        *,
        loaders: list[str],
        game_versions: list[str],
        algorithm: str = "sha512",
    ) -> dict[str, RepoVersion]:
        """Batch fetch latest compatible versions for installed file hashes."""

    @abstractmethod
    def download_file(
        self,
        repo_file: RepoFile,
        dest_dir: Path,
        *,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
    ) -> Path:
        """Download a file from a trusted repository URL and verify its hash."""
