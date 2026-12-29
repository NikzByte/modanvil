"""Updates page: unified compatible updater for both Mods and Resource Packs with filter, preview, and rollback."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote_plus

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QAction, QActionGroup, QColor, QDesktopServices
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QMenu,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from core.backup_manager import detect_running_minecraft
from core.resource_pack_manager import ResourcePackUpdateCandidate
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


@dataclass
class _UnifiedUpdateItem:
    """Common view model wrapping either a Mod or Resource Pack update candidate."""

    kind: str  # "mod" | "resource_pack"
    name: str
    current_version: str
    available_version: Optional[str]
    status: str
    notes: str
    checked: bool = False
    mod_candidate: Optional[ModUpdateCandidate] = None
    pack_candidate: Optional[ResourcePackUpdateCandidate] = None


_VERSION_SUFFIX_RE = re.compile(r"\s+(?:v?\d+(?:\.\d+)*|1\.\d+(?:\.\d+)?)\b.*$", re.IGNORECASE)


def build_curseforge_search_url(name: str, kind: str = "mod") -> str:
    """Build a direct CurseForge browser search URL for a mod or resource pack."""
    cleaned = _VERSION_SUFFIX_RE.sub("", (name or "").strip()).strip() or (name or "").strip()
    cf_class = "texture-packs" if kind == "resource_pack" else "mc-mods"
    return (
        f"https://www.curseforge.com/minecraft/search"
        f"?page=1&pageSize=20&sortBy=relevancy&class={cf_class}&search={quote_plus(cleaned)}"
    )


class ManualCurseForgeUpdateDialog(FramelessDialog):
    """Dark popup offering direct CurseForge browser links for items not matched on Modrinth."""

    def __init__(
        self,
        items: list[_UnifiedUpdateItem],
        *,
        updated_summary: str = "",
        instance: Optional[MinecraftInstance] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            "Manual Updates via CurseForge",
            icon_name="external",
            icon_color="#c5c0ff",
            show_header_bar=True,
            parent=parent,
        )
        self._items = items
        self._instance = instance
        self.setModal(True)
        self.set_dialog_min_size(600, 400)
        self.resize(650, 470)

        if updated_summary:
            banner = QFrame()
            banner.setStyleSheet(
                "QFrame { background-color: #13251d; border: 1px solid #24523b; border-radius: 10px; }"
            )
            blay = QHBoxLayout(banner)
            blay.setContentsMargins(12, 9, 12, 9)
            blay.setSpacing(8)
            blbl = QLabel(f"✓  {updated_summary}")
            blbl.setWordWrap(True)
            blbl.setStyleSheet(
                "font-size: 12.5px; font-weight: 600; color: #7ee2a8; background: transparent; border: none;"
            )
            blay.addWidget(blbl, 1)
            self.body_layout.addWidget(banner)

        intro = QLabel(
            f"{len(items)} item(s) could not be matched or had no compatible release on Modrinth. "
            "Open them on CurseForge below to download manually in your browser:"
        )
        intro.setWordWrap(True)
        intro.setStyleSheet("font-size: 12.5px; color: #b8c0d6; line-height: 1.4;")
        self.body_layout.addWidget(intro)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setStyleSheet("QScrollArea { background: transparent; border: none; }")

        list_host = QWidget()
        list_host.setStyleSheet("background: transparent;")
        list_lay = QVBoxLayout(list_host)
        list_lay.setContentsMargins(0, 2, 4, 2)
        list_lay.setSpacing(8)

        self._row_buttons: list[QPushButton] = []
        for entry in items:
            row_card = QFrame()
            row_card.setStyleSheet(
                "QFrame { background-color: #161926; border: 1px solid #262b40; border-radius: 10px; }"
            )
            rlay = QHBoxLayout(row_card)
            rlay.setContentsMargins(12, 10, 12, 10)
            rlay.setSpacing(12)

            left_col = QVBoxLayout()
            left_col.setSpacing(3)

            top_line = QHBoxLayout()
            top_line.setSpacing(8)
            name_lbl = QLabel(entry.name)
            name_lbl.setStyleSheet(
                "font-size: 13px; font-weight: 700; color: #f3f5fc; background: transparent; border: none;"
            )
            top_line.addWidget(name_lbl)

            type_pill = QLabel("Mod" if entry.kind == "mod" else "Resource Pack")
            if entry.kind == "mod":
                type_pill.setStyleSheet(
                    "background-color: #211f3d; color: #d6d2ff; border: 1px solid #393469; "
                    "border-radius: 7px; padding: 1px 8px; font-size: 10.5px; font-weight: 600;"
                )
            else:
                type_pill.setStyleSheet(
                    "background-color: #142820; color: #7ee2a8; border: 1px solid #24523b; "
                    "border-radius: 7px; padding: 1px 8px; font-size: 10.5px; font-weight: 600;"
                )
            top_line.addWidget(type_pill)
            top_line.addStretch(1)
            left_col.addLayout(top_line)

            reason_txt = entry.notes or "Not matched on Modrinth."
            sub_lbl = QLabel(f"Current: {entry.current_version}  ·  {reason_txt}")
            sub_lbl.setWordWrap(True)
            sub_lbl.setStyleSheet(
                "font-size: 11.5px; color: #949bb2; background: transparent; border: none;"
            )
            left_col.addWidget(sub_lbl)
            rlay.addLayout(left_col, 1)

            cf_url = build_curseforge_search_url(entry.name, entry.kind)
            btn_open = QPushButton("  Open on CurseForge")
            btn_open.setObjectName("PrimaryButton")
            btn_open.setIcon(make_icon("external", size=13, color="#11121a"))
            btn_open.setCursor(Qt.PointingHandCursor)
            btn_open.setFixedHeight(32)
            btn_open.setToolTip(cf_url)

            def _open_link(_checked=False, url: str = cf_url, b: QPushButton = btn_open) -> None:
                QDesktopServices.openUrl(QUrl(url))
                b.setText("  Opened ↗")

            btn_open.clicked.connect(_open_link)
            rlay.addWidget(btn_open, 0, Qt.AlignVCenter)
            self._row_buttons.append(btn_open)
            list_lay.addWidget(row_card)

        list_lay.addStretch(1)
        scroll.setWidget(list_host)
        self.body_layout.addWidget(scroll, 1)

        # Helpful footer shortcuts (no redundant Close button since header X exists)
        footer = QHBoxLayout()
        footer.setSpacing(8)
        tip = QLabel("Install downloaded files via Local JAR (Mods) or Local ZIP (Resources).")
        tip.setWordWrap(True)
        tip.setStyleSheet("font-size: 11.5px; color: #8c93a8;")
        footer.addWidget(tip, 1)

        if instance is not None:
            has_mods = any(i.kind == "mod" for i in items)
            has_packs = any(i.kind == "resource_pack" for i in items)
            if has_mods:
                btn_mods_dir = QPushButton("  Open Mods Folder")
                btn_mods_dir.setIcon(make_icon("folder", size=13, color="#cfd5e6"))
                btn_mods_dir.setCursor(Qt.PointingHandCursor)
                btn_mods_dir.setFixedHeight(32)
                btn_mods_dir.clicked.connect(lambda: self._open_dir(Path(instance.mods_dir)))
                footer.addWidget(btn_mods_dir)
            if has_packs:
                btn_rp_dir = QPushButton("  Open Resource Packs Folder")
                btn_rp_dir.setIcon(make_icon("folder", size=13, color="#cfd5e6"))
                btn_rp_dir.setCursor(Qt.PointingHandCursor)
                btn_rp_dir.setFixedHeight(32)
                btn_rp_dir.clicked.connect(
                    lambda: self._open_dir(Path(instance.root_dir) / "resourcepacks")
                )
                footer.addWidget(btn_rp_dir)

        self.body_layout.addLayout(footer)

    @staticmethod
    def _open_dir(folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]


class UpdatePreviewDialog(FramelessDialog):
    """Preview all planned mod and resource pack updates before applying them."""

    def __init__(self, selected: list[_UnifiedUpdateItem], parent: Optional[QWidget] = None) -> None:
        super().__init__(
            f"Confirm Updates ({len(selected)})",
            icon_name="updates",
            parent=parent,
        )
        self.set_dialog_min_size(580, 380)
        layout = self.body_layout

        layout.addWidget(
            QLabel(
                "The following compatible updates will be downloaded, verified with SHA-512, "
                "and installed after backing up the current files:"
            )
        )
        lst = QListWidget()
        for item in selected:
            tag = "[Mod]" if item.kind == "mod" else "[Resource Pack]"
            fname = "?"
            if item.mod_candidate and item.mod_candidate.target_file:
                fname = item.mod_candidate.target_file.filename
            elif item.pack_candidate and item.pack_candidate.target_file:
                fname = item.pack_candidate.target_file.filename
            lst.addItem(
                f"{tag} {item.name}: {item.current_version}  ->  {item.available_version} ({fname})"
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
    """Unified compatible updater for both Mods and Resource Packs with filter button & rollback."""

    FILTER_LABELS: dict[str, str] = {
        "both": "Both",
        "mod": "Mods Only",
        "resource_pack": "Resource Packs",
    }

    def __init__(
        self,
        context: AppContext,
        on_scan_requested: Callable[[], None],
        run_background: Callable[..., Any],
        on_updates_checked: Optional[Callable[[int], None]] = None,
        on_packs_updated: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.on_scan_requested = on_scan_requested
        self.run_background = run_background
        self.on_updates_checked = on_updates_checked
        self.on_packs_updated = on_packs_updated
        self._instance: Optional[MinecraftInstance] = None
        self._items: list[_UnifiedUpdateItem] = []
        self._visible_items: list[_UnifiedUpdateItem] = []
        self._active_filter: str = "both"  # "both" | "mod" | "resource_pack"
        self._last_mod_batch: Optional[tuple[str, list[str]]] = None
        self._last_pack_batch: Optional[tuple[list[tuple[str, str]], list[str]]] = None
        self._updating_table: bool = False
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*PAGE_MARGINS)
        root.setSpacing(PAGE_SPACING)

        # Filter button with dropdown menu: Both / Mods Only / Resource Packs Only
        self.btn_filter = QPushButton("Filter: Both  ▾")
        self.btn_filter.setCursor(Qt.PointingHandCursor)
        self._filter_menu = QMenu(self)
        self._filter_menu.setStyleSheet(
            "QMenu { background-color: #161824; color: #e8ecf8; border: 1px solid #2b3048; "
            "border-radius: 8px; padding: 4px; }"
            "QMenu::item { padding: 7px 16px; border-radius: 6px; }"
            "QMenu::item:selected { background-color: #28264a; color: #ffffff; }"
        )
        self._filter_group = QActionGroup(self)
        self._filter_group.setExclusive(True)
        self._filter_actions: dict[str, QAction] = {}
        for key, label in (
            ("both", "Show Both (Mods & Resource Packs)"),
            ("mod", "Show Mods Only"),
            ("resource_pack", "Show Resource Packs Only"),
        ):
            act = QAction(label, self)
            act.setCheckable(True)
            act.setChecked(key == "both")
            act.triggered.connect(lambda _checked=False, k=key: self.set_filter(k))
            self._filter_group.addAction(act)
            self._filter_menu.addAction(act)
            self._filter_actions[key] = act
        self.btn_filter.setMenu(self._filter_menu)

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
                "Updates",
                right_widgets=[
                    self.btn_filter,
                    self.btn_check,
                    self.btn_update_selected,
                    self.btn_rollback,
                ],
            )
        )

        # Summary KPI row
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(CARD_GAP)
        self.card_checked = MetricCard(
            "Items Checked", "—", subtitle="Mods & resource packs", icon_name="search", tone="neutral"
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

        summary_row = QHBoxLayout()
        summary_row.setSpacing(10)
        self.summary_label = QLabel(
            "Click 'Check for Updates' to match your installed mods and resource packs against Modrinth via SHA-512."
        )
        self.summary_label.setObjectName("MutedLabel")
        summary_row.addWidget(self.summary_label, 1)

        self.btn_manual_cf = QPushButton("Manual Update on CurseForge ↗")
        self.btn_manual_cf.setObjectName("LinkButton")
        self.btn_manual_cf.setCursor(Qt.PointingHandCursor)
        self.btn_manual_cf.setVisible(False)
        self.btn_manual_cf.clicked.connect(lambda: self._open_manual_curseforge_popup())
        summary_row.addWidget(self.btn_manual_cf, 0, Qt.AlignVCenter)
        root.addLayout(summary_row)

        self.table = QTableWidget(0, 7)
        self.table.setHorizontalHeaderLabels(
            ["", "Name", "Type", "Current", "Available", "Status", "Notes"]
        )
        style_modern_table(self.table)
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(5, QHeaderView.ResizeToContents)
        self.table.horizontalHeader().setSectionResizeMode(6, QHeaderView.Stretch)
        self.table.itemChanged.connect(self._on_table_item_changed)
        root.addWidget(self.table, 1)

    def set_filter(self, filter_mode: str) -> None:
        """Switch visible items between 'both', 'mod', and 'resource_pack'."""
        if filter_mode not in self.FILTER_LABELS:
            filter_mode = "both"
        self._active_filter = filter_mode
        self.btn_filter.setText(f"Filter: {self.FILTER_LABELS[filter_mode]}  ▾")
        if filter_mode in self._filter_actions:
            self._filter_actions[filter_mode].setChecked(True)
        self._render_filtered_table()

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
            self._items = []
            self._visible_items = []
            self.table.setRowCount(0)
            self._last_mod_batch = None
            self._last_pack_batch = None
            self.btn_update_selected.setEnabled(False)
            self.btn_update_selected.setText("  Update Selected")
            self.btn_rollback.setEnabled(False)
            self.btn_manual_cf.setVisible(False)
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

        def _check_all(progress_callback=None) -> tuple[list[ModUpdateCandidate], list[ResourcePackUpdateCandidate]]:
            mod_cands = self.context.update_manager.check_updates(
                inst, progress_callback=progress_callback
            )
            pack_cands = self.context.resource_pack_manager.check_updates(
                inst, progress_callback=progress_callback
            )
            return mod_cands, pack_cands

        def _done(payload: tuple[list[ModUpdateCandidate], list[ResourcePackUpdateCandidate]]) -> None:
            mod_cands, pack_cands = payload
            unified: list[_UnifiedUpdateItem] = []
            for mc in mod_cands:
                unified.append(
                    _UnifiedUpdateItem(
                        kind="mod",
                        name=mc.mod.name,
                        current_version=mc.current_version,
                        available_version=mc.available_version,
                        status=mc.status,
                        notes=mc.notes,
                        checked=(mc.status == "update_available"),
                        mod_candidate=mc,
                    )
                )
            for pc in pack_cands:
                unified.append(
                    _UnifiedUpdateItem(
                        kind="resource_pack",
                        name=pc.pack.name,
                        current_version=pc.current_version or "—",
                        available_version=pc.available_version,
                        status=pc.status,
                        notes=pc.notes,
                        checked=(pc.status == "update_available"),
                        pack_candidate=pc,
                    )
                )
            self._items = unified

            total_avail = sum(1 for item in unified if item.status == "update_available")
            if self.on_updates_checked is not None:
                self.on_updates_checked(total_avail)

            self._render_filtered_table()

        self.run_background(
            f"Checking mod & resource pack updates for {inst.name}",
            _check_all,
            pass_progress=True,
            on_result=_done,
        )

    def _on_table_item_changed(self, item: QTableWidgetItem) -> None:
        if self._updating_table or item.column() != 0:
            return
        row = item.row()
        if 0 <= row < len(self._visible_items):
            entry = self._visible_items[row]
            if entry.status == "update_available":
                entry.checked = item.checkState() == Qt.Checked
                self._refresh_update_button()

    def _manual_curseforge_items(self) -> list[_UnifiedUpdateItem]:
        """Return visible items not matched or incompatible on Modrinth for manual CurseForge lookup."""
        return [
            entry
            for entry in self._visible_items
            if entry.status in ("unmatched", "incompatible")
        ]

    def _open_manual_curseforge_popup(self, updated_summary: str = "") -> None:
        manual_items = self._manual_curseforge_items()
        if not manual_items:
            return
        dlg = ManualCurseForgeUpdateDialog(
            manual_items,
            updated_summary=updated_summary,
            instance=self._instance,
            parent=self,
        )
        dlg.exec()

    def _refresh_update_button(self) -> None:
        checked_count = sum(
            1 for item in self._visible_items if item.status == "update_available" and item.checked
        )
        self.btn_update_selected.setEnabled(checked_count > 0)
        self.btn_update_selected.setText(
            f"  Update Selected ({checked_count})" if checked_count > 0 else "  Update Selected"
        )
        manual_count = len(self._manual_curseforge_items())
        self.btn_manual_cf.setVisible(manual_count > 0)
        if manual_count > 0:
            self.btn_manual_cf.setText(f"Manual Update on CurseForge ({manual_count}) ↗")

    def _render_filtered_table(self) -> None:
        if self._active_filter == "both":
            visible = list(self._items)
        else:
            visible = [item for item in self._items if item.kind == self._active_filter]
        self._visible_items = visible

        if self._items:
            avail_count = sum(1 for c in visible if c.status == "update_available")
            uptodate_count = sum(1 for c in visible if c.status == "up_to_date")
            skipped_count = len(visible) - avail_count - uptodate_count
            self.card_checked.set_value(str(len(visible)))
            self.card_avail.set_value(str(avail_count))
            self.card_uptodate.set_value(str(uptodate_count))
            self.card_skipped.set_value(str(skipped_count))

            mod_total = sum(1 for i in self._items if i.kind == "mod")
            pack_total = sum(1 for i in self._items if i.kind == "resource_pack")
            inst_mc = self._instance.mc_version if self._instance else "?"
            inst_loader = self._instance.loader.value if self._instance else "?"
            self.summary_label.setText(
                f"Checked {mod_total} mod(s) & {pack_total} resource pack(s) for MC {inst_mc or '?'} ({inst_loader}) · "
                f"Showing {self.FILTER_LABELS[self._active_filter]}: {avail_count} compatible update(s) ready."
            )

        status_map = {
            "update_available": ("Update Ready", "lavender"),
            "up_to_date": ("Up to Date", "healthy"),
            "incompatible": ("Incompatible", "warn"),
            "unmatched": ("Unmatched", "neutral"),
            "error": ("Error", "error"),
        }

        self._updating_table = True
        try:
            self.table.clearContents()
            self.table.setRowCount(len(visible))
            for row, entry in enumerate(visible):
                chk = QTableWidgetItem()
                if entry.status == "update_available":
                    chk.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
                    chk.setCheckState(Qt.Checked if entry.checked else Qt.Unchecked)
                else:
                    chk.setFlags(Qt.ItemIsEnabled)
                    chk.setCheckState(Qt.Unchecked)
                self.table.setItem(row, 0, chk)

                name_it = QTableWidgetItem(entry.name)
                name_it.setForeground(QColor("#f3f5fc"))
                self.table.setItem(row, 1, name_it)

                if entry.kind == "mod":
                    set_table_pill(self.table, row, 2, "Mod", "lavender")
                else:
                    set_table_pill(self.table, row, 2, "Resource Pack", "healthy")

                cur_it = QTableWidgetItem(entry.current_version)
                cur_it.setForeground(QColor("#9aa2b8"))
                self.table.setItem(row, 3, cur_it)

                avail_it = QTableWidgetItem(entry.available_version or "—")
                avail_it.setForeground(
                    QColor("#c9c4ff") if entry.status == "update_available" else QColor("#7e869e")
                )
                self.table.setItem(row, 4, avail_it)

                st_label, st_kind = status_map.get(entry.status, (entry.status, "neutral"))
                set_table_pill(self.table, row, 5, st_label, st_kind)

                note_it = QTableWidgetItem(entry.notes)
                note_it.setForeground(QColor("#969db2"))
                self.table.setItem(row, 6, note_it)
        finally:
            self._updating_table = False

        self._refresh_update_button()

    def _selected_updatable(self) -> list[_UnifiedUpdateItem]:
        return [
            entry
            for entry in self._visible_items
            if entry.status == "update_available" and entry.checked
        ]

    def _update_selected(self) -> None:
        if not self._instance:
            return
        selected = self._selected_updatable()
        if not selected:
            QMessageBox.information(self, "None Selected", "Check at least one updatable item first.")
            return

        dlg = UpdatePreviewDialog(selected, parent=self)
        if dlg.exec() != QDialog.Accepted:
            return

        running = detect_running_minecraft()
        if running:
            reply = QMessageBox.warning(
                self,
                "Minecraft Is Running",
                f"Minecraft appears to be running ({running[0]}).\n\nProceed with updating anyway?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        inst = self._instance
        sel_mods = [i.mod_candidate for i in selected if i.kind == "mod" and i.mod_candidate is not None]
        sel_packs = [
            i.pack_candidate
            for i in selected
            if i.kind == "resource_pack" and i.pack_candidate is not None
        ]

        def _apply_all(progress_callback=None):
            mod_res = None
            pack_res = None
            if sel_mods:
                mod_res = self.context.update_manager.apply_updates(
                    inst, sel_mods, progress_callback=progress_callback
                )
            if sel_packs:
                pack_res = self.context.resource_pack_manager.apply_updates(
                    inst, sel_packs, progress_callback=progress_callback
                )
            return mod_res, pack_res

        def _done(result) -> None:
            mod_res, pack_res = result
            self._last_mod_batch = (mod_res[0], mod_res[1]) if mod_res else None
            self._last_pack_batch = (pack_res[1], pack_res[2]) if pack_res else None
            self.btn_rollback.setEnabled(bool(self._last_mod_batch or self._last_pack_batch))

            parts: list[str] = []
            if mod_res:
                parts.append(f"{mod_res[2]} mod(s)")
            if pack_res:
                parts.append(f"{len(pack_res[2])} resource pack(s)")
            summary_msg = f"Updated {' and '.join(parts)} from Modrinth. Backups were created automatically."

            manual_items = self._manual_curseforge_items()
            if manual_items:
                self._open_manual_curseforge_popup(updated_summary=summary_msg)
            else:
                QMessageBox.information(self, "Updates Installed", summary_msg)

            self.on_scan_requested()
            if self.on_packs_updated:
                self.on_packs_updated()
            self.trigger_update_check()

        self.run_background(
            f"Updating {len(selected)} item(s)",
            _apply_all,
            pass_progress=True,
            on_result=_done,
        )

    def _rollback_last(self) -> None:
        if not self._instance or (not self._last_mod_batch and not self._last_pack_batch):
            return
        reply = QMessageBox.question(
            self,
            "Rollback Updates",
            "Restore the previous versions from your last update batch?",
        )
        if reply != QMessageBox.Yes:
            return
        try:
            restored_total = 0
            if self._last_mod_batch:
                batch_id, created_files = self._last_mod_batch
                restored_mods = self.context.update_manager.rollback_update_batch(
                    self._instance, batch_id, created_files=created_files
                )
                restored_total += len(restored_mods)
            if self._last_pack_batch:
                backed_up_pairs, created_files = self._last_pack_batch
                restored_total += self.context.resource_pack_manager.rollback_update_batch(
                    self._instance, backed_up_pairs, created_files
                )
            self._last_mod_batch = None
            self._last_pack_batch = None
            self.btn_rollback.setEnabled(False)
            QMessageBox.information(
                self, "Rolled Back", f"Restored {restored_total} previous file(s)."
            )
            self.on_scan_requested()
            if self.on_packs_updated:
                self.on_packs_updated()
            self.trigger_update_check()
        except Exception as exc:
            QMessageBox.critical(self, "Rollback Failed", str(exc))
