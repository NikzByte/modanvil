"""Compact shared obsidian + lavender UI components for ModAnvil."""

from __future__ import annotations

from typing import Any, Optional

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QLinearGradient, QPainter, QPainterPath, QPaintEvent
from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ui.icons import render_svg_pixmap
from ui.theme import apply_neumorphic_shadow


# Unified layout & sizing tokens across all inner pages
PAGE_MARGINS = (24, 18, 24, 18)
PAGE_SPACING = 14
TAB_MARGINS = (14, 14, 14, 14)
TAB_SPACING = 12
CARD_GAP = 12
HEADER_BUTTON_HEIGHT = 36
TABLE_ROW_HEIGHT = 40


def build_page_header(
    icon_name: str,
    title: str,
    subtitle: str = "",
    right_widgets: Optional[list[QWidget]] = None,
) -> QHBoxLayout:
    """Create a unified ModAnvil page header with consistent 22px title and 36px action buttons."""
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    row.setSpacing(10)

    ic = QLabel()
    ic.setPixmap(render_svg_pixmap(icon_name, size=24, color="#b8b3ff"))
    row.addWidget(ic, 0, Qt.AlignVCenter)

    t_lbl = QLabel(title)
    t_lbl.setStyleSheet("font-size: 22px; font-weight: 800; color: #f5f6fb;")

    if subtitle:
        col = QVBoxLayout()
        col.setSpacing(2)
        s_lbl = QLabel(subtitle)
        s_lbl.setStyleSheet("font-size: 12px; color: #8c93a8;")
        col.addWidget(t_lbl)
        col.addWidget(s_lbl)
        row.addLayout(col)
    else:
        row.addWidget(t_lbl, 0, Qt.AlignVCenter)

    row.addStretch(1)

    for w in right_widgets or []:
        if w.minimumHeight() < HEADER_BUTTON_HEIGHT and w.maximumHeight() > HEADER_BUTTON_HEIGHT:
            w.setFixedHeight(HEADER_BUTTON_HEIGHT)
        row.addWidget(w, 0, Qt.AlignVCenter)

    return row


class MetricCard(QFrame):
    """Substantial icon-badged KPI card with subtle accent glow, watermark icon, and crisp hierarchy."""

    _TONE_STYLES: dict[str, tuple[str, str, str, str]] = {
        # (icon_bg, icon_border, icon_color, card_tint_hex)
        "lavender": ("#211e3c", "#3c3769", "#c9c4ff", "#9f96ff"),
        "healthy": ("#132e23", "#225742", "#4ade80", "#4ade80"),
        "warn": ("#2f2314", "#594124", "#f5c073", "#f5c073"),
        "error": ("#331720", "#612938", "#f28b9c", "#f28b9c"),
        "neutral": ("#1b1f2d", "#2e334a", "#a3abc2", "#8e96b2"),
    }

    def __init__(
        self,
        label: str,
        initial_value: str = "0",
        *,
        subtitle: str = "",
        value_color: str = "#f4f6fc",
        icon_name: str = "cube",
        tone: str = "neutral",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._tone = tone
        self._icon_name = icon_name
        self.setObjectName("MetricCardFrame")
        self.setFixedHeight(84)
        self.setStyleSheet(
            "QFrame#MetricCardFrame { "
            "background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #171a24, stop:1 #12141c); "
            "border-top: 1px solid #272b3d; border-left: 1px solid #232737; "
            "border-right: 1px solid #0c0d13; border-bottom: 1px solid #0b0c10; "
            "border-radius: 14px; }"
        )
        apply_neumorphic_shadow(self, blur=10, offset_x=2, offset_y=2, alpha=58)

        bg, bd, ic_col, tint_hex = self._TONE_STYLES.get(tone, self._TONE_STYLES["neutral"])
        self._tint_color = QColor(tint_hex)
        self._watermark_pm = render_svg_pixmap(icon_name, size=62, color=tint_hex)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(16, 12, 16, 12)
        lay.setSpacing(14)

        icon_box = QFrame()
        icon_box.setObjectName("MetricIconBox")
        icon_box.setFixedSize(46, 46)
        icon_box.setStyleSheet(
            f"QFrame#MetricIconBox {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 12px; }}"
        )
        ib_lay = QVBoxLayout(icon_box)
        ib_lay.setContentsMargins(0, 0, 0, 0)
        ic_lbl = QLabel()
        ic_lbl.setAlignment(Qt.AlignCenter)
        ic_lbl.setPixmap(render_svg_pixmap(icon_name, size=21, color=ic_col))
        ib_lay.addWidget(ic_lbl)
        lay.addWidget(icon_box, 0, Qt.AlignVCenter)

        text_col = QVBoxLayout()
        text_col.setContentsMargins(0, 0, 0, 0)
        text_col.setSpacing(1)

        val_row = QHBoxLayout()
        val_row.setContentsMargins(0, 0, 0, 0)
        val_row.setSpacing(8)
        self.value_label = QLabel(initial_value)
        self.value_label.setStyleSheet(
            f"font-size: 25px; font-weight: 800; color: {value_color}; background: transparent; border: none;"
        )
        val_row.addWidget(self.value_label)
        val_row.addStretch(1)
        text_col.addLayout(val_row)

        self.title_label = QLabel(label)
        self.title_label.setStyleSheet(
            "font-size: 13px; font-weight: 600; color: #cfd5e6; background: transparent; border: none;"
        )
        text_col.addWidget(self.title_label)

        if subtitle:
            sub_lbl = QLabel(subtitle)
            sub_lbl.setStyleSheet(
                "font-size: 11px; color: #7e859c; background: transparent; border: none;"
            )
            text_col.addWidget(sub_lbl)

        lay.addLayout(text_col, 1)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(1, 1, self.width() - 2, self.height() - 2), 12.0, 12.0)
        painter.setClipPath(clip)

        # Subtle left-edge ambient glow wash matching card tone
        grad = QLinearGradient(0, 0, self.width() * 0.55, self.height())
        c0 = QColor(self._tint_color)
        c0.setAlpha(20)
        c1 = QColor(self._tint_color)
        c1.setAlpha(0)
        grad.setColorAt(0.0, c0)
        grad.setColorAt(1.0, c1)
        painter.fillRect(self.rect(), grad)

        # Crisp subtle 3px tinted left accent bar
        bar = QPainterPath()
        bar.addRoundedRect(QRectF(1.0, 14.0, 3.0, self.height() - 28.0), 1.5, 1.5)
        bar_c = QColor(self._tint_color)
        bar_c.setAlpha(180)
        painter.fillPath(bar, bar_c)

        # Faint oversized watermark icon tucked into the bottom-right corner
        painter.setOpacity(0.07)
        wx = self.width() - 56
        wy = self.height() - 52
        painter.drawPixmap(wx, wy, self._watermark_pm)
        painter.end()

    def set_value(self, value: str) -> None:
        self.value_label.setText(value)


