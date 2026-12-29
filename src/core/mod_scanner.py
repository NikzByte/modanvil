"""Minecraft instance mod folder scanner and static compatibility analyzer."""

from __future__ import annotations

import logging
from collections import defaultdict
from pathlib import Path
from typing import Callable, Optional

from core.metadata_parser import RUNTIME_BUILTIN_MOD_IDS, MetadataParser
from core.version_resolver import version_matches
from database.database_manager import DatabaseManager
from database.models import (
    DependencyKind,
    IssueSeverity,
    MinecraftInstance,
    ModLoader,
    ModMetadata,
    ScanIssue,
    ScanResult,
)

logger = logging.getLogger(__name__)


def _is_loader_compatible(mod_loader: ModLoader, instance_loader: ModLoader) -> bool:
    """Return True if a mod's loader can run on the instance's loader."""
    if instance_loader in (ModLoader.UNKNOWN, ModLoader.VANILLA):
        return True
    if mod_loader == ModLoader.UNKNOWN:
        return True
    if mod_loader == instance_loader:
        return True
    # Quilt loader runs standard Fabric mods via Quilted Fabric API / QSL compatibility layer
    if instance_loader == ModLoader.QUILT and mod_loader == ModLoader.FABRIC:
        return True
    return False


class ModScanner:
    """Scans a Minecraft instance's mods directory and analyzes static issues."""

    def __init__(
        self,
        db: Optional[DatabaseManager] = None,
        parser: Optional[MetadataParser] = None,
    ) -> None:
        self.db = db
        self.parser = parser or MetadataParser()

    def scan_instance(
        self,
        instance: MinecraftInstance,
        progress_callback: Optional[Callable[[int, int, str], None]] = None,
        persist: bool = True,
    ) -> ScanResult:
        mods_dir = Path(instance.mods_dir)
        result = ScanResult(instance=instance)

        if not mods_dir.exists() or not mods_dir.is_dir():
            result.issues.append(
                ScanIssue(
                    code="missing_mods_dir",
                    title="Mods directory does not exist",
                    severity=IssueSeverity.INFO,
                    description=(
                        f"The folder '{mods_dir}' has not been created yet. "
                        "It will be created automatically when you install a mod."
                    ),
                    suggested_fix="Launch your modded Minecraft profile once or install a mod through ModAnvil.",
                )
            )
            if persist and self.db is not None and instance.id is not None:
                self.db.sync_scanned_mods(instance.id, [])
                self.db.record_scan(instance.id, 0, 0, len(result.issues), 0, {"missing_mods_dir": True})
            return result

        # Discover .jar and .jar.disabled files (never recurse into unrelated directories)
        jar_files = sorted(
            [
                p
                for p in mods_dir.iterdir()
                if p.is_file()
                and (
                    p.name.lower().endswith(".jar")
                    or p.name.lower().endswith(".jar.disabled")
                )
            ],
            key=lambda p: p.name.lower(),
        )

        result.total_files_scanned = len(jar_files)
        parsed_mods: list[ModMetadata] = []
        for idx, file_path in enumerate(jar_files, start=1):
            if progress_callback:
                progress_callback(idx, len(jar_files), file_path.name)
            mod = self.parser.parse_jar(file_path)
            mod.instance_id = instance.id
            parsed_mods.append(mod)

        if persist and self.db is not None and instance.id is not None:
            parsed_mods = self.db.sync_scanned_mods(instance.id, parsed_mods)

        result.mods = parsed_mods
        result.corrupted_count = sum(1 for m in parsed_mods if m.is_corrupted)
        result.issues = self.analyze_mods(instance, parsed_mods)

        if persist and self.db is not None and instance.id is not None:
            self.db.record_scan(
                instance_id=instance.id,
                total_mods=len(parsed_mods),
                enabled_mods=len(result.enabled_mods),
                issue_count=len(result.issues),
                corrupted_count=result.corrupted_count,
                summary={
                    "issue_codes": [i.code for i in result.issues],
                    "total_files": result.total_files_scanned,
                },
            )

        return result

    def analyze_mods(
        self, instance: MinecraftInstance, mods: list[ModMetadata]
    ) -> list[ScanIssue]:
        """Detect duplicates, corrupted archives, version/loader mismatches, missing deps, and incompatibilities."""
        issues: list[ScanIssue] = []

        # 1. Corrupted / malformed archives
        for mod in mods:
            if mod.is_corrupted:
                issues.append(
                    ScanIssue(
                        code="corrupted_jar",
                        title=f"Corrupted or unreadable mod file: {mod.original_filename}",
                        severity=IssueSeverity.CRITICAL,
                        description=mod.parse_error or "Archive could not be opened or parsed.",
                        affected_mods=[mod.mod_id],
                        affected_files=[mod.file_path],
                        suggested_fix="Quarantine or delete the corrupted file and re-download it from a trusted repository.",
                        auto_repairable=True,
                    )
                )

        # 2. Duplicate JAR files (identical SHA-512 hash)
        by_hash: dict[str, list[ModMetadata]] = defaultdict(list)
        for mod in mods:
            if mod.sha512:
                by_hash[mod.sha512].append(mod)
        for sha, group in by_hash.items():
            if len(group) > 1:
                names = [Path(m.file_path).name for m in group]
                issues.append(
                    ScanIssue(
                        code="duplicate_jar",
                        title=f"Duplicate JAR files detected ({group[0].name})",
                        severity=IssueSeverity.ERROR,
                        description=(
                            f"Multiple files have identical contents (SHA-512 {sha[:12]}...): "
                            + ", ".join(names)
                        ),
                        affected_mods=[group[0].mod_id],
                        affected_files=[m.file_path for m in group],
                        suggested_fix="Quarantine the extra duplicate JAR copy so only one remains.",
                        auto_repairable=True,
                    )
                )

        # Build index of enabled valid mods (including `provides` and `embedded_mod_ids`)
        enabled_valid = [m for m in mods if m.enabled and not m.is_corrupted]
        disabled_by_id: dict[str, list[ModMetadata]] = defaultdict(list)
        for m in mods:
            if not m.enabled and not m.is_corrupted:
                disabled_by_id[m.mod_id.lower()].append(m)

        by_mod_id: dict[str, list[ModMetadata]] = defaultdict(list)
        provided_map: dict[str, list[ModMetadata]] = defaultdict(list)
        embedded_ids: set[str] = set()

        for mod in enabled_valid:
            key = mod.mod_id.lower()
            by_mod_id[key].append(mod)
            provided_map[key].append(mod)
            for alias in mod.provides:
                provided_map[alias.lower()].append(mod)
            for emb in mod.embedded_mod_ids:
                embedded_ids.add(emb.lower())

        # 3. Duplicate mod IDs among enabled mods
        for mod_id_low, group in by_mod_id.items():
            if len(group) > 1:
                # Skip if already reported purely as identical hash? Still report duplicate mod ID
                # when filenames/versions differ so user clearly sees version conflict duplicates.
                unique_hashes = {m.sha512 for m in group}
                if len(unique_hashes) == 1:
                    continue
                versions_desc = ", ".join(
                    f"{Path(m.file_path).name} (v{m.version})" for m in group
                )
                issues.append(
                    ScanIssue(
                        code="duplicate_mod_id",
                        title=f"Duplicate mod ID '{group[0].mod_id}'",
                        severity=IssueSeverity.CRITICAL,
                        description=f"Multiple enabled files provide mod ID '{group[0].mod_id}': {versions_desc}.",
                        affected_mods=[group[0].mod_id],
                        affected_files=[m.file_path for m in group],
                        suggested_fix="Keep only the newest compatible version and quarantine older duplicates.",
                        auto_repairable=True,
                    )
                )

        # 4. Per-mod loader, MC version, dependency, and incompatibility checks
        for mod in enabled_valid:
            # 4a. Incorrect mod loader
            if not _is_loader_compatible(mod.loader, instance.loader):
                issues.append(
                    ScanIssue(
                        code="wrong_loader",
                        title=f"Wrong mod loader for {mod.name}",
                        severity=IssueSeverity.CRITICAL,
                        description=(
                            f"'{mod.name}' ({mod.original_filename}) is built for {mod.loader.value}, "
                            f"but instance '{instance.name}' uses {instance.loader.value}."
                        ),
                        affected_mods=[mod.mod_id],
                        affected_files=[mod.file_path],
                        suggested_fix=(
                            f"Disable '{mod.name}' or replace it with its {instance.loader.value} release."
                        ),
                        auto_repairable=True,
                    )
                )

            # 4b. Incompatible Minecraft version
            if instance.mc_version and mod.mc_version_requirement:
                if not version_matches(instance.mc_version, mod.mc_version_requirement, mod.loader):
                    issues.append(
                        ScanIssue(
                            code="incompatible_mc_version",
                            title=f"Incompatible Minecraft version for {mod.name}",
                            severity=IssueSeverity.ERROR,
                            description=(
                                f"'{mod.name}' requires Minecraft {mod.mc_version_requirement}, "
                                f"but instance '{instance.name}' runs Minecraft {instance.mc_version}."
                            ),
                            affected_mods=[mod.mod_id],
                            affected_files=[mod.file_path],
                            required_version=mod.mc_version_requirement,
                            installed_version=instance.mc_version,
                            suggested_fix=(
                                f"Replace '{mod.name}' with a version supporting Minecraft {instance.mc_version}, or disable it."
                            ),
                            auto_repairable=True,
                        )
                    )

            # 4c. Required dependencies & version checks
            for dep in mod.dependencies:
                dep_low = dep.mod_id.lower()

                if dep.kind == DependencyKind.REQUIRED:
                    # Check loader version if declared (e.g. fabricloader >=0.15.0)
                    if dep_low in ("fabricloader", "fabric-loader", "forge", "neoforge", "quilt_loader", "quilt-loader"):
                        if instance.loader_version and dep.version_range not in ("*", ""):
                            if not version_matches(instance.loader_version, dep.version_range, mod.loader):
                                issues.append(
                                    ScanIssue(
                                        code="incompatible_loader_version",
                                        title=f"{mod.name} requires newer {dep.mod_id}",
                                        severity=IssueSeverity.ERROR,
                                        description=(
                                            f"'{mod.name}' requires {dep.mod_id} {dep.version_range}, "
                                            f"but instance has loader version {instance.loader_version}."
                                        ),
                                        affected_mods=[mod.mod_id],
                                        affected_files=[mod.file_path],
                                        related_mod_id=dep.mod_id,
                                        required_version=dep.version_range,
                                        installed_version=instance.loader_version,
                                        suggested_fix=f"Update {instance.loader.value} loader to satisfy {dep.version_range}.",
                                        auto_repairable=False,
                                    )
                                )
                        continue

                    if dep_low in RUNTIME_BUILTIN_MOD_IDS:
                        continue

                    # Satisfied by an embedded Jar-in-Jar library?
                    if dep_low in embedded_ids:
                        continue

                    providers = provided_map.get(dep_low, [])
                    if not providers:
                        disabled_matches = disabled_by_id.get(dep_low, [])
                        if disabled_matches:
                            issues.append(
                                ScanIssue(
                                    code="disabled_dependency",
                                    title=f"Required dependency '{dep.mod_id}' is disabled",
                                    severity=IssueSeverity.ERROR,
                                    description=(
                                        f"'{mod.name}' requires '{dep.mod_id}' ({dep.version_range}), "
                                        f"which is installed as '{Path(disabled_matches[0].file_path).name}' but currently disabled."
                                    ),
                                    affected_mods=[mod.mod_id, dep.mod_id],
                                    affected_files=[mod.file_path, disabled_matches[0].file_path],
                                    related_mod_id=dep.mod_id,
                                    required_version=dep.version_range,
                                    suggested_fix=f"Re-enable '{disabled_matches[0].name}' in Mod Manager.",
                                    auto_repairable=False,
                                )
                            )
                        else:
                            issues.append(
                                ScanIssue(
                                    code="missing_dependency",
                                    title=f"Missing required dependency '{dep.mod_id}' for {mod.name}",
                                    severity=IssueSeverity.CRITICAL,
                                    description=(
                                        f"'{mod.name}' ({mod.mod_id}) requires '{dep.mod_id}' "
                                        f"(version {dep.version_range}), which is not installed."
                                    ),
                                    affected_mods=[mod.mod_id],
                                    affected_files=[mod.file_path],
                                    related_mod_id=dep.mod_id,
                                    required_version=dep.version_range,
                                    suggested_fix=f"Install '{dep.mod_id}' compatible with Minecraft {instance.mc_version or 'your version'}.",
                                    auto_repairable=True,
                                )
                            )
                        continue

                    # Verify installed dependency version satisfies constraint
                    if dep.version_range and dep.version_range != "*":
                        any_match = any(
                            version_matches(p.version, dep.version_range, mod.loader)
                            for p in providers
                            if p.version and p.version != "unknown"
                        )
                        if not any_match:
                            installed_vers = ", ".join(p.version for p in providers)
                            issues.append(
                                ScanIssue(
                                    code="incompatible_dependency_version",
                                    title=f"Dependency version mismatch: {dep.mod_id}",
                                    severity=IssueSeverity.ERROR,
                                    description=(
                                        f"'{mod.name}' requires '{dep.mod_id}' {dep.version_range}, "
                                        f"but installed version is {installed_vers}."
                                    ),
                                    affected_mods=[mod.mod_id, providers[0].mod_id],
                                    affected_files=[mod.file_path, providers[0].file_path],
                                    related_mod_id=dep.mod_id,
                                    required_version=dep.version_range,
                                    installed_version=installed_vers,
                                    suggested_fix=f"Update or replace '{dep.mod_id}' to satisfy {dep.version_range}.",
                                    auto_repairable=True,
                                )
                            )

                elif dep.kind == DependencyKind.INCOMPATIBLE:
                    if dep_low in RUNTIME_BUILTIN_MOD_IDS:
                        continue
                    conflicting = provided_map.get(dep_low, [])
                    for conflict_mod in conflicting:
                        if conflict_mod.file_path == mod.file_path:
                            continue
                        if version_matches(conflict_mod.version, dep.version_range or "*", mod.loader):
                            issues.append(
                                ScanIssue(
                                    code="mod_incompatibility",
                                    title=f"Incompatible mods: {mod.name} breaks {conflict_mod.name}",
                                    severity=IssueSeverity.CRITICAL,
                                    description=(
                                        f"'{mod.name}' explicitly declares an incompatibility with "
                                        f"'{conflict_mod.name}' ({dep.mod_id} {dep.version_range})."
                                    ),
                                    affected_mods=[mod.mod_id, conflict_mod.mod_id],
                                    affected_files=[mod.file_path, conflict_mod.file_path],
                                    related_mod_id=conflict_mod.mod_id,
                                    suggested_fix=f"Disable or remove either '{mod.name}' or '{conflict_mod.name}'.",
                                    auto_repairable=True,
                                )
                            )

        return issues
