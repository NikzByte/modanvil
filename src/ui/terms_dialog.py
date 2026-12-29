"""Frameless obsidian + lavender Terms & Conditions dialog (first-run gate and Settings viewer)."""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import Qt
from PySide6.QtGui import QShowEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QWidget,
)

from core.legal import TERMS_VERSION, load_terms_text
from ui.dialogs import FramelessDialog


class TermsDialog(FramelessDialog):
    """Dark modal showing ModAnvil Terms & Conditions for acceptance or read-only review."""

    def __init__(
        self,
        *,
        require_acceptance: bool = True,
        accepted_at: str = "",
        accepted_source: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            "ModAnvil Terms & Conditions",
            icon_name="shield",
            icon_color="#c5c0ff",
            show_header_bar=True,
            parent=parent,
        )
        self._require_acceptance = require_acceptance
        self.setModal(True)
        self.set_dialog_min_size(600, 490)
        self.resize(640, 540)

        # Top subtitle + version/status pill
        meta_row = QHBoxLayout()
        meta_row.setSpacing(10)
        subtitle_text = (
            "Please review and accept the Terms & Conditions before using ModAnvil."
            if require_acceptance
            else "Review the ModAnvil Terms & Conditions governing this application."
        )
        subtitle = QLabel(subtitle_text)
        subtitle.setWordWrap(True)
        subtitle.setStyleSheet("font-size: 12.5px; color: #9ea6bd;")
        meta_row.addWidget(subtitle, 1)

        ver_pill = QLabel(f"Version {TERMS_VERSION}")
        ver_pill.setStyleSheet(
            "background-color: #1f2238; color: #c5c0ff; border: 1px solid #35385a; "
            "border-radius: 10px; padding: 3px 10px; font-size: 11px; font-weight: 600;"
        )
        meta_row.addWidget(ver_pill, 0, Qt.AlignVCenter)
        self.body_layout.addLayout(meta_row)

        # Scrollable read-only terms document
        self.terms_view = QPlainTextEdit()
        self.terms_view.setReadOnly(True)
        self.terms_view.setPlainText(load_terms_text())
        self.terms_view.setStyleSheet(
            "QPlainTextEdit {"
            "  background-color: #0c0e15;"
            "  color: #d6dce9;"
            "  border: 1px solid #24283e;"
            "  border-radius: 10px;"
            "  padding: 12px 14px;"
            "  font-size: 12.5px;"
            "  selection-background-color: #3a3768;"
            "}"
        )
        self.body_layout.addWidget(self.terms_view, 1)

        self.chk_accept: Optional[QCheckBox] = None
        self.btn_decline: Optional[QPushButton] = None
        self.btn_accept: Optional[QPushButton] = None

        if require_acceptance:
            self.chk_accept = QCheckBox(
                "I have read and agree to the ModAnvil Terms & Conditions"
            )
            self.chk_accept.setCursor(Qt.PointingHandCursor)
            self.chk_accept.setStyleSheet("font-size: 12.5px; color: #eef2fb; spacing: 8px;")
            self.chk_accept.toggled.connect(self._on_toggle_accept)
            self.body_layout.addWidget(self.chk_accept)

            btn_row = QHBoxLayout()
            btn_row.setSpacing(10)
            btn_row.addStretch(1)

            self.btn_decline = QPushButton("Decline && Exit")
            self.btn_decline.setCursor(Qt.PointingHandCursor)
            self.btn_decline.setFixedHeight(36)
            self.btn_decline.setMinimumWidth(124)
            self.btn_decline.clicked.connect(self.reject)
            btn_row.addWidget(self.btn_decline)

            self.btn_accept = QPushButton("Accept && Continue")
            self.btn_accept.setObjectName("PrimaryButton")
            self.btn_accept.setCursor(Qt.PointingHandCursor)
            self.btn_accept.setFixedHeight(36)
            self.btn_accept.setMinimumWidth(156)
            self.btn_accept.setEnabled(False)
            self.btn_accept.clicked.connect(self.accept)
            btn_row.addWidget(self.btn_accept)

            self.body_layout.addLayout(btn_row)
        else:
            footer = QHBoxLayout()
            footer.setSpacing(8)
            status_text = f"Accepted · Terms v{TERMS_VERSION}"
            if accepted_source == "installer":
                status_text += " (via Windows Installer)"
            if accepted_at:
                status_text += f" · {accepted_at[:10]}"
            pill = QLabel(status_text)
            pill.setObjectName("HealthyPill")
            footer.addWidget(pill, 0, Qt.AlignVCenter)
            footer.addStretch(1)
            self.body_layout.addLayout(footer)

    def _on_toggle_accept(self, checked: bool) -> None:
        if self.btn_accept is not None:
            self.btn_accept.setEnabled(checked)

    def showEvent(self, event: QShowEvent) -> None:
        super().showEvent(event)
        if self.parentWidget() is None:
            screen = QApplication.primaryScreen()
            if screen is not None:
                geo = screen.availableGeometry()
                cx = geo.x() + (geo.width() - self.width()) // 2
                cy = geo.y() + (geo.height() - self.height()) // 2
                self.move(max(geo.x(), cx), max(geo.y(), cy))
