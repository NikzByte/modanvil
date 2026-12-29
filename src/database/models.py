"""Domain data models and enumerations for ModAnvil."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional


def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class ModLoader(str, Enum):
    FABRIC = "fabric"
    FORGE = "forge"
    NEOFORGE = "neoforge"
    QUILT = "quilt"
    VANILLA = "vanilla"
    UNKNOWN = "unknown"

    @classmethod
    def from_str(cls, value: Optional[str]) -> "ModLoader":
        if not value:
            return cls.UNKNOWN
        normalized = value.strip().lower().replace("-", "").replace("_", "")
        mapping = {
            "fabric": cls.FABRIC,
            "fabricloader": cls.FABRIC,
            "forge": cls.FORGE,
            "neoforge": cls.NEOFORGE,
            "quilt": cls.QUILT,
            "quiltloader": cls.QUILT,
            "vanilla": cls.VANILLA,
        }
        return mapping.get(normalized, cls.UNKNOWN)


class DependencyKind(str, Enum):
    REQUIRED = "required"
    OPTIONAL = "optional"
    RECOMMENDED = "recommended"
    INCOMPATIBLE = "incompatible"
    EMBEDDED = "embedded"


class InstallOrigin(str, Enum):
    USER_EXPLICIT = "user_explicit"
    AUTO_DEPENDENCY = "auto_dependency"
    PREEXISTING_UNKNOWN = "preexisting_unknown"


class IssueSeverity(str, Enum):
    CRITICAL = "critical"
    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class FindingStatus(str, Enum):
    CONFIRMED = "confirmed"
    SUSPECTED = "suspected"


class ConfidenceLevel(str, Enum):
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


@dataclass
class MinecraftInstance:
    """Represents an isolated Minecraft Java Edition installation or profile."""

    name: str
    root_dir: str
    mods_dir: str
    mc_version: str = ""
    loader: ModLoader = ModLoader.UNKNOWN
    loader_version: str = ""
    java_version: str = ""
    launcher_type: str = "default"  # default | manual | prism | modrinth | curseforge
    profile_id: str = ""
    is_active: bool = False
    id: Optional[int] = None
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)


@dataclass
class ModDependency:
    """A dependency or incompatibility relationship declared by a mod."""

    mod_id: str
    version_range: str = "*"
    kind: DependencyKind = DependencyKind.REQUIRED
    project_id: Optional[str] = None
    version_id: Optional[str] = None


@dataclass
class ModMetadata:
    """Structured metadata extracted from a mod JAR without executing it."""

    mod_id: str
    name: str
    version: str
    loader: ModLoader
    file_path: str
    original_filename: str
    file_size: int
    sha512: str
    sha1: str
    enabled: bool = True
    description: str = ""
    authors: list[str] = field(default_factory=list)
    mc_version_requirement: str = ""
    dependencies: list[ModDependency] = field(default_factory=list)
    provides: list[str] = field(default_factory=list)
    embedded_mod_ids: list[str] = field(default_factory=list)
    metadata_format: str = ""
    parse_error: Optional[str] = None
    is_corrupted: bool = False
    # Persistent tracking fields populated from DB / repository
    db_id: Optional[int] = None
    instance_id: Optional[int] = None
    project_id: Optional[str] = None
    version_id: Optional[str] = None
    source_repository: Optional[str] = None
    install_origin: InstallOrigin = InstallOrigin.PREEXISTING_UNKNOWN
    is_protected: bool = False
    categories: list[str] = field(default_factory=list)

    @property
    def required_dependencies(self) -> list[ModDependency]:
        return [d for d in self.dependencies if d.kind == DependencyKind.REQUIRED]

    @property
    def optional_dependencies(self) -> list[ModDependency]:
        return [
            d
            for d in self.dependencies
            if d.kind in (DependencyKind.OPTIONAL, DependencyKind.RECOMMENDED)
        ]

    @property
    def incompatible_mods(self) -> list[ModDependency]:
        return [d for d in self.dependencies if d.kind == DependencyKind.INCOMPATIBLE]


@dataclass
class ScanIssue:
    """A concrete problem detected while scanning an instance's mods folder."""

    code: str  # e.g. duplicate_mod_id, duplicate_jar, missing_dependency, mc_incompatible, ...
    title: str
    severity: IssueSeverity
    description: str
    affected_mods: list[str] = field(default_factory=list)
    affected_files: list[str] = field(default_factory=list)
    related_mod_id: Optional[str] = None
    required_version: Optional[str] = None
    installed_version: Optional[str] = None
    suggested_fix: str = ""
    auto_repairable: bool = False


