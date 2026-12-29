"""Unit tests for loader-specific version comparison and constraint evaluation."""

from __future__ import annotations

from core.version_resolver import (
    are_constraints_compatible,
    compare_versions,
    is_newer_version,
    matches_fabric_range,
    matches_maven_range,
    version_matches,
)
from database.models import ModLoader


def test_compare_basic_and_prerelease_versions() -> None:
    assert compare_versions("1.20.1", "1.20.4") < 0
    assert compare_versions("1.20.10", "1.20.2") > 0
    assert compare_versions("1.20.1", "1.20.1+build.42") == 0
    assert compare_versions("1.21.0", "1.21") == 0
    assert compare_versions("1.21-rc1", "1.21") < 0
    assert compare_versions("1.21-alpha.1", "1.21-beta.1") < 0
    assert is_newer_version("0.5.9+mc1.20.1", "0.5.8+mc1.20.1")
    assert not is_newer_version("0.5.8", "0.5.8")


def test_fabric_semver_predicates() -> None:
    assert matches_fabric_range("1.20.1", ">=1.20.1")
    assert matches_fabric_range("1.20.4", ">=1.20.1 <1.21")
    assert not matches_fabric_range("1.21.0", ">=1.20.1 <1.21")
    assert matches_fabric_range("1.20.6", "1.20.x")
    assert not matches_fabric_range("1.21.0", "1.20.x")
    assert matches_fabric_range("1.20.4", "~1.20.1")
    assert not matches_fabric_range("1.21.0", "~1.20.1")
    assert matches_fabric_range("1.25.0", "^1.20.1")
    assert not matches_fabric_range("2.0.0", "^1.20.1")
    assert matches_fabric_range("1.20.4", ["1.20.1", "1.20.4"])
    assert not matches_fabric_range("1.20.2", ["1.20.1", "1.20.4"])
    assert matches_fabric_range("1.20.1", "1.19.4 || 1.20.1")


def test_forge_maven_ranges() -> None:
    assert matches_maven_range("1.20.1", "[1.20.1,1.21)")
    assert matches_maven_range("1.20.6", "[1.20.1,1.21)")
    assert not matches_maven_range("1.21", "[1.20.1,1.21)")
    assert not matches_maven_range("1.20", "[1.20.1,1.21)")
    assert matches_maven_range("47.2.0", "[47,)")
    assert not matches_maven_range("46.0.1", "[47,)")
    assert matches_maven_range("1.20.1", "[1.20.1]")
    assert not matches_maven_range("1.20.2", "[1.20.1]")
    assert matches_maven_range("2.5.0", "[1.0,1.5],[2.0,)")
    assert not matches_maven_range("1.8.0", "[1.0,1.5],[2.0,)")
    assert matches_maven_range("1.20.4", "(1.20.1,1.20.4]")
    assert not matches_maven_range("1.20.1", "(1.20.1,1.20.4]")


def test_loader_aware_version_matches() -> None:
    assert version_matches("1.20.1", "[1.20.1,1.21)", ModLoader.FORGE)
    assert version_matches("21.1.42", "[21.1,)", ModLoader.NEOFORGE)
    assert version_matches("0.92.2+1.20.1", ">=0.91.0", ModLoader.FABRIC)
    assert not version_matches("0.88.0", ">=0.91.0", ModLoader.FABRIC)


def test_constraint_compatibility_detection() -> None:
    assert are_constraints_compatible(
        [(">=1.0.0 <2.0.0", ModLoader.FABRIC), (">=1.5.0", ModLoader.FABRIC)]
    )
    assert not are_constraints_compatible(
        [(">=2.0.0", ModLoader.FABRIC), ("<1.5.0", ModLoader.FABRIC)]
    )
