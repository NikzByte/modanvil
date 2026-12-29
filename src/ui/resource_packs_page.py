"""Resource Manager page: Installed Packs manager and Modrinth Resource Pack browser matching Mod Manager."""

from __future__ import annotations

import html
import os
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QSize, Qt, QThreadPool
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from core.backup_manager import detect_running_minecraft
from core.resource_pack_manager import ResourcePackInfo
from database.models import MinecraftInstance, RepoProject, RepoVersion, ScanResult
from ui.dialogs import ModAnvilMessageBox as QMessageBox
from ui.icons import make_icon, render_svg_pixmap
from ui.mod_manager_page import (
    _FlowLayout,
    _ModGalleryBanner,
    _RoundedModIcon,
    _ScrollFriendlyTable,
    _fmt_downloads,
    _make_rounded_table_icon,
)
from ui.widgets import (
    CARD_GAP,
    PAGE_MARGINS,
    PAGE_SPACING,
    TAB_MARGINS,
    TAB_SPACING,
    TABLE_ROW_HEIGHT,
    MetricCard,
    build_page_header,
    set_table_pill,
    style_modern_table,
)
from ui.workers import FunctionWorker


def _fmt_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.1f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.0f} KB"
    return f"{num_bytes} B"


class ResourcePacksPage(QWidget):
    """Resource Manager mirroring Mod Manager: Installed Packs + instant Browse Modrinth."""

    def __init__(
        self,
        context: AppContext,
        run_background: Callable[..., Any],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.run_background = run_background
        self._instance: Optional[MinecraftInstance] = None
        self._packs: list[ResourcePackInfo] = []
        self._filtered_packs: list[ResourcePackInfo] = []

        self._image_workers: list[FunctionWorker] = []
        self._pixmap_cache: dict[str, QPixmap] = {}
        self._table_icon_cache: dict[str, QIcon] = {}
        self._installed_project_cache: dict[str, Optional[RepoProject]] = {}
        self._installed_icon_cache: dict[str, QIcon] = {}
        self._fallback_table_icon: QIcon = _make_rounded_table_icon(None, size=26)
        self._selected_installed_key: str = ""
        self._inst_prefetch_seq: int = 0

        # Modrinth browser state
        self._mr_results: list[RepoProject] = []
        self._mr_selected: Optional[RepoProject] = None
        self._mr_versions: list[RepoVersion] = []
        self._mr_loaded_mc: Optional[str] = None
        self._mr_loading_mc: Optional[str] = None
        self._mr_search_seq: int = 0
        self._mr_ver_seq: int = 0
        self._mr_silent_select: bool = False

        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*PAGE_MARGINS)
        root.setSpacing(PAGE_SPACING)

        self.btn_install_local = QPushButton("  Install Local ZIP")
        self.btn_install_local.setObjectName("PrimaryButton")
        self.btn_install_local.setIcon(make_icon("plus", size=15, color="#11121a"))
        self.btn_install_local.setCursor(Qt.PointingHandCursor)
        self.btn_install_local.clicked.connect(self._install_local_zip)

        self.btn_open_folder = QPushButton("  Open Folder")
        self.btn_open_folder.setIcon(make_icon("folder", size=15, color="#cfd5e6"))
        self.btn_open_folder.setCursor(Qt.PointingHandCursor)
        self.btn_open_folder.clicked.connect(self._open_resourcepacks_folder)

        self.btn_rescan = QPushButton("  Rescan")
        self.btn_rescan.setIcon(make_icon("updates", size=15, color="#cfd5e6"))
        self.btn_rescan.setCursor(Qt.PointingHandCursor)
        self.btn_rescan.clicked.connect(self.rescan_packs)

        root.addLayout(
            build_page_header(
                "palette",
                "Resource Manager",
                right_widgets=[self.btn_install_local, self.btn_open_folder, self.btn_rescan],
            )
        )

        # KPI strip (exact parity with Mod Manager)
        kpi_row = QHBoxLayout()
        kpi_row.setSpacing(CARD_GAP)
        self.card_total = MetricCard(
            "Installed Packs", "0", subtitle="In resourcepacks folder", icon_name="palette", tone="lavender"
        )
        self.card_enabled = MetricCard(
            "Enabled", "0", subtitle="Available on launch", value_color="#4ade80", icon_name="check_circle", tone="healthy"
        )
        self.card_disabled = MetricCard(
            "Disabled", "0", subtitle="Paused safely", value_color="#9aa2b8", icon_name="pause", tone="neutral"
        )
        self.card_size = MetricCard(
            "Total Size", "0 KB", subtitle="Disk footprint", value_color="#c5c0ff", icon_name="folder", tone="lavender"
        )
        for c in (self.card_total, self.card_enabled, self.card_disabled, self.card_size):
            kpi_row.addWidget(c, 1)
        root.addLayout(kpi_row)

        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)

        self._build_installed_tab()
        self._build_modrinth_tab()

    # ==================== TAB 1: INSTALLED PACKS ====================

    def _build_installed_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(*TAB_MARGINS)
        lay.setSpacing(TAB_SPACING)

        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.filter_input = QLineEdit()
        self.filter_input.setPlaceholderText("Filter installed resource packs by name or filename...")
        self.filter_input.textChanged.connect(self._apply_installed_filters)
        filter_row.addWidget(self.filter_input, 3)

        self.status_filter = QComboBox()
        self.status_filter.addItems(["All Status", "Enabled", "Disabled", "Corrupted"])
        self.status_filter.currentIndexChanged.connect(self._apply_installed_filters)
        filter_row.addWidget(self.status_filter, 1)
        lay.addLayout(filter_row)

        splitter = QSplitter(Qt.Horizontal)

        self.packs_table = QTableWidget(0, 4)
        self.packs_table.setHorizontalHeaderLabels(["Resource Pack", "Format", "Status", "Size"])
        style_modern_table(self.packs_table)
        self.packs_table.setIconSize(QSize(26, 26))
        self.packs_table.setSelectionMode(QTableWidget.SingleSelection)
        self.packs_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.packs_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.packs_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.packs_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.packs_table.itemSelectionChanged.connect(self._on_installed_pack_selected)
        splitter.addWidget(self.packs_table)

        # Scrollable Right Inspector Card (matching Installed Mods with gallery banner + clean layout)
        inspector = QFrame()
        inspector.setObjectName("RpInspectorCard")
        inspector.setStyleSheet(
            "QFrame#RpInspectorCard { background-color: #151722; border: 1px solid #24283a; border-radius: 14px; }"
        )
        insp_outer = QVBoxLayout(inspector)
        insp_outer.setContentsMargins(12, 12, 12, 12)
        insp_outer.setSpacing(10)

        self.inst_scroll = QScrollArea()
        self.inst_scroll.setObjectName("RpInstScroll")
        self.inst_scroll.setWidgetResizable(True)
        self.inst_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.inst_scroll.setFrameShape(QFrame.NoFrame)
        self.inst_scroll.setStyleSheet("QScrollArea#RpInstScroll { background: transparent; border: none; }")
        body = QWidget()
        body.setStyleSheet("background: transparent;")
        blay = QVBoxLayout(body)
        blay.setContentsMargins(4, 2, 6, 4)
        blay.setSpacing(12)

        self.inst_gallery_banner = _ModGalleryBanner()
        self.inst_gallery_banner.image_index_changed.connect(self._on_inst_gallery_changed)
        blay.addWidget(self.inst_gallery_banner)

        self.inst_empty_lbl = QLabel(
            "Select an installed resource pack to inspect its details, preview screenshots, or toggle it."
        )
        self.inst_empty_lbl.setWordWrap(True)
        self.inst_empty_lbl.setStyleSheet("font-size: 12.5px; color: #8c93a8;")
        blay.addWidget(self.inst_empty_lbl)

        self.inst_header_box = QWidget()
        self.inst_header_box.setAttribute(Qt.WA_TranslucentBackground, True)
        hdr_row = QHBoxLayout(self.inst_header_box)
        hdr_row.setContentsMargins(0, 0, 0, 0)
        hdr_row.setSpacing(12)

        self.inst_icon = _RoundedModIcon(size=48)
        hdr_row.addWidget(self.inst_icon, 0, Qt.AlignTop)

        title_col = QVBoxLayout()
        title_col.setContentsMargins(0, 1, 0, 0)
        title_col.setSpacing(5)
        self.inst_title_lbl = QLabel()
        self.inst_title_lbl.setWordWrap(True)
        self.inst_title_lbl.setStyleSheet("font-size: 15.5px; font-weight: 700; color: #f4f6fc;")
        title_col.addWidget(self.inst_title_lbl)

        pills_row = QHBoxLayout()
        pills_row.setContentsMargins(0, 0, 0, 0)
        pills_row.setSpacing(6)
        self.inst_fmt_pill = QLabel("")
        self.inst_fmt_pill.setStyleSheet(
            "background-color: #211f3d; border: 1px solid #393469; color: #d6d2ff; "
            "border-radius: 7px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
        )
        self.inst_status_pill = QLabel("")
        self.inst_status_pill.setObjectName("HealthyPill")
        pills_row.addWidget(self.inst_fmt_pill)
        pills_row.addWidget(self.inst_status_pill)
        pills_row.addStretch(1)
        title_col.addLayout(pills_row)
        hdr_row.addLayout(title_col, 1)
        self.inst_header_box.setVisible(False)
        blay.addWidget(self.inst_header_box)

        self.inst_desc_lbl = QLabel()
        self.inst_desc_lbl.setWordWrap(True)
        self.inst_desc_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.inst_desc_lbl.setStyleSheet("font-size: 12.5px; color: #cfd5e8; line-height: 1.4;")
        self.inst_desc_lbl.setVisible(False)
        blay.addWidget(self.inst_desc_lbl)

        self.inst_meta_card = QFrame()
        self.inst_meta_card.setObjectName("RpMetaGrid")
        self.inst_meta_card.setStyleSheet(
            "QFrame#RpMetaGrid { background-color: #10121b; border: 1px solid #202436; border-radius: 10px; }"
        )
        mg = QGridLayout(self.inst_meta_card)
        mg.setContentsMargins(12, 10, 12, 10)
        mg.setHorizontalSpacing(12)
        mg.setVerticalSpacing(6)

        self._meta_vals: dict[str, QLabel] = {}
        for row_i, (k, lbl_txt) in enumerate(
            [
                ("filename", "Filename"),
                ("type", "Type"),
                ("size", "Size"),
                ("source", "Source"),
            ]
        ):
            kl = QLabel(lbl_txt)
            kl.setStyleSheet("font-size: 11.5px; color: #7e869e; font-weight: 600;")
            vl = QLabel("—")
            vl.setWordWrap(True)
            vl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            vl.setStyleSheet("font-size: 12px; color: #dce1f2;")
            mg.addWidget(kl, row_i, 0, Qt.AlignTop)
            mg.addWidget(vl, row_i, 1, Qt.AlignTop)
            self._meta_vals[k] = vl
        mg.setColumnStretch(1, 1)
        self.inst_meta_card.setVisible(False)
        blay.addWidget(self.inst_meta_card)
        blay.addStretch(1)

        self.inst_scroll.setWidget(body)
        insp_outer.addWidget(self.inst_scroll, 1)

        act_row = QHBoxLayout()
        act_row.setSpacing(8)
        self.btn_toggle_pack = QPushButton("Enable / Disable")
        self.btn_toggle_pack.setObjectName("PrimaryButton")
        self.btn_toggle_pack.setFixedHeight(36)
        self.btn_toggle_pack.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_pack.setEnabled(False)
        self.btn_toggle_pack.clicked.connect(self._toggle_selected_pack)
        act_row.addWidget(self.btn_toggle_pack, 1)

        self.btn_remove_pack = QPushButton("  Remove")
        self.btn_remove_pack.setIcon(make_icon("trash", size=14, color="#f28b9c"))
        self.btn_remove_pack.setFixedHeight(36)
        self.btn_remove_pack.setCursor(Qt.PointingHandCursor)
        self.btn_remove_pack.setEnabled(False)
        self.btn_remove_pack.clicked.connect(self._remove_selected_pack)
        act_row.addWidget(self.btn_remove_pack)
        insp_outer.addLayout(act_row)

        splitter.addWidget(inspector)
        splitter.setSizes([560, 440])
        lay.addWidget(splitter, 1)

        self.tabs.addTab(tab, "Installed Packs")

    # ==================== TAB 2: BROWSE MODRINTH ====================

    def _build_modrinth_tab(self) -> None:
        tab = QWidget()
        lay = QVBoxLayout(tab)
        lay.setContentsMargins(*TAB_MARGINS)
        lay.setSpacing(TAB_SPACING)

        search_row = QHBoxLayout()
        search_row.setSpacing(10)
        self.mr_query_input = QLineEdit()
        self.mr_query_input.setPlaceholderText(
            "Search Modrinth resource packs (e.g. Faithful, Fresh Animations, Stay True)..."
        )
        self.mr_query_input.returnPressed.connect(lambda: self._search_mr(silent=False))
        search_row.addWidget(self.mr_query_input, 3)

        self.mr_mc_input = QLineEdit()
        self.mr_mc_input.setPlaceholderText("MC Version (e.g. 1.21.4)")
        search_row.addWidget(self.mr_mc_input, 1)

        self.btn_mr_search = QPushButton("  Search")
        self.btn_mr_search.setObjectName("PrimaryButton")
        self.btn_mr_search.setIcon(make_icon("search", size=15, color="#11121a"))
        self.btn_mr_search.setCursor(Qt.PointingHandCursor)
        self.btn_mr_search.clicked.connect(lambda: self._search_mr(silent=False))
        search_row.addWidget(self.btn_mr_search)
        lay.addLayout(search_row)

        splitter = QSplitter(Qt.Horizontal)

        self.mr_table = QTableWidget(0, 4)
        self.mr_table.setHorizontalHeaderLabels(["Resource Pack", "Author", "Downloads", "Summary"])
        style_modern_table(self.mr_table)
        self.mr_table.setIconSize(QSize(26, 26))
        self.mr_table.setSelectionMode(QTableWidget.SingleSelection)
        self.mr_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.mr_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.mr_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.mr_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.mr_table.itemSelectionChanged.connect(self._on_mr_selected)
        splitter.addWidget(self.mr_table)

        right_card = QFrame()
        right_card.setObjectName("RpBrowserInspector")
        right_card.setStyleSheet(
            "QFrame#RpBrowserInspector { background-color: #151722; border: 1px solid #24283a; border-radius: 14px; }"
        )
        rlay = QVBoxLayout(right_card)
        rlay.setContentsMargins(12, 12, 12, 12)
        rlay.setSpacing(10)

        self.mr_scroll = QScrollArea()
        self.mr_scroll.setObjectName("RpBrowserScroll")
        self.mr_scroll.setWidgetResizable(True)
        self.mr_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.mr_scroll.setFrameShape(QFrame.NoFrame)
        self.mr_scroll.setStyleSheet("QScrollArea#RpBrowserScroll { background: transparent; border: none; }")
        body = QWidget()
        body.setStyleSheet("background: transparent;")
        blay = QVBoxLayout(body)
        blay.setContentsMargins(4, 2, 6, 4)
        blay.setSpacing(12)

        self.mr_gallery = _ModGalleryBanner()
        self.mr_gallery.image_index_changed.connect(self._on_mr_gallery_changed)
        blay.addWidget(self.mr_gallery)

        self.mr_empty_lbl = QLabel(
            "Select a resource pack to preview screenshots and compatible Minecraft releases."
        )
        self.mr_empty_lbl.setWordWrap(True)
        self.mr_empty_lbl.setStyleSheet("font-size: 12.5px; color: #8c93a8; padding: 2px 0;")
        blay.addWidget(self.mr_empty_lbl)

        self.mr_header_box = QWidget()
        self.mr_header_box.setAttribute(Qt.WA_TranslucentBackground, True)
        hrow = QHBoxLayout(self.mr_header_box)
        hrow.setContentsMargins(0, 0, 0, 0)
        hrow.setSpacing(12)

        self.mr_icon_lbl = _RoundedModIcon(size=48)
        hrow.addWidget(self.mr_icon_lbl, 0, Qt.AlignTop)

        tcol = QVBoxLayout()
        tcol.setContentsMargins(0, 1, 0, 0)
        tcol.setSpacing(5)
        self.mr_title_lbl = QLabel()
        self.mr_title_lbl.setWordWrap(True)
        self.mr_title_lbl.setStyleSheet("font-size: 15.5px; font-weight: 700; color: #f4f6fc;")
        tcol.addWidget(self.mr_title_lbl)

        mrow = QHBoxLayout()
        mrow.setContentsMargins(0, 0, 0, 0)
        mrow.setSpacing(8)
        self.mr_author_lbl = QLabel()
        self.mr_author_lbl.setTextFormat(Qt.RichText)
        self.mr_author_lbl.setStyleSheet("font-size: 12px; color: #949bb2;")
        mrow.addWidget(self.mr_author_lbl)

        dl_pill = QFrame()
        dl_pill.setStyleSheet(
            "background-color: #211f3d; border: 1px solid #393469; border-radius: 8px;"
        )
        dlay = QHBoxLayout(dl_pill)
        dlay.setContentsMargins(7, 2, 8, 2)
        dlay.setSpacing(4)
        dic = QLabel()
        dic.setPixmap(render_svg_pixmap("arrow_down", size=11, color="#cfcaff"))
        dic.setStyleSheet("background: transparent; border: none;")
        self.mr_dl_val = QLabel("0")
        self.mr_dl_val.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #dcd8ff; background: transparent; border: none;"
        )
        dlay.addWidget(dic)
        dlay.addWidget(self.mr_dl_val)
        mrow.addWidget(dl_pill)
        mrow.addStretch(1)
        tcol.addLayout(mrow)
        hrow.addLayout(tcol, 1)
        self.mr_header_box.setVisible(False)
        blay.addWidget(self.mr_header_box)

        self.mr_tags_host = QWidget()
        self.mr_tags_host.setAttribute(Qt.WA_TranslucentBackground, True)
        self.mr_tags_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._mr_tags_flow = _FlowLayout(self.mr_tags_host, h_spacing=6, v_spacing=6)
        self.mr_tags_host.setVisible(False)
        blay.addWidget(self.mr_tags_host)

        self.mr_desc_lbl = QLabel()
        self.mr_desc_lbl.setWordWrap(True)
        self.mr_desc_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.mr_desc_lbl.setStyleSheet("font-size: 12.6px; color: #cfd5e8;")
        self.mr_desc_lbl.setVisible(False)
        blay.addWidget(self.mr_desc_lbl)

        vhdr = QLabel("Compatible Releases")
        vhdr.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #e2e6f2;")
        blay.addWidget(vhdr)

        self.mr_versions_table = _ScrollFriendlyTable(0, 3)
        self.mr_versions_table.setHorizontalHeaderLabels(["Version", "Channel", "MC Versions"])
        style_modern_table(self.mr_versions_table)
        self.mr_versions_table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.mr_versions_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.mr_versions_table.setFixedHeight(124)
        self.mr_versions_table.setSelectionMode(QTableWidget.SingleSelection)
        self.mr_versions_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.mr_versions_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.mr_versions_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        blay.addWidget(self.mr_versions_table)
        blay.addStretch(1)

        self.mr_scroll.setWidget(body)
        rlay.addWidget(self.mr_scroll, 1)

        self.btn_mr_install = QPushButton("  Install Selected Version")
        self.btn_mr_install.setObjectName("PrimaryButton")
        self.btn_mr_install.setIcon(make_icon("download", size=15, color="#11121a"))
        self.btn_mr_install.setFixedHeight(38)
        self.btn_mr_install.setCursor(Qt.PointingHandCursor)
        self.btn_mr_install.clicked.connect(self._install_selected_mr_pack)
        rlay.addWidget(self.btn_mr_install)

        splitter.addWidget(right_card)
        splitter.setSizes([540, 460])
        lay.addWidget(splitter, 1)

        self.tabs.addTab(tab, "Browse Modrinth")

    # ==================== REFRESH & LOCAL ACTIONS ====================

    def refresh(
        self,
        instance: Optional[MinecraftInstance],
        scan_result: Optional[ScanResult] = None,
    ) -> None:
        changed = (self._instance.id if self._instance else None) != (
            instance.id if instance else None
        )
        self._instance = instance
        if instance and instance.mc_version and (changed or not self.mr_mc_input.text().strip()):
            self.mr_mc_input.setText(instance.mc_version)
        self.rescan_packs()

    def rescan_packs(self) -> None:
        if self._instance is None:
            self._packs = []
            self._apply_installed_filters()
            self._update_kpis()
            return
        self._packs = self.context.resource_pack_manager.scan_resource_packs(self._instance)
        self._apply_installed_filters()
        self._update_kpis()
        self._prefetch_installed_pack_media()

    def _update_kpis(self) -> None:
        total = len(self._packs)
        enabled = sum(1 for p in self._packs if p.enabled and not p.is_corrupted)
        disabled = sum(1 for p in self._packs if not p.enabled)
        total_bytes = sum(p.file_size for p in self._packs)
        self.card_total.set_value(str(total))
        self.card_enabled.set_value(str(enabled))
        self.card_disabled.set_value(str(disabled))
        self.card_size.set_value(_fmt_size(total_bytes))

    def _pack_cache_key(self, pack: ResourcePackInfo) -> str:
        return pack.sha512 or pack.file_path

    def _prefetch_installed_pack_media(self) -> None:
        """Silently match installed ZIP packs against Modrinth to enrich icons & gallery previews."""
        self._inst_prefetch_seq += 1
        seq = self._inst_prefetch_seq
        uncached = [
            p
            for p in self._packs
            if not p.is_directory
            and not p.is_corrupted
            and p.sha512
            and self._pack_cache_key(p) not in self._installed_project_cache
        ]
        if not uncached:
            return

        def _lookup() -> dict[str, RepoProject]:
            repo = self.context.mod_repository
            hash_map = {p.sha512: self._pack_cache_key(p) for p in uncached}
            resolved_pids: dict[str, str] = {}
            for p in uncached:
                if p.project_id:
                    resolved_pids[self._pack_cache_key(p)] = p.project_id
            missing_hashes = [h for h, ck in hash_map.items() if ck not in resolved_pids]
            if missing_hashes:
                try:
                    ver_map = repo.get_versions_by_hashes(missing_hashes, algorithm="sha512")
                    for sha, ver in ver_map.items():
                        if ver and ver.project_id and sha in hash_map:
                            resolved_pids[hash_map[sha]] = ver.project_id
                except Exception:
                    pass
            if not resolved_pids:
                return {}
            try:
                proj_by_id = repo.get_projects(list(set(resolved_pids.values())))
            except Exception:
                return {}
            return {
                ck: proj_by_id[pid]
                for ck, pid in resolved_pids.items()
                if pid in proj_by_id
            }

        w = FunctionWorker(_lookup)
        self._image_workers.append(w)

        def _on_found(found: dict[str, RepoProject]) -> None:
            if seq != self._inst_prefetch_seq:
                return
            for ck, proj in found.items():
                self._installed_project_cache[ck] = proj
                if self._selected_installed_key == ck:
                    self._apply_installed_gallery(ck, proj)
                if proj.icon_url and ck not in self._installed_icon_cache:
                    self._fetch_image_async(
                        proj.icon_url,
                        lambda pm, key=ck: self._set_installed_fallback_icon(key, pm),
                    )

        w.signals.result.connect(_on_found)
        w.signals.finished.connect(lambda: self._image_workers.remove(w) if w in self._image_workers else None)
        QThreadPool.globalInstance().start(w)

    def _set_installed_fallback_icon(self, cache_key: str, pm: Optional[QPixmap]) -> None:
        if pm is None or pm.isNull():
            return
        ic = _make_rounded_table_icon(pm, size=26)
        self._installed_icon_cache[cache_key] = ic
        for row, pack in enumerate(self._filtered_packs):
            if self._pack_cache_key(pack) == cache_key and not pack.icon_bytes:
                it = self.packs_table.item(row, 0)
                if it is not None:
                    it.setIcon(ic)
                if self._selected_installed_key == cache_key:
                    self.inst_icon.set_icon_pixmap(pm)

    def _apply_installed_gallery(self, cache_key: str, proj: Optional[RepoProject]) -> None:
        urls = proj.gallery_urls if proj else []
        self.inst_gallery_banner.configure_urls(urls)
        if urls:
            self._load_active_inst_gallery(cache_key)

    def _load_active_inst_gallery(self, cache_key: str) -> None:
        url = self.inst_gallery_banner.current_url()
        if not url:
            return
        if url in self._pixmap_cache:
            self.inst_gallery_banner.set_pixmap(self._pixmap_cache[url])
            return
        self.inst_gallery_banner.set_loading()
        self._fetch_image_async(
            url,
            lambda pm: self.inst_gallery_banner.set_pixmap(pm)
            if (self._selected_installed_key == cache_key and self.inst_gallery_banner.current_url() == url)
            else None,
        )

    def _on_inst_gallery_changed(self, _idx: int) -> None:
        if self._selected_installed_key:
            self._load_active_inst_gallery(self._selected_installed_key)

    def _apply_installed_filters(self) -> None:
        q = self.filter_input.text().strip().lower()
        st = self.status_filter.currentText()
        filtered: list[ResourcePackInfo] = []
        for p in self._packs:
            if q and q not in p.name.lower() and q not in p.filename.lower():
                continue
            if st == "Enabled" and not (p.enabled and not p.is_corrupted):
                continue
            if st == "Disabled" and (p.enabled or p.is_corrupted):
                continue
            if st == "Corrupted" and not p.is_corrupted:
                continue
            filtered.append(p)
        self._filtered_packs = filtered

        self.packs_table.clearContents()
        self.packs_table.setRowCount(len(filtered))
        for row, pack in enumerate(filtered):
            ck = self._pack_cache_key(pack)
            item = QTableWidgetItem(pack.name)
            item.setForeground(QColor("#f3f5fc" if pack.enabled else "#8f96ad"))
            if pack.icon_bytes:
                pm = QPixmap()
                if pm.loadFromData(pack.icon_bytes) and not pm.isNull():
                    item.setIcon(_make_rounded_table_icon(pm, size=26))
                else:
                    item.setIcon(self._installed_icon_cache.get(ck, self._fallback_table_icon))
            else:
                item.setIcon(self._installed_icon_cache.get(ck, self._fallback_table_icon))
            self.packs_table.setItem(row, 0, item)

            fmt_lbl = pack.supported_mc_range or (f"Format {pack.pack_format}" if pack.pack_format else "Unknown")
            set_table_pill(self.packs_table, row, 1, fmt_lbl, "lavender" if pack.pack_format else "neutral")

            if pack.is_corrupted:
                set_table_pill(self.packs_table, row, 2, "Corrupted", "error")
            elif pack.enabled:
                set_table_pill(self.packs_table, row, 2, "Enabled", "healthy")
            else:
                set_table_pill(self.packs_table, row, 2, "Disabled", "neutral")

            sz_item = QTableWidgetItem(_fmt_size(pack.file_size))
            sz_item.setForeground(QColor("#9aa1b6"))
            self.packs_table.setItem(row, 3, sz_item)

        if filtered:
            self.packs_table.selectRow(0)
        else:
            self._clear_installed_inspector()

    def _clear_installed_inspector(self) -> None:
        self._selected_installed_key = ""
        self.inst_gallery_banner.configure_urls([])
        self.inst_empty_lbl.setVisible(True)
        self.inst_header_box.setVisible(False)
        self.inst_desc_lbl.setVisible(False)
        self.inst_meta_card.setVisible(False)
        self.btn_toggle_pack.setEnabled(False)
        self.btn_remove_pack.setEnabled(False)

    def _selected_installed_pack(self) -> Optional[ResourcePackInfo]:
        row = self.packs_table.currentRow()
        if 0 <= row < len(self._filtered_packs):
            return self._filtered_packs[row]
        return None

    def _on_installed_pack_selected(self) -> None:
        pack = self._selected_installed_pack()
        if pack is None:
            self._clear_installed_inspector()
            return

        ck = self._pack_cache_key(pack)
        self._selected_installed_key = ck
        self.inst_scroll.verticalScrollBar().setValue(0)
        self.inst_empty_lbl.setVisible(False)
        self.inst_header_box.setVisible(True)
        self.inst_desc_lbl.setVisible(True)
        self.inst_meta_card.setVisible(True)
        self.btn_toggle_pack.setEnabled(not pack.is_directory)
        self.btn_toggle_pack.setText("Disable Pack" if pack.enabled else "Enable Pack")
        self.btn_remove_pack.setEnabled(True)

        proj = self._installed_project_cache.get(ck)
        self._apply_installed_gallery(ck, proj)

        self.inst_icon.clear_icon()
        if pack.icon_bytes:
            pm = QPixmap()
            if pm.loadFromData(pack.icon_bytes) and not pm.isNull():
                self.inst_icon.set_icon_pixmap(pm)
        elif proj and proj.icon_url:
            self._fetch_image_async(
                proj.icon_url,
                lambda pm: self.inst_icon.set_icon_pixmap(pm) if self._selected_installed_key == ck else None,
            )

        self.inst_title_lbl.setText(proj.title if proj else pack.name)
        self.inst_fmt_pill.setText(pack.supported_mc_range or "Unknown Format")
        if pack.is_corrupted:
            self.inst_status_pill.setText("Corrupted")
            self.inst_status_pill.setObjectName("ErrorPill")
        elif pack.enabled:
            self.inst_status_pill.setText("Enabled")
            self.inst_status_pill.setObjectName("HealthyPill")
        else:
            self.inst_status_pill.setText("Disabled")
            self.inst_status_pill.setObjectName("WarnPill")
        self.inst_status_pill.style().unpolish(self.inst_status_pill)
        self.inst_status_pill.style().polish(self.inst_status_pill)

        desc = pack.description or (proj.description if proj else "") or (
            f"Warning: {pack.parse_error}" if pack.parse_error else "No description in pack.mcmeta."
        )
        self.inst_desc_lbl.setText(desc)
        self._meta_vals["filename"].setText(pack.filename)
        self._meta_vals["type"].setText("Folder Pack" if pack.is_directory else "ZIP Archive")
        self._meta_vals["size"].setText(_fmt_size(pack.file_size))
        self._meta_vals["source"].setText("Modrinth" if (proj or pack.source_repository == "modrinth") else "Local")

    def _confirm_if_running(self, action_desc: str) -> bool:
        running = detect_running_minecraft()
        if not running:
            return True
        reply = QMessageBox.warning(
            self,
            "Minecraft Is Running",
            f"Minecraft appears to be running ({running[0]}).\n\nProceed to {action_desc} anyway?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return reply == QMessageBox.Yes

    def _install_local_zip(self) -> None:
        if not self._instance:
            QMessageBox.information(self, "No Instance", "Select a Minecraft instance first.")
            return
        path_str, _ = QFileDialog.getOpenFileName(
            self, "Select Resource Pack ZIP", "", "Resource Packs (*.zip)"
        )
        if not path_str:
            return
        if not self._confirm_if_running("install a local resource pack"):
            return
        try:
            pack = self.context.resource_pack_manager.install_local_pack(self._instance, Path(path_str))
            self.rescan_packs()
            QMessageBox.information(self, "Resource Pack Installed", f"Installed '{pack.name}'.")
        except Exception as exc:
            QMessageBox.critical(self, "Install Failed", str(exc))

    def _open_resourcepacks_folder(self) -> None:
        if not self._instance:
            return
        folder = self.context.resource_pack_manager.get_resourcepacks_dir(self._instance)
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        else:
            QMessageBox.information(self, "Resource Packs Folder", str(folder))

    def _toggle_selected_pack(self) -> None:
        pack = self._selected_installed_pack()
        if not self._instance or not pack:
            return
        try:
            self.context.resource_pack_manager.toggle_pack(self._instance, pack)
            self.rescan_packs()
        except Exception as exc:
            QMessageBox.warning(self, "Toggle Failed", str(exc))

    def _remove_selected_pack(self) -> None:
        pack = self._selected_installed_pack()
        if not self._instance or not pack:
            return
        reply = QMessageBox.question(
            self,
            "Remove Resource Pack",
            f"Remove '{pack.name}'?\n\nA backup copy will be saved in ModAnvil's backup folder first.",
        )
        if reply != QMessageBox.Yes:
            return
        if not self._confirm_if_running(f"remove {pack.name}"):
            return
        try:
            self.context.resource_pack_manager.remove_pack(self._instance, pack)
            self.rescan_packs()
        except Exception as exc:
            QMessageBox.critical(self, "Remove Failed", str(exc))

    # ==================== BROWSE MODRINTH ====================

    def _on_tab_changed(self, idx: int) -> None:
        if idx == 1 and not self._mr_results and not self.mr_query_input.text().strip():
            self.preload_browse_catalog(self._instance)

    def preload_browse_catalog(
        self,
        instance: Optional[MinecraftInstance] = None,
        *,
        reset_mc: bool = False,
    ) -> None:
        """Silently preload popular compatible Modrinth resource packs so Browse Modrinth is instant."""
        if instance is not None:
            self._instance = instance
            if instance.mc_version and (reset_mc or not self.mr_mc_input.text().strip()):
                self.mr_mc_input.setText(instance.mc_version)
        if self.mr_query_input.text().strip():
            return
        mc = self.mr_mc_input.text().strip() or (self._instance.mc_version if self._instance else "") or ""
        if (self._mr_loaded_mc == mc and self._mr_results) or self._mr_loading_mc == mc:
            return
        self._search_mr(silent=True)

    def _fetch_image_async(self, url: str, on_loaded: Callable[[Optional[QPixmap]], None]) -> None:
        clean = (url or "").strip()
        if not clean:
            on_loaded(None)
            return
        cached = self._pixmap_cache.get(clean)
        if cached is not None:
            on_loaded(cached)
            return
        fetcher = getattr(self.context.mod_repository, "fetch_image_bytes", None)
        if fetcher is None:
            on_loaded(None)
            return

        worker = FunctionWorker(fetcher, clean)
        self._image_workers.append(worker)

        def _done(raw: Optional[bytes]) -> None:
            if not raw:
                on_loaded(None)
                return
            pm = QPixmap()
            if pm.loadFromData(raw) and not pm.isNull():
                if len(self._pixmap_cache) >= 200:
                    self._pixmap_cache.pop(next(iter(self._pixmap_cache)), None)
                self._pixmap_cache[clean] = pm
                on_loaded(pm)
            else:
                on_loaded(None)

        worker.signals.result.connect(_done)
        worker.signals.error.connect(lambda _m, _tb: on_loaded(None))
        worker.signals.finished.connect(
            lambda: self._image_workers.remove(worker) if worker in self._image_workers else None
        )
        QThreadPool.globalInstance().start(worker)

    def _search_mr(self, *, silent: bool = False) -> None:
        query = self.mr_query_input.text().strip()
        mc = self.mr_mc_input.text().strip() or (self._instance.mc_version if self._instance else "") or None
        mc_key = mc or ""
        self._mr_search_seq += 1
        req_seq = self._mr_search_seq
        if not query:
            self._mr_loading_mc = mc_key

        def _on_res(projects: list[RepoProject]) -> None:
            if req_seq != self._mr_search_seq:
                return
            if not query:
                self._mr_loading_mc = None
                self._mr_loaded_mc = mc_key
            self._mr_results = projects
            self._mr_selected = None
            self._mr_versions = []
            self.mr_versions_table.setRowCount(0)
            self.mr_gallery.configure_urls([])
            self.mr_icon_lbl.clear_icon()
            self.mr_header_box.setVisible(False)
            self._mr_tags_flow.clear()
            self.mr_tags_host.setVisible(False)
            self.mr_desc_lbl.setVisible(False)
            self.mr_empty_lbl.setVisible(True)
            self.mr_table.clearSelection()
            self.mr_table.clearContents()
            self.mr_table.setRowCount(len(projects))
            for r, proj in enumerate(projects):
                t_it = QTableWidgetItem(proj.title)
                t_it.setForeground(QColor("#f3f5fc"))
                cached = self._table_icon_cache.get(proj.icon_url) if proj.icon_url else None
                t_it.setIcon(cached if cached is not None else self._fallback_table_icon)
                self.mr_table.setItem(r, 0, t_it)
                if proj.icon_url and cached is None:
                    u, pid = proj.icon_url, proj.project_id

                    def _set_ic(pm: Optional[QPixmap], row_i: int = r, exp: str = pid, url_s: str = u) -> None:
                        if pm is None or pm.isNull():
                            return
                        ic = self._table_icon_cache.setdefault(url_s, _make_rounded_table_icon(pm, size=26))
                        if req_seq == self._mr_search_seq and row_i < len(self._mr_results) and self._mr_results[row_i].project_id == exp:
                            it = self.mr_table.item(row_i, 0)
                            if it is not None:
                                it.setIcon(ic)

                    self._fetch_image_async(u, _set_ic)
                self.mr_table.setItem(r, 1, QTableWidgetItem(proj.author or "-"))
                set_table_pill(self.mr_table, r, 2, _fmt_downloads(proj.downloads), "lavender", icon_name="arrow_down")
                d_it = QTableWidgetItem(proj.description)
                d_it.setForeground(QColor("#9aa1b6"))
                self.mr_table.setItem(r, 3, d_it)
            if projects:
                self._mr_silent_select = silent
                try:
                    self.mr_table.selectRow(0)
                finally:
                    self._mr_silent_select = False

        if silent:
            w = FunctionWorker(self.context.mod_repository.search_resource_packs, query, mc_version=mc, limit=25)
            self._image_workers.append(w)

            def _on_silent_err(_m: str, _tb: str) -> None:
                if req_seq == self._mr_search_seq and not query:
                    self._mr_loading_mc = None

            w.signals.result.connect(_on_res)
            w.signals.error.connect(_on_silent_err)
            w.signals.finished.connect(lambda: self._image_workers.remove(w) if w in self._image_workers else None)
            QThreadPool.globalInstance().start(w)
            return

        self.run_background(
            f"Searching Modrinth resource packs for '{query}'" if query else "Loading Modrinth resource packs",
            self.context.mod_repository.search_resource_packs,
            query,
            mc_version=mc,
            limit=25,
            on_result=_on_res,
            on_error=lambda msg: (
                setattr(self, "_mr_loading_mc", None),
                QMessageBox.critical(self, "Search Failed", msg),
            ),
        )

    def _load_active_mr_gallery(self, proj_id: str) -> None:
        url = self.mr_gallery.current_url()
        if not url:
            return
        if url in self._pixmap_cache:
            self.mr_gallery.set_pixmap(self._pixmap_cache[url])
            return
        self.mr_gallery.set_loading()
        self._fetch_image_async(
            url,
            lambda pm: self.mr_gallery.set_pixmap(pm)
            if (self._mr_selected is not None and self._mr_selected.project_id == proj_id and self.mr_gallery.current_url() == url)
            else None,
        )

    def _on_mr_gallery_changed(self, _idx: int) -> None:
        if self._mr_selected is not None:
            self._load_active_mr_gallery(self._mr_selected.project_id)

    def _on_mr_selected(self) -> None:
        row = self.mr_table.currentRow()
        if not (0 <= row < len(self._mr_results)):
            return
        proj = self._mr_results[row]
        self._mr_selected = proj
        pid = proj.project_id
        self.mr_scroll.verticalScrollBar().setValue(0)

        self.mr_gallery.configure_urls(proj.gallery_urls)
        if proj.gallery_urls:
            self._load_active_mr_gallery(pid)

        self.mr_empty_lbl.setVisible(False)
        self.mr_header_box.setVisible(True)
        self.mr_icon_lbl.clear_icon()
        if proj.icon_url:
            self._fetch_image_async(
                proj.icon_url,
                lambda pm: self.mr_icon_lbl.set_icon_pixmap(pm)
                if (self._mr_selected is not None and self._mr_selected.project_id == pid)
                else None,
            )

        self.mr_title_lbl.setText(proj.title)
        self.mr_author_lbl.setText(
            f"by <span style='color:#dce1f2; font-weight:600;'>{html.escape(proj.author or 'Unknown')}</span>"
        )
        self.mr_dl_val.setText(_fmt_downloads(proj.downloads))

        self._mr_tags_flow.clear()
        for tag in list(dict.fromkeys([c.strip() for c in proj.categories if c and c.strip()]))[:6]:
            pill = QLabel(tag.replace("-", " ").title())
            pill.setStyleSheet(
                "background-color: #191d2b; border: 1px solid #2b3147; color: #b8c1d9; "
                "border-radius: 7px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
            )
            self._mr_tags_flow.addWidget(pill)
        self.mr_tags_host.setVisible(bool(proj.categories))
        self.mr_desc_lbl.setText(proj.description or "No description provided.")
        self.mr_desc_lbl.setVisible(True)

        mc = self.mr_mc_input.text().strip() or (self._instance.mc_version if self._instance else "") or None
        self._mr_ver_seq += 1
        vseq = self._mr_ver_seq

        def _on_vers(vers: list[RepoVersion]) -> None:
            if vseq != self._mr_ver_seq:
                return
            self._mr_versions = vers
            self.mr_versions_table.clearContents()
            self.mr_versions_table.setRowCount(len(vers))
            for r, ver in enumerate(vers):
                v_it = QTableWidgetItem(ver.version_number)
                v_it.setToolTip(f"{ver.version_number} — {ver.name}")
                v_it.setForeground(QColor("#f1f3fa"))
                self.mr_versions_table.setItem(r, 0, v_it)
                vtype = ver.version_type.lower()
                kind = "healthy" if vtype == "release" else ("warn" if vtype == "beta" else "neutral")
                set_table_pill(self.mr_versions_table, r, 1, ver.version_type, kind)
                self.mr_versions_table.setItem(r, 2, QTableWidgetItem(", ".join(ver.game_versions[:4])))
            hdr_h = max(self.mr_versions_table.horizontalHeader().height(), 36)
            visible_rows = min(max(len(vers), 2), 30)
            self.mr_versions_table.setVerticalScrollBarPolicy(
                Qt.ScrollBarAsNeeded if len(vers) > 30 else Qt.ScrollBarAlwaysOff
            )
            self.mr_versions_table.setFixedHeight(hdr_h + visible_rows * TABLE_ROW_HEIGHT + 6)
            if vers:
                self.mr_versions_table.selectRow(0)

        if self._mr_silent_select:
            w = FunctionWorker(self.context.mod_repository.get_project_versions, pid, mc_version=mc, loader=None)
            self._image_workers.append(w)
            w.signals.result.connect(_on_vers)
            w.signals.finished.connect(lambda: self._image_workers.remove(w) if w in self._image_workers else None)
            QThreadPool.globalInstance().start(w)
            return

        self.run_background(
            f"Loading releases for {proj.title}",
            self.context.mod_repository.get_project_versions,
            pid,
            mc_version=mc,
            loader=None,
            on_result=_on_vers,
        )

    def _install_selected_mr_pack(self) -> None:
        if not self._instance or not self._mr_selected:
            QMessageBox.information(self, "Select Pack", "Select an instance and a resource pack first.")
            return
        vrow = self.mr_versions_table.currentRow()
        if not (0 <= vrow < len(self._mr_versions)):
            QMessageBox.information(self, "Select Release", "Select a compatible release first.")
            return
        ver = self._mr_versions[vrow]
        rfile = ver.primary_file
        if rfile is None:
            return
        if not self._confirm_if_running(f"install {self._mr_selected.title}"):
            return

        proj = self._mr_selected
        inst = self._instance

        def _done(pack: ResourcePackInfo) -> None:
            self.rescan_packs()
            QMessageBox.information(
                self, "Resource Pack Installed", f"Installed '{pack.name}' ({ver.version_number})."
            )

        self.run_background(
            f"Installing {proj.title}",
            self.context.resource_pack_manager.install_remote_pack,
            inst,
            proj,
            ver,
            rfile,
            self.context.mod_repository,
            pass_progress=True,
            on_result=_done,
        )
