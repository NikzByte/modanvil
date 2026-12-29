"""Settings page: clean tabbed layout for Minecraft Instances, AI & Preferences, and Backup Restore Points."""

from __future__ import annotations

from pathlib import Path
from typing import Callable, Optional

from PySide6.QtCore import Qt, QThreadPool
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from core.legal import (
    TERMS_ACCEPTED_AT_KEY,
    TERMS_ACCEPTED_SOURCE_KEY,
    TERMS_VERSION,
    has_accepted_terms,
)
from core.paths import APP_VERSION
from database.models import BackupRecord, MinecraftInstance, ModLoader
from ui.app_update_dialog import AppUpdateDialog
from ui.dialogs import FramelessDialog, ModAnvilMessageBox as QMessageBox
from ui.icons import make_icon
from ui.terms_dialog import TermsDialog
from ui.theme import apply_neumorphic_shadow
from ui.workers import FunctionWorker
from ui.widgets import (
    CARD_GAP,
    PAGE_MARGINS,
    PAGE_SPACING,
    TAB_MARGINS,
    TAB_SPACING,
    build_page_header,
    set_table_pill,
    style_modern_table,
)


class InstanceEditDialog(FramelessDialog):
    """Dialog for adding or editing a Minecraft instance profile."""

    def __init__(
        self,
        instance: Optional[MinecraftInstance] = None,
        directory: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            "Edit Instance" if instance else "Add Minecraft Instance",
            icon_name="settings",
            parent=parent,
        )
        self.set_dialog_width(460)
        layout = self.body_layout
        form = QFormLayout()
        form.setSpacing(10)

        self.name_edit = QLineEdit(instance.name if instance else Path(directory).name)
        self.dir_edit = QLineEdit(instance.root_dir if instance else directory)
        self.dir_edit.setReadOnly(instance is not None)
        self.mc_edit = QLineEdit(instance.mc_version if instance else "")
        self.mc_edit.setPlaceholderText("e.g. 1.20.1 or 1.21.1")

        self.loader_combo = QComboBox()
        for loader in (
            ModLoader.FABRIC,
            ModLoader.FORGE,
            ModLoader.NEOFORGE,
            ModLoader.QUILT,
            ModLoader.VANILLA,
            ModLoader.UNKNOWN,
        ):
            self.loader_combo.addItem(loader.value, loader)
        if instance:
            idx = self.loader_combo.findData(instance.loader)
            if idx >= 0:
                self.loader_combo.setCurrentIndex(idx)

        self.loader_ver_edit = QLineEdit(instance.loader_version if instance else "")
        self.loader_ver_edit.setPlaceholderText("e.g. 0.15.11 or 47.2.0")
        self.java_edit = QLineEdit(instance.java_version if instance else "")
        self.java_edit.setPlaceholderText("e.g. Java 17 or Java 21")

        form.addRow("Instance Name:", self.name_edit)
        form.addRow("Directory:", self.dir_edit)
        form.addRow("Minecraft Version:", self.mc_edit)
        form.addRow("Mod Loader:", self.loader_combo)
        form.addRow("Loader Version:", self.loader_ver_edit)
        form.addRow("Java Version:", self.java_edit)
        layout.addLayout(form)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        if ok_btn:
            ok_btn.setObjectName("PrimaryButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class SettingsPage(QWidget):
    """Tabbed Settings screen for Minecraft instances, AI/general config, and backup restore points."""

    def __init__(
        self,
        context: AppContext,
        on_instances_changed: Callable[[], None],
        on_scan_requested: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.on_instances_changed = on_instances_changed
        self.on_scan_requested = on_scan_requested
        self._instances: list[MinecraftInstance] = []
        self._restore_records: list[BackupRecord] = []
        self._detect_workers: list[FunctionWorker] = []
        self._build_ui()
        self.refresh()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*PAGE_MARGINS)
        root.setSpacing(PAGE_SPACING)

        root.addLayout(build_page_header("settings", "Settings"))

        self.tabs = QTabWidget()
        root.addWidget(self.tabs, 1)

        self._build_instances_tab()
        self._build_preferences_tab()
        self._build_restore_tab()

    # ==================== TAB 1: MINECRAFT INSTANCES ====================

    def _build_instances_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(*TAB_MARGINS)
        lay.setSpacing(TAB_SPACING)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.btn_detect = QPushButton("  Auto-Detect Minecraft")
        self.btn_detect.setObjectName("PrimaryButton")
        self.btn_detect.setIcon(make_icon("search", size=14, color="#11121a"))
        self.btn_detect.setCursor(Qt.PointingHandCursor)
        self.btn_detect.clicked.connect(self._auto_detect)

        self.btn_add_dir = QPushButton("  Add Directory...")
        self.btn_add_dir.setIcon(make_icon("plus", size=14, color="#cfd5e6"))
        self.btn_add_dir.setCursor(Qt.PointingHandCursor)
        self.btn_add_dir.clicked.connect(self._add_manual_dir)

        self.btn_edit_inst = QPushButton("Edit Selected")
        self.btn_edit_inst.setCursor(Qt.PointingHandCursor)
        self.btn_edit_inst.clicked.connect(self._edit_selected_instance)

        self.btn_remove_inst = QPushButton("Remove Selected")
        self.btn_remove_inst.setCursor(Qt.PointingHandCursor)
        self.btn_remove_inst.clicked.connect(self._remove_selected_instance)

        for b in (self.btn_detect, self.btn_add_dir, self.btn_edit_inst, self.btn_remove_inst):
            btn_row.addWidget(b)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        self.inst_table = QTableWidget(0, 6)
        self.inst_table.setHorizontalHeaderLabels(
            ["Instance Name", "MC Version", "Loader", "Java", "Source", "Mods Directory"]
        )
        style_modern_table(self.inst_table)
        self.inst_table.setSelectionMode(QTableWidget.SingleSelection)
        self.inst_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.inst_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.inst_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.inst_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.inst_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.inst_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        lay.addWidget(self.inst_table, 1)

        self.tabs.addTab(tab, "Minecraft Instances")

    # ==================== TAB 2: AI & PREFERENCES ====================

    def _build_preferences_tab(self) -> None:
        tab = QWidget()
        outer = QVBoxLayout(tab)
        outer.setContentsMargins(*TAB_MARGINS)
        outer.setSpacing(TAB_SPACING)

        cols = QHBoxLayout()
        cols.setSpacing(CARD_GAP)

        # Left card: ModAnvil AI Assistant (zero-setup status, no exposed provider/key clutter)
        ai_card = QFrame()
        ai_card.setObjectName("PrefsCard")
        ai_card.setStyleSheet(
            "QFrame#PrefsCard { background-color: #151722; border: 1px solid #24283a; border-radius: 14px; }"
        )
        apply_neumorphic_shadow(ai_card, blur=8, offset_x=1, offset_y=2, alpha=50)
        ai_lay = QVBoxLayout(ai_card)
        ai_lay.setContentsMargins(16, 14, 16, 14)
        ai_lay.setSpacing(10)

        ai_hdr_row = QHBoxLayout()
        ai_hdr = QLabel("ModAnvil AI Assistant")
        ai_hdr.setStyleSheet("font-size: 14px; font-weight: 700; color: #f3f5fc;")
        ai_hdr_row.addWidget(ai_hdr)
        ai_hdr_row.addStretch()
        self.ai_mode_label = QLabel("● Active")
        self.ai_mode_label.setObjectName("HealthyPill")
        ai_hdr_row.addWidget(self.ai_mode_label)
        ai_lay.addLayout(ai_hdr_row)

        ai_desc = QLabel(
            "Built-in AI troubleshooting is managed automatically by ModAnvil — no setup or "
            "external API keys are required."
        )
        ai_desc.setWordWrap(True)
        ai_desc.setStyleSheet("font-size: 12.5px; color: #c4cadc; line-height: 1.45;")
        ai_lay.addWidget(ai_desc)

        ai_privacy = QLabel(
            "Privacy Protection: ModAnvil automatically redacts local usernames, Windows file paths, "
            "IP addresses, and session tokens before analyzing diagnostic context."
        )
        ai_privacy.setWordWrap(True)
        ai_privacy.setStyleSheet("font-size: 12px; color: #8c93a8; line-height: 1.45; margin-top: 4px;")
        ai_lay.addWidget(ai_privacy)
        ai_lay.addStretch(1)

        # Right card: Storage & Updates
        st_card = QFrame()
        st_card.setObjectName("StorageCard")
        st_card.setStyleSheet(
            "QFrame#StorageCard { background-color: #151722; border: 1px solid #24283a; border-radius: 14px; }"
        )
        apply_neumorphic_shadow(st_card, blur=8, offset_x=1, offset_y=2, alpha=50)
        st_lay = QVBoxLayout(st_card)
        st_lay.setContentsMargins(16, 14, 16, 14)
        st_lay.setSpacing(10)

        st_hdr = QLabel("Storage & Updates")
        st_hdr.setStyleSheet("font-size: 14px; font-weight: 700; color: #f3f5fc;")
        st_lay.addWidget(st_hdr)

        st_form = QFormLayout()
        st_form.setHorizontalSpacing(14)
        st_form.setVerticalSpacing(10)

        backup_row = QHBoxLayout()
        backup_row.setSpacing(6)
        self.backup_dir_edit = QLineEdit()
        btn_browse_backup = QPushButton("Browse...")
        btn_browse_backup.setCursor(Qt.PointingHandCursor)
        btn_browse_backup.clicked.connect(self._browse_backup_dir)
        backup_row.addWidget(self.backup_dir_edit, 1)
        backup_row.addWidget(btn_browse_backup)
        st_form.addRow("Backup Folder:", backup_row)
        st_lay.addLayout(st_form)

        self.auto_update_check = QCheckBox("Automatically check for compatible mod updates on startup")
        st_lay.addWidget(self.auto_update_check)

        backup_note = QLabel(
            "Safety: ModAnvil automatically creates a backup before updating, removing, or repairing "
            "any mod so changes can be undone at any time."
        )
        backup_note.setWordWrap(True)
        backup_note.setStyleSheet("font-size: 12px; color: #8c93a8; margin-top: 6px;")
        st_lay.addWidget(backup_note)
        st_lay.addStretch(1)

        cols.addWidget(ai_card, 1)
        cols.addWidget(st_card, 1)
        outer.addLayout(cols)

        # Dedicated ModAnvil App Updates card
        app_upd_card = QFrame()
        app_upd_card.setObjectName("AppUpdatesCard")
        app_upd_card.setStyleSheet(
            "QFrame#AppUpdatesCard { background-color: #151722; border: 1px solid #24283a; border-radius: 14px; }"
        )
        apply_neumorphic_shadow(app_upd_card, blur=8, offset_x=1, offset_y=2, alpha=50)
        app_upd_lay = QHBoxLayout(app_upd_card)
        app_upd_lay.setContentsMargins(16, 12, 16, 12)
        app_upd_lay.setSpacing(12)

        app_upd_col = QVBoxLayout()
        app_upd_col.setSpacing(2)
        app_upd_hdr_row = QHBoxLayout()
        app_upd_hdr_row.setSpacing(8)
        app_upd_hdr = QLabel("ModAnvil App Updates")
        app_upd_hdr.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #f3f5fc;")
        app_upd_hdr_row.addWidget(app_upd_hdr)
        app_ver_pill = QLabel(f"v{APP_VERSION}")
        app_ver_pill.setStyleSheet(
            "background-color: #211f3d; color: #d6d2ff; border: 1px solid #393469; "
            "border-radius: 8px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )
        app_upd_hdr_row.addWidget(app_ver_pill)
        app_upd_hdr_row.addStretch()
        app_upd_col.addLayout(app_upd_hdr_row)

        app_upd_desc = QLabel(
            "Automatically checks GitHub Releases for new desktop versions and applies SHA-256 verified upgrades."
        )
        app_upd_desc.setWordWrap(True)
        app_upd_desc.setStyleSheet("font-size: 12px; color: #8c93a8;")
        app_upd_col.addWidget(app_upd_desc)
        app_upd_lay.addLayout(app_upd_col, 1)

        self.btn_check_app_update = QPushButton("  Check for App Updates")
        self.btn_check_app_update.setIcon(make_icon("updates", size=14, color="#cfd5e6"))
        self.btn_check_app_update.setCursor(Qt.PointingHandCursor)
        self.btn_check_app_update.setFixedHeight(34)
        self.btn_check_app_update.clicked.connect(self._check_app_updates_manual)
        app_upd_lay.addWidget(self.btn_check_app_update, 0, Qt.AlignVCenter)
        outer.addWidget(app_upd_card)

        # Dedicated Legal & Terms card
        legal_card = QFrame()
        legal_card.setObjectName("LegalCard")
        legal_card.setStyleSheet(
            "QFrame#LegalCard { background-color: #151722; border: 1px solid #24283a; border-radius: 14px; }"
        )
        apply_neumorphic_shadow(legal_card, blur=8, offset_x=1, offset_y=2, alpha=50)
        legal_lay = QHBoxLayout(legal_card)
        legal_lay.setContentsMargins(16, 12, 16, 12)
        legal_lay.setSpacing(12)

        legal_text_col = QVBoxLayout()
        legal_text_col.setSpacing(2)
        legal_hdr_row = QHBoxLayout()
        legal_hdr_row.setSpacing(8)
        legal_hdr = QLabel("Terms & Conditions")
        legal_hdr.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #f3f5fc;")
        legal_hdr_row.addWidget(legal_hdr)
        self.terms_status_label = QLabel(f"● Accepted (v{TERMS_VERSION})")
        self.terms_status_label.setObjectName("HealthyPill")
        legal_hdr_row.addWidget(self.terms_status_label)
        legal_hdr_row.addStretch()
        legal_text_col.addLayout(legal_hdr_row)

        legal_desc = QLabel(
            "Unofficial Minecraft mod manager (not affiliated with Mojang AB or Microsoft Corporation)."
        )
        legal_desc.setWordWrap(True)
        legal_desc.setStyleSheet("font-size: 12px; color: #8c93a8;")
        legal_text_col.addWidget(legal_desc)
        legal_lay.addLayout(legal_text_col, 1)

        self.btn_view_terms = QPushButton("  View Terms && Conditions")
        self.btn_view_terms.setIcon(make_icon("shield", size=14, color="#cfd5e6"))
        self.btn_view_terms.setCursor(Qt.PointingHandCursor)
        self.btn_view_terms.setFixedHeight(34)
        self.btn_view_terms.clicked.connect(self._open_terms_dialog)
        legal_lay.addWidget(self.btn_view_terms, 0, Qt.AlignVCenter)
        outer.addWidget(legal_card)

        save_row = QHBoxLayout()
        self.btn_save_settings = QPushButton("Save Settings")
        self.btn_save_settings.setObjectName("PrimaryButton")
        self.btn_save_settings.setFixedHeight(36)
        self.btn_save_settings.setMinimumWidth(144)
        self.btn_save_settings.setCursor(Qt.PointingHandCursor)
        self.btn_save_settings.clicked.connect(self._save_settings)
        save_row.addWidget(self.btn_save_settings)
        save_row.addStretch()
        outer.addLayout(save_row)
        outer.addStretch(1)

        self.tabs.addTab(tab, "Preferences")

    # ==================== TAB 3: BACKUP & RESTORE POINTS ====================

    def _build_restore_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(*TAB_MARGINS)
        lay.setSpacing(TAB_SPACING)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)
        self.btn_restore_selected = QPushButton("Restore Selected File")
        self.btn_restore_selected.setObjectName("PrimaryButton")
        self.btn_restore_selected.setCursor(Qt.PointingHandCursor)
        self.btn_restore_selected.clicked.connect(self._restore_selected_record)

        self.btn_restore_batch = QPushButton("Restore Entire Batch")
        self.btn_restore_batch.setCursor(Qt.PointingHandCursor)
        self.btn_restore_batch.clicked.connect(self._restore_selected_batch)

        btn_row.addWidget(self.btn_restore_selected)
        btn_row.addWidget(self.btn_restore_batch)
        btn_row.addStretch()
        lay.addLayout(btn_row)

        self.restore_table = QTableWidget(0, 6)
        self.restore_table.setHorizontalHeaderLabels(
            ["Timestamp", "Reason", "Mod", "Version", "Filename", "Restored"]
        )
        style_modern_table(self.restore_table)
        self.restore_table.setSelectionMode(QTableWidget.SingleSelection)
        self.restore_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.restore_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.restore_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.restore_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.restore_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.Stretch)
        self.restore_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        lay.addWidget(self.restore_table, 1)

        self.tabs.addTab(tab, "Backup && Restore Points")

    # --- Data Refresh & Handlers ---

    def refresh(self) -> None:
        self._instances = self.context.instance_manager.list_instances()
        self.inst_table.clearContents()
        self.inst_table.setRowCount(len(self._instances))
        for row, inst in enumerate(self._instances):
            name_it = QTableWidgetItem(inst.name + ("  (Active)" if inst.is_active else ""))
            name_it.setForeground(QColor("#ffffff" if inst.is_active else "#d4daeb"))
            self.inst_table.setItem(row, 0, name_it)
            self.inst_table.setItem(row, 1, QTableWidgetItem(inst.mc_version or "Unknown"))

            loader_txt = inst.loader.value + (f" {inst.loader_version}" if inst.loader_version else "")
            set_table_pill(
                self.inst_table,
                row,
                2,
                loader_txt,
                "lavender" if inst.loader.value != "unknown" else "neutral",
            )
            self.inst_table.setItem(row, 3, QTableWidgetItem(inst.java_version or "—"))
            set_table_pill(
                self.inst_table,
                row,
                4,
                inst.launcher_type,
                "healthy" if inst.is_active else "neutral",
            )
            dir_it = QTableWidgetItem(inst.mods_dir)
            dir_it.setForeground(QColor("#8e95ac"))
            self.inst_table.setItem(row, 5, dir_it)

        ai_ready = bool(self.context.ai_provider and self.context.ai_provider.is_configured())
        if ai_ready:
            self.ai_mode_label.setText("● Active")
            self.ai_mode_label.setObjectName("HealthyPill")
        else:
            self.ai_mode_label.setText("● Offline Mode")
            self.ai_mode_label.setObjectName("WarnPill")
        self.ai_mode_label.style().unpolish(self.ai_mode_label)
        self.ai_mode_label.style().polish(self.ai_mode_label)

        self.backup_dir_edit.setText(str(self.context.get_backup_dir()))
        self.auto_update_check.setChecked(self.context.get_auto_check_updates())

        if has_accepted_terms(self.context.db):
            self.terms_status_label.setText(f"● Accepted (v{TERMS_VERSION})")
            self.terms_status_label.setObjectName("HealthyPill")
        else:
            self.terms_status_label.setText(f"● Pending (v{TERMS_VERSION})")
            self.terms_status_label.setObjectName("WarnPill")
        self.terms_status_label.style().unpolish(self.terms_status_label)
        self.terms_status_label.style().polish(self.terms_status_label)

        active = self.context.get_active_instance()
        self._restore_records = (
            self.context.backup_manager.list_restore_points(active.id)
            if active and active.id is not None
            else []
        )
        self.restore_table.clearContents()
        self.restore_table.setRowCount(len(self._restore_records))
        for row, rec in enumerate(self._restore_records):
            self.restore_table.setItem(row, 0, QTableWidgetItem(rec.created_at[:19].replace("T", " ")))
            set_table_pill(self.restore_table, row, 1, rec.reason, "lavender")
            self.restore_table.setItem(row, 2, QTableWidgetItem(rec.mod_name or rec.mod_id or "—"))
            self.restore_table.setItem(row, 3, QTableWidgetItem(rec.mod_version or "—"))
            self.restore_table.setItem(row, 4, QTableWidgetItem(rec.original_filename))
            set_table_pill(
                self.restore_table,
                row,
                5,
                "Restored" if rec.restored else "Available",
                "healthy" if rec.restored else "neutral",
            )

    def _restore_selected_record(self) -> None:
        active = self.context.get_active_instance()
        row = self.restore_table.currentRow()
        if not active or not (0 <= row < len(self._restore_records)):
            QMessageBox.information(self, "Select Backup", "Select a backup record to restore.")
            return
        rec = self._restore_records[row]
        reply = QMessageBox.question(
            self,
            "Restore Backup",
            f"Restore '{rec.original_filename}' back to '{active.mods_dir}'?",
        )
        if reply != QMessageBox.Yes:
            return
        try:
            restored = self.context.backup_manager.restore_record(active, rec)
            QMessageBox.information(self, "Restored", f"Restored file to:\n{restored}")
            self.refresh()
            if self.on_scan_requested:
                self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(self, "Restore Failed", str(exc))

    def _restore_selected_batch(self) -> None:
        active = self.context.get_active_instance()
        row = self.restore_table.currentRow()
        if not active or not (0 <= row < len(self._restore_records)):
            QMessageBox.information(self, "Select Backup", "Select any record from the batch to restore.")
            return
        batch_id = self._restore_records[row].batch_id
        reply = QMessageBox.question(
            self,
            "Restore Backup Batch",
            f"Restore ALL files from backup batch '{batch_id}'?",
        )
        if reply != QMessageBox.Yes:
            return
        try:
            restored = self.context.backup_manager.restore_batch(active, batch_id)
            QMessageBox.information(
                self, "Batch Restored", f"Restored {len(restored)} file(s) from batch {batch_id}."
            )
            self.refresh()
            if self.on_scan_requested:
                self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(self, "Batch Restore Failed", str(exc))

    def _auto_detect(self) -> None:
        before_count = len(self.context.instance_manager.list_instances())
        self.btn_detect.setEnabled(False)
        self.btn_detect.setText("  Scanning all drives...")

        def _run_scan():
            detected = self.context.instance_manager.auto_detect_instances(
                time_budget_seconds=6.0
            )
            drives = list(self.context.instance_manager.last_scanned_drives)
            return detected, drives

        worker = FunctionWorker(_run_scan)
        self._detect_workers.append(worker)

        def _cleanup() -> None:
            if worker in self._detect_workers:
                self._detect_workers.remove(worker)
            self.btn_detect.setEnabled(True)
            self.btn_detect.setText("  Auto-Detect Minecraft")

        def _on_done(payload) -> None:
            _cleanup()
            detected, drives = payload
            self.refresh()
            self.on_instances_changed()
            new_count = max(0, len(detected) - before_count)
            drives_str = ", ".join(drives) if drives else "local drives"
            if detected:
                extra = f" ({new_count} newly added)" if new_count > 0 else ""
                QMessageBox.information(
                    self,
                    "Instance Detection",
                    f"Scanned {drives_str}.\n\n"
                    f"Found {len(detected)} Minecraft instance(s){extra}.",
                )
            else:
                QMessageBox.information(
                    self,
                    "Instance Detection",
                    f"Scanned {drives_str}, but no Minecraft installations were found automatically.\n\n"
                    "Click 'Add Directory...' to select your Minecraft or mods folder manually.",
                )

        def _on_error(msg: str, _tb: str = "") -> None:
            _cleanup()
            QMessageBox.critical(self, "Instance Detection Failed", msg)

        worker.signals.result.connect(_on_done)
        worker.signals.error.connect(_on_error)
        worker.signals.finished.connect(_cleanup)
        QThreadPool.globalInstance().start(worker)

    def _add_manual_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Minecraft Instance or Mods Directory")
        if not chosen:
            return
        dlg = InstanceEditDialog(directory=chosen, parent=self)
        if dlg.exec() == QDialog.Accepted:
            try:
                self.context.instance_manager.add_manual_instance(
                    Path(chosen),
                    name=dlg.name_edit.text().strip() or None,
                    mc_version=dlg.mc_edit.text().strip(),
                    loader=dlg.loader_combo.currentData(),
                    loader_version=dlg.loader_ver_edit.text().strip(),
                    java_version=dlg.java_edit.text().strip(),
                )
                self.refresh()
                self.on_instances_changed()
            except Exception as exc:
                QMessageBox.critical(self, "Error Adding Instance", str(exc))

    def _edit_selected_instance(self) -> None:
        row = self.inst_table.currentRow()
        if not (0 <= row < len(self._instances)):
            QMessageBox.information(self, "Select Instance", "Select an instance row first.")
            return
        inst = self._instances[row]
        dlg = InstanceEditDialog(instance=inst, parent=self)
        if dlg.exec() == QDialog.Accepted and inst.id is not None:
            self.context.instance_manager.update_instance_metadata(
                inst.id,
                name=dlg.name_edit.text().strip(),
                mc_version=dlg.mc_edit.text().strip(),
                loader=dlg.loader_combo.currentData(),
                loader_version=dlg.loader_ver_edit.text().strip(),
                java_version=dlg.java_edit.text().strip(),
            )
            self.refresh()
            self.on_instances_changed()

    def _remove_selected_instance(self) -> None:
        row = self.inst_table.currentRow()
        if not (0 <= row < len(self._instances)):
            QMessageBox.information(self, "Select Instance", "Select an instance row first.")
            return
        inst = self._instances[row]
        reply = QMessageBox.question(
            self,
            "Remove Instance Profile",
            f"Remove '{inst.name}' from ModAnvil?\n\nYour Minecraft files on disk will NOT be deleted.",
        )
        if reply == QMessageBox.Yes and inst.id is not None:
            self.context.instance_manager.remove_instance(inst.id)
            self.refresh()
            self.on_instances_changed()

    def _browse_backup_dir(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Select Backup Storage Directory")
        if chosen:
            self.backup_dir_edit.setText(chosen)

    def _check_app_updates_manual(self) -> None:
        self.btn_check_app_update.setEnabled(False)
        self.btn_check_app_update.setText("  Checking...")

        worker = FunctionWorker(
            lambda: self.context.app_updater.check_for_update(raise_on_error=True)
        )
        self._detect_workers.append(worker)

        def _cleanup() -> None:
            if worker in self._detect_workers:
                self._detect_workers.remove(worker)
            self.btn_check_app_update.setEnabled(True)
            self.btn_check_app_update.setText("  Check for App Updates")

        def _on_done(info) -> None:
            _cleanup()
            if info is not None and info.is_update_available:
                dlg = AppUpdateDialog(info, self.context.app_updater, parent=self)
                dlg.exec()
            else:
                QMessageBox.information(
                    self,
                    "ModAnvil Up to Date",
                    f"You are already running the latest version of ModAnvil (v{APP_VERSION}).",
                )

        def _on_error(msg: str, _tb: str = "") -> None:
            _cleanup()
            QMessageBox.warning(self, "App Update Check Failed", msg)

        worker.signals.result.connect(_on_done)
        worker.signals.error.connect(_on_error)
        worker.signals.finished.connect(_cleanup)
        QThreadPool.globalInstance().start(worker)

    def _open_terms_dialog(self) -> None:
        accepted_at = self.context.db.get_setting(TERMS_ACCEPTED_AT_KEY, "") or ""
        accepted_source = self.context.db.get_setting(TERMS_ACCEPTED_SOURCE_KEY, "") or ""
        dlg = TermsDialog(
            require_acceptance=False,
            accepted_at=accepted_at,
            accepted_source=accepted_source,
            parent=self,
        )
        dlg.exec()

    def _save_settings(self) -> None:
        backup_path = self.backup_dir_edit.text().strip()
        if backup_path:
            self.context.backup_manager.set_backup_root(Path(backup_path))
        self.context.db.set_setting(
            "auto_check_updates", "true" if self.auto_update_check.isChecked() else "false"
        )
        self.refresh()
        QMessageBox.information(self, "Settings Saved", "Application settings have been saved.")
