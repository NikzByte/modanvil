"""End-to-end integration tests covering multi-instance isolation, full mod lifecycle, and headless PySide6 UI."""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace

from PySide6.QtWidgets import QApplication

from ai.gemini_provider import GeminiProvider
from core.app_context import AppContext
from core.backup_manager import BackupManager
from core.cleanup_manager import CleanupManager
from core.dependency_resolver import DependencyResolver
from core.diagnostic_engine import DiagnosticEngine
from core.mod_manager import ModManager
from core.mod_scanner import ModScanner
from core.repair_manager import RepairManager
from core.update_manager import UpdateManager
from database.database_manager import DatabaseManager
from database.models import (
    DependencyKind,
    MinecraftInstance,
    ModLoader,
    RepoDependency,
)
from tests.conftest import make_fabric_jar
from tests.test_dependency_resolver import FakeRepository
from ui.cleanup_page import CleanupPreviewDialog
from ui.install_plan_dialog import InstallPlanDialog
from ui.main_window import MainWindow
from ui.settings_page import InstanceEditDialog
from ui.troubleshoot_page import (
    FixItDialog,
    GuideMeDialog,
    LogSourcesDialog,
    PasteLogDialog,
    RepairPreviewDialog,
    classify_chat_intent,
)
from ui.updates_page import UpdatePreviewDialog


