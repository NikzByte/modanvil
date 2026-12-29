"""Obsidian + soft lavender subtle neumorphism theme for ModAnvil."""

from __future__ import annotations

from PySide6.QtGui import QColor
from PySide6.QtWidgets import QGraphicsDropShadowEffect, QWidget


def apply_neumorphic_shadow(
    widget: QWidget,
    *,
    blur: float = 12.0,
    offset_x: float = 2.0,
    offset_y: float = 3.0,
    alpha: int = 80,
) -> QGraphicsDropShadowEffect:
    """Attach a light, understated shadow for subtle dark neumorphic depth."""
    shadow = QGraphicsDropShadowEffect(widget)
    shadow.setBlurRadius(blur)
    shadow.setOffset(offset_x, offset_y)
    shadow.setColor(QColor(4, 5, 9, alpha))
    widget.setGraphicsEffect(shadow)
    return shadow


DARK_STYLESHEET = """
/* ==================== BASE OBSIDIAN CANVAS ==================== */
QMainWindow, QDialog, QWidget {
    background-color: #0e1015;
    color: #e6e8f0;
    font-family: "Segoe UI", "Inter", Arial, sans-serif;
    font-size: 13px;
}

/* ==================== TOP HEADER & SIDEBAR ==================== */
QFrame#TopHeaderBar {
    background-color: #0b0c10;
    border-bottom: 1px solid #1d202b;
}

QFrame#Sidebar {
    background-color: #0c0d12;
    border-right: 1px solid #1d202b;
}

QPushButton#NavButton {
    background-color: transparent;
    color: #9ba1b4;
    border: 1px solid transparent;
    border-radius: 10px;
    padding: 10px 14px;
    text-align: left;
    font-weight: 500;
    font-size: 13px;
}

QPushButton#NavButton:hover {
    background-color: #161822;
    color: #eceef6;
    border: 1px solid #222534;
}

QPushButton#NavButton[active="true"] {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #26233d, stop:1 #1a1b28);
    color: #ffffff;
    font-weight: 600;
    border-top: 1px solid #353254;
    border-left: 1px solid #302d4d;
    border-right: 1px solid #1f2232;
    border-bottom: 1px solid #161822;
}

QFrame#InstanceCard {
    background-color: #13151d;
    border-top: 1px solid #232635;
    border-left: 1px solid #202331;
    border-right: 1px solid #0a0b0f;
    border-bottom: 1px solid #090a0e;
    border-radius: 12px;
}

QComboBox#SidebarInstanceCombo {
    background-color: transparent;
    color: #b4bacf;
    border: none;
    padding: 0px 2px;
    font-size: 12px;
}

QComboBox#SidebarInstanceCombo::drop-down {
    width: 0px;
    border: none;
}

QComboBox#SidebarInstanceCombo:hover {
    color: #ffffff;
}

/* ==================== DASHBOARD HERO & CARDS ==================== */
QFrame#NeuCard, QFrame#StatusCard {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #161821, stop:1 #12141b);
    border-top: 1px solid #252838;
    border-left: 1px solid #222534;
    border-right: 1px solid #0c0d12;
    border-bottom: 1px solid #0b0c10;
    border-radius: 14px;
}

QFrame#QuickAccessContainer {
    background-color: #11131a;
    border-top: 1px solid #202330;
    border-left: 1px solid #1d202c;
    border-right: 1px solid #0a0b0f;
    border-bottom: 1px solid #0a0b0f;
    border-radius: 14px;
}

QFrame#QuickTile {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #171923, stop:1 #13151d);
    border-top: 1px solid #242838;
    border-left: 1px solid #212533;
    border-right: 1px solid #0c0d12;
    border-bottom: 1px solid #0b0c10;
    border-radius: 12px;
}

QFrame#QuickTile:hover {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1d2030, stop:1 #171926);
    border: 1px solid #3c3a5c;
}

QPushButton#HeroPrimaryButton {
    background-color: #d6d2ff;
    color: #11121a;
    border: 1px solid #e6e3ff;
    padding: 0px 18px;
    border-radius: 10px;
    font-size: 13.5px;
    font-weight: 700;
}

QPushButton#HeroPrimaryButton:hover {
    background-color: #e4e1ff;
    color: #0b0c12;
}

QPushButton#HeroPrimaryButton:pressed {
    background-color: #beb8fa;
}

QPushButton#HeroSecondaryButton {
    background-color: #161822;
    color: #eceef6;
    border: 1px solid #2b2f40;
    padding: 0px 16px;
    border-radius: 10px;
    font-size: 13.5px;
    font-weight: 600;
}

QPushButton#HeroSecondaryButton:hover {
    background-color: #212432;
    border: 1px solid #3c3f59;
    color: #ffffff;
}

QPushButton#LinkButton {
    background-color: transparent;
    color: #b8b3ff;
    border: none;
    padding: 2px 4px;
    font-weight: 600;
    font-size: 12.5px;
    text-align: left;
}

QPushButton#LinkButton:hover {
    color: #dad7ff;
}

QLabel#HealthyPill {
    background-color: #132c22;
    color: #4ade80;
    border: 1px solid #1f4d3a;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
}

QLabel#WarnPill {
    background-color: #2e2214;
    color: #f6c177;
    border: 1px solid #594124;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
}

QLabel#ErrorPill {
    background-color: #30171d;
    color: #f28b9c;
    border: 1px solid #5e2935;
    border-radius: 11px;
    padding: 3px 10px;
    font-size: 12px;
    font-weight: 600;
}

QLabel#UpdateCountBadge {
    background-color: #c7c3ff;
    color: #11121a;
    border-radius: 12px;
    padding: 0px;
    font-size: 12px;
    font-weight: 800;
}

/* ==================== GROUP BOXES ==================== */
QGroupBox {
    background-color: #13151d;
    border-top: 1px solid #232635;
    border-left: 1px solid #202331;
    border-right: 1px solid #0b0c10;
    border-bottom: 1px solid #0a0b0f;
    border-radius: 12px;
    margin-top: 12px;
    padding: 12px 12px 10px 12px;
    font-weight: 600;
    color: #d7dbe8;
}

QGroupBox::title {
    subcontrol-origin: margin;
    subcontrol-position: top left;
    left: 12px;
    top: 2px;
    padding: 1px 8px;
    background-color: #171923;
    border: 1px solid #242838;
    border-radius: 6px;
    color: #d7dbe8;
}

/* ==================== STANDARD BUTTONS ==================== */
QPushButton {
    background-color: qlineargradient(x1:0, y1:0, x2:1, y2:1, stop:0 #1b1e28, stop:1 #161821);
    color: #e6e8f0;
    border-top: 1px solid #282c3b;
    border-left: 1px solid #252937;
    border-right: 1px solid #0c0d12;
    border-bottom: 1px solid #0b0c10;
    padding: 7px 14px;
    border-radius: 9px;
    font-weight: 500;
    font-size: 13px;
}

QPushButton:hover {
    background-color: #212533;
    border-top: 1px solid #34394d;
    border-left: 1px solid #303547;
    color: #ffffff;
}

QPushButton:pressed {
    background-color: #12141b;
    border-top: 1px solid #0b0c10;
    border-left: 1px solid #0d0e13;
    border-right: 1px solid #262a39;
    border-bottom: 1px solid #2a2e3e;
}

QPushButton:disabled {
    background-color: #12141b;
    color: #555a6b;
    border: 1px solid #1d202b;
}

QPushButton#PrimaryButton {
    background-color: #cec9ff;
    color: #11121a;
    border: 1px solid #e1deff;
    font-weight: 700;
}

QPushButton#PrimaryButton:hover {
    background-color: #dedbff;
    color: #0b0c12;
}

QPushButton#PrimaryButton:pressed {
    background-color: #b5aff5;
}

QPushButton#ChipButton {
    background-color: #171923;
    color: #bfc5d6;
    border-top: 1px solid #252838;
    border-left: 1px solid #222534;
    border-right: 1px solid #0c0d12;
    border-bottom: 1px solid #0b0c10;
    padding: 4px 12px;
    border-radius: 11px;
    font-size: 12px;
}

QPushButton#ChipButton:hover {
    background-color: #202332;
    border: 1px solid #3a385c;
    color: #ffffff;
}

/* ==================== INPUTS, TABLES & LISTS ==================== */
QLineEdit, QComboBox, QSpinBox {
    background-color: #11131a;
    color: #eceef6;
    border-top: 1px solid #0a0b0f;
    border-left: 1px solid #0b0c11;
    border-right: 1px solid #222634;
    border-bottom: 1px solid #252938;
    padding: 7px 12px;
    border-radius: 9px;
    selection-background-color: #464278;
}

QPlainTextEdit, QTextEdit {
    background-color: #11131a;
    color: #eceef6;
    border-top: 1px solid #0a0b0f;
    border-left: 1px solid #0b0c11;
    border-right: 1px solid #222634;
    border-bottom: 1px solid #252938;
    padding: 8px 10px;
    border-radius: 9px;
    selection-background-color: #464278;
}

QLineEdit:focus, QPlainTextEdit:focus, QTextEdit:focus, QComboBox:focus {
    border: 1px solid #7670c7;
    background-color: #0f1118;
}

QComboBox::drop-down {
    border: none;
    width: 22px;
    padding-right: 4px;
}

QComboBox QAbstractItemView {
    background-color: #171923;
    color: #eceef6;
    border: 1px solid #2a2e3e;
    border-radius: 8px;
    selection-background-color: #2c2848;
    padding: 4px;
}

QTableWidget, QTreeWidget, QListWidget {
    background-color: #11131b;
    alternate-background-color: #141720;
    color: #e4e8f0;
    border: 1px solid #222636;
    border-radius: 14px;
    gridline-color: #1a1d29;
    padding: 4px;
    outline: none;
}

QTableWidget::item {
    padding: 6px 12px;
    border-bottom: 1px solid #1a1d28;
}

QListWidget::item {
    padding: 8px 12px;
    border-radius: 8px;
}

QTableWidget::item:selected, QTreeWidget::item:selected, QListWidget::item:selected {
    background-color: #24223d;
    color: #ffffff;
}

QHeaderView::section {
    background-color: #151722;
    color: #9ba2b8;
    border: none;
    border-bottom: 1px solid #222636;
    padding: 9px 12px;
    font-size: 12px;
    font-weight: 600;
}

/* ==================== TABS ==================== */
QTabWidget::pane {
    background-color: #12141d;
    border: 1px solid #222636;
    border-radius: 14px;
    top: -1px;
}

QTabBar::tab {
    background-color: transparent;
    color: #8b92a8;
    border: 1px solid transparent;
    border-bottom: none;
    padding: 9px 18px;
    margin-right: 4px;
    border-top-left-radius: 10px;
    border-top-right-radius: 10px;
    font-size: 13px;
    font-weight: 500;
}

QTabBar::tab:hover:!selected {
    color: #e4e8f0;
    background-color: #171924;
}

QTabBar::tab:selected {
    background-color: #181a28;
    color: #ffffff;
    font-weight: 700;
    border-top: 2px solid #b8b3ff;
    border-left: 1px solid #25283a;
    border-right: 1px solid #25283a;
}

/* ==================== MISC CONTROLS ==================== */
QSplitter::handle {
    background-color: transparent;
    width: 8px;
    height: 8px;
}

QSplitter::handle:hover {
    background-color: #26293a;
    border-radius: 3px;
}

QProgressBar {
    background-color: #11131a;
    border: 1px solid #222534;
    border-radius: 6px;
    text-align: center;
    color: #eceef6;
    height: 15px;
    font-size: 11px;
}

QProgressBar::chunk {
    background-color: #9e98f5;
    border-radius: 5px;
}

QStatusBar {
    background-color: #0b0c10;
    color: #888fa3;
    border-top: 1px solid #1b1e29;
    padding: 2px 10px;
}

QCheckBox {
    spacing: 8px;
    color: #dce0ec;
    background: transparent;
}

QCheckBox::indicator {
    width: 15px;
    height: 15px;
    border-radius: 4px;
    background-color: #11131a;
    border: 1px solid #2b2f40;
}

QCheckBox::indicator:checked {
    background-color: #b8b3ff;
    border: 1px solid #d4d0ff;
}

/* ==================== SCROLLBARS ==================== */
QScrollBar:vertical {
    background: #101218;
    width: 8px;
    margin: 4px 2px 4px 2px;
    border-radius: 4px;
}

QScrollBar::handle:vertical {
    background: #272b3b;
    min-height: 28px;
    border-radius: 4px;
}

QScrollBar::handle:vertical:hover {
    background: #3b4057;
}

QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical,
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {
    background: none;
    height: 0px;
}

QScrollBar:horizontal {
    background: #101218;
    height: 8px;
    margin: 2px 4px 2px 4px;
    border-radius: 4px;
}

QScrollBar::handle:horizontal {
    background: #272b3b;
    min-width: 28px;
    border-radius: 4px;
}

QScrollBar::handle:horizontal:hover {
    background: #3b4057;
}

QScrollBar::add-line:horizontal, QScrollBar::sub-line:horizontal,
QScrollBar::add-page:horizontal, QScrollBar::sub-page:horizontal {
    background: none;
    width: 0px;
}

/* ==================== LABELS & BADGES ==================== */
QLabel {
    background: transparent;
}

QLabel#SectionTitle {
    font-size: 18px;
    font-weight: 700;
    color: #f3f5fa;
}

QLabel#MutedLabel {
    color: #8b92a6;
    font-size: 12px;
}

QLabel#PillBadge {
    background-color: #141620;
    color: #c2c0e8;
    border: 1px solid #26293a;
    border-radius: 9px;
    padding: 4px 10px;
    font-size: 12px;
}

QLabel#WarningBanner {
    background-color: #2b2216;
    color: #f2cb7e;
    border: 1px solid #523e21;
    border-radius: 8px;
    padding: 8px 12px;
}
"""
