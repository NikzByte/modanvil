"""Safe Minecraft mod JAR metadata parser (never executes JAR files).

Supports:
- Fabric (`fabric.mod.json`)
- Forge (`META-INF/mods.toml`)
- NeoForge (`META-INF/neoforge.mods.toml`)
- Quilt (`quilt.mod.json`)
- Manifest `${file.jarVersion}` resolution (`META-INF/MANIFEST.MF`)
- Nested / Jar-in-Jar metadata (`META-INF/jars/`, `META-INF/jarjar/metadata.json`)
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import re
import tomllib
import zipfile
from pathlib import Path
from typing import Any, Optional

from database.models import DependencyKind, ModDependency, ModLoader, ModMetadata

logger = logging.getLogger(__name__)

# Maximum uncompressed bytes read from any single metadata entry inside a JAR (5 MB)
MAX_METADATA_ENTRY_BYTES = 5 * 1024 * 1024
# Maximum nested JAR bytes inspected in memory (20 MB)
MAX_NESTED_JAR_BYTES = 20 * 1024 * 1024

RUNTIME_BUILTIN_MOD_IDS = frozenset(
    {
        "minecraft",
        "java",
        "fabricloader",
        "fabric-loader",
        "forge",
        "neoforge",
        "fml",
        "quilt_loader",
        "quilt-loader",
    }
)


def compute_file_hashes(file_path: Path) -> tuple[str, str]:
    """Compute (sha512, sha1) hex digests for a file."""
    h512 = hashlib.sha512()
    h1 = hashlib.sha1()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(1024 * 1024)
            if not chunk:
                break
            h512.update(chunk)
            h1.update(chunk)
    return h512.hexdigest(), h1.hexdigest()


def _safe_read_zip_member(zf: zipfile.ZipFile, member_name: str, max_bytes: int = MAX_METADATA_ENTRY_BYTES) -> bytes:
    """Safely read a zip entry with path-traversal and zip-bomb size checks."""
    if ".." in Path(member_name).parts or member_name.startswith(("/", "\\")):
        raise ValueError(f"Unsafe archive entry path: {member_name}")
    info = zf.getinfo(member_name)
    if info.file_size > max_bytes:
        raise ValueError(f"Archive entry '{member_name}' exceeds safe size limit ({info.file_size} bytes)")
    with zf.open(info, "r") as stream:
        data = stream.read(max_bytes + 1)
    if len(data) > max_bytes:
        raise ValueError(f"Archive entry '{member_name}' decompressed size exceeded safe limit")
    return data


def _read_manifest_version(zf: zipfile.ZipFile) -> str:
    """Extract Implementation-Version from META-INF/MANIFEST.MF if present."""
    names = {n.upper(): n for n in zf.namelist()}
    manifest_name = names.get("META-INF/MANIFEST.MF")
    if not manifest_name:
        return ""
    try:
        text = _safe_read_zip_member(zf, manifest_name).decode("utf-8", errors="replace")
    except Exception:
        return ""
    # Handle RFC-style wrapped manifest continuation lines
    unfolded_lines: list[str] = []
    for raw_line in text.splitlines():
        if raw_line.startswith(" ") and unfolded_lines:
            unfolded_lines[-1] += raw_line[1:]
        else:
            unfolded_lines.append(raw_line)
    for line in unfolded_lines:
        if ":" in line:
            key, val = line.split(":", 1)
            if key.strip().lower() == "implementation-version":
                return val.strip()
    return ""


def _parse_json_lenient(raw_bytes: bytes) -> dict[str, Any]:
    """Parse JSON tolerating UTF-8 BOM, trailing commas, and control characters common in mod JSONs."""
    text = raw_bytes.decode("utf-8-sig", errors="replace")
    try:
        data = json.loads(text, strict=False)
        if isinstance(data, dict):
            return data
        raise ValueError("Top-level JSON value is not an object")
    except json.JSONDecodeError:
        # Remove simple trailing commas before } or ]
        cleaned = re.sub(r",\s*([}\]])", r"\1", text)
        data = json.loads(cleaned, strict=False)
        if isinstance(data, dict):
            return data
        raise ValueError("Top-level JSON value is not an object")


def _extract_authors(raw_authors: Any) -> list[str]:
    if not raw_authors:
        return []
    if isinstance(raw_authors, str):
        return [a.strip() for a in re.split(r"[,;]", raw_authors) if a.strip()]
    if isinstance(raw_authors, dict):
        return [str(k).strip() for k in raw_authors.keys() if str(k).strip()]
    if isinstance(raw_authors, list):
        out: list[str] = []
        for entry in raw_authors:
            if isinstance(entry, str) and entry.strip():
                out.append(entry.strip())
            elif isinstance(entry, dict) and entry.get("name"):
                out.append(str(entry["name"]).strip())
        return out
    return []


def _format_version_value(val: Any) -> str:
    if isinstance(val, list):
        return " || ".join(str(x).strip() for x in val if str(x).strip())
    return str(val).strip() if val is not None else "*"


def _extract_nested_mod_ids_from_zip(zf: zipfile.ZipFile, jar_entries: list[str]) -> list[str]:
    """Inspect nested Jar-in-Jar entries (in memory only) to record bundled mod IDs."""
    embedded: list[str] = []
    namelist = set(zf.namelist())
    for rel_path in jar_entries[:40]:  # bound work for huge bundles like Fabric API
        normalized = rel_path.lstrip("./")
        if normalized not in namelist:
            continue
        try:
            nested_bytes = _safe_read_zip_member(zf, normalized, max_bytes=MAX_NESTED_JAR_BYTES)
            with zipfile.ZipFile(io.BytesIO(nested_bytes), "r") as nested_zf:
                nested_names = set(nested_zf.namelist())
                if "fabric.mod.json" in nested_names:
                    nested_data = _parse_json_lenient(_safe_read_zip_member(nested_zf, "fabric.mod.json"))
                    nid = str(nested_data.get("id", "")).strip()
                    if nid:
                        embedded.append(nid)
                    for p in nested_data.get("provides", []) or []:
                        if isinstance(p, str) and p.strip():
                            embedded.append(p.strip())
                elif "quilt.mod.json" in nested_names:
                    nested_data = _parse_json_lenient(_safe_read_zip_member(nested_zf, "quilt.mod.json"))
                    ql = nested_data.get("quilt_loader", {})
                    if isinstance(ql, dict) and ql.get("id"):
                        embedded.append(str(ql["id"]).strip())
                elif "META-INF/neoforge.mods.toml" in nested_names or "META-INF/mods.toml" in nested_names:
                    toml_path = (
                        "META-INF/neoforge.mods.toml"
                        if "META-INF/neoforge.mods.toml" in nested_names
                        else "META-INF/mods.toml"
                    )
                    toml_data = tomllib.loads(
                        _safe_read_zip_member(nested_zf, toml_path).decode("utf-8-sig", errors="replace")
                    )
                    for m in toml_data.get("mods", []) or []:
                        if isinstance(m, dict) and m.get("modId"):
                            embedded.append(str(m["modId"]).strip())
        except Exception:
            continue
    return sorted(set(embedded))


def _parse_fabric(zf: zipfile.ZipFile) -> dict[str, Any]:
    data = _parse_json_lenient(_safe_read_zip_member(zf, "fabric.mod.json"))
    mod_id = str(data.get("id", "")).strip()
    name = str(data.get("name") or mod_id).strip()
    version = str(data.get("version", "")).strip()
    description = str(data.get("description", "")).strip()
    authors = _extract_authors(data.get("authors"))

    dependencies: list[ModDependency] = []
    mc_req = ""

    def _add_map(raw_map: Any, kind: DependencyKind) -> None:
        nonlocal mc_req
        if not isinstance(raw_map, dict):
            return
        for dep_id, ver_val in raw_map.items():
            dep_id_str = str(dep_id).strip()
            ver_str = _format_version_value(ver_val)
            if dep_id_str.lower() == "minecraft" and kind == DependencyKind.REQUIRED:
                mc_req = ver_str
            dependencies.append(ModDependency(mod_id=dep_id_str, version_range=ver_str, kind=kind))

    _add_map(data.get("depends"), DependencyKind.REQUIRED)
    _add_map(data.get("recommends"), DependencyKind.RECOMMENDED)
    _add_map(data.get("suggests"), DependencyKind.OPTIONAL)
    _add_map(data.get("breaks"), DependencyKind.INCOMPATIBLE)
    _add_map(data.get("conflicts"), DependencyKind.INCOMPATIBLE)

    provides = [str(p).strip() for p in (data.get("provides") or []) if isinstance(p, str) and p.strip()]
    jar_paths = [
        str(j.get("file", "")).strip()
        for j in (data.get("jars") or [])
        if isinstance(j, dict) and j.get("file")
    ]
    embedded = _extract_nested_mod_ids_from_zip(zf, jar_paths)

    return {
        "mod_id": mod_id,
        "name": name,
        "version": version,
        "loader": ModLoader.FABRIC,
        "description": description,
        "authors": authors,
        "mc_version_requirement": mc_req,
        "dependencies": dependencies,
        "provides": provides,
        "embedded_mod_ids": embedded,
        "metadata_format": "fabric.mod.json",
    }


def _parse_quilt(zf: zipfile.ZipFile) -> dict[str, Any]:
    data = _parse_json_lenient(_safe_read_zip_member(zf, "quilt.mod.json"))
    ql = data.get("quilt_loader", {})
    if not isinstance(ql, dict):
        raise ValueError("Missing quilt_loader object in quilt.mod.json")

    meta = ql.get("metadata", {}) if isinstance(ql.get("metadata"), dict) else {}
    mod_id = str(ql.get("id", "")).strip()
    name = str(meta.get("name") or mod_id).strip()
    version = str(ql.get("version", "")).strip()
    description = str(meta.get("description", "")).strip()
    authors = _extract_authors(meta.get("contributors"))

    dependencies: list[ModDependency] = []
    mc_req = ""

    def _parse_quilt_dep_list(items: Any, default_kind: DependencyKind) -> None:
        nonlocal mc_req
        if not isinstance(items, list):
            return
        for item in items:
            if isinstance(item, str):
                dep_id = item.strip()
                ver_str = "*"
                kind = default_kind
            elif isinstance(item, dict):
                dep_id = str(item.get("id", "")).strip()
                ver_str = _format_version_value(item.get("versions", "*"))
                if default_kind == DependencyKind.REQUIRED and item.get("optional"):
                    kind = DependencyKind.OPTIONAL
                else:
                    kind = default_kind
            else:
                continue
            if not dep_id:
                continue
            if dep_id.lower() == "minecraft" and kind == DependencyKind.REQUIRED:
                mc_req = ver_str
            dependencies.append(ModDependency(mod_id=dep_id, version_range=ver_str, kind=kind))

    _parse_quilt_dep_list(ql.get("depends"), DependencyKind.REQUIRED)
    _parse_quilt_dep_list(ql.get("breaks"), DependencyKind.INCOMPATIBLE)

    provides: list[str] = []
    for p in ql.get("provides") or []:
        if isinstance(p, str) and p.strip():
            provides.append(p.strip())
        elif isinstance(p, dict) and p.get("id"):
            provides.append(str(p["id"]).strip())

    jar_paths = [str(j).strip() for j in (ql.get("jars") or []) if isinstance(j, str) and j.strip()]
    embedded = _extract_nested_mod_ids_from_zip(zf, jar_paths)

    return {
        "mod_id": mod_id,
        "name": name,
        "version": version,
        "loader": ModLoader.QUILT,
        "description": description,
        "authors": authors,
        "mc_version_requirement": mc_req,
        "dependencies": dependencies,
        "provides": provides,
        "embedded_mod_ids": embedded,
        "metadata_format": "quilt.mod.json",
    }


def _parse_forge_or_neoforge(zf: zipfile.ZipFile, toml_member: str, loader: ModLoader) -> dict[str, Any]:
    raw_text = _safe_read_zip_member(zf, toml_member).decode("utf-8-sig", errors="replace")
    data = tomllib.loads(raw_text)

    mods_list = data.get("mods", [])
    if not isinstance(mods_list, list) or not mods_list:
        raise ValueError(f"No [[mods]] section found in {toml_member}")

    primary = mods_list[0]
    mod_id = str(primary.get("modId", "")).strip()
    name = str(primary.get("displayName") or mod_id).strip()
    version = str(primary.get("version", "")).strip()
    if "${file.jarVersion}" in version or not version:
        manifest_ver = _read_manifest_version(zf)
        if manifest_ver:
            version = manifest_ver
    description = str(primary.get("description", "")).strip()
    authors = _extract_authors(primary.get("authors"))

    # Additional [[mods]] entries in the same JAR act as provided mod IDs
    provides = [
        str(m.get("modId", "")).strip()
        for m in mods_list[1:]
        if isinstance(m, dict) and m.get("modId")
    ]

    dependencies: list[ModDependency] = []
    mc_req = ""
    deps_table = data.get("dependencies", {})
    if isinstance(deps_table, dict):
        # Match dependencies keyed by mod_id (case-insensitive)
        dep_entries: list[dict[str, Any]] = []
        for k, v in deps_table.items():
            if k.lower() == mod_id.lower() and isinstance(v, list):
                dep_entries.extend(e for e in v if isinstance(e, dict))
        for entry in dep_entries:
            dep_id = str(entry.get("modId", "")).strip()
            if not dep_id:
                continue
            ver_range = str(entry.get("versionRange", "*") or "*").strip()
            # NeoForge uses `type` ("required", "optional", "incompatible", "discouraged")
            # Forge uses boolean `mandatory`
            dep_type_raw = str(entry.get("type", "")).strip().lower()
            if dep_type_raw == "required":
                kind = DependencyKind.REQUIRED
            elif dep_type_raw == "optional":
                kind = DependencyKind.OPTIONAL
            elif dep_type_raw in ("incompatible", "discouraged"):
                kind = DependencyKind.INCOMPATIBLE
            else:
                mandatory = entry.get("mandatory", True)
                kind = DependencyKind.REQUIRED if bool(mandatory) else DependencyKind.OPTIONAL

            if dep_id.lower() == "minecraft" and kind == DependencyKind.REQUIRED:
                mc_req = ver_range
            dependencies.append(ModDependency(mod_id=dep_id, version_range=ver_range, kind=kind))

    # Detect Forge/NeoForge Jar-in-Jar metadata
    embedded: list[str] = []
    if "META-INF/jarjar/metadata.json" in set(zf.namelist()):
        try:
            jj = _parse_json_lenient(_safe_read_zip_member(zf, "META-INF/jarjar/metadata.json"))
            jar_paths = [
                str(j.get("path", "")).strip()
                for j in (jj.get("jars") or [])
                if isinstance(j, dict) and j.get("path")
            ]
            embedded = _extract_nested_mod_ids_from_zip(zf, jar_paths)
        except Exception:
            pass

    return {
        "mod_id": mod_id,
        "name": name,
        "version": version,
        "loader": loader,
        "description": description,
        "authors": authors,
        "mc_version_requirement": mc_req,
        "dependencies": dependencies,
        "provides": provides,
        "embedded_mod_ids": embedded,
        "metadata_format": toml_member,
    }


class MetadataParser:
    """Reads mod metadata safely from .jar or .jar.disabled files."""

    def parse_jar(self, file_path: Path) -> ModMetadata:
        path = Path(file_path)
        filename = path.name
        enabled = not filename.lower().endswith(".disabled")
        original_filename = (
            filename[: -len(".disabled")] if not enabled else filename
        )
        fallback_stem = Path(original_filename).stem

        try:
            file_size = path.stat().st_size
            sha512, sha1 = compute_file_hashes(path)
        except OSError as exc:
            return ModMetadata(
                mod_id=fallback_stem,
                name=original_filename,
                version="unknown",
                loader=ModLoader.UNKNOWN,
                file_path=str(path),
                original_filename=original_filename,
                file_size=0,
                sha512="",
                sha1="",
                enabled=enabled,
                is_corrupted=True,
                parse_error=f"Cannot read file: {exc}",
            )

        if file_size == 0:
            return ModMetadata(
                mod_id=fallback_stem,
                name=original_filename,
                version="unknown",
                loader=ModLoader.UNKNOWN,
                file_path=str(path),
                original_filename=original_filename,
                file_size=0,
                sha512=sha512,
                sha1=sha1,
                enabled=enabled,
                is_corrupted=True,
                parse_error="Mod file is empty (0 bytes).",
            )

        try:
            with zipfile.ZipFile(path, "r") as zf:
                names = set(zf.namelist())
                parsed: Optional[dict[str, Any]] = None
                parse_errors: list[str] = []

                # Priority order: NeoForge > Forge > Quilt > Fabric
                # (Multi-loader / Connector jars may carry multiple metadata descriptors;
                # inspect the most specific or first valid one)
                parsers = [
                    ("META-INF/neoforge.mods.toml", lambda: _parse_forge_or_neoforge(zf, "META-INF/neoforge.mods.toml", ModLoader.NEOFORGE)),
                    ("META-INF/mods.toml", lambda: _parse_forge_or_neoforge(zf, "META-INF/mods.toml", ModLoader.FORGE)),
                    ("quilt.mod.json", lambda: _parse_quilt(zf)),
                    ("fabric.mod.json", lambda: _parse_fabric(zf)),
                ]

                for descriptor, fn in parsers:
                    if descriptor in names:
                        try:
                            parsed = fn()
                            break
                        except Exception as exc:
                            parse_errors.append(f"{descriptor}: {exc}")

                if parsed is None:
                    error_msg = (
                        "; ".join(parse_errors)
                        if parse_errors
                        else "No supported mod metadata file found (fabric.mod.json, mods.toml, neoforge.mods.toml, quilt.mod.json)."
                    )
                    return ModMetadata(
                        mod_id=fallback_stem,
                        name=original_filename,
                        version="unknown",
                        loader=ModLoader.UNKNOWN,
                        file_path=str(path),
                        original_filename=original_filename,
                        file_size=file_size,
                        sha512=sha512,
                        sha1=sha1,
                        enabled=enabled,
                        is_corrupted=bool(parse_errors),
                        parse_error=error_msg,
                    )

                return ModMetadata(
                    mod_id=parsed["mod_id"] or fallback_stem,
                    name=parsed["name"] or original_filename,
                    version=parsed["version"] or "unknown",
                    loader=parsed["loader"],
                    file_path=str(path),
                    original_filename=original_filename,
                    file_size=file_size,
                    sha512=sha512,
                    sha1=sha1,
                    enabled=enabled,
                    description=parsed["description"],
                    authors=parsed["authors"],
                    mc_version_requirement=parsed["mc_version_requirement"],
                    dependencies=parsed["dependencies"],
                    provides=parsed["provides"],
                    embedded_mod_ids=parsed["embedded_mod_ids"],
                    metadata_format=parsed["metadata_format"],
                )
        except (zipfile.BadZipFile, zipfile.LargeZipFile, ValueError) as exc:
            return ModMetadata(
                mod_id=fallback_stem,
                name=original_filename,
                version="unknown",
                loader=ModLoader.UNKNOWN,
                file_path=str(path),
                original_filename=original_filename,
                file_size=file_size,
                sha512=sha512,
                sha1=sha1,
                enabled=enabled,
                is_corrupted=True,
                parse_error=f"Corrupted or unreadable archive: {exc}",
            )
        except Exception as exc:
            logger.exception("Unexpected error parsing JAR %s", path)
            return ModMetadata(
                mod_id=fallback_stem,
                name=original_filename,
                version="unknown",
                loader=ModLoader.UNKNOWN,
                file_path=str(path),
                original_filename=original_filename,
                file_size=file_size,
                sha512=sha512,
                sha1=sha1,
                enabled=enabled,
                is_corrupted=True,
                parse_error=f"Unexpected metadata parse failure: {exc}",
            )
