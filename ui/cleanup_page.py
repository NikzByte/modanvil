"""Dependency Cleanup page: obsidian/lavender unused dependency scanner with safety guarantees."""

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from core.backup_manager import detect_running_minecraft
from database.models import BackupRecord, CleanupCandidate, MinecraftInstance, ScanResult
from ui.dialogs import FramelessDialog, ModAnvilMessageBox as QMessageBox
from ui.icons import make_icon, render_svg_pixmap
from ui.widgets import (
    CARD_GAP,
    PAGE_MARGINS,
    PAGE_SPACING,
    MetricCard,
    build_page_header,
    set_table_pill,
    style_modern_table,
)


class CleanupPreviewDialog(FramelessDialog):
    """Confirms reversible quarantine removal of selected unused dependencies."""

    def __init__(self, candidates: list[CleanupCandidate], parent: Optional[QWidget] = None) -> None:
        super().__init__(
            f"Confirm Dependency Cleanup ({len(candidates)})",
            icon_name="cleanup",
            parent=parent,
        )
        self.set_dialog_min_size(540, 360)
        layout = self.body_layout
        layout.addWidget(
            QLabel(
                "The selected unused dependencies will be moved to ModAnvil's quarantine backup folder.\n"
                "You can restore them at any time from Settings -> Backup & Restore Points."
            )
        )
        lst = QListWidget()
        for c in candidates:
            lst.addItem(f"{c.mod.name} ({c.mod.original_filename})\n    Reason: {c.reason}")
        layout.addWidget(lst, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        if ok_btn:
            ok_btn.setText("Quarantine Selected")
            ok_btn.setObjectName("PrimaryButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class CleanupPage(QWidget):
    """Unused dependency scanner and reversible cleanup view."""

    def __init__(
        self,
        context: AppContext,
        on_scan_requested: Callable[[], None],
        run_background: Callable[..., Any],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.on_scan_requested = on_scan_requested
        self.run_background = run_background
        self._instance: Optional[MinecraftInstance] = None
        self._candidates: list[CleanupCandidate] = []
        self._last_batch_id: Optional[str] = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*PAGE_MARGINS)
        root.setSpacing(PAGE_SPACING)

        self.btn_scan = QPushButton("  Scan Unused")
        self.btn_scan.setObjectName("PrimaryButton")
        self.btn_scan.setIcon(make_icon("search", size=15, color="#11121a"))
        self.btn_scan.setCursor(Qt.PointingHandCursor)
        self.btn_scan.clicked.connect(self._scan_unused)

        self.btn_protect = QPushButton("  Pin / Protect")
        self.btn_protect.setIcon(make_icon("pin", size=14, color="#cfd5e6"))
        self.btn_protect.setCursor(Qt.PointingHandCursor)
        self.btn_protect.clicked.connect(self._protect_selected)

        self.btn_remove = QPushButton("  Quarantine Selected")
        self.btn_remove.setIcon(make_icon("trash", size=14, color="#f29aa8"))
        self.btn_remove.setCursor(Qt.PointingHandCursor)
        self.btn_remove.clicked.connect(self._remove_selected)

        self.btn_undo = QPushButton("Restore Last")
        self.btn_undo.setEnabled(False)
        self.btn_undo.setCursor(Qt.PointingHandCursor)
        self.btn_undo.clicked.connect(self._restore_last_cleanup)

        root.addLayout(
            build_page_header(
                "cleanup",
                "Dependency Cleanup",
                right_widgets=[self.btn_scan, self.btn_protect, self.btn_remove, self.btn_undo],
            )
        )

        # Safety callout card
        shield_card = QFrame()
        shield_card.setObjectName("SafetyCallout")
        shield_card.setStyleSheet(
            "QFrame#SafetyCallout { background-color: #131a1c; border: 1px solid #1f3c33; border-radius: 14px; }"
        )
        sc_row = QHBoxLayout(shield_card)
        sc_row.setContentsMargins(16, 12, 16, 12)
        sc_row.setSpacing(12)
        sh_ic = QLabel()
        sh_ic.setPixmap(render_svg_pixmap("shield", size=22, color="#4ade80"))
        sc_row.addWidget(sh_ic)
        self.info_label = QLabel(
            "Safety Protection Active — Manually installed, pinned, shared, and preexisting unknown mods are always protected. "
            "ModAnvil never flags a mod simply because its filename contains 'library', 'core', or 'API'."
        )
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet("font-size: 12.5px; color: #b7d6c7;")
        sc_row.addWidget(self.info_label, 1)
        root.addWidget(shield_card)

        # KPI strip
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(CARD_GAP)
        self.card_unused = MetricCard(
            "Unused Candidates", "—", subtitle="Safe to quarantine", value_color="#c5c0ff", icon_name="cleanup", tone="lavender"
        )
        self.card_protected = MetricCard(
            "Protected / Pinned Mods", "0", subtitle="Excluded from cleanup", value_color="#4ade80", icon_name="shield", tone="healthy"
        )
        self.card_reclaim = MetricCard(
            "Reclaimable Space", "—", subtitle="Recoverable disk size", icon_name="folder", tone="neutral"
        )
        for c in (self.card_unused, self.card_protected, self.card_reclaim):
            kpi_row.addWidget(c, 1)
        root.addLayout(kpi_row)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["", "Mod Name", "Mod ID", "Version", "Former Parent(s)", "Why Marked Unused"]
        )
        style_modern_table(self.table)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)
        root.addWidget(self.table, 1)

    def refresh(
        self,
        instance: Optional[MinecraftInstance],
        scan_result: Optional[ScanResult],
    ) -> None:
        changed = (self._instance.id if self._instance else None) != (
            instance.id if instance else None
        )
        self._instance = instance
        if scan_result is not None:
            pinned_count = sum(1 for m in scan_result.mods if m.is_protected)
            self.card_protected.set_value(str(pinned_count))
        if changed:
            self._candidates = []
            self.table.setRowCount(0)
            self._last_batch_id = None
            self.btn_undo.setEnabled(False)
            self.card_unused.set_value("—")
            self.card_reclaim.set_value("—")

    def _scan_unused(self) -> None:
        if not self._instance:
            QMessageBox.information(self, "No Instance", "Select a Minecraft instance first.")
            return
        inst = self._instance

        def _done(candidates: list[CleanupCandidate]) -> None:
            self._candidates = candidates
            self.card_unused.set_value(str(len(candidates)))
            total_bytes = sum(c.mod.file_size for c in candidates)
            if total_bytes >= 1024 * 1024:
                self.card_reclaim.set_value(f"{total_bytes / (1024 * 1024):.2f} MB")
            elif total_bytes > 0:
                self.card_reclaim.set_value(f"{total_bytes / 1024:.1f} KB")
            else:
                self.card_reclaim.set_value("0 KB")

            self.table.clearContents()
            self.table.setRowCount(len(candidates))
            for row, cand in enumerate(candidates):
                chk = QTableWidgetItem()
                chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                chk.setCheckState(Qt.Checked)
                self.table.setItem(row, 0, chk)

                name_it = QTableWidgetItem(cand.mod.name)
                name_it.setForeground(QColor("#f3f5fc"))
                self.table.setItem(row, 1, name_it)

                id_it = QTableWidgetItem(cand.mod.mod_id)
                id_it.setForeground(QColor("#8e95ac"))
                self.table.setItem(row, 2, id_it)

                self.table.setItem(row, 3, QTableWidgetItem(cand.mod.version))

                parent_txt = ", ".join(cand.former_parents) if cand.former_parents else "Removed mod"
                set_table_pill(self.table, row, 4, parent_txt, "lavender")

                reason_it = QTableWidgetItem(cand.reason)
                reason_it.setForeground(QColor("#a4acc2"))
                self.table.setItem(row, 5, reason_it)

            if not candidates:
                QMessageBox.information(
                    self, "No Unused Dependencies", "No unused auto-installed dependencies were found."
                )

        self.run_background(
            f"Scanning unused dependencies in {inst.name}",
            self.context.cleanup_manager.find_unused_dependencies,
            inst,
            on_result=_done,
        )

    def _checked_candidates(self) -> list[CleanupCandidate]:
        chosen: list[CleanupCandidate] = []
        for row, cand in enumerate(self._candidates):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.Checked:
                chosen.append(cand)
        return chosen

    def _protect_selected(self) -> None:
        row = self.table.currentRow()
        if not (0 <= row < len(self._candidates)):
            QMessageBox.information(self, "Select Dependency", "Select a dependency row to pin/protect.")
            return
        cand = self._candidates[row]
        try:
            self.context.cleanup_manager.protect_mod(cand.mod, True)
            QMessageBox.information(
                self, "Mod Protected", f"'{cand.mod.name}' is now pinned and protected from cleanup."
            )
            self._scan_unused()
            self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(self, "Error", str(exc))

    def _remove_selected(self) -> None:
        if not self._instance:
            return
        chosen = self._checked_candidates()
        if not chosen:
            QMessageBox.information(self, "Nothing Selected", "Check one or more unused dependencies first.")
            return

        running = detect_running_minecraft()
        if running:
            reply = QMessageBox.warning(
                self,
                "Minecraft Appears to Be Running",
                "Detected running Minecraft process(es):\n- "
                + "\n- ".join(running)
                + "\n\nProceed with quarantining unused dependencies anyway?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        dlg = CleanupPreviewDialog(chosen, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return

        inst = self._instance

        def _done(res: tuple[str, list[BackupRecord]]) -> None:
            batch_id, backups = res
            self._last_batch_id = batch_id
            self.btn_undo.setEnabled(bool(backups))
            QMessageBox.information(
                self,
                "Cleanup Complete",
                f"Quarantined {len(backups)} unused dependency(ies) into backup batch {batch_id}.",
            )
            self._scan_unused()
            self.on_scan_requested()

        self.run_background(
            f"Quarantining {len(chosen)} unused dependency(ies)",
            self.context.cleanup_manager.quarantine_unused_dependencies,
            inst,
            chosen,
            on_result=_done,
        )

    def _restore_last_cleanup(self) -> None:
        if not self._instance or not self._last_batch_id:
            return
        try:
            restored = self.context.backup_manager.restore_batch(self._instance, self._last_batch_id)
            self._last_batch_id = None
            self.btn_undo.setEnabled(False)
            QMessageBox.information(
                self, "Cleanup Restored", f"Restored {len(restored)} quarantined dependency file(s)."
            )
            self._scan_unused()
            self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(self, "Restore Failed", str(exc))
