"""Home / Dashboard page with proportional responsive scaling matching ModAnvil's reference layout."""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPaintEvent, QPixmap, QResizeEvent
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from core.paths import get_resource_path
from database.models import IssueSeverity, MinecraftInstance, ScanResult
from ui.icons import make_icon, render_svg_pixmap
from ui.theme import apply_neumorphic_shadow


class _ResponsiveArtLabel(QLabel):
    """Art label that grows proportionally with window size while allowing the window to shrink freely."""

    def __init__(self, base_min: int = 240, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._base_min = base_min
        self._target_size = base_min
        self.setAlignment(Qt.AlignCenter)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)

    def set_target_size(self, size: int) -> None:
        self._target_size = max(self._base_min, size)
        self.setMaximumSize(self._target_size, self._target_size)
        self.updateGeometry()

    def minimumSizeHint(self) -> QSize:
        return QSize(self._base_min, self._base_min)

    def sizeHint(self) -> QSize:
        return QSize(self._target_size, self._target_size)


class _CreeperWatermarkCard(QFrame):
    """Game Status card with a subtle dark pixelated creeper silhouette watermark."""

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("StatusCard")
        self.setCursor(Qt.PointingHandCursor)
        self._scale = 1.0
        self._target_size = QSize(314, 158)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)

    def set_responsive_size(self, width: int, height: int, scale: float) -> None:
        self._scale = scale
        self._target_size = QSize(width, height)
        self.setMinimumSize(min(280, width), min(142, height))
        self.setMaximumSize(width, height)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return self._target_size

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)
        c = QColor(255, 255, 255, 11)
        u = max(8, round(9 * self._scale))
        x0 = self.width() - (u * 8) - round(12 * self._scale)
        y0 = self.height() - (u * 7) - round(10 * self._scale)
        for bx, by, bw, bh in (
            (1, 1, 2, 2),
            (5, 1, 2, 2),
            (3, 3, 2, 2),
            (2, 4, 4, 2),
            (2, 6, 1, 1),
            (5, 6, 1, 1),
        ):
            painter.fillRect(x0 + bx * u, y0 + by * u, bw * u, bh * u, c)
        painter.end()


