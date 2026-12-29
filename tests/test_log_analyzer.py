"""Automated tests for LogAnalyzer and DiagnosticEngine."""

from __future__ import annotations

import gzip
from pathlib import Path

from core.diagnostic_engine import DiagnosticEngine
from core.log_analyzer import LogAnalyzer, discover_instance_logs, read_log_file
from core.mod_scanner import ModScanner
from database.database_manager import DatabaseManager
from database.models import ConfidenceLevel, FindingStatus, MinecraftInstance, ModLoader, ModMetadata


def test_fabric_missing_fabric_api_and_version_mismatch() -> None:
    log = """
[main/ERROR]: Incompatible mod set!
net.fabricmc.loader.impl.FormattedException: Mod resolution encountered an incompatible mod set!
\t- Mod 'Sodium Extra' (sodium-extra) 0.5.4 requires any version of fabric-api, which is missing!
\t- Mod 'Iris' (iris) 1.7.0 requires version 0.5.8 or later of mod 'Sodium' (sodium), but only the wrong version is present: 0.5.3!
\t- Mod 'OptiFabric' (optifabric) 1.14.0 is incompatible with any version of mod 'Sodium' (sodium)
"""
    findings = LogAnalyzer().analyze_text(log)
    cats = {f.category: f for f in findings}
    assert "missing_fabric_api" in cats
    assert cats["missing_fabric_api"].status == FindingStatus.CONFIRMED
    assert "dependency_version_mismatch" in cats
    assert cats["dependency_version_mismatch"].status == FindingStatus.CONFIRMED
    assert "mod_incompatibility" in cats
    assert cats["mod_incompatibility"].status == FindingStatus.CONFIRMED


def test_forge_dependency_java_oom_mixin_and_registry_errors() -> None:
    log = """
[main/ERROR]: Missing or unsupported mandatory dependencies:
\tMod ID: 'flywheel', Requested by: 'create', Expected range: '[0.6.10,)', Actual version: '[MISSING]'
\tMod ID: 'minecraft', Requested by: 'oldmod', Expected range: '[1.19.2]', Actual version: '1.20.1'
java.lang.UnsupportedClassVersionError: com/example/Mod has been compiled by a more recent version of the Java Runtime (class file version 65.0), this version of the Java Runtime only recognizes class file versions up to 61.0
org.spongepowered.asm.mixin.transformer.throwables.MixinTransformerError: An unexpected critical error was encountered
Caused by: org.spongepowered.asm.mixin.throwables.MixinApplyError: Mixin [coolmod.mixins.json:PlayerMixin] failed
java.lang.OutOfMemoryError: Java heap space
java.lang.IllegalStateException: Registry is already frozen
java.util.zip.ZipException: zip END header not found while opening broken-mod.jar
"""
    findings = LogAnalyzer().analyze_text(log)
    by_cat = {f.category: f for f in findings}

    assert "missing_dependency" in by_cat
    assert by_cat["missing_dependency"].status == FindingStatus.CONFIRMED
    assert "incorrect_minecraft_version" in by_cat
    assert "unsupported_java_version" in by_cat
    assert "Java 21" in by_cat["unsupported_java_version"].title
    assert "Java 17" in by_cat["unsupported_java_version"].title
    assert "memory_error" in by_cat
    assert "corrupted_mod_file" in by_cat
    assert "broken-mod.jar" in by_cat["corrupted_mod_file"].title
    assert "mixin_error" in by_cat
    assert by_cat["mixin_error"].status == FindingStatus.SUSPECTED
    assert "coolmod" in by_cat["mixin_error"].affected_mods
    assert "registry_error" in by_cat


def test_stack_trace_does_not_confirm_blame() -> None:
    log = """
java.lang.NoClassDefFoundError: net/minecraft/client/gui/Screen
\tat com.example.inventorytweaks.Hook.open(Hook.java:42)
"""
    installed = [
        ModMetadata(
            mod_id="inventorytweaks",
            name="Inventory Tweaks",
            version="1.0.0",
            loader=ModLoader.FABRIC,
            file_path="mods/inventorytweaks.jar",
            original_filename="inventorytweaks.jar",
            file_size=100,
            sha512="a",
            sha1="b",
        )
    ]
    findings = LogAnalyzer().analyze_text(log, installed_mods=installed)
    assert len(findings) == 1
    assert findings[0].category == "missing_class"
    # Must be SUSPECTED with LOW confidence, never CONFIRMED solely from stack trace
    assert findings[0].status == FindingStatus.SUSPECTED
    assert findings[0].confidence == ConfidenceLevel.LOW


def test_discover_and_read_gzip_logs_and_diagnostic_engine(
    temp_db: DatabaseManager, fabric_instance: MinecraftInstance
) -> None:
    root = Path(fabric_instance.root_dir)
    latest = root / "logs" / "latest.log"
    latest.write_text("java.lang.OutOfMemoryError: Java heap space\n", encoding="utf-8")

    gz_log = root / "logs" / "2026-01-01-1.log.gz"
    with gzip.open(gz_log, "wt", encoding="utf-8") as fh:
        fh.write("Duplicate mods found: examplemod\n")

    crash = root / "crash-reports" / "crash-2026-01-01.txt"
    crash.write_text("---- Minecraft Crash Report ----\n", encoding="utf-8")

    discovered = discover_instance_logs(fabric_instance)
    assert latest in discovered
    assert crash in discovered
    assert gz_log in discovered
    assert "Duplicate mods found" in read_log_file(gz_log)

    engine = DiagnosticEngine(temp_db, ModScanner(temp_db))
    report = engine.run_diagnosis(
        fabric_instance,
        user_description="Game crashes when opening inventory",
        log_files=[latest, gz_log],
        use_ai=False,
    )
    assert len(report.confirmed_findings) >= 2
    assert len(report.manual_guide_steps) >= 3
    assert report.id is not None
    assert len(temp_db.get_diagnostic_reports(fabric_instance.id)) == 1