def test_full_end_to_end_multi_instance_lifecycle(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "e2e.db")
    repo = FakeRepository(tmp_path)
    backup = BackupManager(db, backup_root=tmp_path / "backups")
    scanner = ModScanner(db)
    mod_mgr = ModManager(db, backup)
    resolver = DependencyResolver(db, repo, backup, scanner, staging_root=tmp_path / "staging")
    updater = UpdateManager(db, repo, backup, scanner, staging_root=tmp_path / "staging")
    repair_mgr = RepairManager(db, backup, mod_mgr, scanner, repo, resolver, updater)
    cleanup_mgr = CleanupManager(db, backup, mod_mgr, scanner)

    # Create two isolated Minecraft instances
    root1 = tmp_path / "inst_fabric"
    (root1 / "mods").mkdir(parents=True)
    (root1 / "logs").mkdir(parents=True)
    inst1 = db.upsert_instance(
        MinecraftInstance(
            name="Fabric Survival",
            root_dir=str(root1),
            mods_dir=str(root1 / "mods"),
            mc_version="1.20.1",
            loader=ModLoader.FABRIC,
            loader_version="0.15.11",
            is_active=True,
        )
    )

    root2 = tmp_path / "inst_forge"
    (root2 / "mods").mkdir(parents=True)
    inst2 = db.upsert_instance(
        MinecraftInstance(
            name="Forge Tech",
            root_dir=str(root2),
            mods_dir=str(root2 / "mods"),
            mc_version="1.20.1",
            loader=ModLoader.FORGE,
            loader_version="47.2.0",
        )
    )

    # Register repo projects
    repo.register("p_dep", "cloth-config", "Cloth Config", "vcloth1", "11.1.0")
    p_mod, v_mod1 = repo.register(
        "p_mod",
        "sodium-extra",
        "Sodium Extra",
        "vsx1",
        "0.5.3",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_dep")],
        jar_depends={"cloth_config": ">=11.0.0"},
    )
    repo.register(
        "p_mod",
        "sodium-extra",
        "Sodium Extra",
        "vsx2",
        "0.5.4",
        dependencies=[RepoDependency(DependencyKind.REQUIRED, project_id="p_dep")],
        jar_depends={"cloth_config": ">=11.0.0"},
    )

    # 1. Install Sodium Extra + auto-resolve Cloth Config into inst1
    plan = resolver.build_install_plan(inst1, p_mod, v_mod1)
    resolver.execute_install_plan(inst1, plan)
    assert len(db.list_mods(inst1.id)) == 2
    assert len(db.list_mods(inst2.id)) == 0  # strict instance isolation!

    # 2. Check & apply compatible update for Sodium Extra (0.5.3 -> 0.5.4)
    cands = [c for c in updater.check_updates(inst1) if c.status == "update_available"]
    assert len(cands) == 1
    assert cands[0].available_version == "0.5.4"
    updater.apply_updates(inst1, cands)
    assert (Path(inst1.mods_dir) / "sodium-extra-0.5.4.jar").is_file()

    # 3. Introduce a duplicate mod and write a crash log, then run Diagnosis + Repair + Rollback
    dup_old = make_fabric_jar(Path(inst1.mods_dir) / "extra-dup-1.0.jar", mod_id="duptest", version="1.0.0")
    dup_new = make_fabric_jar(Path(inst1.mods_dir) / "extra-dup-2.0.jar", mod_id="duptest", version="2.0.0")
    latest_log = root1 / "logs" / "latest.log"
    latest_log.write_text("Duplicate mods found: duptest\n", encoding="utf-8")

    fake_ai_json = json.dumps(
        {
            "summary": "Duplicate copies of duptest were detected.",
            "suspected_causes": [
                {"title": "Duplicate JAR", "explanation": "Two versions of duptest exist.", "status": "confirmed"}
            ],
            "affected_mods": ["duptest"],
            "evidence": ["Duplicate mods found: duptest"],
            "confidence": "high",
            "recommended_actions": [
                {
                    "action_type": "quarantine_duplicate_mod",
                    "title": "Quarantine duplicate duptest",
                    "description": "Move older duptest JAR to quarantine.",
                    "target_mod_id": "duptest",
                }
            ],
            "additional_information_needed": [],
        }
    )
    ai = GeminiProvider(
        api_key_getter=lambda: "mock-key",
        client_factory=lambda _: SimpleNamespace(
            models=SimpleNamespace(generate_content=lambda **kw: SimpleNamespace(text=fake_ai_json, parsed=None))
        ),
    )
    engine = DiagnosticEngine(db, scanner, ai_provider=ai)
    report = engine.run_diagnosis(
        inst1,
        user_description="Minecraft won't start",
        log_files=[latest_log],
        use_ai=True,
    )
    assert report.confirmed_findings
    assert report.ai_response is not None

    repairs = repair_mgr.propose_repairs(inst1, report)
    dup_repair = next(r for r in repairs if r.action_type == "quarantine_duplicate_mod")
    res = repair_mgr.apply_repair(inst1, dup_repair)
    assert res.success
    assert dup_new.is_file()
    assert not dup_old.exists()

    # Rollback restores duplicate copy
    repair_mgr.rollback_repair(inst1, res.repair_record_id)
    assert dup_old.is_file()

    # 4. Remove Sodium Extra -> Cleanup detects Cloth Config as unused -> Quarantine -> Restore!
    sx_mod = next(m for m in db.list_mods(inst1.id) if m.mod_id == "sodium_extra")
    mod_mgr.remove_mod(inst1, sx_mod)
    unused = cleanup_mgr.find_unused_dependencies(inst1)
    assert [c.mod.mod_id for c in unused] == ["cloth_config"]

    batch_id, backups = cleanup_mgr.quarantine_unused_dependencies(inst1, unused)
    assert len(backups) == 1
    assert not (Path(inst1.mods_dir) / "cloth-config-11.1.0.jar").exists()

    backup.restore_batch(inst1, batch_id)
    assert (Path(inst1.mods_dir) / "cloth-config-11.1.0.jar").is_file()


