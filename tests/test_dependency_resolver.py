"""Automated tests for DependencyResolver: recursive resolution, optional exclusion, cycles, conflicts, and rollback."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Callable, Optional

import pytest

from core.backup_manager import BackupManager
from core.dependency_resolver import DependencyResolutionError, DependencyResolver
from core.mod_scanner import ModScanner
from database.database_manager import DatabaseManager
from database.models import (
    DependencyKind,
    InstallOrigin,
    MinecraftInstance,
    RepoDependency,
    RepoFile,
    RepoProject,
    RepoVersion,
)
from repositories.base_repository import BaseModRepository, HashVerificationError, NotFoundError
from tests.conftest import make_fabric_jar


class FakeRepository(BaseModRepository):
    """In-memory mock repository backed by synthetic valid JAR files."""

    name = "mockrinth"

    def __init__(self, tmp_dir: Path) -> None:
        self.tmp_dir = tmp_dir
        self.projects: dict[str, RepoProject] = {}
        self.versions_by_project: dict[str, list[RepoVersion]] = {}
        self.versions_by_id: dict[str, RepoVersion] = {}
        self.file_paths: dict[str, Path] = {}
        self.fail_download_filenames: set[str] = set()

    def register(
        self,
        project_id: str,
        slug: str,
        title: str,
        version_id: str,
        version_number: str,
        *,
        mc_versions: Optional[list[str]] = None,
        loaders: Optional[list[str]] = None,
        dependencies: Optional[list[RepoDependency]] = None,
        jar_depends: Optional[dict[str, str]] = None,
    ) -> tuple[RepoProject, RepoVersion]:
        jar_name = f"{slug}-{version_number}.jar"
        jar_path = make_fabric_jar(
            self.tmp_dir / "repo_jars" / jar_name,
            mod_id=slug.replace("-", "_"),
            version=version_number,
            name=title,
            depends=jar_depends,
        )
        raw = jar_path.read_bytes()
        sha512 = hashlib.sha512(raw).hexdigest()
        sha1 = hashlib.sha1(raw).hexdigest()
        self.file_paths[jar_name] = jar_path

        proj = self.projects.get(project_id) or RepoProject(
            project_id=project_id, slug=slug, title=title, repository=self.name
        )
        self.projects[project_id] = proj

        ver = RepoVersion(
            version_id=version_id,
            project_id=project_id,
            name=f"{title} {version_number}",
            version_number=version_number,
            game_versions=mc_versions or ["1.20.1"],
            loaders=loaders or ["fabric"],
            files=[
                RepoFile(
                    url=f"https://cdn.modrinth.com/data/{project_id}/{jar_name}",
                    filename=jar_name,
                    primary=True,
                    size=len(raw),
                    sha512=sha512,
                    sha1=sha1,
                )
            ],
            dependencies=dependencies or [],
            repository=self.name,
        )
        self.versions_by_project.setdefault(project_id, []).append(ver)
        self.versions_by_id[version_id] = ver
        return proj, ver

    def search_mods(self, query: str, **kwargs) -> list[RepoProject]:
        return [p for p in self.projects.values() if query.lower() in p.title.lower()]

    def get_project(self, project_id_or_slug: str) -> RepoProject:
        if project_id_or_slug in self.projects:
            return self.projects[project_id_or_slug]
        for p in self.projects.values():
            if p.slug == project_id_or_slug:
                return p
        raise NotFoundError(project_id_or_slug)

    def get_projects(self, project_ids: list[str]) -> dict[str, RepoProject]:
        return {pid: self.projects[pid] for pid in project_ids if pid in self.projects}

    def get_project_versions(self, project_id_or_slug: str, **kwargs) -> list[RepoVersion]:
        proj = self.get_project(project_id_or_slug)
        return list(self.versions_by_project.get(proj.project_id, []))

    def get_version(self, version_id: str) -> RepoVersion:
        if version_id not in self.versions_by_id:
            raise NotFoundError(version_id)
        return self.versions_by_id[version_id]

    def get_version_by_hash(self, file_hash: str, algorithm: str = "sha512") -> Optional[RepoVersion]:
        for v in self.versions_by_id.values():
            if v.primary_file and getattr(v.primary_file, algorithm) == file_hash:
                return v
        return None

    def get_versions_by_hashes(self, hashes: list[str], algorithm: str = "sha512") -> dict[str, RepoVersion]:
        out: dict[str, RepoVersion] = {}
        for h in hashes:
            found = self.get_version_by_hash(h, algorithm)
            if found:
                out[h] = found
        return out

    def get_latest_updates_by_hashes(self, hashes: list[str], *, loaders, game_versions, algorithm="sha512") -> dict[str, RepoVersion]:
        out: dict[str, RepoVersion] = {}
        for h in hashes:
            cur = self.get_version_by_hash(h, algorithm)
            if cur:
                vers = self.versions_by_project.get(cur.project_id, [])
                if vers:
                    out[h] = vers[-1]
        return out

    def download_file(self, repo_file: RepoFile, dest_dir: Path, *, progress_callback: Optional[Callable] = None) -> Path:
        if repo_file.filename in self.fail_download_filenames:
            raise HashVerificationError(f"Simulated download failure for {repo_file.filename}")
        src = self.file_paths[repo_file.filename]
        dest_dir.mkdir(parents=True, exist_ok=True)
        out = dest_dir / repo_file.filename
        out.write_bytes(src.read_bytes())
        return out


def test_recursive_dependency_resolution_and_optional_exclusion(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    repo = FakeRepository(tmp_path)
    p_base, _ = repo.register("p_base", "base-lib", "Base Lib", "v_base_1", "1.0.0")
    p_mid, _ = repo.register(
        "p_mid",
        "mid-lib",
        "Mid Lib",
        "v_mid_1",
        "2.0.0",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_base")],
    )
    p_opt, _ = repo.register("p_opt", "opt-addon", "Optional Addon", "v_opt_1", "1.0.0")
    p_main, v_main = repo.register(
        "p_main",
        "main-mod",
        "Main Mod",
        "v_main_1",
        "3.0.0",
        dependencies=[
            RepoDependency(DependencyKind.REQUIRED, project_id="p_mid"),
            RepoDependency(DependencyKind.OPTIONAL, project_id="p_opt"),
        ],
    )

    backup_mgr = BackupManager(temp_db, backup_root=tmp_path / "backups")
    scanner = ModScanner(temp_db)
    resolver = DependencyResolver(
        temp_db, repo, backup_mgr, scanner, staging_root=tmp_path / "staging"
    )

    plan = resolver.build_install_plan(fabric_instance, p_main, v_main)
    assert not plan.has_blocking_conflicts
    planned_ids = {item.project.project_id for item in plan.to_install}
    assert planned_ids == {"p_main", "p_mid", "p_base"}
    # Optional mod must NOT be in to_install automatically
    assert "p_opt" not in planned_ids
    assert len(plan.optional_dependencies) == 1
    assert plan.optional_dependencies[0][0].project_id == "p_opt"

    # Execute installation plan
    msg = resolver.execute_install_plan(fabric_instance, plan)
    assert "3 mod(s)" in msg

    mods = {m.project_id: m for m in temp_db.list_mods(fabric_instance.id)}
    assert set(mods.keys()) == {"p_main", "p_mid", "p_base"}
    assert mods["p_main"].install_origin == InstallOrigin.USER_EXPLICIT
    assert mods["p_mid"].install_origin == InstallOrigin.AUTO_DEPENDENCY
    assert mods["p_base"].install_origin == InstallOrigin.AUTO_DEPENDENCY


def test_circular_dependencies_and_version_conflicts(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    repo = FakeRepository(tmp_path)
    # Circular: A -> B -> A
    p_a, v_a = repo.register(
        "p_a",
        "mod-a",
        "Mod A",
        "va1",
        "1.0.0",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_b")],
    )
    repo.register(
        "p_b",
        "mod-b",
        "Mod B",
        "vb1",
        "1.0.0",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_a")],
    )

    backup_mgr = BackupManager(temp_db, backup_root=tmp_path / "backups")
    resolver = DependencyResolver(temp_db, repo, backup_mgr, ModScanner(temp_db))

    plan_cycle = resolver.build_install_plan(fabric_instance, p_a, v_a)
    assert any(c.conflict_type == "circular" for c in plan_cycle.conflicts)
    assert len(plan_cycle.to_install) == 2  # terminated cleanly without infinite loop

    # Version conflict: Root requires X (pinned to lib v1) and Y (pinned to lib v2)
    repo.register("p_lib", "shared-lib", "Shared Lib", "vlib1", "1.0.0")
    repo.register("p_lib", "shared-lib", "Shared Lib", "vlib2", "2.0.0")
    repo.register(
        "p_x",
        "mod-x",
        "Mod X",
        "vx1",
        "1.0.0",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_lib", version_id="vlib1")],
    )
    repo.register(
        "p_y",
        "mod-y",
        "Mod Y",
        "vy1",
        "1.0.0",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_lib", version_id="vlib2")],
    )
    p_root, v_root = repo.register(
        "p_root",
        "root-pack",
        "Root Pack",
        "vroot1",
        "1.0.0",
        dependencies=[
            RepoDependency(DependencyKind.REQUIRED, project_id="p_x"),
            RepoDependency(DependencyKind.REQUIRED, project_id="p_y"),
        ],
    )

    plan_conflict = resolver.build_install_plan(fabric_instance, p_root, v_root)
    assert plan_conflict.has_blocking_conflicts
    assert any(c.conflict_type == "version_conflict" for c in plan_conflict.conflicts)


def test_transactional_rollback_on_partial_failure(
    tmp_path: Path, temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    repo = FakeRepository(tmp_path)
    repo.register("p_dep", "dep-mod", "Dep Mod", "vdep1", "1.0.0")
    p_main, v_main = repo.register(
        "p_main",
        "main-mod",
        "Main Mod",
        "vmain1",
        "1.0.0",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_dep")],
    )
    # Force failure on dependency download
    repo.fail_download_filenames.add("dep-mod-1.0.0.jar")

    backup_mgr = BackupManager(temp_db, backup_root=tmp_path / "backups")
    resolver = DependencyResolver(
        temp_db, repo, backup_mgr, ModScanner(temp_db), staging_root=tmp_path / "staging"
    )
    plan = resolver.build_install_plan(fabric_instance, p_main, v_main)

    with pytest.raises(DependencyResolutionError):
        resolver.execute_install_plan(fabric_instance, plan)

    # Mods folder must remain completely clean (nothing partially left behind!)
    mods_dir = Path(fabric_instance.mods_dir)
    assert list(mods_dir.iterdir()) == []