class _UpdatesStatusCard(QFrame):
    """Mod Updates card with a subtle translucent voxel grass block tucked cleanly into the bottom-right corner."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("StatusCard")
        self._scale = 1.0
        self._target_size = QSize(314, 158)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Preferred)
        self._source_pix: Optional[QPixmap] = None
        self._corner_pix: Optional[QPixmap] = None
        grass_path = get_resource_path("resources/grass_block.png")
        if grass_path.is_file():
            pm = QPixmap(str(grass_path))
            if not pm.isNull():
                self._source_pix = pm
                self._update_corner_pixmap(102)

    def _update_corner_pixmap(self, sz: int) -> None:
        if self._source_pix is not None:
            self._corner_pix = self._source_pix.scaled(
                sz, sz, Qt.KeepAspectRatio, Qt.SmoothTransformation
            )

    def set_responsive_size(self, width: int, height: int, scale: float) -> None:
        self._scale = scale
        self._target_size = QSize(width, height)
        self.setMinimumSize(min(280, width), min(142, height))
        self.setMaximumSize(width, height)
        self._update_corner_pixmap(round(104 * scale))
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        return self._target_size

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self._corner_pix is not None:
            painter = QPainter(self)
            painter.setRenderHint(QPainter.Antialiasing, True)
            clip = QPainterPath()
            clip.addRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 13.0, 13.0)
            painter.setClipPath(clip)
            painter.setOpacity(0.42)
            x = self.width() - self._corner_pix.width() + round(14 * self._scale)
            y = self.height() - self._corner_pix.height() + round(18 * self._scale)
            painter.drawPixmap(x, y, self._corner_pix)
            painter.end()


class QuickAccessTile(QFrame):
    """Clickable Quick Access action card that scales cleanly with window size."""

    clicked = Signal()

    def __init__(
        self,
        icon_name: str,
        title: str,
        subtitle: str,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self._target_h = 108
        self.setObjectName("QuickTile")
        self.setCursor(Qt.PointingHandCursor)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self.setMinimumHeight(98)
        apply_neumorphic_shadow(self, blur=8, offset_x=1, offset_y=2, alpha=55)

        self._row = QHBoxLayout(self)
        self._row.setContentsMargins(16, 14, 14, 14)
        self._row.setSpacing(13)

        self._icon_lbl = QLabel()
        self._icon_lbl.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        self._row.addWidget(self._icon_lbl)

        self._text_col = QVBoxLayout()
        self._text_col.setSpacing(5)
        self._t_lbl = QLabel(title)
        self._t_lbl.setWordWrap(True)
        self._s_lbl = QLabel(subtitle)
        self._s_lbl.setWordWrap(True)
        self._text_col.addWidget(self._t_lbl)
        self._text_col.addWidget(self._s_lbl)
        self._text_col.addStretch()
        self._row.addLayout(self._text_col, 1)

        self.apply_scale(1.0)

    def apply_scale(self, s: float) -> None:
        self._target_h = round(112 * s)
        self.setMaximumHeight(self._target_h)
        pad_x = round(18 * s)
        pad_y = round(15 * s)
        self._row.setContentsMargins(pad_x, pad_y, round(14 * s), pad_y)
        self._row.setSpacing(round(14 * s))
        self._text_col.setSpacing(round(6 * s))

        ic_sz = round(28 * s)
        self._icon_lbl.setPixmap(render_svg_pixmap(self._icon_name, size=ic_sz, color="#a2a8bf"))
        self._icon_lbl.setFixedWidth(ic_sz + 4)

        t_px = round(14.5 * s)
        s_px = round(12.2 * s)
        self._t_lbl.setStyleSheet(
            f"font-size: {t_px}px; font-weight: 700; color: #f0f2fa; line-height: 1.2;"
        )
        self._s_lbl.setStyleSheet(
            f"font-size: {s_px}px; color: #8c93a8; line-height: 1.32;"
        )
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        return QSize(200, self._target_h)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.clicked.emit()
        super().mousePressEvent(event)


class DashboardPage(QWidget):
    """Home screen scaling proportionally from 1240x700 up to maximized 1920x1080+."""

    def __init__(
        self,
        context: AppContext,
        on_scan_requested: Callable[[], None],
        on_navigate: Callable[[int], None],
        on_check_updates: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.on_scan_requested = on_scan_requested
        self.on_navigate = on_navigate
        self.on_check_updates = on_check_updates
        self._available_updates_count: Optional[int] = None
        self._health_kind: str = "healthy"
        self._last_scale: float = -1.0
        self._last_card_w: int = -1
        self._hero_source: Optional[QPixmap] = None
        self._grass_source: Optional[QPixmap] = None
        self._load_source_art()
        self._build_ui()
        self._apply_responsive_scale(1044, 648)

    def _load_source_art(self) -> None:
        hero_path = get_resource_path("resources/anvil_hero.png")
        if hero_path.is_file():
            pm = QPixmap(str(hero_path))
            if not pm.isNull():
                self._hero_source = pm
        grass_path = get_resource_path("resources/grass_block.png")
        if grass_path.is_file():
            pm = QPixmap(str(grass_path))
            if not pm.isNull():
                self._grass_source = pm

    def paintEvent(self, event: QPaintEvent) -> None:
        """Paint subtle obsidian dot-grid and faint voxel blocks in top-right corner."""
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, False)

        dot_color = QColor(184, 179, 255, 11)
        step = 24
        for x in range(16, self.width(), step):
            for y in range(16, self.height(), step):
                painter.fillRect(x, y, 2, 2, dot_color)

        s = self._last_scale if self._last_scale > 0 else 1.0
        sq = round(18 * s)
        for bx, by, alpha in (
            (1, 0, 18),
            (2, 0, 26),
            (3, 0, 14),
            (2, 1, 18),
            (3, 1, 12),
            (1, 2, 12),
        ):
            painter.fillRect(
                self.width() - (bx * sq) - 6,
                by * sq + 4,
                sq - 2,
                sq - 2,
                QColor(180, 185, 215, alpha),
            )
        painter.end()

    def _build_ui(self) -> None:
        self._root = QVBoxLayout(self)
        self._root.setContentsMargins(24, 20, 24, 20)
        self._root.setSpacing(18)

        # ==================== TOP ROW: PROPORTIONAL HERO + RIGHT STATUS STACK ====================
        self._top_row = QHBoxLayout()
        self._top_row.setSpacing(20)

        # --- Left Hero Section ---
        hero_wrap = QWidget()
        hero_wrap.setAttribute(Qt.WA_TranslucentBackground, True)
        self._hero_lay = QHBoxLayout(hero_wrap)
        self._hero_lay.setContentsMargins(0, 0, 0, 0)
        self._hero_lay.setSpacing(20)
        self._hero_lay.addStretch(1)

        self.hero_art_lbl = _ResponsiveArtLabel(base_min=235)
        self._hero_lay.addWidget(self.hero_art_lbl, 0, Qt.AlignVCenter)

        self._copy_col = QVBoxLayout()
        self._copy_col.setSpacing(0)
        self._copy_col.addStretch(1)

        self.hero_heading = QLabel()
        self.hero_heading.setTextFormat(Qt.RichText)
        self._copy_col.addWidget(self.hero_heading)

        self._copy_gap_1 = QWidget()
        self._copy_gap_1.setAttribute(Qt.WA_TranslucentBackground, True)
        self._copy_col.addWidget(self._copy_gap_1)

        self.lead_lbl = QLabel("Your all-in-one Minecraft mod assistant.")
        self._copy_col.addWidget(self.lead_lbl)

        self._copy_gap_2 = QWidget()
        self._copy_gap_2.setAttribute(Qt.WA_TranslucentBackground, True)
        self._copy_col.addWidget(self._copy_gap_2)

        self.desc_lbl = QLabel(
            "Detect issues, manage mods, and keep your\nmodded world running smoothly."
        )
        self._copy_col.addWidget(self.desc_lbl)

        self._copy_gap_3 = QWidget()
        self._copy_gap_3.setAttribute(Qt.WA_TranslucentBackground, True)
        self._copy_col.addWidget(self._copy_gap_3)

        self._cta_row = QHBoxLayout()
        self._cta_row.setSpacing(12)

        self.btn_rescan = QPushButton("  Scan My Mods   →")
        self.btn_rescan.setObjectName("HeroPrimaryButton")
        self.btn_rescan.setCursor(Qt.PointingHandCursor)
        self.btn_rescan.clicked.connect(self.on_scan_requested)
        self._cta_row.addWidget(self.btn_rescan)

        self.btn_open_mods = QPushButton("  Open Mod Manager")
        self.btn_open_mods.setObjectName("HeroSecondaryButton")
        self.btn_open_mods.setCursor(Qt.PointingHandCursor)
        self.btn_open_mods.clicked.connect(lambda: self.on_navigate(1))
        self._cta_row.addWidget(self.btn_open_mods)
        self._cta_row.addStretch()

        self._copy_col.addLayout(self._cta_row)
        self._copy_col.addStretch(1)
        self._hero_lay.addLayout(self._copy_col, 0)
        self._hero_lay.addStretch(1)

        self._top_row.addWidget(hero_wrap, 1)

        # --- Right Stacked Cards (~29% of content width, stacked vertically) ---
        self._right_col = QVBoxLayout()
        self._right_col.setSpacing(16)
        self._right_col.addStretch(1)

        # 1. Game Status Card
        self.status_card = _CreeperWatermarkCard()
        apply_neumorphic_shadow(self.status_card, blur=10, offset_x=2, offset_y=2, alpha=65)
        self.status_card.clicked.connect(lambda: self.on_navigate(self._status_nav_target))

        self._st_lay = QVBoxLayout(self.status_card)
        self._st_lay.setContentsMargins(18, 16, 18, 16)
        self._st_lay.setSpacing(12)

        st_hdr = QHBoxLayout()
        self.status_icon_lbl = QLabel()
        st_hdr.addWidget(self.status_icon_lbl)

        self.st_title = QLabel("Game Status")
        st_hdr.addWidget(self.st_title)
        st_hdr.addStretch()

        self.health_pill = QLabel("● Healthy")
        self.health_pill.setObjectName("HealthyPill")
        st_hdr.addWidget(self.health_pill)
        self._st_lay.addLayout(st_hdr)

        self._st_body_row = QHBoxLayout()
        self._st_body_row.setSpacing(10)
        self.status_check_icon = QLabel()
        self.status_check_icon.setAlignment(Qt.AlignTop)
        self._st_body_row.addWidget(self.status_check_icon)

        self.lbl_status_headline = QLabel("No critical issues detected!")
        self.lbl_status_headline.setWordWrap(True)
        self._st_body_row.addWidget(self.lbl_status_headline, 1)
        self._st_lay.addLayout(self._st_body_row)
        self._st_lay.addStretch()

        self._status_nav_target: int = 2
        self.btn_status_action = QPushButton("Troubleshoot   →")
        self.btn_status_action.setObjectName("LinkButton")
        self.btn_status_action.setCursor(Qt.PointingHandCursor)
        self.btn_status_action.clicked.connect(lambda: self.on_navigate(self._status_nav_target))
        self._st_lay.addWidget(self.btn_status_action, 0, Qt.AlignLeft)

        self._right_col.addWidget(self.status_card)

        # 2. Mod Updates Card
        self.updates_card = _UpdatesStatusCard()
        apply_neumorphic_shadow(self.updates_card, blur=10, offset_x=2, offset_y=2, alpha=65)

        self._up_lay = QVBoxLayout(self.updates_card)
        self._up_lay.setContentsMargins(18, 16, 18, 16)
        self._up_lay.setSpacing(10)

        up_hdr = QHBoxLayout()
        self.up_icon = QLabel()
        up_hdr.addWidget(self.up_icon)

        self.up_title = QLabel("Mod Updates")
        up_hdr.addWidget(self.up_title)
        up_hdr.addStretch()

        self.update_badge = QLabel("0")
        self.update_badge.setObjectName("UpdateCountBadge")
        self.update_badge.setAlignment(Qt.AlignCenter)
        up_hdr.addWidget(self.update_badge)
        self._up_lay.addLayout(up_hdr)

        self.lbl_updates_desc = QLabel(
            "New versions may be available for\nsome of your installed mods."
        )
        self.lbl_updates_desc.setWordWrap(True)
        self._up_lay.addWidget(self.lbl_updates_desc)
        self._up_lay.addStretch()

        self.btn_view_updates = QPushButton("View Updates   →")
        self.btn_view_updates.setObjectName("LinkButton")
        self.btn_view_updates.setCursor(Qt.PointingHandCursor)
        self.btn_view_updates.clicked.connect(self._open_updates)
        self._up_lay.addWidget(self.btn_view_updates, 0, Qt.AlignLeft)

        self._right_col.addWidget(self.updates_card)
        self._right_col.addStretch(1)
        self._top_row.addLayout(self._right_col, 0)
        self._root.addLayout(self._top_row, 1)

        # ==================== BOTTOM PANEL: QUICK ACCESS ====================
        qa_container = QFrame()
        qa_container.setObjectName("QuickAccessContainer")
        apply_neumorphic_shadow(qa_container, blur=10, offset_x=2, offset_y=2, alpha=60)
        self._qa_lay = QVBoxLayout(qa_container)
        self._qa_lay.setContentsMargins(20, 14, 20, 16)
        self._qa_lay.setSpacing(12)

        qa_hdr = QHBoxLayout()
        self.qa_icon = QLabel()
        qa_hdr.addWidget(self.qa_icon)

        self.qa_title = QLabel("Quick Access")
        qa_hdr.addWidget(self.qa_title)
        qa_hdr.addStretch()

        self.btn_see_all = QPushButton("See all  →")
        self.btn_see_all.setObjectName("LinkButton")
        self.btn_see_all.setCursor(Qt.PointingHandCursor)
        self.btn_see_all.clicked.connect(lambda: self.on_navigate(1))
        qa_hdr.addWidget(self.btn_see_all)
        self._qa_lay.addLayout(qa_hdr)

        self._tiles_row = QHBoxLayout()
        self._tiles_row.setSpacing(14)

        t_manage = QuickAccessTile(
            "cube", "Manage\nMods", "Install, remove,\nand organize mods."
        )
        t_manage.clicked.connect(lambda: self.on_navigate(1))

        t_trouble = QuickAccessTile(
            "wrench", "Troubleshoot\nErrors", "Find and fix mod\nissues easily."
        )
        t_trouble.clicked.connect(lambda: self.on_navigate(2))

        t_updates = QuickAccessTile(
            "updates", "Check for\nUpdates", "Keep your mods\nup to date."
        )
        t_updates.clicked.connect(self._open_updates)

        t_cleanup = QuickAccessTile(
            "cleanup", "Clean Unused\nDependencies", "Remove what you\ndon't need."
        )
        t_cleanup.clicked.connect(lambda: self.on_navigate(4))

        self._quick_tiles = [t_manage, t_trouble, t_updates, t_cleanup]
        for tile in self._quick_tiles:
            self._tiles_row.addWidget(tile, 1)

        self._qa_lay.addLayout(self._tiles_row)
        self._root.addWidget(qa_container, 0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        sz = event.size()
        if sz.width() > 300 and sz.height() > 250:
            self._apply_responsive_scale(sz.width(), sz.height())

    def _apply_responsive_scale(self, width: int, height: int) -> None:
        """Proportionally scale hero art, typography, right cards, and Quick Access tiles to window size."""
        s = max(0.96, min(1.56, min(width / 1040.0, height / 640.0)))
        s = round(s * 50) / 50.0  # quantize to 0.02 steps for flicker-free resizing
        card_w = min(max(round(314 * s), round(width * 0.285)), 505)
        if abs(s - self._last_scale) < 0.015 and abs(card_w - self._last_card_w) < 6:
            return
        self._last_scale = s
        self._last_card_w = card_w

        # Outer margins & spacing (lift Quick Access comfortably off the bottom edge and closer to hero/cards)
        mx = round(24 * s)
        mt = round(16 * s)
        mb = round(42 * s)
        self._root.setContentsMargins(mx, mt, mx, mb)
        self._root.setSpacing(round(14 * s))
        self._top_row.setSpacing(round(20 * s))
        self._hero_lay.setSpacing(round(22 * s))
        self._right_col.setSpacing(round(16 * s))

        # Hero Anvil artwork
        anvil_sz = round(282 * s)
        self.hero_art_lbl.set_target_size(anvil_sz)
        if self._hero_source is not None:
            self.hero_art_lbl.setPixmap(
                self._hero_source.scaled(
                    anvil_sz - 4, anvil_sz - 4, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
        else:
            self.hero_art_lbl.setPixmap(
                render_svg_pixmap("anvil", size=round(160 * s), color="#b8b3ff")
            )

        # Hero typography & spacing
        wel_px = round(27 * s)
        brand_px = round(56 * s)
        self.hero_heading.setText(
            f"<div style='line-height: 1.05;'>"
            f"<div style='font-size:{wel_px}px; font-weight:500; color:#cdd2e4; margin-bottom:2px;'>Welcome to</div>"
            f"<div style='font-size:{brand_px}px; font-weight:800;'>"
            f"<span style='color:#ffffff;'>Mod</span>"
            f"<span style='color:#c6c1ff;'>Anvil</span>"
            f"</div></div>"
        )
        self._copy_gap_1.setFixedHeight(round(8 * s))
        self._copy_gap_2.setFixedHeight(round(6 * s))
        self._copy_gap_3.setFixedHeight(round(20 * s))

        self.lead_lbl.setStyleSheet(
            f"font-size: {round(16 * s)}px; font-weight: 500; color: #dce0ec;"
        )
        self.desc_lbl.setStyleSheet(
            f"font-size: {round(13.8 * s)}px; color: #8c93a8; line-height: 1.42;"
        )

        # Hero CTA buttons
        btn_h = round(46 * s)
        btn_font = round(14 * s)
        btn_ic = round(17 * s)
        btn_pad = round(20 * s)
        self._cta_row.setSpacing(round(12 * s))
        self.btn_rescan.setFixedHeight(btn_h)
        self.btn_rescan.setIcon(make_icon("search", size=btn_ic, color="#11121a"))
        self.btn_rescan.setIconSize(QSize(btn_ic, btn_ic))
        self.btn_rescan.setStyleSheet(
            f"QPushButton#HeroPrimaryButton {{ font-size: {btn_font}px; padding: 0px {btn_pad}px; border-radius: {round(10 * s)}px; }}"
        )
        self.btn_open_mods.setFixedHeight(btn_h)
        self.btn_open_mods.setIcon(make_icon("folder", size=btn_ic, color="#d7dbe8"))
        self.btn_open_mods.setIconSize(QSize(btn_ic, btn_ic))
        self.btn_open_mods.setStyleSheet(
            f"QPushButton#HeroSecondaryButton {{ font-size: {btn_font}px; padding: 0px {round(18 * s)}px; border-radius: {round(10 * s)}px; }}"
        )

        # Right Status Cards
        card_h = round(162 * s)
        self.status_card.set_responsive_size(card_w, card_h, s)
        self.updates_card.set_responsive_size(card_w, card_h, s)

        c_px = round(19 * s)
        c_py = round(17 * s)
        self._st_lay.setContentsMargins(c_px, c_py, c_px, c_py)
        self._st_lay.setSpacing(round(10 * s))
        self._st_body_row.setSpacing(round(11 * s))
        self._up_lay.setContentsMargins(c_px, c_py, c_px, c_py)
        self._up_lay.setSpacing(round(10 * s))

        grass_sz = round(32 * s)
        if self._grass_source is not None:
            self.status_icon_lbl.setPixmap(
                self._grass_source.scaled(
                    grass_sz, grass_sz, Qt.KeepAspectRatio, Qt.SmoothTransformation
                )
            )
        else:
            self.status_icon_lbl.setPixmap(render_svg_pixmap("cube", size=grass_sz, color="#58c775"))

        card_title_px = round(15.5 * s)
        self.st_title.setStyleSheet(f"font-size: {card_title_px}px; font-weight: 700; color: #f0f2fa;")
        self.up_title.setStyleSheet(f"font-size: {card_title_px}px; font-weight: 700; color: #f0f2fa;")
        self.up_icon.setPixmap(render_svg_pixmap("updates", size=round(24 * s), color="#d7dbe8"))

        pill_px = round(12 * s)
        self.health_pill.setStyleSheet(
            f"font-size: {pill_px}px; padding: {round(3 * s)}px {round(11 * s)}px; border-radius: {round(11 * s)}px;"
        )
        self._refresh_status_icon()

        self.lbl_status_headline.setStyleSheet(
            f"font-size: {round(13.8 * s)}px; font-weight: 600; color: #eceef6; line-height: 1.35;"
        )

        badge_d = round(25 * s)
        self.update_badge.setFixedSize(badge_d, badge_d)
        self.update_badge.setStyleSheet(
            f"QLabel#UpdateCountBadge {{ border-radius: {badge_d // 2}px; font-size: {round(12.5 * s)}px; }}"
        )
        self.lbl_updates_desc.setStyleSheet(
            f"font-size: {round(13.2 * s)}px; color: #9aa1b6; line-height: 1.38;"
        )
        link_px = round(13 * s)
        self.btn_status_action.setStyleSheet(f"QPushButton#LinkButton {{ font-size: {link_px}px; }}")
        self.btn_view_updates.setStyleSheet(f"QPushButton#LinkButton {{ font-size: {link_px}px; }}")

        # Bottom Quick Access Panel
        self._qa_lay.setContentsMargins(round(20 * s), round(15 * s), round(20 * s), round(17 * s))
        self._qa_lay.setSpacing(round(14 * s))
        self._tiles_row.setSpacing(round(16 * s))
        self.qa_icon.setPixmap(render_svg_pixmap("chart", size=round(19 * s), color="#c5c0ff"))
        self.qa_title.setStyleSheet(f"font-size: {card_title_px}px; font-weight: 700; color: #f0f2fa;")
        self.btn_see_all.setStyleSheet(f"QPushButton#LinkButton {{ font-size: {link_px}px; }}")

        for tile in self._quick_tiles:
            tile.apply_scale(s)

    def _refresh_status_icon(self) -> None:
        s = self._last_scale if self._last_scale > 0 else 1.0
        ic_sz = round(21 * s)
        if self._health_kind == "healthy":
            self.status_check_icon.setPixmap(render_svg_pixmap("check_circle", size=ic_sz, color="#4ade80"))
        elif self._health_kind == "error":
            self.status_check_icon.setPixmap(render_svg_pixmap("alert_circle", size=ic_sz, color="#f28b9c"))
        else:
            self.status_check_icon.setPixmap(render_svg_pixmap("alert_circle", size=ic_sz, color="#f6c177"))

    def _open_updates(self) -> None:
        self.on_navigate(3)
        if self.on_check_updates:
            self.on_check_updates()

    def set_available_updates_count(self, count: int) -> None:
        """Update the Mod Updates card badge and copy when an update check completes."""
        self._available_updates_count = count
        self.update_badge.setText(str(count))
        if count > 0:
            self.lbl_updates_desc.setText(
                f"New versions are available for\n{count} of your installed mod(s)."
            )
        else:
            self.lbl_updates_desc.setText("All matched mods are up to date\nfor this instance.")

    def refresh(
        self,
        instance: Optional[MinecraftInstance],
        scan_result: Optional[ScanResult],
    ) -> None:
        if instance is None:
            self._set_health_state(
                "warn",
                "● No Instance",
                "No Minecraft instance selected.",
                link_text="Configure Instance   →",
                nav_target=5,
            )
            return

        if scan_result is None:
            self._set_health_state(
                "healthy",
                "● Ready",
                "Ready to scan your mods.",
                link_text="Troubleshoot   →",
                nav_target=2,
            )
            return

        real_issues = [i for i in scan_result.issues if i.code != "missing_mods_dir"]
        critical_or_error = [
            i for i in real_issues if i.severity in (IssueSeverity.CRITICAL, IssueSeverity.ERROR)
        ]

        if not real_issues:
            self._set_health_state(
                "healthy",
                "● Healthy",
                "No critical issues detected!",
                link_text="Troubleshoot   →",
                nav_target=2,
            )
        elif critical_or_error:
            top = critical_or_error[0].title
            self._set_health_state(
                "error",
                f"● {len(real_issues)} Issue{'s' if len(real_issues) != 1 else ''}",
                top,
                link_text="Fix Issues   →",
                nav_target=2,
            )
        else:
            self._set_health_state(
                "warn",
                f"● {len(real_issues)} Warning{'s' if len(real_issues) != 1 else ''}",
                real_issues[0].title,
                link_text="Review Warnings   →",
                nav_target=2,
            )

    def _set_health_state(
        self,
        kind: str,
        pill_text: str,
        headline: str,
        *,
        link_text: str = "Troubleshoot   →",
        nav_target: int = 2,
    ) -> None:
        self._health_kind = kind
        self._status_nav_target = nav_target
        self.health_pill.setText(pill_text)
        if kind == "healthy":
            self.health_pill.setObjectName("HealthyPill")
        elif kind == "error":
            self.health_pill.setObjectName("ErrorPill")
        else:
            self.health_pill.setObjectName("WarnPill")
        self.health_pill.style().unpolish(self.health_pill)
        self.health_pill.style().polish(self.health_pill)
        self._refresh_status_icon()
        self.lbl_status_headline.setText(headline)
        self.btn_status_action.setText(link_text)