def style_modern_table(table: QTableWidget, *, row_height: int = TABLE_ROW_HEIGHT) -> None:
    """Apply clean compact dark styling to a QTableWidget."""
    table.setSelectionBehavior(QAbstractItemView.SelectRows)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.setAlternatingRowColors(False)
    table.setShowGrid(False)
    table.setFocusPolicy(Qt.NoFocus)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(row_height)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)


_PILL_STYLES: dict[str, tuple[str, str, str]] = {
    "healthy": ("#132c22", "#4ade80", "#1f4d3a"),
    "lavender": ("#262247", "#cfcaff", "#423b78"),
    "warn": ("#2e2214", "#f5c073", "#594124"),
    "error": ("#33171e", "#f590a1", "#612936"),
    "neutral": ("#1a1d2a", "#9aa2b8", "#2a2e42"),
}


def make_status_pill(
    text: str, kind: str = "neutral", *, icon_name: Optional[str] = None
) -> QWidget:
    """Return a vertically centered compact pill widget for QTableWidget.setCellWidget."""
    bg, fg, bd = _PILL_STYLES.get(kind, _PILL_STYLES["neutral"])
    holder = QWidget()
    holder.setAttribute(Qt.WA_TranslucentBackground, True)
    lay = QHBoxLayout(holder)
    lay.setContentsMargins(4, 0, 4, 0)
    lay.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

    if icon_name:
        pill = QFrame()
        pill.setObjectName("IconStatusPill")
        pill.setStyleSheet(
            f"QFrame#IconStatusPill {{ background-color: {bg}; border: 1px solid {bd}; border-radius: 8px; }}"
        )
        pl = QHBoxLayout(pill)
        pl.setContentsMargins(8, 2, 9, 2)
        pl.setSpacing(4)
        ic = QLabel()
        ic.setPixmap(render_svg_pixmap(icon_name, size=11, color=fg))
        ic.setStyleSheet("background: transparent; border: none;")
        lbl = QLabel(text)
        lbl.setStyleSheet(
            f"QLabel {{ color: {fg}; font-size: 11px; font-weight: 600; background: transparent; border: none; }}"
        )
        pl.addWidget(ic, 0, Qt.AlignVCenter)
        pl.addWidget(lbl, 0, Qt.AlignVCenter)
        lay.addWidget(pill)
    else:
        pill = QLabel(text)
        pill.setStyleSheet(
            f"QLabel {{ background-color: {bg}; color: {fg}; border: 1px solid {bd}; "
            "border-radius: 8px; padding: 2px 9px; font-size: 11px; font-weight: 600; }}"
        )
        lay.addWidget(pill)
    return holder


def set_table_pill(
    table: QTableWidget,
    row: int,
    col: int,
    text: str,
    kind: str = "neutral",
    *,
    icon_name: Optional[str] = None,
) -> None:
    """Place a status pill in a table cell with generous exact sizeHint so ResizeToContents never clips."""
    widget = make_status_pill(text, kind, icon_name=icon_name)
    hint_w = max(widget.sizeHint().width() + 28, 84)
    sizer = QTableWidgetItem("")
    sizer.setSizeHint(QSize(hint_w, table.verticalHeader().defaultSectionSize()))
    sizer.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
    table.setItem(row, col, sizer)
    table.setCellWidget(row, col, widget)


class FlowLayout(QLayout):
    """Responsive wrapping layout for rounded pill chips and action links."""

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