@dataclass
class ScanResult:
    """Complete output of scanning a Minecraft instance's mods directory."""

    instance: MinecraftInstance
    mods: list[ModMetadata] = field(default_factory=list)
    issues: list[ScanIssue] = field(default_factory=list)
    scanned_at: str = field(default_factory=utc_now_iso)
    total_files_scanned: int = 0
    corrupted_count: int = 0

    @property
    def enabled_mods(self) -> list[ModMetadata]:
        return [m for m in self.mods if m.enabled and not m.is_corrupted]

    @property
    def disabled_mods(self) -> list[ModMetadata]:
        return [m for m in self.mods if not m.enabled]


# --- Repository models ---


@dataclass
class RepoFile:
    """A downloadable file belonging to a repository version."""

    url: str
    filename: str
    primary: bool = True
    size: int = 0
    sha512: Optional[str] = None
    sha1: Optional[str] = None


@dataclass
class RepoDependency:
    """A dependency declared by a repository version."""

    dependency_type: DependencyKind
    project_id: Optional[str] = None
    version_id: Optional[str] = None
    file_name: Optional[str] = None


@dataclass
class RepoVersion:
    """A release version of a project in a mod repository."""

    version_id: str
    project_id: str
    name: str
    version_number: str
    game_versions: list[str] = field(default_factory=list)
    loaders: list[str] = field(default_factory=list)
    version_type: str = "release"
    date_published: str = ""
    files: list[RepoFile] = field(default_factory=list)
    dependencies: list[RepoDependency] = field(default_factory=list)
    repository: str = "modrinth"

    @property
    def primary_file(self) -> Optional[RepoFile]:
        for f in self.files:
            if f.primary:
                return f
        return self.files[0] if self.files else None


@dataclass
class RepoProject:
    """Summary or full details of a mod project in a repository."""

    project_id: str
    slug: str
    title: str
    description: str = ""
    body: str = ""
    author: str = ""
    categories: list[str] = field(default_factory=list)
    loaders: list[str] = field(default_factory=list)
    game_versions: list[str] = field(default_factory=list)
    downloads: int = 0
    icon_url: str = ""
    featured_gallery: str = ""
    gallery_urls: list[str] = field(default_factory=list)
    source_url: str = ""
    repository: str = "modrinth"


# --- Dependency install plan models ---


@dataclass
class PlannedModInstall:
    """A single mod scheduled to be installed or upgraded in a plan."""

    project: RepoProject
    version: RepoVersion
    file: RepoFile
    origin: InstallOrigin
    required_by: list[str] = field(default_factory=list)
    replaces_file: Optional[str] = None
    replaces_version: Optional[str] = None
    reason: str = ""


@dataclass
class DependencyConflict:
    """A version conflict, incompatibility, or cycle detected during resolution."""

    conflict_type: str  # version_conflict | incompatible | circular | missing_compatible_version
    subject: str
    message: str
    involved_mods: list[str] = field(default_factory=list)


@dataclass
class InstallPlan:
    """Previewable installation plan presented to the user before making changes."""

    target_project: RepoProject
    target_version: RepoVersion
    to_install: list[PlannedModInstall] = field(default_factory=list)
    optional_dependencies: list[tuple[RepoProject, Optional[RepoVersion], DependencyKind]] = (
        field(default_factory=list)
    )
    already_satisfied: list[str] = field(default_factory=list)
    conflicts: list[DependencyConflict] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def has_blocking_conflicts(self) -> bool:
        return any(
            c.conflict_type in ("version_conflict", "incompatible", "missing_compatible_version")
            for c in self.conflicts
        )


