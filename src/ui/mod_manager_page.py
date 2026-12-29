"""Mod Manager page: sleek obsidian/lavender installed mods view and Modrinth browser."""

from __future__ import annotations

import html
import json
import os
import tomllib
import zipfile
from pathlib import Path
from typing import Any, Callable, Optional

from PySide6.QtCore import QEasingCurve, QPoint, QRect, QRectF, QSize, Qt, QThreadPool, QVariantAnimation, Signal
from PySide6.QtGui import QColor, QIcon, QLinearGradient, QPainter, QPainterPath, QPaintEvent, QPixmap
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLayout,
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
from core.paths import get_staging_dir
from database.models import (
    InstallOrigin,
    MinecraftInstance,
    ModMetadata,
    RepoProject,
    RepoVersion,
    ScanResult,
)
from ui.dialogs import ModAnvilMessageBox as QMessageBox
from ui.icons import make_icon, render_svg_pixmap
from ui.theme import apply_neumorphic_shadow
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


def _fmt_downloads(n: int) -> str:
    if n >= 1_000_000:
        return f"{n / 1_000_000:.1f}M"
    if n >= 1_000:
        return f"{n / 1_000:.1f}K"
    return str(n)


def _fmt_size(num_bytes: int) -> str:
    if num_bytes >= 1024 * 1024:
        return f"{num_bytes / (1024 * 1024):.2f} MB"
    if num_bytes >= 1024:
        return f"{num_bytes / 1024:.1f} KB"
    return f"{num_bytes} B"


def _make_rounded_table_icon(pm: Optional[QPixmap], size: int = 26) -> QIcon:
    """Render a crisp 2x high-DPI rounded mod logo icon for table rows."""
    dpr = 2
    px = size * dpr
    canvas = QPixmap(px, px)
    canvas.fill(Qt.transparent)
    painter = QPainter(canvas)
    painter.setRenderHint(QPainter.Antialiasing, True)
    painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

    rect = QRectF(1.0, 1.0, px - 2.0, px - 2.0)
    radius = 6.0 * dpr
    clip = QPainterPath()
    clip.addRoundedRect(rect, radius, radius)
    painter.fillPath(clip, QColor("#1a1d2a"))

    if pm is not None and not pm.isNull():
        painter.save()
        painter.setClipPath(clip)
        scaled = pm.scaled(px, px, Qt.KeepAspectRatioByExpanding, Qt.SmoothTransformation)
        sx = (scaled.width() - px) // 2
        sy = (scaled.height() - px) // 2
        painter.drawPixmap(0, 0, scaled, sx, sy, px, px)
        painter.restore()
    else:
        fb_sz = int(size * 0.56)
        fb = render_svg_pixmap("cube", size=fb_sz, color="#a8a2f5")
        fb_logical_w = fb.width() / fb.devicePixelRatio()
        fb_logical_h = fb.height() / fb.devicePixelRatio()
        painter.save()
        painter.scale(dpr, dpr)
        painter.drawPixmap(
            int((size - fb_logical_w) / 2),
            int((size - fb_logical_h) / 2),
            fb,
        )
        painter.restore()

    painter.setPen(QColor("#2c3147"))
    painter.drawPath(clip)
    painter.end()
    canvas.setDevicePixelRatio(float(dpr))
    icon = QIcon()
    icon.addPixmap(canvas, QIcon.Normal, QIcon.Off)
    icon.addPixmap(canvas, QIcon.Selected, QIcon.Off)
    return icon


def _extract_jar_icon_bytes(file_path: str) -> Optional[bytes]:
    """Safely read an embedded mod logo PNG/WebP/JPG from a local JAR archive without executing it."""
    if not file_path:
        return None
    path = Path(file_path)
    if not path.is_file():
        return None
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            icon_candidates: list[str] = []

            if "fabric.mod.json" in names:
                try:
                    data = json.loads(zf.read("fabric.mod.json").decode("utf-8", errors="replace"))
                    ic = data.get("icon")
                    if isinstance(ic, str) and ic.strip():
                        icon_candidates.append(ic.strip())
                    elif isinstance(ic, dict):
                        # Pick largest resolution entry
                        ordered = sorted(
                            ((int(k) if str(k).isdigit() else 0, str(v).strip()) for k, v in ic.items()),
                            reverse=True,
                        )
                        icon_candidates.extend(v for _, v in ordered if v)
                except Exception:
                    pass

            if not icon_candidates and "quilt.mod.json" in names:
                try:
                    data = json.loads(zf.read("quilt.mod.json").decode("utf-8", errors="replace"))
                    ic = (data.get("quilt_loader") or {}).get("metadata", {}).get("icon")
                    if isinstance(ic, str) and ic.strip():
                        icon_candidates.append(ic.strip())
                    elif isinstance(ic, dict):
                        ordered = sorted(
                            ((int(k) if str(k).isdigit() else 0, str(v).strip()) for k, v in ic.items()),
                            reverse=True,
                        )
                        icon_candidates.extend(v for _, v in ordered if v)
                except Exception:
                    pass

            if not icon_candidates:
                for toml_name in ("META-INF/neoforge.mods.toml", "META-INF/mods.toml"):
                    if toml_name in names:
                        try:
                            tdata = tomllib.loads(zf.read(toml_name).decode("utf-8", errors="replace"))
                            for mod_entry in tdata.get("mods") or []:
                                if isinstance(mod_entry, dict) and mod_entry.get("logoFile"):
                                    icon_candidates.append(str(mod_entry["logoFile"]).strip())
                            if tdata.get("logoFile"):
                                icon_candidates.append(str(tdata["logoFile"]).strip())
                        except Exception:
                            pass

            for raw_cand in icon_candidates:
                cand = raw_cand.lstrip("/")
                if ".." in cand.split("/"):
                    continue
                if cand in names:
                    info = zf.getinfo(cand)
                    if 0 < info.file_size <= 2 * 1024 * 1024:
                        return zf.read(cand)
    except Exception:
        return None
    return None


