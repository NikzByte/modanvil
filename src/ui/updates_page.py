"""Updates page: obsidian/lavender compatible mod updater with summary strip, preview, and rollback."""

from __future__ import annotations

from typing import Any, Callable, Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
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
from database.models import MinecraftInstance, ModUpdateCandidate, ScanResult
from ui.dialogs import FramelessDialog, ModAnvilMessageBox as QMessageBox
from ui.icons import make_icon
from ui.widgets import (
    CARD_GAP,
    PAGE_MARGINS,
    PAGE_SPACING,
    MetricCard,
    build_page_header,
    set_table_pill,
    style_modern_table,
)


class UpdatePreviewDialog(FramelessDialog):
    """Preview all planned mod version replacements before applying updates."""

    def __init__(self, selected: list[ModUpdateCandidate], parent: Optional[QWidget] = None) -> None:
        super().__init__(
            f"Confirm Mod Updates ({len(selected)})",
            icon_name="updates",
            parent=parent,
        )
        self.set_dialog_min_size(560, 380)
        layout = self.body_layout

        layout.addWidget(
            QLabel(
                "The following compatible updates will be downloaded, verified with SHA-512, "
                "and installed after backing up the current JAR files:"
            )
        )
        lst = QListWidget()
        for c in selected:
            lst.addItem(
                f"{c.mod.name}: {c.current_version}  ->  {c.available_version} "
                f"({c.target_file.filename if c.target_file else '?'})"
            )
        layout.addWidget(lst, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        if ok_btn:
            ok_btn.setText("Confirm && Update")
            ok_btn.setObjectName("PrimaryButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class UpdatesPage(QWidget):
    """Compatible mod updater view."""

    def __init__(
        self,
        context: AppContext,
        on_scan_requested: Callable[[], None],
        run_background: Callable[..., Any],
        on_updates_checked: Optional[Callable[[int], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.on_scan_requested = on_scan_requested
        self.run_background = run_background
        self.on_updates_checked = on_updates_checked
        self._instance: Optional[MinecraftInstance] = None
        self._candidates: list[ModUpdateCandidate] = []
        self._last_batch: Optional[tuple[str, list[str]]] = None
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*PAGE_MARGINS)
        root.setSpacing(PAGE_SPACING)

        self.btn_check = QPushButton("  Check for Updates")
        self.btn_check.setObjectName("PrimaryButton")
        self.btn_check.setIcon(make_icon("updates", size=15, color="#11121a"))
        self.btn_check.setCursor(Qt.PointingHandCursor)
        self.btn_check.clicked.connect(self.trigger_update_check)

        self.btn_update_selected = QPushButton("  Update Selected")
        self.btn_update_selected.setIcon(make_icon("download", size=15, color="#cfd5e6"))
        self.btn_update_selected.setCursor(Qt.PointingHandCursor)
        self.btn_update_selected.setEnabled(False)
        self.btn_update_selected.clicked.connect(self._update_selected)

        self.btn_rollback = QPushButton("Rollback Last")
        self.btn_rollback.setEnabled(False)
        self.btn_rollback.setCursor(Qt.PointingHandCursor)
        self.btn_rollback.clicked.connect(self._rollback_last)

        root.addLayout(
            build_page_header(
                "updates",
                "Mod Updates",
                right_widgets=[self.btn_check, self.btn_update_selected, self.btn_rollback],
            )
        )

        # Summary KPI row
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(CARD_GAP)
        self.card_checked = MetricCard(
            "Mods Checked", "—", subtitle="Scanned against Modrinth", icon_name="search", tone="neutral"
        )
        self.card_avail = MetricCard(
            "Updates Available", "—", subtitle="Ready to install", value_color="#c5c0ff", icon_name="download", tone="lavender"
        )
        self.card_uptodate = MetricCard(
            "Up to Date", "—", subtitle="Latest compatible release", value_color="#4ade80", icon_name="check_circle", tone="healthy"
        )
        self.card_skipped = MetricCard(
            "Unmatched / Skipped", "—", subtitle="Local or unsupported", value_color="#9aa2b8", icon_name="info_circle", tone="neutral"
        )
        for c in (self.card_checked, self.card_avail, self.card_uptodate, self.card_skipped):
            kpi_row.addWidget(c, 1)
        root.addLayout(kpi_row)

        self.summary_label = QLabel(
            "Click 'Check for Updates' to match your installed mods against Modrinth via SHA-512 hashes."
        )
        self.summary_label.setObjectName("MutedLabel")
        root.addWidget(self.summary_label)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["", "Mod Name", "Current", "Available", "Status", "Notes"]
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
        if changed:
            self._candidates = []
            self.table.setRowCount(0)
            self._last_batch = None
            self.btn_update_selected.setEnabled(False)
            self.btn_update_selected.setText("  Update Selected")
            self.btn_rollback.setEnabled(False)
            for c in (self.card_checked, self.card_avail, self.card_uptodate, self.card_skipped):
                c.set_value("—")
            self.summary_label.setText(
                f"Instance: {instance.name} ({instance.mc_version or '?'} · {instance.loader.value}). Click 'Check for Updates'."
                if instance
                else "No instance selected."
            )

    def trigger_update_check(self) -> None:
        if not self._instance:
            QMessageBox.information(self, "No Instance", "Select a Minecraft instance first.")
            return
        inst = self._instance

        def _done(candidates: list[ModUpdateCandidate]) -> None:
            self._candidates = candidates
            avail_count = sum(1 for c in candidates if c.status == "update_available")
            uptodate_count = sum(1 for c in candidates if c.status == "up_to_date")
            skipped_count = len(candidates) - avail_count - uptodate_count

            self.card_checked.set_value(str(len(candidates)))
            self.card_avail.set_value(str(avail_count))
            self.card_uptodate.set_value(str(uptodate_count))
            self.card_skipped.set_value(str(skipped_count))
            self.btn_update_selected.setEnabled(avail_count > 0)
            self.btn_update_selected.setText(
                f"  Update Selected ({avail_count})" if avail_count > 0 else "  Update Selected"
            )

            if self.on_updates_checked is not None:
                self.on_updates_checked(avail_count)
            self.summary_label.setText(
                f"Checked {len(candidates)} mod(s) for MC {inst.mc_version or '?'} ({inst.loader.value}): "
                f"{avail_count} compatible update(s) ready."
            )

            status_map = {
                "update_available": ("Update Ready", "lavender"),
                "up_to_date": ("Up to Date", "healthy"),
                "incompatible": ("Incompatible", "warn"),
                "unmatched": ("Unmatched", "neutral"),
                "error": ("Error", "error"),
            }

            self.table.clearContents()
            self.table.setRowCount(len(candidates))
            for row, c in enumerate(candidates):
                chk = QTableWidgetItem()
                if c.status == "update_available":
                    chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                    chk.setCheckState(Qt.Checked)
                else:
                    chk.setFlags(Qt.ItemIsEnabled)
                    chk.setCheckState(Qt.Unchecked)
                self.table.setItem(row, 0, chk)

                name_it = QTableWidgetItem(c.mod.name)
                name_it.setForeground(QColor("#f3f5fc"))
                self.table.setItem(row, 1, name_it)

                cur_it = QTableWidgetItem(c.current_version)
                cur_it.setForeground(QColor("#9aa2b8"))
                self.table.setItem(row, 2, cur_it)

                avail_it = QTableWidgetItem(c.available_version or "—")
                avail_it.setForeground(
                    QColor("#c9c4ff") if c.status == "update_available" else QColor("#7e869e")
                )
                self.table.setItem(row, 3, avail_it)

                st_label, st_kind = status_map.get(c.status, (c.status, "neutral"))
                set_table_pill(self.table, row, 4, st_label, st_kind)

                note_it = QTableWidgetItem(c.notes)
                note_it.setForeground(QColor("#969db2"))
                self.table.setItem(row, 5, note_it)

        self.run_background(
            f"Checking updates for {inst.name}",
            self.context.update_manager.check_updates,
            inst,
            pass_progress=True,
            on_result=_done,
        )

    def _selected_candidates(self) -> list[ModUpdateCandidate]:
        out: list[ModUpdateCandidate] = []
        for row, c in enumerate(self._candidates):
            item = self.table.item(row, 0)
            if item and item.checkState() == Qt.Checked and c.status == "update_available":
                out.append(c)
        return out

    def _update_selected(self) -> None:
        chosen = self._selected_candidates()
        if not chosen:
            QMessageBox.information(self, "No Updates Selected", "Check one or more available updates first.")
            return
        self._confirm_and_apply(chosen)

    def _update_all_compatible(self) -> None:
        chosen = [c for c in self._candidates if c.status == "update_available"]
        if not chosen:
            QMessageBox.information(self, "Up to Date", "No compatible updates are available.")
            return
        self._confirm_and_apply(chosen)

    def _confirm_and_apply(self, chosen: list[ModUpdateCandidate]) -> None:
        if not self._instance:
            return
        running = detect_running_minecraft()
        if running:
            reply = QMessageBox.warning(
                self,
                "Minecraft Appears to Be Running",
                "Detected running Minecraft process(es):\n- "
                + "\n- ".join(running)
                + "\n\nProceed with updating mods anyway?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        dlg = UpdatePreviewDialog(chosen, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return

        inst = self._instance

        def _done(res: tuple[str, list[str], int]) -> None:
            batch_id, created_files, count = res
            self._last_batch = (batch_id, created_files)
            self.btn_rollback.setEnabled(True)
            QMessageBox.information(
                self,
                "Updates Applied",
                f"Successfully updated {count} mod(s).\nBackup batch: {batch_id}",
            )
            self.on_scan_requested()
            self.trigger_update_check()

        self.run_background(
            f"Updating {len(chosen)} mod(s)",
            self.context.update_manager.apply_updates,
            inst,
            chosen,
            pass_progress=True,
            on_result=_done,
        )

    def _rollback_last(self) -> None:
        if not self._instance or not self._last_batch:
            return
        batch_id, created_files = self._last_batch
        reply = QMessageBox.question(
            self,
            "Confirm Rollback",
            f"Restore previous mod versions from update batch '{batch_id}'?",
        )
        if reply != QMessageBox.Yes:
            return
        try:
            restored = self.context.update_manager.rollback_update_batch(
                self._instance, batch_id, created_files
            )
            self._last_batch = None
            self.btn_rollback.setEnabled(False)
            QMessageBox.information(
                self, "Rollback Complete", f"Restored {len(restored)} previous mod file(s)."
            )
            self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(self, "Rollback Failed", str(exc))