# --- Backup & Restore models ---


@dataclass
class BackupRecord:
    """Metadata for a backed-up or quarantined mod file."""

    instance_id: int
    batch_id: str
    reason: str  # pre_remove | pre_update | pre_repair | quarantine | pre_install_replace
    original_path: str
    backup_path: str
    original_filename: str
    mod_id: str = ""
    mod_name: str = ""
    mod_version: str = ""
    sha512: str = ""
    restored: bool = False
    id: Optional[int] = None
    created_at: str = field(default_factory=utc_now_iso)


# --- Diagnostics & AI models ---


@dataclass
class DiagnosticFinding:
    """A structured finding produced by rule-based log/crash analysis."""

    title: str
    severity: IssueSeverity
    category: str
    status: FindingStatus
    confidence: ConfidenceLevel
    likely_cause: str
    evidence: list[str] = field(default_factory=list)
    affected_mods: list[str] = field(default_factory=list)
    suggested_solutions: list[str] = field(default_factory=list)
    auto_repair_supported: bool = False
    repair_action_type: Optional[str] = None
    repair_parameters: dict[str, Any] = field(default_factory=dict)


@dataclass
class AIDiagnosticResponse:
    """Structured diagnostic report returned by an AI provider."""

    summary: str
    suspected_causes: list[dict[str, str]] = field(default_factory=list)
    affected_mods: list[str] = field(default_factory=list)
    evidence: list[str] = field(default_factory=list)
    confidence: ConfidenceLevel = ConfidenceLevel.LOW
    recommended_actions: list[dict[str, Any]] = field(default_factory=list)
    additional_information_needed: list[str] = field(default_factory=list)
    raw_provider: str = "gemini"
    model_name: str = ""


@dataclass
class DiagnosticReport:
    """Combined rule-based + optional AI diagnostic report."""

    instance_id: int
    user_description: str = ""
    log_sources: list[str] = field(default_factory=list)
    confirmed_findings: list[DiagnosticFinding] = field(default_factory=list)
    suspected_findings: list[DiagnosticFinding] = field(default_factory=list)
    manual_guide_steps: list[str] = field(default_factory=list)
    ai_response: Optional[AIDiagnosticResponse] = None
    ai_error: Optional[str] = None
    created_at: str = field(default_factory=utc_now_iso)
    id: Optional[int] = None


# --- Repair models ---


@dataclass
class RepairAction:
    """A single predefined, safe, reversible repair step."""

    action_type: str  # disable_mod | install_missing_dependency | replace_incompatible_version | restore_previous_version | quarantine_duplicate_mod | update_mod
    title: str
    reason: str
    affected_mods: list[str] = field(default_factory=list)
    affected_files: list[str] = field(default_factory=list)
    parameters: dict[str, Any] = field(default_factory=dict)


@dataclass
class RepairResult:
    """Outcome of executing a RepairAction with rollback reference."""

    action: RepairAction
    success: bool
    message: str
    backup_batch_id: Optional[str] = None
    created_files: list[str] = field(default_factory=list)
    modified_files: list[tuple[str, str]] = field(default_factory=list)  # (old_path, new_path)
    repair_record_id: Optional[int] = None


# --- Update models ---


@dataclass
class ModUpdateCandidate:
    """Update evaluation for a single installed mod."""

    mod: ModMetadata
    status: str  # update_available | up_to_date | unmatched | incompatible | error
    current_version: str
    available_version: Optional[str] = None
    project: Optional[RepoProject] = None
    target_version: Optional[RepoVersion] = None
    target_file: Optional[RepoFile] = None
    notes: str = ""
    missing_dependencies: list[str] = field(default_factory=list)


# --- Cleanup models ---


@dataclass
class CleanupCandidate:
    """An automatically installed dependency suspected to be unused."""

    mod: ModMetadata
    reason: str
    former_parents: list[str] = field(default_factory=list)
    installed_at: Optional[str] = None