class _FlowLayout(QLayout):
    """Responsive wrapping layout for rounded dependency pill chips."""

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        h_spacing: int = 6,
        v_spacing: int = 6,
    ) -> None:
        super().__init__(parent)
        self._items: list[Any] = []
        self._h_space = h_spacing
        self._v_space = v_spacing
        self.setContentsMargins(0, 0, 0, 0)

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items[index]
        return None

    def takeAt(self, index: int):
        if 0 <= index < len(self._items):
            return self._items.pop(index)
        return None

    def expandingDirections(self) -> Qt.Orientations:
        return Qt.Orientations(0)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._do_layout(QRect(0, 0, max(width, 40), 0), test_only=True)

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._do_layout(rect, test_only=False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        size = QSize()
        for item in self._items:
            size = size.expandedTo(item.minimumSize())
        m = self.contentsMargins()
        size += QSize(m.left() + m.right(), m.top() + m.bottom())
        return size

    def clear(self) -> None:
        while self._items:
            item = self.takeAt(0)
            w = item.widget() if item is not None else None
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

    def _do_layout(self, rect: QRect, *, test_only: bool) -> int:
        m = self.contentsMargins()
        eff = rect.adjusted(m.left(), m.top(), -m.right(), -m.bottom())
        x = eff.x()
        y = eff.y()
        line_h = 0
        avail_w = max(eff.width(), 40)

        for item in self._items:
            hint = item.sizeHint()
            iw = min(hint.width(), avail_w)
            ih = hint.height()
            next_x = x + iw + self._h_space
            if next_x - self._h_space > eff.right() + 1 and line_h > 0:
                x = eff.x()
                y = y + line_h + self._v_space
                next_x = x + iw + self._h_space
                line_h = 0
            if not test_only:
                item.setGeometry(QRect(QPoint(x, y), QSize(iw, ih)))
            x = next_x
            line_h = max(line_h, ih)

        return y + line_h - rect.y() + m.bottom()


class _DependencySection(QWidget):
    """Labeled dependency group with count badge and clean wrapping pill chips."""

    _STYLES = {
        "required": (
            "background-color: #211f3d; border: 1px solid #393469; color: #dcd8ff; "
            "border-radius: 7px; padding: 3px 9px; font-size: 11.5px;",
            "#a29be6",
        ),
        "optional": (
            "background-color: #191d2b; border: 1px solid #2b3147; color: #c4cce0; "
            "border-radius: 7px; padding: 3px 9px; font-size: 11.5px;",
            "#8890ab",
        ),
        "incompatible": (
            "background-color: #2e161d; border: 1px solid #592635; color: #f7a8b6; "
            "border-radius: 7px; padding: 3px 9px; font-size: 11.5px;",
            "#db7f90",
        ),
    }

    def __init__(self, title: str, tone: str = "required", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._tone = tone
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(7)

        hdr = QHBoxLayout()
        hdr.setContentsMargins(0, 0, 0, 0)
        hdr.setSpacing(6)

        lbl = QLabel(title)
        lbl.setStyleSheet("font-size: 12px; font-weight: 700; color: #a8b0c7;")
        hdr.addWidget(lbl)

        self._count_pill = QLabel("0")
        self._count_pill.setStyleSheet(
            "background-color: #1b1e2b; border: 1px solid #2a2f42; color: #959db5; "
            "border-radius: 8px; padding: 1px 7px; font-size: 10.5px; font-weight: 700;"
        )
        hdr.addWidget(self._count_pill)
        hdr.addStretch(1)
        lay.addLayout(hdr)

        self._empty_lbl = QLabel("None")
        self._empty_lbl.setStyleSheet("font-size: 12px; color: #676e85; padding-left: 2px;")
        lay.addWidget(self._empty_lbl)

        self._chips_host = QWidget()
        self._chips_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._flow = _FlowLayout(self._chips_host, h_spacing=6, v_spacing=6)
        lay.addWidget(self._chips_host)

    def set_dependencies(self, deps: list[tuple[str, str]]) -> None:
        self._flow.clear()
        self._count_pill.setText(str(len(deps)))
        self._count_pill.setVisible(len(deps) > 0)
        self._empty_lbl.setVisible(len(deps) == 0)
        self._chips_host.setVisible(len(deps) > 0)

        chip_css, range_fg = self._STYLES.get(self._tone, self._STYLES["required"])
        for mod_id, ver_range in deps:
            vr = (ver_range or "*").strip()
            chip = QLabel()
            chip.setTextFormat(Qt.RichText)
            chip.setStyleSheet(chip_css)
            chip.setTextInteractionFlags(Qt.TextSelectableByMouse)
            if vr and vr != "*":
                chip.setText(
                    f"<b>{html.escape(mod_id)}</b> "
                    f"<span style='color:{range_fg};'>{html.escape(vr)}</span>"
                )
            else:
                chip.setText(f"<b>{html.escape(mod_id)}</b>")
            chip.setToolTip(f"{mod_id} ({vr})")
            self._flow.addWidget(chip)

        self._chips_host.updateGeometry()
        self.updateGeometry()


class _ScrollFriendlyTable(QTableWidget):
    """QTableWidget that smoothly forwards wheel scrolling to an enclosing QScrollArea."""

    def _find_parent_scroll(self) -> Optional[QScrollArea]:
        parent = self.parentWidget()
        while parent is not None:
            if isinstance(parent, QScrollArea):
                return parent
            parent = parent.parentWidget()
        return None

    def wheelEvent(self, event) -> None:
        sb = self.verticalScrollBar()
        dy = event.angleDelta().y()
        pass_to_parent = (
            self.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
            or sb is None
            or sb.maximum() <= sb.minimum()
            or (dy > 0 and sb.value() <= sb.minimum())
            or (dy < 0 and sb.value() >= sb.maximum())
        )
        if pass_to_parent:
            parent_scroll = self._find_parent_scroll()
            if parent_scroll is not None:
                psb = parent_scroll.verticalScrollBar()
                if psb is not None:
                    # Standard 120 delta = 3 lines (~60px) smooth scroll step
                    step = int(-dy / 120.0 * 64) if dy else 0
                    if step == 0 and dy != 0:
                        step = -24 if dy > 0 else 24
                    psb.setValue(psb.value() + step)
                    event.accept()
                    return
            event.ignore()
            return
        super().wheelEvent(event)


class _RoundedModIcon(QLabel):
    """Crisp 48x48 rounded mod icon loaded asynchronously from Modrinth CDN."""

    def __init__(self, size: int = 48, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._size = size
        self._pixmap: Optional[QPixmap] = None
        self.setFixedSize(size, size)

    def clear_icon(self) -> None:
        self._pixmap = None
        self.update()

    def set_icon_pixmap(self, pm: Optional[QPixmap]) -> None:
        self._pixmap = pm if (pm is not None and not pm.isNull()) else None
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 10.0, 10.0)
        painter.fillPath(clip, QColor("#1a1d2a"))

        if self._pixmap is not None:
            painter.save()
            painter.setClipPath(clip)
            scaled = self._pixmap.scaled(
                self.width(),
                self.height(),
                Qt.KeepAspectRatioByExpanding,
                Qt.SmoothTransformation,
            )
            sx = (scaled.width() - self.width()) // 2
            sy = (scaled.height() - self.height()) // 2
            painter.drawPixmap(0, 0, scaled, sx, sy, self.width(), self.height())
            painter.restore()
        else:
            fallback = render_svg_pixmap("cube", size=22, color="#b8b3ff")
            fx = (self.width() - 22) // 2
            fy = (self.height() - 22) // 2
            painter.drawPixmap(fx, fy, fallback)

        painter.setPen(QColor("#2b2f45"))
        painter.drawPath(clip)
        painter.end()


class _ModGalleryBanner(QFrame):
    """Rounded aspect-fill Modrinth sample screenshot banner with smooth prev/next browsing."""

    image_index_changed = Signal(int)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("ModGalleryBanner")
        self.setFixedHeight(176)
        self._urls: list[str] = []
        self._index: int = 0
        self._current_pm: Optional[QPixmap] = None
        self._prev_pm: Optional[QPixmap] = None
        self._fade_t: float = 1.0
        self._loading: bool = False
        self._fade_anim: Optional[QVariantAnimation] = None

        overlay = QVBoxLayout(self)
        overlay.setContentsMargins(10, 10, 10, 10)
        overlay.setSpacing(0)
        overlay.addStretch(1)

        nav_row = QHBoxLayout()
        nav_row.setContentsMargins(0, 0, 0, 0)

        btn_css = (
            "QPushButton { background-color: rgba(14, 16, 24, 185); border: 1px solid rgba(200, 196, 255, 65); "
            "border-radius: 15px; padding: 0px; }"
            "QPushButton:hover { background-color: rgba(34, 32, 58, 225); border-color: #c5c0ff; }"
        )
        self.btn_prev = QPushButton()
        self.btn_prev.setFixedSize(30, 30)
        self.btn_prev.setIcon(make_icon("chevron_left", size=16, color="#f2f4fb"))
        self.btn_prev.setIconSize(QSize(16, 16))
        self.btn_prev.setStyleSheet(btn_css)
        self.btn_prev.setCursor(Qt.PointingHandCursor)
        self.btn_prev.clicked.connect(self._go_prev)

        self.btn_next = QPushButton()
        self.btn_next.setFixedSize(30, 30)
        self.btn_next.setIcon(make_icon("chevron_right", size=16, color="#f2f4fb"))
        self.btn_next.setIconSize(QSize(16, 16))
        self.btn_next.setStyleSheet(btn_css)
        self.btn_next.setCursor(Qt.PointingHandCursor)
        self.btn_next.clicked.connect(self._go_next)

        nav_row.addWidget(self.btn_prev, 0, Qt.AlignLeft | Qt.AlignVCenter)
        nav_row.addStretch(1)
        nav_row.addWidget(self.btn_next, 0, Qt.AlignRight | Qt.AlignVCenter)
        overlay.addLayout(nav_row)

        overlay.addStretch(1)

        foot_row = QHBoxLayout()
        foot_row.setContentsMargins(0, 0, 0, 0)
        foot_row.addStretch(1)
        self.lbl_counter = QLabel("")
        self.lbl_counter.setStyleSheet(
            "QLabel { background-color: rgba(14, 16, 24, 195); color: #e6e8f4; "
            "border: 1px solid rgba(195, 190, 255, 55); border-radius: 9px; "
            "padding: 2px 8px; font-size: 11px; font-weight: 600; }"
        )
        foot_row.addWidget(self.lbl_counter, 0, Qt.AlignRight | Qt.AlignBottom)
        overlay.addLayout(foot_row)

        self.setVisible(False)

    def configure_urls(self, urls: list[str]) -> None:
        self._urls = list(urls)
        self._index = 0
        self._current_pm = None
        self._prev_pm = None
        self._fade_t = 1.0
        has_any = bool(self._urls)
        self._loading = has_any
        self.setVisible(has_any)
        multi = len(self._urls) > 1
        self.btn_prev.setVisible(multi)
        self.btn_next.setVisible(multi)
        self.lbl_counter.setVisible(multi)
        if multi:
            self.lbl_counter.setText(f"1 / {len(self._urls)}")
        self.update()

    def current_url(self) -> str:
        if 0 <= self._index < len(self._urls):
            return self._urls[self._index]
        return ""

    def set_loading(self) -> None:
        self._loading = True
        self.update()

    def set_pixmap(self, pm: Optional[QPixmap]) -> None:
        self._loading = False
        if pm is None or pm.isNull():
            self.update()
            return
        self._prev_pm = self._current_pm
        self._current_pm = pm
        if self._fade_anim is not None:
            self._fade_anim.stop()
        anim = QVariantAnimation(self)
        anim.setDuration(190)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)

        def _tick(val: float) -> None:
            self._fade_t = float(val)
            self.update()

        anim.valueChanged.connect(_tick)
        self._fade_anim = anim
        anim.start()

    def _go_prev(self) -> None:
        if len(self._urls) <= 1:
            return
        self._index = (self._index - 1) % len(self._urls)
        self.lbl_counter.setText(f"{self._index + 1} / {len(self._urls)}")
        self.image_index_changed.emit(self._index)

    def _go_next(self) -> None:
        if len(self._urls) <= 1:
            return
        self._index = (self._index + 1) % len(self._urls)
        self.lbl_counter.setText(f"{self._index + 1} / {len(self._urls)}")
        self.image_index_changed.emit(self._index)

    def _draw_cover_pixmap(self, painter: QPainter, pm: QPixmap) -> None:
        scaled = pm.scaled(
            self.width(),
            self.height(),
            Qt.KeepAspectRatioByExpanding,
            Qt.SmoothTransformation,
        )
        sx = max(0, (scaled.width() - self.width()) // 2)
        sy = max(0, (scaled.height() - self.height()) // 2)
        painter.drawPixmap(0, 0, scaled, sx, sy, self.width(), self.height())

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        rect = QRectF(0.5, 0.5, self.width() - 1.0, self.height() - 1.0)
        clip = QPainterPath()
        clip.addRoundedRect(rect, 10.0, 10.0)
        painter.fillPath(clip, QColor("#10121b"))

        painter.save()
        painter.setClipPath(clip)
        if self._prev_pm is not None and self._fade_t < 1.0:
            painter.setOpacity(1.0 - self._fade_t)
            self._draw_cover_pixmap(painter, self._prev_pm)
        if self._current_pm is not None:
            painter.setOpacity(self._fade_t)
            self._draw_cover_pixmap(painter, self._current_pm)
            # Subtle dark gradient near bottom edge so counter pill pops cleanly
            painter.setOpacity(1.0)
            scrim = QLinearGradient(0, self.height() * 0.55, 0, self.height())
            scrim.setColorAt(0.0, QColor(10, 12, 18, 0))
            scrim.setColorAt(1.0, QColor(10, 12, 18, 135))
            painter.fillRect(self.rect(), scrim)
        elif self._loading:
            painter.setPen(QColor("#8289a1"))
            painter.drawText(self.rect(), Qt.AlignCenter, "Loading preview...")
        painter.restore()

        painter.setPen(QColor("#262a3d"))
        painter.drawPath(clip)
        painter.end()


class ModManagerPage(QWidget):
    """Built-in mod manager with local management and Modrinth repository browser."""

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
        self._mods: list[ModMetadata] = []
        self._filtered_mods: list[ModMetadata] = []
        self._search_results: list[RepoProject] = []
        self._selected_project: Optional[RepoProject] = None
        self._project_versions: list[RepoVersion] = []
        self._image_workers: list[FunctionWorker] = []
        self._pixmap_cache: dict[str, QPixmap] = {}
        self._table_icon_cache: dict[str, QIcon] = {}
        self._installed_pixmap_cache: dict[str, QPixmap] = {}
        self._installed_icon_cache: dict[str, QIcon] = {}
        self._fallback_table_icon: QIcon = _make_rounded_table_icon(None, size=26)
        self._installed_project_cache: dict[str, Optional[RepoProject]] = {}
        self._selected_installed_key: str = ""
        self._mr_loaded_filter_key: Optional[tuple[Optional[str], Optional[str]]] = None
        self._mr_loading_filter_key: Optional[tuple[Optional[str], Optional[str]]] = None
        self._mr_search_seq: int = 0
        self._mr_ver_seq: int = 0
        self._mr_silent_select: bool = False
        self._inst_prefetch_seq: int = 0
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*PAGE_MARGINS)
        root.setSpacing(PAGE_SPACING)

        self.btn_install_local = QPushButton("  Install Local JAR")
        self.btn_install_local.setObjectName("PrimaryButton")
        self.btn_install_local.setIcon(make_icon("plus", size=15, color="#11121a"))
        self.btn_install_local.setCursor(Qt.PointingHandCursor)
        self.btn_install_local.clicked.connect(self._install_local_jar)

        self.btn_open_folder = QPushButton("  Open Folder")
        self.btn_open_folder.setIcon(make_icon("folder", size=15, color="#cfd5e6"))
        self.btn_open_folder.setCursor(Qt.PointingHandCursor)
        self.btn_open_folder.clicked.connect(self._open_mods_folder)

        self.btn_refresh = QPushButton("  Rescan")
        self.btn_refresh.setIcon(make_icon("updates", size=15, color="#cfd5e6"))
        self.btn_refresh.setCursor(Qt.PointingHandCursor)
        self.btn_refresh.clicked.connect(self.on_scan_requested)

        root.addLayout(
            build_page_header(
                "cube",
                "Mod Manager",
                right_widgets=[self.btn_install_local, self.btn_open_folder, self.btn_refresh],
            )
        )

        # Substantial KPI metrics row
        metrics_row = QHBoxLayout()
        metrics_row.setSpacing(CARD_GAP)
        self.card_total = MetricCard(
            "Installed Mods", "0", subtitle="In active mods folder", icon_name="cube", tone="lavender"
        )
        self.card_enabled = MetricCard(
            "Enabled", "0", subtitle="Active on launch", value_color="#4ade80", icon_name="check_circle", tone="healthy"
        )
        self.card_disabled = MetricCard(
            "Disabled", "0", subtitle="Paused safely", value_color="#9aa2b8", icon_name="pause", tone="neutral"
        )
        self.card_pinned = MetricCard(
            "Pinned / Protected", "0", subtitle="Kept during cleanup", value_color="#c5c0ff", icon_name="pin", tone="lavender"
        )
        for c in (self.card_total, self.card_enabled, self.card_disabled, self.card_pinned):
            metrics_row.addWidget(c, 1)
        root.addLayout(metrics_row)

        self.tabs = QTabWidget()
        self.tabs.currentChanged.connect(self._on_tab_changed)
        root.addWidget(self.tabs, 1)

        self._build_installed_tab()
        self._build_modrinth_tab()

    # ==================== TAB 1: INSTALLED MODS ====================

    def _build_installed_tab(self) -> None:
        installed_tab = QWidget()
        inst_layout = QVBoxLayout(installed_tab)
        inst_layout.setContentsMargins(*TAB_MARGINS)
        inst_layout.setSpacing(TAB_SPACING)

        # Filter bar card
        filter_row = QHBoxLayout()
        filter_row.setSpacing(10)
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Filter installed mods by name or filename...")
        self.search_input.textChanged.connect(self._apply_filters)
        filter_row.addWidget(self.search_input, 3)

        self.loader_filter = QComboBox()
        self.loader_filter.addItems(["All Loaders", "fabric", "forge", "neoforge", "quilt", "unknown"])
        self.loader_filter.currentIndexChanged.connect(self._apply_filters)
        filter_row.addWidget(self.loader_filter, 1)

        self.status_filter = QComboBox()
        self.status_filter.addItems(["All Statuses", "Enabled", "Disabled", "Corrupted", "Protected"])
        self.status_filter.currentIndexChanged.connect(self._apply_filters)
        filter_row.addWidget(self.status_filter, 1)

        self.category_filter = QComboBox()
        self.category_filter.addItem("All Categories")
        self.category_filter.currentIndexChanged.connect(self._apply_filters)
        filter_row.addWidget(self.category_filter, 1)
        inst_layout.addLayout(filter_row)

        splitter = QSplitter(Qt.Horizontal)

        self.mods_table = QTableWidget(0, 5)
        self.mods_table.setHorizontalHeaderLabels(
            ["Mod Name", "Version", "Loader", "Status", "Origin"]
        )
        style_modern_table(self.mods_table)
        self.mods_table.setIconSize(QSize(26, 26))
        self.mods_table.setSelectionMode(QTableWidget.SingleSelection)
        self.mods_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.mods_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.mods_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.mods_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.mods_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeToContents)
        self.mods_table.horizontalHeader().setStretchLastSection(True)
        self.mods_table.itemSelectionChanged.connect(self._on_selection_changed)
        splitter.addWidget(self.mods_table)

        # Structured Right Inspector Card (matching Browse Modrinth with gallery banner + clean layout)
        inspector = QFrame()
        inspector.setObjectName("InspectorCard")
        inspector.setStyleSheet(
            "QFrame#InspectorCard { background-color: #151722; border: 1px solid #24283a; border-radius: 14px; }"
        )
        apply_neumorphic_shadow(inspector, blur=10, offset_x=2, offset_y=2, alpha=60)
        insp_lay = QVBoxLayout(inspector)
        insp_lay.setContentsMargins(12, 12, 12, 12)
        insp_lay.setSpacing(10)

        # Smooth vertical scroll area wrapping gallery banner + header + metadata + dependencies
        self.inst_scroll = QScrollArea()
        self.inst_scroll.setObjectName("DetailScroll")
        self.inst_scroll.setWidgetResizable(True)
        self.inst_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.inst_scroll.setFrameShape(QFrame.NoFrame)
        self.inst_scroll.setStyleSheet("QScrollArea#DetailScroll { background: transparent; border: none; }")

        inst_body = QWidget()
        inst_body.setObjectName("InstScrollBody")
        inst_body.setStyleSheet("QWidget#InstScrollBody { background: transparent; }")
        body_lay = QVBoxLayout(inst_body)
        body_lay.setContentsMargins(4, 2, 6, 6)
        body_lay.setSpacing(12)

        # Sample picture gallery banner on top (same as Browse Modrinth)
        self.inst_gallery_banner = _ModGalleryBanner()
        self.inst_gallery_banner.image_index_changed.connect(self._on_inst_gallery_index_changed)
        body_lay.addWidget(self.inst_gallery_banner)

        # Mod icon + title + subtitle header row
        insp_hdr = QHBoxLayout()
        insp_hdr.setSpacing(12)
        self.inst_icon_label = _RoundedModIcon(size=48)
        insp_hdr.addWidget(self.inst_icon_label, 0, Qt.AlignTop)

        hdr_text = QVBoxLayout()
        hdr_text.setSpacing(3)
        self.lbl_det_name = QLabel("Select a mod")
        self.lbl_det_name.setWordWrap(True)
        self.lbl_det_name.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_det_name.setStyleSheet("font-size: 15.5px; font-weight: 700; color: #f4f6fc;")
        self.lbl_det_sub = QLabel("Click any row to inspect metadata & dependencies")
        self.lbl_det_sub.setWordWrap(True)
        self.lbl_det_sub.setStyleSheet("font-size: 12px; color: #8c93a8;")
        hdr_text.addWidget(self.lbl_det_name)
        hdr_text.addWidget(self.lbl_det_sub)
        insp_hdr.addLayout(hdr_text, 1)
        body_lay.addLayout(insp_hdr)

        # Empty-state helper label (shown when no mod is selected)
        self.lbl_det_empty = QLabel(
            "Choose an installed mod on the left to inspect its pictures, metadata, file hash, and dependencies."
        )
        self.lbl_det_empty.setWordWrap(True)
        self.lbl_det_empty.setStyleSheet("font-size: 12.5px; color: #8c93a8; padding: 2px 0;")
        body_lay.addWidget(self.lbl_det_empty)

        # Clean description paragraph
        self.lbl_det_desc = QLabel()
        self.lbl_det_desc.setWordWrap(True)
        self.lbl_det_desc.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_det_desc.setStyleSheet("font-size: 12.8px; color: #d4daeb;")
        self.lbl_det_desc.setVisible(False)
        body_lay.addWidget(self.lbl_det_desc)

        # Structured 2-column metadata box
        self.det_meta_card = QFrame()
        self.det_meta_card.setObjectName("DetMetaCard")
        self.det_meta_card.setStyleSheet(
            "QFrame#DetMetaCard { background-color: #10121a; border: 1px solid #222638; border-radius: 10px; }"
        )
        meta_grid = QGridLayout(self.det_meta_card)
        meta_grid.setContentsMargins(12, 10, 12, 10)
        meta_grid.setHorizontalSpacing(14)
        meta_grid.setVerticalSpacing(7)
        meta_grid.setColumnStretch(0, 0)
        meta_grid.setColumnStretch(1, 1)

        self._meta_value_labels: dict[str, QLabel] = {}
        meta_fields = [
            ("mc_req", "MC Version", "font-size: 12px; font-weight: 700; color: #f2f4fc;"),
            ("authors", "Authors", "font-size: 12px; color: #d4daeb;"),
            ("file", "File", "font-size: 12px; color: #d4daeb;"),
            ("project_id", "Project ID", "font-family: Consolas, monospace; font-size: 11.5px; color: #c7c2ff;"),
            ("sha512", "SHA-512", "font-family: Consolas, monospace; font-size: 11px; color: #9fa6bd;"),
        ]
        for row_idx, (key, caption, val_css) in enumerate(meta_fields):
            k_lbl = QLabel(caption)
            k_lbl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            k_lbl.setStyleSheet("font-size: 11.8px; font-weight: 600; color: #7e859e;")
            v_lbl = QLabel("-")
            v_lbl.setWordWrap(True)
            v_lbl.setAlignment(Qt.AlignTop | Qt.AlignLeft)
            v_lbl.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Minimum)
            v_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            v_lbl.setStyleSheet(val_css)
            meta_grid.addWidget(k_lbl, row_idx, 0)
            meta_grid.addWidget(v_lbl, row_idx, 1)
            self._meta_value_labels[key] = v_lbl

        self.det_meta_card.setVisible(False)
        body_lay.addWidget(self.det_meta_card)

        # Clean wrapping dependency chip sections
        self.sec_req_deps = _DependencySection("Required Dependencies", tone="required")
        self.sec_opt_deps = _DependencySection("Optional / Recommended", tone="optional")
        self.sec_inc_deps = _DependencySection("Incompatible Mods", tone="incompatible")
        for sec in (self.sec_req_deps, self.sec_opt_deps, self.sec_inc_deps):
            sec.setVisible(False)
            body_lay.addWidget(sec)

        # Optional metadata parse warning banner
        self.det_warn_box = QFrame()
        self.det_warn_box.setObjectName("DetWarnBox")
        self.det_warn_box.setStyleSheet(
            "QFrame#DetWarnBox { background-color: #29141a; border: 1px solid #572432; border-radius: 9px; }"
        )
        warn_lay = QVBoxLayout(self.det_warn_box)
        warn_lay.setContentsMargins(10, 8, 10, 8)
        self.lbl_det_warn = QLabel()
        self.lbl_det_warn.setWordWrap(True)
        self.lbl_det_warn.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.lbl_det_warn.setStyleSheet("font-size: 12px; color: #f7a8b6;")
        warn_lay.addWidget(self.lbl_det_warn)
        self.det_warn_box.setVisible(False)
        body_lay.addWidget(self.det_warn_box)

        body_lay.addStretch(1)
        self.inst_scroll.setWidget(inst_body)
        insp_lay.addWidget(self.inst_scroll, 1)

        # Subtle divider + pinned action button strip at bottom
        act_div = QFrame()
        act_div.setFixedHeight(1)
        act_div.setStyleSheet("background-color: #222638; border: none;")
        insp_lay.addWidget(act_div)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        self.btn_toggle_enable = QPushButton("Disable")
        self.btn_toggle_enable.setIcon(make_icon("pause", size=14, color="#d6dbe8"))
        self.btn_toggle_enable.setFixedHeight(36)
        self.btn_toggle_enable.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_enable.clicked.connect(self._toggle_selected_mod)

        self.btn_toggle_protect = QPushButton("Pin")
        self.btn_toggle_protect.setIcon(make_icon("pin", size=14, color="#d6dbe8"))
        self.btn_toggle_protect.setFixedHeight(36)
        self.btn_toggle_protect.setCursor(Qt.PointingHandCursor)
        self.btn_toggle_protect.clicked.connect(self._toggle_protect_selected)

        self.btn_remove_mod = QPushButton("Remove")
        self.btn_remove_mod.setIcon(make_icon("trash", size=14, color="#f29aa8"))
        self.btn_remove_mod.setFixedHeight(36)
        self.btn_remove_mod.setCursor(Qt.PointingHandCursor)
        self.btn_remove_mod.clicked.connect(self._remove_selected_mod)

        for b in (self.btn_toggle_enable, self.btn_toggle_protect, self.btn_remove_mod):
            btn_row.addWidget(b, 1)
        insp_lay.addLayout(btn_row)

        splitter.addWidget(inspector)
        splitter.setSizes([580, 420])

        inst_layout.addWidget(splitter, 1)
        self.tabs.addTab(installed_tab, "Installed Mods")

    # ==================== TAB 2: BROWSE MODRINTH ====================

    def _build_modrinth_tab(self) -> None:
        browse_tab = QWidget()
        layout = QVBoxLayout(browse_tab)
        layout.setContentsMargins(*TAB_MARGINS)
        layout.setSpacing(TAB_SPACING)

        search_row = QHBoxLayout()
        search_row.setSpacing(10)
        self.mr_query_input = QLineEdit()
        self.mr_query_input.setPlaceholderText("Search Modrinth mods (e.g. Sodium, Lithium, JEI, Fabric API)...")
        self.mr_query_input.returnPressed.connect(lambda: self._search_modrinth(silent=False))
        search_row.addWidget(self.mr_query_input, 3)

        self.mr_mc_input = QLineEdit()
        self.mr_mc_input.setPlaceholderText("MC Version (e.g. 1.21.1)")
        search_row.addWidget(self.mr_mc_input, 1)

        self.mr_loader_combo = QComboBox()
        self.mr_loader_combo.addItems(["Instance Loader", "fabric", "forge", "neoforge", "quilt", "all"])
        search_row.addWidget(self.mr_loader_combo, 1)

        self.btn_mr_search = QPushButton("  Search")
        self.btn_mr_search.setObjectName("PrimaryButton")
        self.btn_mr_search.setIcon(make_icon("search", size=15, color="#11121a"))
        self.btn_mr_search.setCursor(Qt.PointingHandCursor)
        self.btn_mr_search.clicked.connect(lambda: self._search_modrinth(silent=False))
        search_row.addWidget(self.btn_mr_search)
        layout.addLayout(search_row)

        splitter = QSplitter(Qt.Horizontal)

        self.mr_results_table = QTableWidget(0, 4)
        self.mr_results_table.setHorizontalHeaderLabels(["Mod", "Author", "Downloads", "Summary"])
        style_modern_table(self.mr_results_table)
        self.mr_results_table.setIconSize(QSize(26, 26))
        self.mr_results_table.setSelectionMode(QTableWidget.SingleSelection)
        self.mr_results_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.mr_results_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.mr_results_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.mr_results_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.Stretch)
        self.mr_results_table.itemSelectionChanged.connect(self._on_mr_project_selected)
        splitter.addWidget(self.mr_results_table)

        right_card = QFrame()
        right_card.setObjectName("MrInspectorCard")
        right_card.setStyleSheet(
            "QFrame#MrInspectorCard { background-color: #151722; border: 1px solid #24283a; border-radius: 14px; }"
        )
        right_layout = QVBoxLayout(right_card)
        right_layout.setContentsMargins(12, 12, 12, 12)
        right_layout.setSpacing(10)

        # Smooth vertical scroll area wrapping gallery + title/description + releases list
        self.mr_scroll = QScrollArea()
        self.mr_scroll.setObjectName("MrInspectorScroll")
        self.mr_scroll.setWidgetResizable(True)
        self.mr_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.mr_scroll.setFrameShape(QFrame.NoFrame)
        self.mr_scroll.setStyleSheet(
            "QScrollArea#MrInspectorScroll { background: transparent; border: none; }"
        )
        mr_scroll_body = QWidget()
        mr_scroll_body.setObjectName("MrScrollBody")
        mr_scroll_body.setStyleSheet("QWidget#MrScrollBody { background: transparent; }")
        mr_body_lay = QVBoxLayout(mr_scroll_body)
        mr_body_lay.setContentsMargins(4, 2, 6, 4)
        mr_body_lay.setSpacing(12)

        # Sample picture gallery banner (before title & description!)
        self.mr_gallery_banner = _ModGalleryBanner()
        self.mr_gallery_banner.image_index_changed.connect(self._on_mr_gallery_index_changed)
        mr_body_lay.addWidget(self.mr_gallery_banner)

        # Empty-state helper label (shown before a mod is selected)
        self.mr_empty_lbl = QLabel(
            "Select a mod to view sample screenshots, compatible releases, and automatic dependency plans."
        )
        self.mr_empty_lbl.setWordWrap(True)
        self.mr_empty_lbl.setStyleSheet("font-size: 12.5px; color: #8c93a8; padding: 2px 0;")
        mr_body_lay.addWidget(self.mr_empty_lbl)

        # Structured Mod Icon + Title + Author & Downloads header
        self.mr_header_box = QWidget()
        self.mr_header_box.setAttribute(Qt.WA_TranslucentBackground, True)
        mr_hdr_row = QHBoxLayout(self.mr_header_box)
        mr_hdr_row.setContentsMargins(0, 0, 0, 0)
        mr_hdr_row.setSpacing(12)

        self.mr_icon_label = _RoundedModIcon(size=48)
        mr_hdr_row.addWidget(self.mr_icon_label, 0, Qt.AlignTop)

        mr_title_col = QVBoxLayout()
        mr_title_col.setContentsMargins(0, 1, 0, 0)
        mr_title_col.setSpacing(5)

        self.mr_title_lbl = QLabel()
        self.mr_title_lbl.setWordWrap(True)
        self.mr_title_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.mr_title_lbl.setStyleSheet("font-size: 15.5px; font-weight: 700; color: #f4f6fc;")
        mr_title_col.addWidget(self.mr_title_lbl)

        mr_meta_row = QHBoxLayout()
        mr_meta_row.setContentsMargins(0, 0, 0, 0)
        mr_meta_row.setSpacing(8)

        self.mr_author_lbl = QLabel()
        self.mr_author_lbl.setTextFormat(Qt.RichText)
        self.mr_author_lbl.setStyleSheet("font-size: 12px; color: #949bb2;")
        mr_meta_row.addWidget(self.mr_author_lbl, 0, Qt.AlignVCenter)

        self.mr_dl_pill = QFrame()
        self.mr_dl_pill.setObjectName("MrDlPill")
        self.mr_dl_pill.setStyleSheet(
            "QFrame#MrDlPill { background-color: #211f3d; border: 1px solid #393469; border-radius: 8px; }"
        )
        dl_lay = QHBoxLayout(self.mr_dl_pill)
        dl_lay.setContentsMargins(7, 2, 8, 2)
        dl_lay.setSpacing(4)
        dl_ic = QLabel()
        dl_ic.setPixmap(render_svg_pixmap("arrow_down", size=11, color="#cfcaff"))
        dl_ic.setStyleSheet("background: transparent; border: none;")
        self.mr_dl_val = QLabel("0")
        self.mr_dl_val.setStyleSheet(
            "font-size: 11px; font-weight: 700; color: #dcd8ff; background: transparent; border: none;"
        )
        dl_lay.addWidget(dl_ic, 0, Qt.AlignVCenter)
        dl_lay.addWidget(self.mr_dl_val, 0, Qt.AlignVCenter)
        mr_meta_row.addWidget(self.mr_dl_pill, 0, Qt.AlignVCenter)
        mr_meta_row.addStretch(1)

        mr_title_col.addLayout(mr_meta_row)
        mr_hdr_row.addLayout(mr_title_col, 1)
        self.mr_header_box.setVisible(False)
        mr_body_lay.addWidget(self.mr_header_box)

        # Clean wrapping loader & category tags (e.g. Fabric, NeoForge, Library, Optimization)
        self.mr_tags_host = QWidget()
        self.mr_tags_host.setAttribute(Qt.WA_TranslucentBackground, True)
        self.mr_tags_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        self._mr_tags_flow = _FlowLayout(self.mr_tags_host, h_spacing=6, v_spacing=6)
        self.mr_tags_host.setVisible(False)
        mr_body_lay.addWidget(self.mr_tags_host)

        # Clean description paragraph
        self.mr_desc_lbl = QLabel()
        self.mr_desc_lbl.setWordWrap(True)
        self.mr_desc_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.mr_desc_lbl.setStyleSheet("font-size: 12.6px; color: #cfd5e8;")
        self.mr_desc_lbl.setVisible(False)
        mr_body_lay.addWidget(self.mr_desc_lbl)

        ver_hdr = QLabel("Compatible Releases")
        ver_hdr.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #e2e6f2;")
        mr_body_lay.addWidget(ver_hdr)

        self.mr_versions_table = _ScrollFriendlyTable(0, 4)
        self.mr_versions_table.setHorizontalHeaderLabels(["Version", "Channel", "MC", "Loaders"])
        style_modern_table(self.mr_versions_table)
        self.mr_versions_table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.mr_versions_table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.mr_versions_table.setFixedHeight(124)
        self.mr_versions_table.setSelectionMode(QTableWidget.SingleSelection)
        self.mr_versions_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        self.mr_versions_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.mr_versions_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeToContents)
        self.mr_versions_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        mr_body_lay.addWidget(self.mr_versions_table)
        mr_body_lay.addStretch(1)

        self.mr_scroll.setWidget(mr_scroll_body)
        right_layout.addWidget(self.mr_scroll, 1)

        self.btn_mr_install = QPushButton("  Install Selected Version")
        self.btn_mr_install.setObjectName("PrimaryButton")
        self.btn_mr_install.setIcon(make_icon("download", size=15, color="#11121a"))
        self.btn_mr_install.setFixedHeight(38)
        self.btn_mr_install.setCursor(Qt.PointingHandCursor)
        self.btn_mr_install.clicked.connect(self._install_selected_modrinth_version)
        right_layout.addWidget(self.btn_mr_install)

        splitter.addWidget(right_card)
        splitter.setSizes([540, 460])
        layout.addWidget(splitter, 1)

        self.tabs.addTab(browse_tab, "Browse Modrinth")

    # --- Safety warning helper ---

    def _confirm_if_minecraft_running(self, action_desc: str) -> bool:
        running = detect_running_minecraft()
        if not running:
            return True
        reply = QMessageBox.warning(
            self,
            "Minecraft Appears to Be Running",
            "Detected running Minecraft process(es):\n- "
            + "\n- ".join(running)
            + f"\n\nModifying mods while Minecraft is open can cause file locks or crashes.\n"
            f"Proceed with '{action_desc}' anyway?",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        return reply == QMessageBox.Yes

    # --- Installed mods methods ---

    def refresh(
        self,
        instance: Optional[MinecraftInstance],
        scan_result: Optional[ScanResult],
    ) -> None:
        self._instance = instance
        self._mods = list(scan_result.mods) if scan_result else []

        self.card_total.set_value(str(len(self._mods)))
        self.card_enabled.set_value(str(sum(1 for m in self._mods if m.enabled and not m.is_corrupted)))
        self.card_disabled.set_value(str(sum(1 for m in self._mods if not m.enabled)))
        self.card_pinned.set_value(str(sum(1 for m in self._mods if m.is_protected)))

        if instance and not self.mr_mc_input.text().strip() and instance.mc_version:
            self.mr_mc_input.setText(instance.mc_version)

        current_cat = self.category_filter.currentText()
        cats = sorted({c for m in self._mods for c in m.categories})
        self.category_filter.blockSignals(True)
        self.category_filter.clear()
        self.category_filter.addItem("All Categories")
        for c in cats:
            self.category_filter.addItem(c)
        idx = self.category_filter.findText(current_cat)
        self.category_filter.setCurrentIndex(idx if idx >= 0 else 0)
        self.category_filter.blockSignals(False)

        self._apply_filters()
        self._prefetch_installed_mod_icons(self._mods)

    def _apply_filters(self) -> None:
        query = self.search_input.text().strip().lower()
        loader_sel = self.loader_filter.currentText()
        status_sel = self.status_filter.currentText()
        cat_sel = self.category_filter.currentText()

        filtered: list[ModMetadata] = []
        for mod in self._mods:
            if query:
                haystack = f"{mod.name} {mod.mod_id} {mod.original_filename}".lower()
                if query not in haystack:
                    continue
            if loader_sel != "All Loaders" and mod.loader.value != loader_sel:
                continue
            if status_sel == "Enabled" and (not mod.enabled or mod.is_corrupted):
                continue
            if status_sel == "Disabled" and mod.enabled:
                continue
            if status_sel == "Corrupted" and not mod.is_corrupted:
                continue
            if status_sel == "Protected" and not mod.is_protected:
                continue
            if cat_sel != "All Categories" and cat_sel not in mod.categories:
                continue
            filtered.append(mod)

        self._filtered_mods = filtered
        self.mods_table.clearContents()
        self.mods_table.setRowCount(len(filtered))

        origin_labels = {
            InstallOrigin.USER_EXPLICIT: ("Manual", "lavender"),
            InstallOrigin.AUTO_DEPENDENCY: ("Auto Dep", "neutral"),
            InstallOrigin.PREEXISTING_UNKNOWN: ("Existing", "neutral"),
        }

        for row, mod in enumerate(filtered):
            cache_key = self._installed_mod_cache_key(mod)
            name_item = QTableWidgetItem(mod.name)
            name_item.setForeground(QColor("#f3f5fc"))
            name_item.setIcon(self._installed_icon_cache.get(cache_key, self._fallback_table_icon))
            self.mods_table.setItem(row, 0, name_item)

            ver_item = QTableWidgetItem(mod.version)
            ver_item.setForeground(QColor("#c7cde0"))
            self.mods_table.setItem(row, 1, ver_item)

            set_table_pill(
                self.mods_table,
                row,
                2,
                mod.loader.value,
                "lavender" if mod.loader.value != "unknown" else "neutral",
            )

            if mod.is_corrupted:
                st_txt, st_kind = "Corrupted", "error"
            elif mod.enabled:
                st_txt, st_kind = ("Enabled ★" if mod.is_protected else "Enabled"), "healthy"
            else:
                st_txt, st_kind = ("Disabled ★" if mod.is_protected else "Disabled"), "neutral"
            set_table_pill(self.mods_table, row, 3, st_txt, st_kind)

            org_txt, org_kind = origin_labels.get(mod.install_origin, ("Existing", "neutral"))
            set_table_pill(self.mods_table, row, 4, org_txt, org_kind)

        if filtered and self.mods_table.currentRow() < 0:
            self.mods_table.selectRow(0)
        else:
            self._on_selection_changed()

    def get_selected_mod(self) -> Optional[ModMetadata]:
        row = self.mods_table.currentRow()
        if 0 <= row < len(self._filtered_mods):
            return self._filtered_mods[row]
        return None

    def _installed_mod_cache_key(self, mod: ModMetadata) -> str:
        return mod.project_id or mod.sha512 or f"{mod.mod_id}:{mod.file_path}"

    def _set_installed_mod_pixmap(self, cache_key: str, pm: QPixmap) -> None:
        if pm.isNull():
            return
        self._installed_pixmap_cache[cache_key] = pm
        icon = _make_rounded_table_icon(pm, size=26)
        self._installed_icon_cache[cache_key] = icon
        for row, mod in enumerate(self._filtered_mods):
            if self._installed_mod_cache_key(mod) == cache_key:
                item = self.mods_table.item(row, 0)
                if item is not None:
                    item.setIcon(icon)
        if self._selected_installed_key == cache_key and self.inst_icon_label._pixmap is None:
            self.inst_icon_label.set_icon_pixmap(pm)

    def _prefetch_installed_mod_icons(self, mods: list[ModMetadata]) -> None:
        """Load embedded JAR logos immediately and batch-fetch Modrinth icons/projects in the background."""
        if not mods:
            return
        self._inst_prefetch_seq += 1
        seq = self._inst_prefetch_seq
        snapshot = list(mods)

        # 1. Fast local JAR icon extraction on thread pool (offline, zero network latency)
        pending_jar = [
            (self._installed_mod_cache_key(m), m.file_path)
            for m in snapshot
            if self._installed_mod_cache_key(m) not in self._installed_icon_cache
        ]
        if pending_jar:
            def _read_jars() -> dict[str, bytes]:
                out: dict[str, bytes] = {}
                for ckey, fpath in pending_jar:
                    raw = _extract_jar_icon_bytes(fpath)
                    if raw:
                        out[ckey] = raw
                return out

            jar_worker = FunctionWorker(_read_jars)
            self._image_workers.append(jar_worker)

            def _on_jars(found: dict[str, bytes]) -> None:
                if seq != self._inst_prefetch_seq:
                    return
                for ckey, raw in found.items():
                    pm = QPixmap()
                    if pm.loadFromData(raw) and not pm.isNull():
                        self._set_installed_mod_pixmap(ckey, pm)

            def _cleanup_jar() -> None:
                if jar_worker in self._image_workers:
                    self._image_workers.remove(jar_worker)

            jar_worker.signals.result.connect(_on_jars)
            jar_worker.signals.finished.connect(_cleanup_jar)
            QThreadPool.globalInstance().start(jar_worker)

        # 2. Batch Modrinth project lookup (upgrades missing/higher-res logos AND pre-caches gallery metadata!)
        uncached_mods = [
            m for m in snapshot if self._installed_mod_cache_key(m) not in self._installed_project_cache
        ]
        if not uncached_mods:
            for m in snapshot:
                ckey = self._installed_mod_cache_key(m)
                proj = self._installed_project_cache.get(ckey)
                if proj and proj.icon_url and ckey not in self._installed_icon_cache:
                    self._fetch_preview_image_async(
                        proj.icon_url,
                        lambda pm, ck=ckey: self._set_installed_mod_pixmap(ck, pm) if pm is not None else None,
                    )
            return

        def _batch_lookup() -> dict[str, Optional[RepoProject]]:
            repo = self.context.mod_repository
            resolved_pids: dict[str, str] = {}
            hashes_to_lookup: dict[str, list[str]] = {}
            for m in uncached_mods:
                ckey = self._installed_mod_cache_key(m)
                if m.project_id:
                    resolved_pids[ckey] = m.project_id
                elif m.sha512:
                    hashes_to_lookup.setdefault(m.sha512, []).append(ckey)

            if hashes_to_lookup:
                try:
                    ver_map = repo.get_versions_by_hashes(list(hashes_to_lookup.keys()), algorithm="sha512")
                    for sha, ver in ver_map.items():
                        if ver and ver.project_id:
                            for ckey in hashes_to_lookup.get(sha, []):
                                resolved_pids[ckey] = ver.project_id
                except Exception:
                    pass

            proj_by_id: dict[str, RepoProject] = {}
            if resolved_pids:
                try:
                    proj_by_id = repo.get_projects(list(set(resolved_pids.values())))
                except Exception:
                    pass

            out: dict[str, Optional[RepoProject]] = {}
            for m in uncached_mods:
                ckey = self._installed_mod_cache_key(m)
                pid = resolved_pids.get(ckey)
                if pid and pid in proj_by_id:
                    out[ckey] = proj_by_id[pid]
            return out

        net_worker = FunctionWorker(_batch_lookup)
        self._image_workers.append(net_worker)

        def _on_batch(found: dict[str, Optional[RepoProject]]) -> None:
            if seq != self._inst_prefetch_seq:
                return
            for ckey, proj in found.items():
                if proj is None:
                    continue
                self._installed_project_cache[ckey] = proj
                if self._selected_installed_key == ckey:
                    self._apply_installed_project_media(ckey, proj)
                if proj.icon_url:
                    self._fetch_preview_image_async(
                        proj.icon_url,
                        lambda pm, ck=ckey: self._set_installed_mod_pixmap(ck, pm) if pm is not None else None,
                    )

        def _cleanup_net() -> None:
            if net_worker in self._image_workers:
                self._image_workers.remove(net_worker)

        net_worker.signals.result.connect(_on_batch)
        net_worker.signals.finished.connect(_cleanup_net)
        QThreadPool.globalInstance().start(net_worker)

    def _resolve_installed_mod_project(self, mod: ModMetadata) -> Optional[RepoProject]:
        repo = self.context.mod_repository
        if mod.project_id:
            try:
                return repo.get_project(mod.project_id)
            except Exception:
                pass
        if mod.sha512:
            try:
                ver = repo.get_version_by_hash(mod.sha512, algorithm="sha512")
                if ver and ver.project_id:
                    return repo.get_project(ver.project_id)
            except Exception:
                pass
        slug_candidates: list[str] = []
        if mod.mod_id:
            slug_candidates.append(mod.mod_id.lower())
            if "_" in mod.mod_id:
                slug_candidates.append(mod.mod_id.lower().replace("_", "-"))
        for slug in dict.fromkeys(slug_candidates):
            try:
                return repo.get_project(slug)
            except Exception:
                continue
        return None

    def _load_active_inst_gallery_image(self, cache_key: str) -> None:
        url = self.inst_gallery_banner.current_url()
        if not url:
            return
        if url in self._pixmap_cache:
            self.inst_gallery_banner.set_pixmap(self._pixmap_cache[url])
            return
        self.inst_gallery_banner.set_loading()

        def _apply(pm: Optional[QPixmap]) -> None:
            if (
                self._selected_installed_key == cache_key
                and self.inst_gallery_banner.current_url() == url
            ):
                self.inst_gallery_banner.set_pixmap(pm)

        self._fetch_preview_image_async(url, _apply)

    def _on_inst_gallery_index_changed(self, _idx: int) -> None:
        if self._selected_installed_key:
            self._load_active_inst_gallery_image(self._selected_installed_key)

    def _apply_installed_project_media(self, cache_key: str, proj: Optional[RepoProject]) -> None:
        if self._selected_installed_key != cache_key:
            return
        if proj is None:
            self.inst_gallery_banner.configure_urls([])
            return
        if proj.project_id and self._meta_value_labels["project_id"].text() == "Unlinked":
            self._meta_value_labels["project_id"].setText(proj.project_id)
        self.inst_gallery_banner.configure_urls(proj.gallery_urls)
        if proj.gallery_urls:
            self._load_active_inst_gallery_image(cache_key)
        if proj.icon_url:
            def _apply_icon(pm: Optional[QPixmap]) -> None:
                if pm is not None:
                    self._set_installed_mod_pixmap(cache_key, pm)
                if self._selected_installed_key == cache_key:
                    self.inst_icon_label.set_icon_pixmap(pm)

            self._fetch_preview_image_async(proj.icon_url, _apply_icon)

    def _fetch_installed_mod_media_async(self, mod: ModMetadata, cache_key: str) -> None:
        if cache_key in self._installed_project_cache:
            self._apply_installed_project_media(cache_key, self._installed_project_cache[cache_key])
            return

        worker = FunctionWorker(self._resolve_installed_mod_project, mod)
        self._image_workers.append(worker)

        def _done(proj: Optional[RepoProject]) -> None:
            self._installed_project_cache[cache_key] = proj
            self._apply_installed_project_media(cache_key, proj)

        def _err(_msg: str, _tb: str) -> None:
            self._installed_project_cache[cache_key] = None
            self._apply_installed_project_media(cache_key, None)

        def _cleanup() -> None:
            if worker in self._image_workers:
                self._image_workers.remove(worker)

        worker.signals.result.connect(_done)
        worker.signals.error.connect(_err)
        worker.signals.finished.connect(_cleanup)
        QThreadPool.globalInstance().start(worker)

    def _on_selection_changed(self) -> None:
        mod = self.get_selected_mod()
        has_mod = mod is not None
        self.btn_toggle_enable.setEnabled(has_mod)
        self.btn_remove_mod.setEnabled(has_mod)
        self.btn_toggle_protect.setEnabled(has_mod)
        self.btn_install_local.setEnabled(self._instance is not None)
        self.inst_scroll.verticalScrollBar().setValue(0)

        if mod is None:
            self._selected_installed_key = ""
            self.inst_gallery_banner.configure_urls([])
            self.inst_icon_label.clear_icon()
            self.lbl_det_name.setText("No mod selected")
            self.lbl_det_sub.setText("Select a row to inspect details & dependencies")
            self.lbl_det_empty.setVisible(True)
            self.lbl_det_desc.setVisible(False)
            self.det_meta_card.setVisible(False)
            self.sec_req_deps.setVisible(False)
            self.sec_opt_deps.setVisible(False)
            self.sec_inc_deps.setVisible(False)
            self.det_warn_box.setVisible(False)
            return

        cache_key = self._installed_mod_cache_key(mod)
        self._selected_installed_key = cache_key
        self.inst_gallery_banner.configure_urls([])
        cached_pm = self._installed_pixmap_cache.get(cache_key)
        if cached_pm is not None:
            self.inst_icon_label.set_icon_pixmap(cached_pm)
        else:
            self.inst_icon_label.clear_icon()

        self.lbl_det_name.setText(mod.name)
        self.lbl_det_sub.setText(f"v{mod.version}  ·  {mod.loader.value}")
        self.btn_toggle_enable.setText("Disable" if mod.enabled else "Enable")
        self.btn_toggle_protect.setText("Unpin" if mod.is_protected else "Pin")

        self.lbl_det_empty.setVisible(False)
        self.lbl_det_desc.setText(mod.description or "No description provided in mod metadata.")
        self.lbl_det_desc.setVisible(True)

        self._meta_value_labels["mc_req"].setText(mod.mc_version_requirement or "Not specified")
        self._meta_value_labels["authors"].setText(", ".join(mod.authors) if mod.authors else "Unknown")
        self._meta_value_labels["file"].setText(f"{mod.original_filename}  ({_fmt_size(mod.file_size)})")
        self._meta_value_labels["project_id"].setText(mod.project_id or "Unlinked")
        sha_lbl = self._meta_value_labels["sha512"]
        if mod.sha512:
            sha_lbl.setText(f"{mod.sha512[:20]}…")
            sha_lbl.setToolTip(mod.sha512)
        else:
            sha_lbl.setText("N/A")
            sha_lbl.setToolTip("")
        self.det_meta_card.setVisible(True)

        self.sec_req_deps.set_dependencies([(d.mod_id, d.version_range) for d in mod.required_dependencies])
        self.sec_opt_deps.set_dependencies([(d.mod_id, d.version_range) for d in mod.optional_dependencies])
        self.sec_inc_deps.set_dependencies([(d.mod_id, d.version_range) for d in mod.incompatible_mods])
        self.sec_req_deps.setVisible(True)
        self.sec_opt_deps.setVisible(True)
        self.sec_inc_deps.setVisible(True)

        if mod.parse_error:
            self.lbl_det_warn.setText(f"Metadata Warning: {mod.parse_error}")
            self.det_warn_box.setVisible(True)
        else:
            self.det_warn_box.setVisible(False)

        self._fetch_installed_mod_media_async(mod, cache_key)

    def _toggle_selected_mod(self) -> None:
        mod = self.get_selected_mod()
        if not self._instance or not mod:
            return
        action = "disable" if mod.enabled else "enable"
        if not self._confirm_if_minecraft_running(f"{action} {mod.name}"):
            return
        try:
            self.context.mod_manager.toggle_mod_enabled(self._instance, mod)
            self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(self, "Mod Toggle Failed", str(exc))

    def _remove_selected_mod(self) -> None:
        mod = self.get_selected_mod()
        if not self._instance or not mod:
            return
        if not self._confirm_if_minecraft_running(f"remove {mod.name}"):
            return
        reply = QMessageBox.question(
            self,
            "Confirm Mod Removal",
            f"Remove '{mod.name}' ({mod.original_filename}) from '{self._instance.name}'?\n\n"
            "A backup/quarantine copy will be created first so you can restore it anytime.",
        )
        if reply != QMessageBox.Yes:
            return
        try:
            rec = self.context.mod_manager.remove_mod(self._instance, mod)
            QMessageBox.information(
                self,
                "Mod Removed",
                f"Removed '{mod.name}'.\nBackup created (batch {rec.batch_id}).",
            )
            self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(self, "Remove Failed", str(exc))

    def _install_local_jar(self) -> None:
        if not self._instance:
            QMessageBox.information(self, "No Instance", "Select a Minecraft instance first.")
            return
        if not self._confirm_if_minecraft_running("install local mod JAR"):
            return
        paths, _ = QFileDialog.getOpenFileNames(
            self, "Select Minecraft Mod JAR File(s)", "", "Mod JAR Files (*.jar)"
        )
        if not paths:
            return
        installed_names: list[str] = []
        errors: list[str] = []
        for p in paths:
            try:
                meta, _ = self.context.mod_manager.install_local_jar(self._instance, Path(p))
                installed_names.append(f"{meta.name} ({meta.version})")
            except Exception as exc:
                errors.append(f"{Path(p).name}: {exc}")
        self.on_scan_requested()
        msg_parts: list[str] = []
        if installed_names:
            msg_parts.append("Installed:\n- " + "\n- ".join(installed_names))
        if errors:
            msg_parts.append("Failed:\n- " + "\n- ".join(errors))
        if msg_parts:
            QMessageBox.information(self, "Local JAR Installation", "\n\n".join(msg_parts))

    def _toggle_protect_selected(self) -> None:
        mod = self.get_selected_mod()
        if not mod:
            return
        try:
            self.context.mod_manager.set_mod_protected(mod, not mod.is_protected)
            self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(self, "Protection Update Failed", str(exc))

    def _open_mods_folder(self) -> None:
        if self._instance is None:
            QMessageBox.information(self, "No Instance", "Select a Minecraft instance first.")
            return
        folder = Path(self._instance.mods_dir)
        folder.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(folder))  # type: ignore[attr-defined]
        else:
            QMessageBox.information(self, "Mods Folder", str(folder))

    # --- Modrinth browsing & installation ---

    def _on_tab_changed(self, idx: int) -> None:
        if idx == 1 and not self._search_results and not self.mr_query_input.text().strip():
            self.preload_browse_catalog(self._instance)

    def preload_browse_catalog(
        self,
        instance: Optional[MinecraftInstance] = None,
        *,
        reset_mc: bool = False,
    ) -> None:
        """Silently preload popular compatible Modrinth mods so Browse Modrinth is populated immediately."""
        if instance is not None:
            self._instance = instance
            if instance.mc_version and (reset_mc or not self.mr_mc_input.text().strip()):
                self.mr_mc_input.setText(instance.mc_version)
        if self.mr_query_input.text().strip():
            return
        filter_key = self._effective_mr_filters()
        if (
            (self._mr_loaded_filter_key == filter_key and self._search_results)
            or self._mr_loading_filter_key == filter_key
        ):
            return
        self._search_modrinth(silent=True)

    def _effective_mr_filters(self) -> tuple[Optional[str], Optional[str]]:
        mc = self.mr_mc_input.text().strip() or (self._instance.mc_version if self._instance else "")
        loader_choice = self.mr_loader_combo.currentText()
        if loader_choice == "Instance Loader":
            loader = self._instance.loader.value if self._instance else None
        elif loader_choice == "all":
            loader = None
        else:
            loader = loader_choice
        if loader in ("unknown", "vanilla", ""):
            loader = None
        return (mc or None), loader

    def _search_modrinth(self, *, silent: bool = False) -> None:
        query = self.mr_query_input.text().strip()
        mc, loader = self._effective_mr_filters()
        filter_key = (mc, loader)
        self._mr_search_seq += 1
        req_seq = self._mr_search_seq
        if not query:
            self._mr_loading_filter_key = filter_key

        def _on_results(projects: list[RepoProject]) -> None:
            if req_seq != self._mr_search_seq:
                return
            if not query:
                self._mr_loading_filter_key = None
                self._mr_loaded_filter_key = filter_key
            self._search_results = projects
            self._selected_project = None
            self._project_versions = []
            self.mr_versions_table.setRowCount(0)
            self.mr_versions_table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.mr_versions_table.setFixedHeight(124)
            self.mr_gallery_banner.configure_urls([])
            self.mr_icon_label.clear_icon()
            self.mr_header_box.setVisible(False)
            self._mr_tags_flow.clear()
            self.mr_tags_host.setVisible(False)
            self.mr_desc_lbl.setVisible(False)
            self.mr_empty_lbl.setVisible(True)
            self.mr_results_table.clearSelection()
            self.mr_results_table.clearContents()
            self.mr_results_table.setRowCount(len(projects))
            for row, proj in enumerate(projects):
                t_item = QTableWidgetItem(proj.title)
                t_item.setForeground(QColor("#f3f5fc"))
                cached_icon = self._table_icon_cache.get(proj.icon_url) if proj.icon_url else None
                t_item.setIcon(cached_icon if cached_icon is not None else self._fallback_table_icon)
                self.mr_results_table.setItem(row, 0, t_item)
                if proj.icon_url and cached_icon is None:
                    icon_url = proj.icon_url
                    pid = proj.project_id

                    def _apply_mr_row_icon(
                        pm: Optional[QPixmap],
                        r: int = row,
                        expected_pid: str = pid,
                        u: str = icon_url,
                    ) -> None:
                        if pm is None or pm.isNull():
                            return
                        ic = self._table_icon_cache.get(u)
                        if ic is None:
                            ic = _make_rounded_table_icon(pm, size=26)
                            self._table_icon_cache[u] = ic
                        if (
                            req_seq == self._mr_search_seq
                            and r < len(self._search_results)
                            and self._search_results[r].project_id == expected_pid
                        ):
                            item = self.mr_results_table.item(r, 0)
                            if item is not None:
                                item.setIcon(ic)

                    self._fetch_preview_image_async(icon_url, _apply_mr_row_icon)
                self.mr_results_table.setItem(row, 1, QTableWidgetItem(proj.author or "-"))
                set_table_pill(
                    self.mr_results_table,
                    row,
                    2,
                    _fmt_downloads(proj.downloads),
                    "lavender",
                    icon_name="arrow_down",
                )
                d_item = QTableWidgetItem(proj.description)
                d_item.setForeground(QColor("#9aa1b6"))
                self.mr_results_table.setItem(row, 3, d_item)
            if projects:
                self._mr_silent_select = silent
                try:
                    self.mr_results_table.selectRow(0)
                finally:
                    self._mr_silent_select = False

        if silent:
            worker = FunctionWorker(
                self.context.mod_repository.search_mods,
                query,
                mc_version=mc,
                loader=loader,
                limit=25,
            )
            self._image_workers.append(worker)

            def _on_silent_err(_msg: str, _tb: str) -> None:
                if req_seq == self._mr_search_seq and not query:
                    self._mr_loading_filter_key = None

            def _cleanup() -> None:
                if worker in self._image_workers:
                    self._image_workers.remove(worker)

            worker.signals.result.connect(_on_results)
            worker.signals.error.connect(_on_silent_err)
            worker.signals.finished.connect(_cleanup)
            QThreadPool.globalInstance().start(worker)
            return

        self.run_background(
            f"Searching Modrinth for '{query}'" if query else "Loading popular Modrinth mods",
            self.context.mod_repository.search_mods,
            query,
            mc_version=mc,
            loader=loader,
            limit=25,
            on_result=_on_results,
            on_error=lambda msg: (
                setattr(self, "_mr_loading_filter_key", None),
                QMessageBox.critical(self, "Search Failed", msg),
            ),
        )

    def _fetch_preview_image_async(
        self, url: str, on_loaded: Callable[[Optional[QPixmap]], None]
    ) -> None:
        """Silently load and cache a Modrinth CDN preview image on the background thread pool."""
        clean_url = (url or "").strip()
        if not clean_url:
            on_loaded(None)
            return
        cached = self._pixmap_cache.get(clean_url)
        if cached is not None:
            on_loaded(cached)
            return
        fetcher = getattr(self.context.mod_repository, "fetch_image_bytes", None)
        if fetcher is None:
            on_loaded(None)
            return

        worker = FunctionWorker(fetcher, clean_url)
        self._image_workers.append(worker)

        def _done(raw: Optional[bytes]) -> None:
            if not raw:
                on_loaded(None)
                return
            pm = QPixmap()
            if pm.loadFromData(raw) and not pm.isNull():
                if len(self._pixmap_cache) >= 200:
                    self._pixmap_cache.pop(next(iter(self._pixmap_cache)), None)
                self._pixmap_cache[clean_url] = pm
                on_loaded(pm)
            else:
                on_loaded(None)

        def _cleanup() -> None:
            if worker in self._image_workers:
                self._image_workers.remove(worker)

        worker.signals.result.connect(_done)
        worker.signals.error.connect(lambda _m, _tb: on_loaded(None))
        worker.signals.finished.connect(_cleanup)
        QThreadPool.globalInstance().start(worker)

    def _load_active_gallery_image(self, proj_id: str) -> None:
        url = self.mr_gallery_banner.current_url()
        if not url:
            return
        if url in self._pixmap_cache:
            self.mr_gallery_banner.set_pixmap(self._pixmap_cache[url])
            return
        self.mr_gallery_banner.set_loading()

        def _apply(pm: Optional[QPixmap]) -> None:
            if (
                self._selected_project is not None
                and self._selected_project.project_id == proj_id
                and self.mr_gallery_banner.current_url() == url
            ):
                self.mr_gallery_banner.set_pixmap(pm)

        self._fetch_preview_image_async(url, _apply)

    def _on_mr_gallery_index_changed(self, _idx: int) -> None:
        if self._selected_project is not None:
            self._load_active_gallery_image(self._selected_project.project_id)

    def _on_mr_project_selected(self) -> None:
        row = self.mr_results_table.currentRow()
        if not (0 <= row < len(self._search_results)):
            return
        proj = self._search_results[row]
        self._selected_project = proj
        proj_id = proj.project_id
        self.mr_scroll.verticalScrollBar().setValue(0)

        # Configure sample picture gallery banner (before title & description)
        self.mr_gallery_banner.configure_urls(proj.gallery_urls)
        if proj.gallery_urls:
            self._load_active_gallery_image(proj_id)

        # Configure rounded mod icon + structured title, author, downloads & category pills
        self.mr_empty_lbl.setVisible(False)
        self.mr_header_box.setVisible(True)
        self.mr_icon_label.clear_icon()
        if proj.icon_url:
            def _apply_icon(pm: Optional[QPixmap]) -> None:
                if self._selected_project is not None and self._selected_project.project_id == proj_id:
                    self.mr_icon_label.set_icon_pixmap(pm)

            self._fetch_preview_image_async(proj.icon_url, _apply_icon)

        self.mr_title_lbl.setText(proj.title)
        self.mr_author_lbl.setText(
            f"by <span style='color:#dce1f2; font-weight:600;'>{html.escape(proj.author or 'Unknown')}</span>"
        )
        self.mr_dl_val.setText(_fmt_downloads(proj.downloads))

        self._mr_tags_flow.clear()
        loader_set = {"fabric", "forge", "neoforge", "quilt"}
        raw_tags = list(dict.fromkeys([c.strip() for c in proj.categories if c and c.strip()]))[:6]
        # Order loader tags first, then functional categories (e.g. Library, Optimization)
        ordered_tags = [t for t in raw_tags if t.lower() in loader_set] + [
            t for t in raw_tags if t.lower() not in loader_set
        ]
        loader_names = {"fabric": "Fabric", "forge": "Forge", "neoforge": "NeoForge", "quilt": "Quilt"}
        for tag in ordered_tags:
            low_t = tag.lower()
            is_loader = low_t in loader_set
            label_txt = loader_names.get(low_t, tag.replace("-", " ").title())
            pill = QLabel(label_txt)
            if is_loader:
                pill.setStyleSheet(
                    "background-color: #211f3d; border: 1px solid #393469; color: #d6d2ff; "
                    "border-radius: 7px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
                )
            else:
                pill.setStyleSheet(
                    "background-color: #191d2b; border: 1px solid #2b3147; color: #b8c1d9; "
                    "border-radius: 7px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
                )
            self._mr_tags_flow.addWidget(pill)
        self.mr_tags_host.setVisible(bool(ordered_tags))
        self.mr_tags_host.updateGeometry()

        self.mr_desc_lbl.setText(proj.description or "No description provided.")
        self.mr_desc_lbl.setVisible(True)
        mc, loader = self._effective_mr_filters()
        self._mr_ver_seq += 1
        ver_seq = self._mr_ver_seq
        silent_load = self._mr_silent_select

        def _on_versions(versions: list[RepoVersion]) -> None:
            if ver_seq != self._mr_ver_seq:
                return
            self._project_versions = versions
            self.mr_versions_table.clearContents()
            self.mr_versions_table.setRowCount(len(versions))
            for r, ver in enumerate(versions):
                v_item = QTableWidgetItem(ver.version_number)
                v_item.setToolTip(f"{ver.version_number} — {ver.name}")
                v_item.setForeground(QColor("#f1f3fa"))
                self.mr_versions_table.setItem(r, 0, v_item)
                vtype = ver.version_type.lower()
                kind = "healthy" if vtype == "release" else ("warn" if vtype == "beta" else "neutral")
                set_table_pill(self.mr_versions_table, r, 1, ver.version_type, kind)
                self.mr_versions_table.setItem(r, 2, QTableWidgetItem(", ".join(ver.game_versions[:3])))
                self.mr_versions_table.setItem(r, 3, QTableWidgetItem(", ".join(ver.loaders)))
            hdr_h = max(self.mr_versions_table.horizontalHeader().height(), 36)
            visible_rows = min(max(len(versions), 2), 40)
            if len(versions) > 40:
                self.mr_versions_table.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
            else:
                self.mr_versions_table.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            self.mr_versions_table.setFixedHeight(hdr_h + visible_rows * TABLE_ROW_HEIGHT + 6)
            if versions:
                self.mr_versions_table.selectRow(0)

        if silent_load:
            worker = FunctionWorker(
                self.context.mod_repository.get_project_versions,
                proj.project_id,
                mc_version=mc,
                loader=loader,
            )
            self._image_workers.append(worker)

            def _cleanup() -> None:
                if worker in self._image_workers:
                    self._image_workers.remove(worker)

            worker.signals.result.connect(_on_versions)
            worker.signals.finished.connect(_cleanup)
            QThreadPool.globalInstance().start(worker)
            return

        self.run_background(
            f"Loading versions for {proj.title}",
            self.context.mod_repository.get_project_versions,
            proj.project_id,
            mc_version=mc,
            loader=loader,
            on_result=_on_versions,
        )

    def _install_selected_modrinth_version(self) -> None:
        if not self._instance:
            QMessageBox.information(self, "No Instance", "Select a Minecraft instance first.")
            return
        if not self._selected_project:
            QMessageBox.information(self, "No Mod Selected", "Select a mod from search results first.")
            return
        vrow = self.mr_versions_table.currentRow()
        if not (0 <= vrow < len(self._project_versions)):
            QMessageBox.information(self, "No Version Selected", "Select a compatible version first.")
            return
        if not self._confirm_if_minecraft_running(f"install {self._selected_project.title}"):
            return

        project = self._selected_project
        version = self._project_versions[vrow]

        if self.context.dependency_resolver is not None:
            self._start_resolved_install(project, version)
            return

        repo_file = version.primary_file
        if repo_file is None:
            QMessageBox.warning(self, "No File", "Selected version has no downloadable file.")
            return

        def _download_and_place(progress_callback=None) -> str:
            staged = self.context.mod_repository.download_file(
                repo_file, get_staging_dir(), progress_callback=progress_callback
            )
            try:
                meta, _ = self.context.mod_manager.install_local_jar(self._instance, staged)
                if self._instance.id is not None:
                    self.context.db.update_mod_provenance(
                        self._instance.id,
                        meta.file_path,
                        project_id=project.project_id,
                        version_id=version.version_id,
                        source_repository="modrinth",
                        install_origin=InstallOrigin.USER_EXPLICIT,
                        categories=project.categories,
                    )
                return f"Installed {project.title} ({version.version_number})."
            finally:
                staged.unlink(missing_ok=True)

        def _done(msg: str) -> None:
            QMessageBox.information(self, "Mod Installed", msg)
            self.on_scan_requested()

        self.run_background(
            f"Installing {project.title}",
            _download_and_place,
            pass_progress=True,
            on_result=_done,
        )

    def _start_resolved_install(self, project: RepoProject, version: RepoVersion) -> None:
        from ui.install_plan_dialog import InstallPlanDialog

        inst = self._instance
        if inst is None or self.context.dependency_resolver is None:
            return

        def _on_plan_ready(plan) -> None:
            dlg = InstallPlanDialog(plan, parent=self)
            if dlg.exec() != dlg.DialogCode.Accepted:
                return
            chosen_optional = dlg.get_selected_optional()

            def _apply_plan(progress_callback=None):
                return self.context.dependency_resolver.execute_install_plan(
                    inst,
                    plan,
                    include_optional=chosen_optional,
                    progress_callback=progress_callback,
                )

            def _installed(result_msg: str) -> None:
                QMessageBox.information(self, "Installation Complete", result_msg)
                self.on_scan_requested()

            self.run_background(
                f"Installing {project.title} and dependencies",
                _apply_plan,
                pass_progress=True,
                on_result=_installed,
            )

        self.run_background(
            f"Resolving dependencies for {project.title}",
            self.context.dependency_resolver.build_install_plan,
            inst,
            project,
            version,
            on_result=_on_plan_ready,
        )
