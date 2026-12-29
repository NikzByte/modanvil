"""Loader-specific version parsing, comparison, and constraint evaluation.

Supports:
- Fabric / Quilt SemVer predicates (>=, <=, >, <, =, ^, ~, *, x, ||, space-AND)
- Forge / NeoForge Maven version ranges ([1.20.1,1.21), [47,), [1.20.1], unions)
- Minecraft version normalization (1.20.1, 1.21-pre1, 1.21-rc1, snapshots 24w14a)
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Optional

from database.models import ModLoader


_BUILD_META_RE = re.compile(r"\+.*$")
_SNAPSHOT_RE = re.compile(r"^(\d{2})w(\d{2})([a-z])$", re.IGNORECASE)
_PRE_STAGE_ORDER = {
    "dev": 0,
    "snapshot": 1,
    "alpha": 2,
    "a": 2,
    "beta": 3,
    "b": 3,
    "pre": 4,
    "rc": 5,
    "release": 6,
    "final": 6,
}


@dataclass(frozen=True)
class ParsedVersion:
    """Normalized comparable representation of a Minecraft or mod version."""

    raw: str
    components: tuple[int, ...]
    prerelease: tuple[tuple[int, int | str], ...] = ()
    is_snapshot: bool = False

    def __lt__(self, other: "ParsedVersion") -> bool:
        return compare_parsed(self, other) < 0

    def __le__(self, other: "ParsedVersion") -> bool:
        return compare_parsed(self, other) <= 0

    def __gt__(self, other: "ParsedVersion") -> bool:
        return compare_parsed(self, other) > 0

    def __ge__(self, other: "ParsedVersion") -> bool:
        return compare_parsed(self, other) >= 0

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, ParsedVersion):
            return NotImplemented
        return compare_parsed(self, other) == 0


def _tokenize_prerelease(pre: str) -> tuple[tuple[int, int | str], ...]:
    tokens: list[tuple[int, int | str]] = []
    for part in re.split(r"[.\-_]+", pre.strip()):
        if not part:
            continue
        m = re.match(r"^([a-zA-Z]+)(\d+)$", part)
        if m:
            label = m.group(1).lower()
            num = int(m.group(2))
            if label in _PRE_STAGE_ORDER:
                tokens.append((0, _PRE_STAGE_ORDER[label]))
            else:
                tokens.append((1, label))
            tokens.append((0, num))
        elif part.isdigit():
            tokens.append((0, int(part)))
        else:
            low = part.lower()
            if low in _PRE_STAGE_ORDER:
                tokens.append((0, _PRE_STAGE_ORDER[low]))
            else:
                tokens.append((1, low))
    return tuple(tokens)


def parse_version(raw: str) -> ParsedVersion:
    """Parse a mod or Minecraft version string into a comparable ParsedVersion."""
    cleaned = (raw or "").strip()
    if not cleaned:
        return ParsedVersion(raw="", components=(0,))

    # Strip leading 'v' if followed by digit (e.g., v1.2.3)
    if len(cleaned) > 1 and cleaned[0] in ("v", "V") and cleaned[1].isdigit():
        cleaned = cleaned[1:]

    # Strip SemVer build metadata (+build.12, +mc1.20.1)
    no_build = _BUILD_META_RE.sub("", cleaned)

    # Minecraft snapshot format like 24w14a
    snap = _SNAPSHOT_RE.match(no_build)
    if snap:
        year = int(snap.group(1))
        week = int(snap.group(2))
        rev = ord(snap.group(3).lower()) - ord("a")
        return ParsedVersion(
            raw=raw,
            components=(0, year, week, rev),
            prerelease=((0, 1),),
            is_snapshot=True,
        )

    # Split main version vs prerelease on first '-'
    if "-" in no_build:
        main_part, pre_part = no_build.split("-", 1)
    else:
        main_part, pre_part = no_build, ""

    # Handle mod versions that prefix MC version like "1.20.1-4.3.2" or "mc1.20.1-0.5.8"
    # If main_part starts with non-digit prefix like "mc1.20.1", keep digits cleanly.
    nums: list[int] = []
    extra_pre: list[str] = []
    for seg in main_part.split("."):
        if not seg:
            continue
        if seg.isdigit():
            nums.append(int(seg))
        else:
            m = re.match(r"^(\d+)(.*)$", seg)
            if m:
                nums.append(int(m.group(1)))
                if m.group(2):
                    extra_pre.append(m.group(2))
            else:
                extra_pre.append(seg)

    if not nums:
        nums = [0]

    combined_pre = "-".join(p for p in [*extra_pre, pre_part] if p)
    pre_tokens = _tokenize_prerelease(combined_pre) if combined_pre else ()
    return ParsedVersion(raw=raw, components=tuple(nums), prerelease=pre_tokens)


def compare_parsed(a: ParsedVersion, b: ParsedVersion) -> int:
    """Compare two ParsedVersion instances (-1, 0, or 1)."""
    max_len = max(len(a.components), len(b.components))
    a_pad = a.components + (0,) * (max_len - len(a.components))
    b_pad = b.components + (0,) * (max_len - len(b.components))
    if a_pad != b_pad:
        return -1 if a_pad < b_pad else 1

    # No prerelease > has prerelease (SemVer rule: 1.20.1 > 1.20.1-rc1)
    if not a.prerelease and not b.prerelease:
        return 0
    if not a.prerelease and b.prerelease:
        return 1
    if a.prerelease and not b.prerelease:
        return -1

    for ta, tb in zip(a.prerelease, b.prerelease):
        if ta == tb:
            continue
        # Compare tag types first (numeric/stage vs string), then values
        if ta[0] != tb[0]:
            return -1 if ta[0] < tb[0] else 1
        if ta[1] != tb[1]:
            return -1 if ta[1] < tb[1] else 1

    if len(a.prerelease) != len(b.prerelease):
        return -1 if len(a.prerelease) < len(b.prerelease) else 1
    return 0


def compare_versions(v1: str, v2: str) -> int:
    """Compare two raw version strings (-1 if v1 < v2, 0 if equal, 1 if v1 > v2)."""
    return compare_parsed(parse_version(v1), parse_version(v2))


def _match_fabric_single_predicate(version: str, predicate: str) -> bool:
    """Evaluate a single Fabric/Quilt SemVer predicate token (e.g. '>=1.20.1', '^0.92.0', '1.20.x')."""
    pred = predicate.strip()
    if not pred or pred in ("*", "x", "X", "any"):
        return True

    ver = parse_version(version)

    # Wildcard patterns like 1.20.x, 1.20.*, 1.x
    if pred.endswith((".x", ".X", ".*")) and not pred[0] in "<>=^~":
        prefix_parts = [p for p in pred.split(".") if p.lower() not in ("x", "*")]
        if not prefix_parts:
            return True
        try:
            prefix_nums = tuple(int(p) for p in prefix_parts)
        except ValueError:
            return version.startswith(".".join(prefix_parts))
        v_pad = ver.components + (0,) * max(0, len(prefix_nums) - len(ver.components))
        return v_pad[: len(prefix_nums)] == prefix_nums

    # Caret range: ^MAJOR.MINOR.PATCH (Fabric Loader: >= target and < next major)
    if pred.startswith("^"):
        target = parse_version(pred[1:].strip())
        if compare_parsed(ver, target) < 0:
            return False
        major = target.components[0] if target.components else 0
        upper = ParsedVersion(raw="", components=(major + 1, 0, 0))
        return compare_parsed(ver, upper) < 0

    # Tilde range: ~MAJOR.MINOR.PATCH (Fabric Loader: >= target and < next minor, or next major if only 1 component)
    if pred.startswith("~"):
        raw_target = pred[1:].strip()
        target = parse_version(raw_target)
        if compare_parsed(ver, target) < 0:
            return False
        if len(target.components) >= 2:
            upper = ParsedVersion(raw="", components=(target.components[0], target.components[1] + 1, 0))
        else:
            upper = ParsedVersion(raw="", components=(target.components[0] + 1, 0, 0))
        return compare_parsed(ver, upper) < 0

    for op in (">=", "<=", "!=", ">", "<", "="):
        if pred.startswith(op):
            rhs = pred[len(op) :].strip()
            if rhs.endswith((".x", ".X", ".*")):
                # e.g. >=1.20.x -> >=1.20.0
                rhs = re.sub(r"\.[xX*]+$", ".0", rhs)
            target = parse_version(rhs)
            cmp = compare_parsed(ver, target)
            if op == ">=":
                return cmp >= 0
            if op == "<=":
                return cmp <= 0
            if op == ">":
                return cmp > 0
            if op == "<":
                return cmp < 0
            if op == "=":
                return cmp == 0
            if op == "!=":
                return cmp != 0

    # Exact match fallback (Fabric treats bare version as exact match, e.g. "1.20.1")
    target = parse_version(pred)
    return compare_parsed(ver, target) == 0


def matches_fabric_range(version: str, constraint: str | list[str]) -> bool:
    """Evaluate Fabric/Quilt version constraint(s).

    Supports:
    - List of OR alternatives (as used in fabric.mod.json arrays)
    - '||' OR groups
    - Space-separated AND clauses (e.g. '>=1.20.1 <1.21')
    """
    if not version:
        return False
    if constraint is None:
        return True
    if isinstance(constraint, list):
        if not constraint:
            return True
        return any(matches_fabric_range(version, item) for item in constraint)

    raw = constraint.strip()
    if not raw or raw in ("*", "x", "X"):
        return True

    or_groups = [g.strip() for g in raw.split("||") if g.strip()]
    for group in or_groups:
        # Normalize spaces after operators like ">= 1.20.1" -> ">=1.20.1"
        normalized = re.sub(r"(>=|<=|!=|>|<|=|\^|~)\s+", r"\1", group)
        and_clauses = [c.strip() for c in normalized.split() if c.strip()]
        if and_clauses and all(_match_fabric_single_predicate(version, c) for c in and_clauses):
            return True
    return False


_MAVEN_INTERVAL_RE = re.compile(r"([\[\(])([^\]\)]*)([\]\)])")


def _match_maven_interval(ver: ParsedVersion, left: str, body: str, right: str) -> bool:
    parts = [p.strip() for p in body.split(",")]
    if len(parts) == 1:
        # Exact version [1.20.1]
        if not parts[0]:
            return True
        target = parse_version(parts[0])
        return compare_parsed(ver, target) == 0

    low_raw, high_raw = parts[0], parts[1]
    if low_raw:
        low = parse_version(low_raw)
        cmp_low = compare_parsed(ver, low)
        if left == "[" and cmp_low < 0:
            return False
        if left == "(" and cmp_low <= 0:
            return False

    if high_raw:
        high = parse_version(high_raw)
        cmp_high = compare_parsed(ver, high)
        if right == "]" and cmp_high > 0:
            return False
        if right == ")" and cmp_high >= 0:
            return False

    return True


def matches_maven_range(version: str, constraint: str) -> bool:
    """Evaluate a Forge/NeoForge Maven versionRange expression.

    Examples:
    - '[1.20.1,1.21)' -> 1.20.1 <= v < 1.21
    - '[47,)' -> v >= 47
    - '[1.20.1]' -> v == 1.20.1
    - '(,1.20.4]' -> v <= 1.20.4
    - '[1.20.1,1.20.2],[1.20.4,)' -> union of intervals
    - '' or '*' -> any version
    - bare '1.20.1' -> soft version (treated as >= 1.20.1 in Maven/Forge, or exact if MC)
    """
    if not version:
        return False
    raw = (constraint or "").strip()
    if not raw or raw == "*":
        return True

    ver = parse_version(version)
    intervals = list(_MAVEN_INTERVAL_RE.finditer(raw))
    if intervals:
        return any(
            _match_maven_interval(ver, m.group(1), m.group(2), m.group(3))
            for m in intervals
        )

    # Fallback if a Forge mod used SemVer-style predicate instead of Maven brackets
    if any(raw.startswith(op) for op in (">=", "<=", ">", "<", "=", "^", "~")) or "||" in raw:
        return matches_fabric_range(version, raw)

    # Bare Maven soft version requirement: satisfied if installed >= required
    target = parse_version(raw)
    return compare_parsed(ver, target) >= 0


def version_matches(
    version: str,
    constraint: str | list[str],
    loader: ModLoader = ModLoader.UNKNOWN,
) -> bool:
    """Evaluate whether `version` satisfies `constraint` using loader-appropriate rules."""
    if not constraint:
        return True
    if isinstance(constraint, list):
        return matches_fabric_range(version, constraint)

    raw = constraint.strip()
    if not raw or raw in ("*", "x", "X"):
        return True

    # Auto-detect Maven brackets regardless of loader
    if _MAVEN_INTERVAL_RE.search(raw):
        return matches_maven_range(version, raw)

    if loader in (ModLoader.FORGE, ModLoader.NEOFORGE):
        return matches_maven_range(version, raw)

    return matches_fabric_range(version, raw)


def is_newer_version(candidate: str, current: str) -> bool:
    """Return True if candidate version is strictly newer than current version."""
    if not candidate:
        return False
    if not current:
        return True
    return compare_versions(candidate, current) > 0


def format_constraint_display(constraint: str | list[str]) -> str:
    """Format a version constraint cleanly for UI display."""
    if isinstance(constraint, list):
        return " || ".join(str(c) for c in constraint if c)
    return str(constraint or "*")


def are_constraints_compatible(
    constraints: list[tuple[str, ModLoader]],
    candidate_versions: Optional[list[str]] = None,
) -> bool:
    """Check whether multiple version constraints can simultaneously be satisfied.

    If `candidate_versions` are supplied, checks whether at least one candidate satisfies all.
    Otherwise checks basic contradiction heuristics against extracted boundary points.
    """
    if len(constraints) <= 1:
        return True

    if candidate_versions:
        return any(
            all(version_matches(v, c, loader) for c, loader in constraints)
            for v in candidate_versions
        )

    # Probe versions extracted from constraint strings + slight neighbors
    probes: set[str] = set()
    version_token_re = re.compile(r"\d+(?:\.\d+){0,3}(?:-[a-zA-Z0-9.]+)?")
    for c, _ in constraints:
        for token in version_token_re.findall(c):
            probes.add(token)
            parsed = parse_version(token)
            comps = list(parsed.components)
            while len(comps) < 3:
                comps.append(0)
            probes.add(f"{comps[0]}.{comps[1]}.{comps[2] + 1}")
            if comps[2] > 0:
                probes.add(f"{comps[0]}.{comps[1]}.{comps[2] - 1}")
            probes.add(f"{comps[0]}.{comps[1] + 1}.0")

    if not probes:
        return True
    return any(all(version_matches(p, c, loader) for c, loader in constraints) for p in probes)