def test_headless_ui_window_and_dialogs_smoke(tmp_path: Path) -> None:
    os.environ["QT_QPA_PLATFORM"] = "offscreen"
    app = QApplication.instance() or QApplication([])

    ctx = AppContext(db_path=tmp_path / "ui.db", backup_dir=tmp_path / "backups")
    root = tmp_path / "mc_ui"
    (root / "mods").mkdir(parents=True)
    make_fabric_jar(root / "mods" / "sample.jar", mod_id="sample", version="1.0.0")
    inst = ctx.instance_manager.add_manual_instance(
        root, name="UI Test", mc_version="1.20.1", loader=ModLoader.FABRIC
    )
    ctx.instance_manager.switch_instance(inst.id)
    scan = ctx.mod_scanner.scan_instance(inst)
    ctx.current_scan = scan

    win = MainWindow(ctx, auto_startup_scan=False)
    win._refresh_all_pages(inst, scan)
    for page_idx in range(6):
        win.navigate_to(page_idx)
        assert win.stack.currentIndex() == page_idx

    # Verify dialogs instantiate cleanly
    repo = FakeRepository(tmp_path)
    p, v = repo.register("p1", "demo", "Demo Mod", "v1", "1.0.0")
    plan = DependencyResolver(ctx.db, repo, ctx.backup_manager, ctx.mod_scanner).build_install_plan(
        inst, p, v
    )
    assert InstallPlanDialog(plan).get_selected_optional() == []
    assert InstanceEditDialog(instance=inst) is not None
    assert UpdatePreviewDialog([]) is not None
    assert CleanupPreviewDialog([]) is not None
    from database.models import RepairAction

    assert RepairPreviewDialog(
        RepairAction(action_type="disable_mod", title="Disable sample", reason="Test")
    ) is not None
    assert PasteLogDialog("sample error").get_text() == "sample error"

    # Verify gibberish / greeting / small-talk / off-topic classifier protects Troubleshoot from fake crash scans
    assert classify_chat_intent("dksjfkfhjkshfe", scan.mods) == "unclear"
    assert classify_chat_intent("???", scan.mods) == "unclear"
    assert classify_chat_intent("hi", scan.mods) == "greeting"
    assert classify_chat_intent("how r u", scan.mods) == "greeting"
    assert classify_chat_intent("how are you?", scan.mods) == "greeting"
    assert classify_chat_intent("who are you", scan.mods) == "about"
    assert classify_chat_intent("what can you do", scan.mods) == "about"
    assert classify_chat_intent("lol", scan.mods) == "chitchat"
    assert classify_chat_intent("tell me a joke", scan.mods) == "offtopic"
    assert classify_chat_intent("Minecraft crashes when I open my inventory", scan.mods) == "diagnose"
    assert classify_chat_intent("my game freezes when I enter a village", scan.mods) == "diagnose"
    assert classify_chat_intent("some blocks are invisible", scan.mods) == "diagnose"
    assert classify_chat_intent("exit code 1", scan.mods) == "diagnose"
    assert classify_chat_intent("sample", scan.mods) == "diagnose"

    # Verify Troubleshoot chat rendering, 3 separate popups, and live Fix It For Me count updates
    report = ctx.diagnostic_engine.run_diagnosis(inst, user_description="Test chat", use_ai=False)
    sample_repair = RepairAction(
        action_type="disable_mod",
        title="Disable sample",
        reason="Test",
        affected_mods=["sample"],
    )
    win.troubleshoot_page._latest_report = report
    win.troubleshoot_page._proposed_repairs = [sample_repair]
    before_msgs = win.troubleshoot_page.chat_messages_layout.count()
    win.troubleshoot_page._render_turn_result(report, [sample_repair], requested_ai=False)
    assert win.troubleshoot_page.chat_messages_layout.count() == before_msgs + 1
    assert len(win.troubleshoot_page._fix_buttons) == 1
    assert win.troubleshoot_page._fix_buttons[0].text() == "Fix It For Me (1)"

    assert LogSourcesDialog(
        log_paths=[],
        checked_paths=set(),
        pasted_text="",
        on_add_external=lambda: [],
        on_run_rules_only=lambda: None,
    ) is not None
    fix_dlg = FixItDialog(
        proposed_repairs=[sample_repair],
        repair_history=[],
        on_apply_repair=lambda _a, _w: None,
        on_rollback_repair=lambda _id, _w: None,
    )
    assert fix_dlg._rem_badge.text() == "1 remaining"
    win.troubleshoot_page._active_fix_dialog = fix_dlg
    # Simulate clean rescan with 0 issues -> live button & FixItDialog must both update to 0 / All Fixed
    win.troubleshoot_page.refresh(inst, scan)
    assert len(win.troubleshoot_page._proposed_repairs) == 0
    assert "All Fixed" in win.troubleshoot_page._fix_buttons[0].text()
    assert fix_dlg._rem_badge.text() == "All Fixed"
    win.troubleshoot_page._active_fix_dialog = None
    assert GuideMeDialog(report=report, installed_mods=scan.mods, instance=inst) is not None

    win.close()
    app.processEvents()
