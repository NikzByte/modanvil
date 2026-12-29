"""Frameless obsidian + lavender modal dialog base and drop-in message box for ModAnvil."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QMouseEvent, QShowEvent
from PySide6.QtWidgets import (
    QDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ui.icons import make_icon, render_svg_pixmap
from ui.theme import apply_neumorphic_shadow


class FramelessDialog(QDialog):
    """Draggable, rounded, shadow-framed obsidian popup with zero native Windows white title bar."""

    def __init__(
        self,
        title: str = "",
        *,
        icon_name: str = "anvil",
        icon_color: str = "#c5c0ff",
        show_header_bar: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._drag_offset: Optional[QPoint] = None
        self._centered_once = False

        self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        if title:
            self.setWindowTitle(title)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(12, 12, 12, 12)
        outer.setSpacing(0)

        self.shell = QFrame()
        self.shell.setObjectName("FramelessDialogShell")
        self.shell.setStyleSheet(
            "QFrame#FramelessDialogShell { background-color: #11131b; "
            "border: 1px solid #2b3048; border-radius: 14px; }"
        )
        apply_neumorphic_shadow(self.shell, blur=24, offset_x=0, offset_y=6, alpha=160)
        outer.addWidget(self.shell)

        self.body_layout = QVBoxLayout(self.shell)
        self.body_layout.setContentsMargins(20, 16, 20, 18)
        self.body_layout.setSpacing(12)

        self.header_title_label: Optional[QLabel] = None
        self.header_close_btn: Optional[QPushButton] = None

        if show_header_bar:
            hdr = QHBoxLayout()
            hdr.setContentsMargins(0, 0, 0, 2)
            hdr.setSpacing(10)

            ic_lbl = QLabel()
            ic_lbl.setPixmap(render_svg_pixmap(icon_name, size=18, color=icon_color))
            hdr.addWidget(ic_lbl, 0, Qt.AlignVCenter)

            self.header_title_label = QLabel(title)
            self.header_title_label.setStyleSheet(
                "font-size: 14.5px; font-weight: 700; color: #f4f6fc;"
            )
            hdr.addWidget(self.header_title_label, 1, Qt.AlignVCenter)

            self.header_close_btn = self.make_close_button()
            hdr.addWidget(self.header_close_btn, 0, Qt.AlignVCenter)
            self.body_layout.addLayout(hdr)

            sep = QFrame()
            sep.setFixedHeight(1)
            sep.setStyleSheet("background-color: #202436; border: none;")
            self.body_layout.addWidget(sep)

    def make_close_button(self) -> QPushButton:
        btn = QPushButton()
        btn.setFixedSize(28, 28)
        btn.setIcon(make_icon("close", size=15, color="#8f96ad", active_color="#ffffff"))
        btn.setIconSize(QSize(15, 15))
        btn.setCursor(Qt.PointingHandCursor)
        btn.setToolTip("Close")
        btn.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 7px; padding: 0px; }"
            "QPushButton:hover { background-color: #26293d; }"
        )
        btn.clicked.connect(self.reject)
        return btn

    def set_dialog_width(self, min_w: int, max_w: Optional[int] = None) -> None:
        # Account for 24px transparent shadow margin
        self.setMinimumWidth(min_w + 24)
        if max_w is not None:
            self.setMaximumWidth(max_w + 24)

    def set_dialog_min_size(self, min_w: int, min_h: int) -> None:
        self.setMinimumSize(min_w + 24, min_h + 24)

    def recenter_over_parent(self) -> None:
        parent = self.parentWidget()
        if parent is None:
            return
        top_win = parent.window()
        pg = top_win.frameGeometry()
        cx = pg.x() + (pg.width() - self.width()) // 2
        cy = pg.y() + (pg.height() - self.height()) // 2
        self.move(max(0, cx), max(0, cy))

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if not self._centered_once:
            self._centered_once = True
            self.recenter_over_parent()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._drag_offset = event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag_offset is not None and (event.buttons() & Qt.LeftButton):
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self._drag_offset = None
        super().mouseReleaseEvent(event)


class ModAnvilMessageBox(FramelessDialog):
    """Drop-in frameless dark replacement for QMessageBox.information / warning / critical / question."""

    Yes = QMessageBox.Yes
    No = QMessageBox.No
    Ok = QMessageBox.Ok
    Cancel = QMessageBox.Cancel

    def __init__(
        self,
        title: str,
        message: str,
        *,
        kind: str = "info",
        buttons=QMessageBox.Ok,
        default_button=None,
        parent: Optional[QWidget] = None,
    ) -> None:
        icon_map = {
            "info": ("info_circle", "#c5c0ff"),
            "warning": ("warning_triangle", "#f5c073"),
            "critical": ("alert_circle", "#f28b9c"),
            "question": ("info_circle", "#c5c0ff"),
        }
        ic_name, ic_color = icon_map.get(kind, ("info_circle", "#c5c0ff"))
        super().__init__(
            title,
            icon_name=ic_name,
            icon_color=ic_color,
            show_header_bar=True,
            parent=parent,
        )
        self.set_dialog_width(400, 560)
        self._clicked_button = QMessageBox.Cancel

        msg_lbl = QLabel(message)
        msg_lbl.setWordWrap(True)
        msg_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        msg_lbl.setStyleSheet("font-size: 13px; color: #d6dce9; line-height: 1.45;")
        self.body_layout.addWidget(msg_lbl)

        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        order = [
            (QMessageBox.No, "No", False),
            (QMessageBox.Cancel, "Cancel", False),
            (QMessageBox.Yes, "Yes", True),
            (QMessageBox.Ok, "OK", True),
        ]
        for flag, text, is_primary in order:
            if buttons & flag:
                btn = QPushButton(text)
                btn.setCursor(Qt.PointingHandCursor)
                btn.setMinimumWidth(82)
                if is_primary:
                    btn.setObjectName("PrimaryButton")
                if default_button is not None and flag == default_button:
                    btn.setDefault(True)
                btn.clicked.connect(lambda _c=False, f=flag: self._choose(f))
                btn_row.addWidget(btn)

        self.body_layout.addSpacing(4)
        self.body_layout.addLayout(btn_row)

    def _choose(self, button_flag) -> None:
        self._clicked_button = button_flag
        self.accept()

    def chosen_button(self):
        return self._clicked_button

    @classmethod
    def _run(cls, parent, title: str, text: str, *, kind: str, buttons, default_button=None):
        dlg = cls(
            title,
            text,
            kind=kind,
            buttons=buttons,
            default_button=default_button,
            parent=parent,
        )
        dlg.exec()
        return dlg.chosen_button()

    @classmethod
    def information(cls, parent, title: str, text: str, buttons=QMessageBox.Ok, defaultButton=QMessageBox.Ok):
        return cls._run(parent, title, text, kind="info", buttons=buttons, default_button=defaultButton)

    @classmethod
    def warning(cls, parent, title: str, text: str, buttons=QMessageBox.Ok, defaultButton=QMessageBox.Ok):
        return cls._run(parent, title, text, kind="warning", buttons=buttons, default_button=defaultButton)

    @classmethod
    def critical(cls, parent, title: str, text: str, buttons=QMessageBox.Ok, defaultButton=QMessageBox.Ok):
        return cls._run(parent, title, text, kind="critical", buttons=buttons, default_button=defaultButton)

    @classmethod
    def question(
        cls,
        parent,
        title: str,
        text: str,
        buttons=QMessageBox.Yes | QMessageBox.No,
        defaultButton=QMessageBox.Yes,
    ):
        return cls._run(parent, title, text, kind="question", buttons=buttons, default_button=defaultButton)
