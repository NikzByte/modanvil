"""Main desktop application window matching ModAnvil's obsidian & lavender sidebar shell."""

from __future__ import annotations

import ctypes
import os
import sys
from typing import Optional

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QThreadPool,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QColor,
    QIcon,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QComboBox,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QProgressBar,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from core.paths import APP_NAME, APP_VERSION, get_resource_path
from database.models import MinecraftInstance, ScanResult
from ui.app_update_dialog import AppUpdateDialog
from ui.cleanup_page import CleanupPage
from ui.dashboard_page import DashboardPage
from ui.dialogs import ModAnvilMessageBox as QMessageBox
from ui.icons import make_icon, render_svg_pixmap
from ui.mod_manager_page import ModManagerPage
from ui.resource_packs_page import ResourcePacksPage
from ui.scan_dialog import ScanPopupDialog
from ui.settings_page import SettingsPage
from ui.theme import apply_neumorphic_shadow
from ui.troubleshoot_page import TroubleshootPage
from ui.updates_page import UpdatesPage
from ui.workers import FunctionWorker


class _TitleBarFrame(QFrame):
    """Draggable top header bar supporting native OS Aero Snap and double-click maximize."""

    def __init__(
        self,
        on_toggle_maximize,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._on_toggle_maximize = on_toggle_maximize
        self._drag_pos: Optional[QPoint] = None

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._on_toggle_maximize()
            event.accept()
            return
        super().mouseDoubleClickEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            win = self.window()
            if win is not None:
                if getattr(win, "_is_soft_maximized", False):
                    # Unmaximize smoothly centered under cursor before dragging
                    gx = int(event.globalPosition().x())
                    gy = int(event.globalPosition().y())
                    win._toggle_maximize()
                    new_x = max(0, gx - win.width() // 2)
                    win.move(new_x, max(0, gy - 20))
                handle = win.windowHandle()
                if handle is not None and handle.startSystemMove():
                    event.accept()
                    return
                self._drag_pos = event.globalPosition().toPoint() - win.frameGeometry().topLeft()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_pos is not None and (event.buttons() & Qt.LeftButton):
            win = self.window()
            if win is not None:
                win.move(event.globalPosition().toPoint() - self._drag_pos)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_pos = None
        super().mouseReleaseEvent(event)


class _EdgeResizeGrip(QWidget):
    """Invisible 5px perimeter handle enabling native OS 8-edge window resizing on frameless windows."""

    def __init__(self, edges: Qt.Edge, parent: QWidget) -> None:
        super().__init__(parent)
        self._base_edges = edges
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)

    def _effective_edges(self, pos: QPoint) -> Qt.Edge:
        edges = self._base_edges
        corner = 14
        if edges in (Qt.TopEdge, Qt.BottomEdge):
            if pos.x() <= corner:
                edges |= Qt.LeftEdge
            elif pos.x() >= self.width() - corner:
                edges |= Qt.RightEdge
        elif edges in (Qt.LeftEdge, Qt.RightEdge):
            if pos.y() <= corner:
                edges |= Qt.TopEdge
            elif pos.y() >= self.height() - corner:
                edges |= Qt.BottomEdge
        return edges

    def _cursor_for_edges(self, edges: Qt.Edge) -> Qt.CursorShape:
        if (edges == (Qt.TopEdge | Qt.LeftEdge)) or (edges == (Qt.BottomEdge | Qt.RightEdge)):
            return Qt.SizeFDiagCursor
        if (edges == (Qt.TopEdge | Qt.RightEdge)) or (edges == (Qt.BottomEdge | Qt.LeftEdge)):
            return Qt.SizeBDiagCursor
        if edges in (Qt.LeftEdge, Qt.RightEdge):
            return Qt.SizeHorCursor
        return Qt.SizeVerCursor

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self.setCursor(self._cursor_for_edges(self._effective_edges(event.position().toPoint())))
        super().mouseMoveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            win = self.window()
            if win is not None and win.windowHandle() is not None:
                edges = self._effective_edges(event.position().toPoint())
                win.windowHandle().startSystemResize(edges)
                event.accept()
                return
        super().mousePressEvent(event)


class _FloatingStatusToast(QFrame):
    """Non-intrusive floating bottom-right activity pill that never shifts window layout or spacing."""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("FloatingToast")
        self.setStyleSheet(
            "QFrame#FloatingToast { background-color: rgba(20, 22, 33, 244); "
            "border: 1px solid #30344d; border-radius: 12px; }"
        )
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self.setMinimumWidth(260)
        self.setMaximumWidth(420)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(14, 9, 14, 9)
        lay.setSpacing(6)

        row = QHBoxLayout()
        row.setSpacing(8)
        self._icon = QLabel()
        self._icon.setPixmap(render_svg_pixmap("updates", size=14, color="#c5c0ff"))
        row.addWidget(self._icon)
        self._msg = QLabel("Working...")
        self._msg.setStyleSheet("font-size: 12px; font-weight: 600; color: #e8ebf5;")
        row.addWidget(self._msg, 1)
        lay.addLayout(row)

        self.bar = QProgressBar()
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        self.bar.setStyleSheet(
            "QProgressBar { background-color: #202334; border: none; border-radius: 2px; }"
            "QProgressBar::chunk { background-color: #b8b3ff; border-radius: 2px; }"
        )
        lay.addWidget(self.bar)

        self._opacity = QGraphicsOpacityEffect(self)
        self._opacity.setOpacity(0.0)
        self.setGraphicsEffect(self._opacity)
        self._fade_anim = QPropertyAnimation(self._opacity, b"opacity", self)
        self._fade_anim.setDuration(170)
        self._fade_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._fade_anim.finished.connect(self._on_fade_finished)
        self._hiding = False
        self.setVisible(False)

    def _on_fade_finished(self) -> None:
        if self._hiding:
            self.setVisible(False)

    def reposition(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        self.adjustSize()
        w = max(260, min(self.sizeHint().width(), 420))
        h = self.sizeHint().height()
        self.setGeometry(parent.width() - w - 20, parent.height() - h - 18, w, h)

    def show_toast(self, message: str, *, show_bar: bool = True, is_error: bool = False) -> None:
        self._msg.setText(message)
        if is_error:
            self._icon.setPixmap(render_svg_pixmap("alert_circle", size=14, color="#f28b9c"))
        elif show_bar:
            self._icon.setPixmap(render_svg_pixmap("updates", size=14, color="#c5c0ff"))
        else:
            self._icon.setPixmap(render_svg_pixmap("check_circle", size=14, color="#4ade80"))
        self.bar.setVisible(show_bar)
        self.reposition()
        self.raise_()
        self._hiding = False
        if not self.isVisible():
            self.setVisible(True)
            self._fade_anim.stop()
            self._fade_anim.setStartValue(self._opacity.opacity())
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.start()
        elif self._opacity.opacity() < 0.99:
            self._fade_anim.stop()
            self._fade_anim.setStartValue(self._opacity.opacity())
            self._fade_anim.setEndValue(1.0)
            self._fade_anim.start()

    def hide_toast(self) -> None:
        if not self.isVisible():
            return
        self._hiding = True
        self._fade_anim.stop()
        self._fade_anim.setStartValue(self._opacity.opacity())
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()


class _SidebarFrame(QFrame):
    """Left navigation sidebar with smoothly sliding lavender pill and backlit Minecraft castle silhouette."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._active_button: Optional[QPushButton] = None
        self._pill_y: Optional[float] = None
        self._pill_h: float = 28.0
        self._pill_anim: Optional[QVariantAnimation] = None
        self._bg_source: Optional[QPixmap] = None
        self._bg_cached: Optional[QPixmap] = None
        self._bg_cached_w: int = -1
        bg_path = get_resource_path("resources/sidebar_bg.png")
        if bg_path.is_file():
            pm = QPixmap(str(bg_path))
            if not pm.isNull():
                self._bg_source = pm

    def _target_pill_rect(self, btn: QPushButton) -> tuple[float, float]:
        g = btn.geometry()
        pill_h = float(max(24, g.height() - 10))
        pill_y = float(g.y()) + (g.height() - pill_h) / 2.0
        return pill_y, pill_h

    def sync_pill_immediately(self) -> None:
        if self._active_button is not None and self._active_button.height() > 0:
            self._pill_y, self._pill_h = self._target_pill_rect(self._active_button)
            self.update()

    def set_active_button(self, btn: Optional[QPushButton], *, animate: bool = True) -> None:
        self._active_button = btn
        if btn is None:
            self.update()
            return
        if btn.height() <= 0:
            self._pill_y = None
            self.update()
            return

        target_y, target_h = self._target_pill_rect(btn)
        if not animate or self._pill_y is None or abs(target_y - self._pill_y) < 1.0:
            self._pill_y = target_y
            self._pill_h = target_h
            self.update()
            return

        start_y = self._pill_y
        start_h = self._pill_h
        if self._pill_anim is not None:
            self._pill_anim.stop()
        anim = QVariantAnimation(self)
        anim.setDuration(210)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)

        def _step(val: float) -> None:
            t = float(val)
            self._pill_y = start_y + (target_y - start_y) * t
            self._pill_h = start_h + (target_h - start_h) * t
            self.update()

        anim.valueChanged.connect(_step)
        self._pill_anim = anim
        anim.start()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)

        # Backlit atmospheric Minecraft fortress & voxel trees silhouette at bottom of sidebar
        if self._bg_source is not None:
            target_w = max(1, self.width() - 1)  # stay inside the 1px right border
            if self._bg_cached is None or self._bg_cached_w != target_w:
                self._bg_cached = self._bg_source.scaledToWidth(
                    target_w, Qt.SmoothTransformation
                )
                self._bg_cached_w = target_w
            draw_y = self.height() - self._bg_cached.height()
            painter.drawPixmap(0, draw_y, self._bg_cached)

        # Smoothly animated glowing lavender vertical pill along far-left edge
        if self._active_button is not None and self._active_button.isVisible():
            if self._pill_y is None:
                self._pill_y, self._pill_h = self._target_pill_rect(self._active_button)
            pill_y = self._pill_y
            pill_h = self._pill_h
            painter.setRenderHint(QPainter.Antialiasing, True)
            glow_path = QPainterPath()
            glow_path.addRoundedRect(QRectF(0.0, pill_y - 3.0, 8.0, pill_h + 6.0), 4.0, 4.0)
            painter.fillPath(glow_path, QColor(190, 184, 255, 45))
            core_path = QPainterPath()
            core_path.addRoundedRect(QRectF(0.0, pill_y, 4.0, pill_h), 2.0, 2.0)
            painter.fillPath(core_path, QColor("#cbc6ff"))

        painter.end()


class MainWindow(QMainWindow):
    """ModAnvil main shell with branded top bar, icon sidebar, bottom instance switcher, and 7 pages."""

    NAV_ITEMS: list[tuple[str, str, int]] = [
        ("Home", "home", 0),
        ("Mod Manager", "cube", 1),
        ("Resource Manager", "palette", 6),
        ("Troubleshoot", "wrench", 2),
        ("Updates", "updates", 3),
        ("Cleanup", "cleanup", 4),
        ("Settings", "settings", 5),
    ]

    def __init__(self, context: AppContext, auto_startup_scan: bool = True) -> None:
        super().__init__()
        self.context = context
        self.thread_pool = QThreadPool.globalInstance()
        self._active_workers: list[FunctionWorker] = []
        self._silent_workers: list[FunctionWorker] = []
        self._instances: list[MinecraftInstance] = []
        self._nav_buttons: list[QPushButton] = []
        self._shell_scale: float = -1.0
        self._active_page_idx: int = 0
        self._is_soft_maximized: bool = False
        self._normal_geometry: Optional[QRect] = None
        self._win11_dwm_rounded: bool = False
        self._page_fade_anim: Optional[QPropertyAnimation] = None
        self._page_fade_widget: Optional[QWidget] = None

        self.setWindowFlags(
            Qt.Window
            | Qt.FramelessWindowHint
            | Qt.WindowSystemMenuHint
            | Qt.WindowMinimizeButtonHint
            | Qt.WindowMaximizeButtonHint
        )
        self._grass_source: Optional[QPixmap] = None
        grass_path = get_resource_path("resources/grass_block.png")
        if grass_path.is_file():
            pm = QPixmap(str(grass_path))
            if not pm.isNull():
                self._grass_source = pm

        self._logo_source: Optional[QPixmap] = None
        logo_path = get_resource_path("resources/modanvil_logo.png")
        if logo_path.is_file():
            lpm = QPixmap(str(logo_path))
            if not lpm.isNull():
                self._logo_source = lpm
                # Also set a crisp dark-badge window icon for titlebar / taskbar
                icon_pm = QPixmap(64, 64)
                icon_pm.fill(Qt.transparent)
                ip = QPainter(icon_pm)
                ip.setRenderHint(QPainter.Antialiasing, True)
                ip.setRenderHint(QPainter.SmoothPixmapTransform, True)
                badge = QPainterPath()
                badge.addRoundedRect(QRectF(2, 2, 60, 60), 14, 14)
                ip.fillPath(badge, QColor("#181926"))
                ip.setPen(QColor("#38355c"))
                ip.drawPath(badge)
                scaled_logo = lpm.scaled(46, 46, Qt.KeepAspectRatio, Qt.SmoothTransformation)
                ip.drawPixmap(
                    (64 - scaled_logo.width()) // 2,
                    (64 - scaled_logo.height()) // 2,
                    scaled_logo,
                )
                ip.end()
                self.setWindowIcon(QIcon(icon_pm))

        self.setWindowTitle(f"{APP_NAME} v{APP_VERSION}")
        self.resize(1240, 700)
        self._build_ui()
        self._apply_shell_scale(1240, 700)

        # Auto-detect instances on first run if none exist yet (bounded time budget for snappy startup)
        if not self.context.instance_manager.list_instances():
            self.context.instance_manager.auto_detect_instances(time_budget_seconds=2.5)

        self.reload_instances(trigger_scan=auto_startup_scan)
        if auto_startup_scan and self.context.get_auto_check_updates() and self.context.get_active_instance():
            self.updates_page.trigger_update_check()
        if auto_startup_scan:
            QTimer.singleShot(2500, self._check_app_update_silently)

    def _check_app_update_silently(self) -> None:
        """Silently check GitHub Releases for a newer ModAnvil desktop version."""
        worker = FunctionWorker(self.context.app_updater.check_for_update)
        self._silent_workers.append(worker)

        def _cleanup() -> None:
            if worker in self._silent_workers:
                self._silent_workers.remove(worker)

        def _on_result(info) -> None:
            if info is not None and info.is_update_available and self.isVisible():
                dlg = AppUpdateDialog(info, self.context.app_updater, parent=self)
                dlg.exec()

        worker.signals.result.connect(_on_result)
        worker.signals.finished.connect(_cleanup)
        self.thread_pool.start(worker)

    def _build_ui(self) -> None:
        self._window_frame = QFrame()
        self._window_frame.setObjectName("WindowRootFrame")
        self._window_frame.setStyleSheet(
            "QFrame#WindowRootFrame { background-color: #0e1015; border: 1px solid #222638; }"
        )
        self.setCentralWidget(self._window_frame)
        root_col = QVBoxLayout(self._window_frame)
        root_col.setContentsMargins(0, 0, 0, 0)
        root_col.setSpacing(0)

        # ==================== FULL-WIDTH DRAGGABLE TOP HEADER BAR ====================
        self.header_bar = _TitleBarFrame(on_toggle_maximize=self._toggle_maximize)
        self.header_bar.setObjectName("TopHeaderBar")
        self.header_bar.setFixedHeight(52)
        self._hdr_lay = QHBoxLayout(self.header_bar)
        self._hdr_lay.setContentsMargins(18, 0, 10, 0)
        self._hdr_lay.setSpacing(12)

        self._brand_lay = QHBoxLayout()
        self._brand_lay.setContentsMargins(0, 0, 0, 0)
        self._brand_lay.setSpacing(6)

        self.logo_icon = QLabel()
        self._brand_lay.addWidget(self.logo_icon, 0, Qt.AlignVCenter)

        self.brand_name = QLabel(APP_NAME)
        self._brand_lay.addWidget(self.brand_name, 0, Qt.AlignVCenter)
        self._hdr_lay.addLayout(self._brand_lay)

        self.hdr_sep = QFrame()
        self.hdr_sep.setFrameShape(QFrame.VLine)
        self.hdr_sep.setFixedHeight(18)
        self.hdr_sep.setStyleSheet("color: #262938; background-color: #262938;")
        self._hdr_lay.addWidget(self.hdr_sep)

        self.tagline_lbl = QLabel("Minecraft Mod Manager")
        self._hdr_lay.addWidget(self.tagline_lbl)
        self._hdr_lay.addStretch()

        # Integrated dark window controls (Minimize / Maximize-Restore / Close)
        win_btn_css = (
            "QPushButton { background: transparent; border: none; border-radius: 7px; padding: 0px; }"
            "QPushButton:hover { background-color: #1f2233; }"
        )
        close_btn_css = (
            "QPushButton { background: transparent; border: none; border-radius: 7px; padding: 0px; }"
            "QPushButton:hover { background-color: #c42b3c; }"
        )
        self._win_ctrl_lay = QHBoxLayout()
        self._win_ctrl_lay.setContentsMargins(6, 0, 0, 0)
        self._win_ctrl_lay.setSpacing(4)

        self.btn_win_min = QPushButton()
        self.btn_win_min.setToolTip("Minimize")
        self.btn_win_min.setCursor(Qt.PointingHandCursor)
        self.btn_win_min.setStyleSheet(win_btn_css)
        self.btn_win_min.clicked.connect(self.showMinimized)
        self._win_ctrl_lay.addWidget(self.btn_win_min)

        self.btn_win_max = QPushButton()
        self.btn_win_max.setToolTip("Maximize")
        self.btn_win_max.setCursor(Qt.PointingHandCursor)
        self.btn_win_max.setStyleSheet(win_btn_css)
        self.btn_win_max.clicked.connect(self._toggle_maximize)
        self._win_ctrl_lay.addWidget(self.btn_win_max)

        self.btn_win_close = QPushButton()
        self.btn_win_close.setToolTip("Close")
        self.btn_win_close.setCursor(Qt.PointingHandCursor)
        self.btn_win_close.setStyleSheet(close_btn_css)
        self.btn_win_close.clicked.connect(self.close)
        self._win_ctrl_lay.addWidget(self.btn_win_close)

        self._hdr_lay.addLayout(self._win_ctrl_lay)

        root_col.addWidget(self.header_bar)

        # ==================== BODY: LEFT SIDEBAR + STACKED PAGES ====================
        body_row = QHBoxLayout()
        body_row.setContentsMargins(0, 0, 0, 0)
        body_row.setSpacing(0)

        # --- Left Navigation Sidebar ---
        self.sidebar = _SidebarFrame()
        self.sidebar.setObjectName("Sidebar")
        self.sidebar.setFixedWidth(196)
        self._side_lay = QVBoxLayout(self.sidebar)
        self._side_lay.setContentsMargins(14, 16, 12, 14)
        self._side_lay.setSpacing(6)

        for label, icon_key, page_idx in self.NAV_ITEMS:
            btn = QPushButton(f"  {label}")
            btn.setObjectName("NavButton")
            btn.setIcon(make_icon(icon_key, size=18, color="#8f96aa"))
            btn.setIconSize(QSize(18, 18))
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _chk=False, i=page_idx: self.navigate_to(i))
            self._side_lay.addWidget(btn)
            self._nav_buttons.append(btn)

        self._side_lay.addStretch(1)

        # Bottom-left Instance Switcher Card (matching mockup)
        inst_card = QFrame()
        inst_card.setObjectName("InstanceCard")
        apply_neumorphic_shadow(inst_card, blur=10, offset_x=1, offset_y=2, alpha=70)
        self._inst_lay = QHBoxLayout(inst_card)
        self._inst_lay.setContentsMargins(10, 10, 10, 10)
        self._inst_lay.setSpacing(10)

        self.sidebar_grass_lbl = QLabel()
        self._inst_lay.addWidget(self.sidebar_grass_lbl)

        inst_text_col = QVBoxLayout()
        inst_text_col.setSpacing(1)
        self.mc_hdr_lbl = QLabel("Minecraft")
        inst_text_col.addWidget(self.mc_hdr_lbl)

        inst_combo_row = QHBoxLayout()
        inst_combo_row.setContentsMargins(0, 0, 0, 0)
        inst_combo_row.setSpacing(2)
        self.instance_combo = QComboBox()
        self.instance_combo.setObjectName("SidebarInstanceCombo")
        self.instance_combo.setCursor(Qt.PointingHandCursor)
        self.instance_combo.currentIndexChanged.connect(self._on_instance_combo_changed)
        inst_combo_row.addWidget(self.instance_combo, 1)

        self.inst_chev_lbl = QLabel()
        self.inst_chev_lbl.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        inst_combo_row.addWidget(self.inst_chev_lbl, 0, Qt.AlignVCenter)
        inst_text_col.addLayout(inst_combo_row)

        self._inst_lay.addLayout(inst_text_col, 1)
        self._side_lay.addWidget(inst_card)

        body_row.addWidget(self.sidebar)

        # --- Stacked Content Area ---
        self.stack = QStackedWidget()
        self.updates_page = UpdatesPage(
            self.context,
            on_scan_requested=self.trigger_mod_scan,
            run_background=self.run_background,
            on_updates_checked=self._on_updates_checked,
        )
        self.dashboard_page = DashboardPage(
            self.context,
            on_scan_requested=lambda: self.trigger_mod_scan(show_popup=True),
            on_navigate=self.navigate_to,
            on_check_updates=self.updates_page.trigger_update_check,
        )
        self.mod_manager_page = ModManagerPage(
            self.context,
            on_scan_requested=self.trigger_mod_scan,
            run_background=self.run_background,
        )
        self.troubleshoot_page = TroubleshootPage(
            self.context,
            on_scan_requested=self.trigger_mod_scan,
            run_background=self.run_background,
            on_navigate=self.navigate_to,
            on_check_updates=self.updates_page.trigger_update_check,
        )
        self.cleanup_page = CleanupPage(
            self.context,
            on_scan_requested=self.trigger_mod_scan,
            run_background=self.run_background,
        )
        self.settings_page = SettingsPage(
            self.context,
            on_instances_changed=lambda: self.reload_instances(trigger_scan=True),
            on_scan_requested=self.trigger_mod_scan,
        )
        self.resource_packs_page = ResourcePacksPage(
            self.context,
            run_background=self.run_background,
        )
        self.updates_page.on_packs_updated = self.resource_packs_page.rescan_packs

        for page in (
            self.dashboard_page,
            self.mod_manager_page,
            self.troubleshoot_page,
            self.updates_page,
            self.cleanup_page,
            self.settings_page,
            self.resource_packs_page,
        ):
            self.stack.addWidget(page)

        body_row.addWidget(self.stack, 1)
        root_col.addLayout(body_row, 1)

        # --- Floating zero-layout-shift activity toast (replaces resizing statusBar!) ---
        self.statusBar().setVisible(False)
        self._toast = _FloatingStatusToast(self)
        self.progress_bar = self._toast.bar
        self._status_hide_timer = QTimer(self)
        self._status_hide_timer.setSingleShot(True)
        self._status_hide_timer.timeout.connect(self._maybe_hide_status_bar)

        # --- Invisible 5px perimeter resize grips for smooth frameless resizing ---
        self._edge_top = _EdgeResizeGrip(Qt.TopEdge, self)
        self._edge_bottom = _EdgeResizeGrip(Qt.BottomEdge, self)
        self._edge_left = _EdgeResizeGrip(Qt.LeftEdge, self)
        self._edge_right = _EdgeResizeGrip(Qt.RightEdge, self)
        self._reposition_resize_grips()

        self.navigate_to(0)

    def _is_effectively_maximized(self) -> bool:
        return self._is_soft_maximized or self.isMaximized()

    def _toggle_maximize(self) -> None:
        if self._is_effectively_maximized():
            self._is_soft_maximized = False
            if self.isMaximized():
                self.showNormal()
            # Reset responsive scale cleanly before shrinking back down
            self._apply_shell_scale(1240, 700)
            self.dashboard_page._apply_responsive_scale(1044, 648)
            if self._normal_geometry is not None:
                self.setGeometry(self._normal_geometry)
            else:
                self.resize(1240, 700)
        else:
            self._normal_geometry = QRect(self.geometry())
            self._is_soft_maximized = True
            scr = self.screen()
            if scr is not None:
                self.setGeometry(scr.availableGeometry())
            else:
                self.showMaximized()
        self._sync_window_chrome_state()

    @staticmethod
    def _is_windows_11() -> bool:
        if os.name != "nt":
            return False
        try:
            return sys.getwindowsversion().build >= 22000
        except AttributeError:
            return False

    def _apply_win11_rounded_corners(self, is_maximized: bool) -> bool:
        """Apply native Windows 11 DWM rounded corners (8px) and matching border color."""
        if not self._is_windows_11():
            return False
        if not self.isVisible() and not self.testAttribute(Qt.WA_WState_Created):
            return False
        try:
            hwnd = int(self.winId())
            if not hwnd:
                return False
            dwmapi = ctypes.windll.dwmapi
            # DWMWA_WINDOW_CORNER_PREFERENCE = 33; DWMWCP_DONOTROUND = 1, DWMWCP_ROUND = 2
            pref = ctypes.c_int(1 if is_maximized else 2)
            hr = dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(33),
                ctypes.byref(pref),
                ctypes.sizeof(pref),
            )
            if hr != 0:
                return False
            # DWMWA_BORDER_COLOR = 34; #222638 in Win32 COLORREF (0x00BBGGRR) = 0x00382622
            border_color = ctypes.c_uint(0xFFFFFFFE if is_maximized else 0x00382622)
            dwmapi.DwmSetWindowAttribute(
                ctypes.c_void_p(hwnd),
                ctypes.c_uint(34),
                ctypes.byref(border_color),
                ctypes.sizeof(border_color),
            )
            return True
        except Exception:
            return False

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if hasattr(self, "btn_win_max"):
            self._sync_window_chrome_state()

    def _sync_window_chrome_state(self) -> None:
        is_max = self._is_effectively_maximized()
        s = self._shell_scale if self._shell_scale > 0 else 1.0
        ic_sz = round(14 * s)
        self.btn_win_max.setIcon(
            make_icon(
                "win_restore" if is_max else "win_maximize",
                size=ic_sz,
                color="#aeb5ca",
                active_color="#ffffff",
            )
        )
        self.btn_win_max.setToolTip("Restore Down" if is_max else "Maximize")
        self._win11_dwm_rounded = self._apply_win11_rounded_corners(is_max)
        # On Win11 with active DWM rounded border, omit inner square border so corners stay crisp
        border_css = "none" if (is_max or self._win11_dwm_rounded) else "1px solid #222638"
        self._window_frame.setStyleSheet(
            f"QFrame#WindowRootFrame {{ background-color: #0e1015; border: {border_css}; }}"
        )
        for grip in (self._edge_top, self._edge_bottom, self._edge_left, self._edge_right):
            grip.setVisible(not is_max)

    def _reposition_resize_grips(self) -> None:
        if not hasattr(self, "_edge_top"):
            return
        w, h = self.width(), self.height()
        t = 5
        self._edge_top.setGeometry(0, 0, w, t)
        self._edge_bottom.setGeometry(0, h - t, w, t)
        self._edge_left.setGeometry(0, t, t, max(0, h - 2 * t))
        self._edge_right.setGeometry(w - t, t, t, max(0, h - 2 * t))
        for grip in (self._edge_top, self._edge_bottom, self._edge_left, self._edge_right):
            grip.raise_()

    def _show_status(
        self,
        message: str,
        *,
        auto_hide_ms: int = 0,
        show_bar: bool = True,
        is_error: bool = False,
    ) -> None:
        self._status_hide_timer.stop()
        if self.isVisible():
            self._toast.show_toast(message, show_bar=show_bar, is_error=is_error)
        if auto_hide_ms > 0 and not self._active_workers:
            self._status_hide_timer.start(auto_hide_ms)

    def _maybe_hide_status_bar(self) -> None:
        if not self._active_workers:
            self._toast.hide_toast()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.WindowStateChange:
            if not self.isMaximized() and not self._is_soft_maximized:
                self._apply_shell_scale(1240, 700)
                self.dashboard_page._apply_responsive_scale(1044, 648)
            if hasattr(self, "btn_win_max"):
                self._sync_window_chrome_state()

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        sz = event.size()
        if sz.width() > 600 and sz.height() > 400:
            self._apply_shell_scale(sz.width(), sz.height())
        self._reposition_resize_grips()
        if hasattr(self, "_toast") and self._toast.isVisible():
            self._toast.reposition()

    def _apply_shell_scale(self, width: int, height: int) -> None:
        """Proportionally scale header bar and left navigation sidebar to match window size."""
        s = max(1.0, min(1.36, min(width / 1240.0, height / 700.0)))
        s = round(s * 50) / 50.0
        if abs(s - self._shell_scale) < 0.015:
            return
        self._shell_scale = s

        # Top bar
        self.header_bar.setFixedHeight(round(52 * s))
        self._hdr_lay.setContentsMargins(round(20 * s), 0, round(12 * s), 0)
        self._hdr_lay.setSpacing(round(13 * s))
        self._brand_lay.setSpacing(round(6 * s))
        if self._logo_source is not None:
            logo_h = round(20 * s)
            logo_w = round(36 * s)
            scaled_logo = self._logo_source.scaled(
                logo_w * 2, logo_h * 2, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
            scaled_logo.setDevicePixelRatio(2.0)
            self.logo_icon.setPixmap(scaled_logo)
        else:
            self.logo_icon.setPixmap(render_svg_pixmap("anvil", size=round(23 * s), color="#ffffff"))
        self.brand_name.setStyleSheet(
            f"font-size: {round(17 * s)}px; font-weight: 700; color: #ffffff;"
        )
        self.hdr_sep.setFixedHeight(round(20 * s))
        self.tagline_lbl.setStyleSheet(f"color: #8b92a6; font-size: {round(13.5 * s)}px;")

        # Integrated dark window controls
        wb_w = round(36 * s)
        wb_h = round(30 * s)
        wic = round(14 * s)
        for btn in (self.btn_win_min, self.btn_win_max, self.btn_win_close):
            btn.setFixedSize(wb_w, wb_h)
            btn.setIconSize(QSize(wic, wic))
        self.btn_win_min.setIcon(make_icon("win_minimize", size=wic, color="#aeb5ca", active_color="#ffffff"))
        self.btn_win_close.setIcon(make_icon("close", size=wic, color="#aeb5ca", active_color="#ffffff"))
        self._sync_window_chrome_state()

        # Sidebar
        self.sidebar.setFixedWidth(round(196 * s))
        self._side_lay.setContentsMargins(round(14 * s), round(18 * s), round(12 * s), round(16 * s))
        self._side_lay.setSpacing(round(7 * s))

        ic_sz = round(18 * s)
        nav_font = round(13.5 * s)
        nav_py = round(10 * s)
        nav_px = round(14 * s)
        for idx, btn in enumerate(self._nav_buttons):
            _label, icon_key, page_idx = self.NAV_ITEMS[idx]
            is_active = page_idx == self._active_page_idx
            btn.setIcon(make_icon(icon_key, size=ic_sz, color="#ffffff" if is_active else "#8f96aa"))
            btn.setIconSize(QSize(ic_sz, ic_sz))
            btn.setStyleSheet(
                f"QPushButton#NavButton {{ font-size: {nav_font}px; padding: {nav_py}px {nav_px}px; border-radius: {round(10 * s)}px; }}"
            )

        # Bottom Minecraft instance card
        self._inst_lay.setContentsMargins(round(11 * s), round(11 * s), round(11 * s), round(11 * s))
        self._inst_lay.setSpacing(round(11 * s))
        grass_sz = round(34 * s)
        if self._grass_source is not None:
            self.sidebar_grass_lbl.setPixmap(
                self._grass_source.scaled(grass_sz, grass_sz, Qt.KeepAspectRatio, Qt.SmoothTransformation)
            )
        else:
            self.sidebar_grass_lbl.setPixmap(render_svg_pixmap("cube", size=grass_sz, color="#58c775"))
        self.mc_hdr_lbl.setStyleSheet(
            f"font-size: {round(13 * s)}px; font-weight: 700; color: #f0f2fa;"
        )
        self.instance_combo.setStyleSheet(
            f"QComboBox#SidebarInstanceCombo {{ font-size: {round(12.2 * s)}px; }}"
        )
        self.inst_chev_lbl.setPixmap(
            render_svg_pixmap("chevron_down", size=round(15 * s), color="#9aa1b6")
        )
        QTimer.singleShot(0, self.sidebar.sync_pill_immediately)

    def _animate_page_fade(self, page: QWidget) -> None:
        if self._page_fade_anim is not None:
            self._page_fade_anim.stop()
            if self._page_fade_widget is not None:
                self._page_fade_widget.setGraphicsEffect(None)
        effect = QGraphicsOpacityEffect(page)
        effect.setOpacity(0.76)
        page.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(155)
        anim.setStartValue(0.76)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)

        def _cleanup() -> None:
            if page.graphicsEffect() is effect:
                page.setGraphicsEffect(None)

        anim.finished.connect(_cleanup)
        self._page_fade_widget = page
        self._page_fade_anim = anim
        anim.start()

    def navigate_to(self, page_index: int) -> None:
        if 0 <= page_index < self.stack.count():
            changed = page_index != self._active_page_idx
            self._active_page_idx = page_index
            self.stack.setCurrentIndex(page_index)
            s = self._shell_scale if self._shell_scale > 0 else 1.0
            ic_sz = round(18 * s)
            active_btn: Optional[QPushButton] = None
            for idx, btn in enumerate(self._nav_buttons):
                _label, icon_key, target_idx = self.NAV_ITEMS[idx]
                is_active = target_idx == page_index
                if is_active:
                    active_btn = btn
                btn.setProperty("active", "true" if is_active else "false")
                btn.setIcon(make_icon(icon_key, size=ic_sz, color="#ffffff" if is_active else "#8f96aa"))
                btn.style().unpolish(btn)
                btn.style().polish(btn)
            if active_btn is not None:
                self.sidebar.set_active_button(active_btn, animate=changed)
            if changed and self.isVisible():
                self._animate_page_fade(self.stack.widget(page_index))

    def _on_updates_checked(self, available_count: int) -> None:
        self.dashboard_page.set_available_updates_count(available_count)

    def reload_instances(self, trigger_scan: bool = False) -> None:
        self._instances = self.context.instance_manager.list_instances()
        active = self.context.get_active_instance()

        self.instance_combo.blockSignals(True)
        self.instance_combo.clear()
        active_idx = 0
        for idx, inst in enumerate(self._instances):
            display = inst.mc_version or inst.name
            if inst.mc_version and inst.name and inst.mc_version not in inst.name:
                display = f"{inst.mc_version} ({inst.name})"
            self.instance_combo.addItem(display, inst.id)
            self.instance_combo.setItemData(idx, f"{inst.name} — {inst.mods_dir}", Qt.ToolTipRole)
            if active and inst.id == active.id:
                active_idx = idx
        if self._instances:
            self.instance_combo.setCurrentIndex(active_idx)
        self.instance_combo.blockSignals(False)

        self.settings_page.refresh()

        if trigger_scan and active is not None:
            self.trigger_mod_scan()
            self.mod_manager_page.preload_browse_catalog(active)
            self.resource_packs_page.preload_browse_catalog(active)
        else:
            self._refresh_all_pages(active, self.context.current_scan)
            if trigger_scan:
                self.mod_manager_page.preload_browse_catalog(None)
                self.resource_packs_page.preload_browse_catalog(None)

    def _on_instance_combo_changed(self, idx: int) -> None:
        inst_id = self.instance_combo.itemData(idx)
        if inst_id is None:
            return
        inst = self.context.instance_manager.switch_instance(int(inst_id))
        self.context.current_scan = None
        self.settings_page.refresh()
        self.mod_manager_page.refresh_curseforge_status()
        self.trigger_mod_scan()
        self.mod_manager_page.preload_browse_catalog(inst, reset_mc=True)
        self.resource_packs_page.preload_browse_catalog(inst, reset_mc=True)

    def run_background(
        self,
        label: str,
        fn,
        *args,
        on_result=None,
        on_error=None,
        on_progress=None,
        pass_progress: bool = False,
        pass_cancel: bool = False,
        show_toast: bool = True,
        **kwargs,
    ) -> FunctionWorker:
        worker = FunctionWorker(
            fn,
            *args,
            pass_progress=pass_progress,
            pass_cancel=pass_cancel,
            **kwargs,
        )
        worker_pool_list = self._active_workers if show_toast else self._silent_workers
        worker_pool_list.append(worker)
        if show_toast:
            self.progress_bar.setRange(0, 0)
            self._show_status(label, show_bar=True)

        def _on_progress(cur: int, total: int, msg: str) -> None:
            if on_progress:
                on_progress(cur, total, msg)
            if show_toast:
                if total > 0:
                    self.progress_bar.setRange(0, total)
                    self.progress_bar.setValue(cur)
                if msg:
                    self._show_status(f"{label}: {msg}", show_bar=True)

        def _on_result(res) -> None:
            if on_result:
                on_result(res)

        def _on_error(msg: str, _tb: str) -> None:
            if show_toast:
                self._show_status(f"Error: {msg}", auto_hide_ms=4500, show_bar=False, is_error=True)
            if on_error:
                on_error(msg)
            else:
                QMessageBox.critical(self, "Operation Failed", msg)

        def _on_finished() -> None:
            if worker in worker_pool_list:
                worker_pool_list.remove(worker)
            if show_toast and not self._active_workers:
                self.progress_bar.setVisible(False)
                if not self._status_hide_timer.isActive():
                    self._toast.hide_toast()

        worker.signals.progress.connect(_on_progress)
        worker.signals.result.connect(_on_result)
        worker.signals.error.connect(_on_error)
        worker.signals.finished.connect(_on_finished)
        self.thread_pool.start(worker)
        return worker

    def trigger_mod_scan(self, show_popup: bool = False) -> None:
        inst = self.context.get_active_instance()
        if inst is None:
            self._refresh_all_pages(None, None)
            if show_popup:
                QMessageBox.information(
                    self,
                    "No Minecraft Instance",
                    "Add or auto-detect a Minecraft instance in Settings before scanning mods.",
                )
            return

        popup: Optional[ScanPopupDialog] = None
        if show_popup:
            popup = ScanPopupDialog(inst, on_navigate=self.navigate_to, parent=self)
            popup.setAttribute(Qt.WA_DeleteOnClose, True)
            popup.show()

        def _prog(cur: int, total: int, msg: str) -> None:
            if popup is not None:
                try:
                    if popup.isVisible():
                        popup.update_progress(cur, total, msg)
                except RuntimeError:
                    pass

        def _done(scan_result: ScanResult) -> None:
            self.context.current_scan = scan_result
            self._refresh_all_pages(inst, scan_result)
            if popup is not None:
                try:
                    popup.show_results(scan_result)
                except RuntimeError:
                    pass
            else:
                self._show_status(
                    f"Scan complete: {len(scan_result.mods)} mod(s), {len(scan_result.issues)} issue(s).",
                    auto_hide_ms=2600,
                    show_bar=False,
                )

        def _err(msg: str) -> None:
            if popup is not None:
                try:
                    popup.show_error(msg)
                except RuntimeError:
                    pass
            else:
                QMessageBox.critical(self, "Scan Failed", msg)

        self.run_background(
            f"Scanning {inst.name}",
            self.context.mod_scanner.scan_instance,
            inst,
            pass_progress=True,
            show_toast=not show_popup,
            on_progress=_prog,
            on_result=_done,
            on_error=_err,
        )

    def _refresh_all_pages(
        self,
        instance: Optional[MinecraftInstance],
        scan_result: Optional[ScanResult],
    ) -> None:
        self.dashboard_page.refresh(instance, scan_result)
        self.mod_manager_page.refresh(instance, scan_result)
        self.troubleshoot_page.refresh(instance, scan_result)
        self.updates_page.refresh(instance, scan_result)
        self.cleanup_page.refresh(instance, scan_result)
        self.resource_packs_page.refresh(instance, scan_result)
        self.settings_page.refresh()

    def closeEvent(self, event) -> None:
        for w in list(self._active_workers) + list(self._silent_workers):
            w.cancel()
        if self.context.mod_repository is not None:
            try:
                self.context.mod_repository.close()
            except Exception:
                pass
        super().closeEvent(event)
