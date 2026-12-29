"""Obsidian + lavender modal scan progress & results popup for ModAnvil."""

from __future__ import annotations

from typing import Callable, Optional

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from database.models import IssueSeverity, MinecraftInstance, ScanResult
from ui.dialogs import FramelessDialog
from ui.icons import make_icon, render_svg_pixmap
from ui.theme import apply_neumorphic_shadow


class ScanPopupDialog(FramelessDialog):
    """Frameless modal popup showing live mod scan progress and transitioning seamlessly to the scan summary."""

    def __init__(
        self,
        instance: MinecraftInstance,
        *,
        on_navigate: Optional[Callable[[int], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            "ModAnvil — Mod Scan",
            show_header_bar=False,
            parent=parent,
        )
        self._instance = instance
        self._on_navigate = on_navigate
        self._has_issues = False

        self.setWindowModality(Qt.WindowModal)
        self.set_dialog_width(560, 740)

        root = self.body_layout
        root.setContentsMargins(20, 18, 20, 18)
        root.setSpacing(14)

        # ==================== HEADER ====================
        hdr = QHBoxLayout()
        hdr.setSpacing(12)

        self.hdr_icon_box = QFrame()
        self.hdr_icon_box.setObjectName("ScanIconBox")
        self.hdr_icon_box.setFixedSize(40, 40)
        self.hdr_icon_box.setStyleSheet(
            "QFrame#ScanIconBox { background-color: #1c1a30; border: 1px solid #353159; border-radius: 10px; }"
        )
        ib_lay = QVBoxLayout(self.hdr_icon_box)
        ib_lay.setContentsMargins(0, 0, 0, 0)
        self.hdr_icon = QLabel()
        self.hdr_icon.setAlignment(Qt.AlignCenter)
        self.hdr_icon.setPixmap(render_svg_pixmap("search", size=20, color="#c8c3ff"))
        ib_lay.addWidget(self.hdr_icon)
        hdr.addWidget(self.hdr_icon_box)

        title_col = QVBoxLayout()
        title_col.setSpacing(2)
        self.lbl_title = QLabel("Scanning Your Mods...")
        self.lbl_title.setStyleSheet("font-size: 16px; font-weight: 800; color: #f4f6fc;")
        mc_v = instance.mc_version or "MC ?"
        self.lbl_instance = QLabel(f"{instance.name}  ·  {mc_v}  ·  {instance.loader.value}")
        self.lbl_instance.setStyleSheet("font-size: 12px; color: #8f96ad;")
        title_col.addWidget(self.lbl_title)
        title_col.addWidget(self.lbl_instance)
        hdr.addLayout(title_col, 1)

        self.status_pill = QLabel("● Scanning")
        self.status_pill.setObjectName("PillBadge")
        hdr.addWidget(self.status_pill, 0, Qt.AlignVCenter)

        self.hdr_close_btn = self.make_close_button()
        hdr.addWidget(self.hdr_close_btn, 0, Qt.AlignVCenter)
        root.addLayout(hdr)

        # ==================== PROGRESS BAR & STATUS ====================
        self.lbl_progress = QLabel("Reading mod metadata and checking compatibility...")
        self.lbl_progress.setStyleSheet("font-size: 12.5px; color: #b7bed4;")
        self.lbl_progress.setWordWrap(True)
        root.addWidget(self.lbl_progress)

        self.bar = QProgressBar()
        self.bar.setFixedHeight(6)
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setValue(120)
        self.bar.setStyleSheet(
            "QProgressBar { background-color: #1c1f2e; border: none; border-radius: 3px; }"
            "QProgressBar::chunk { background-color: #c5c0ff; border-radius: 3px; }"
        )
        root.addWidget(self.bar)

        self._bar_anim = QPropertyAnimation(self.bar, b"value", self)
        self._bar_anim.setEasingCurve(QEasingCurve.OutCubic)

        # ==================== SUMMARY SECTION (REVEALED ON COMPLETE) ====================
        self.summary_wrap = QWidget()
        self.summary_wrap.setAttribute(Qt.WA_TranslucentBackground, True)
        sum_lay = QVBoxLayout(self.summary_wrap)
        sum_lay.setContentsMargins(0, 2, 0, 0)
        sum_lay.setSpacing(12)

        # 3-stat compact strip
        stats_row = QHBoxLayout()
        stats_row.setSpacing(10)
        self._stat_mods = self._make_stat_tile("Mods Found", "0", "#f3f5fc")
        self._stat_enabled = self._make_stat_tile("Enabled", "0", "#4ade80")
        self._stat_issues = self._make_stat_tile("Issues", "0", "#c5c0ff")
        for tile_frame, _ in (self._stat_mods, self._stat_enabled, self._stat_issues):
            stats_row.addWidget(tile_frame, 1)
        sum_lay.addLayout(stats_row)

        # Scrollable findings box
        self.findings_scroll = QScrollArea()
        self.findings_scroll.setObjectName("ScanFindingsScroll")
        self.findings_scroll.setWidgetResizable(True)
        self.findings_scroll.setFrameShape(QFrame.NoFrame)
        self.findings_scroll.setMinimumHeight(240)
        self.findings_scroll.setMaximumHeight(360)
        self.findings_scroll.setStyleSheet(
            "QScrollArea#ScanFindingsScroll { background-color: #151722; border: 1px solid #24283a; border-radius: 10px; }"
        )
        self.findings_container = QWidget()
        self.findings_container.setObjectName("ScanFindingsInner")
        self.findings_container.setStyleSheet("QWidget#ScanFindingsInner { background: transparent; }")
        self.findings_lay = QVBoxLayout(self.findings_container)
        self.findings_lay.setContentsMargins(12, 10, 12, 10)
        self.findings_lay.setSpacing(8)
        self.findings_scroll.setWidget(self.findings_container)
        sum_lay.addWidget(self.findings_scroll, 1)

        self.summary_wrap.setVisible(False)
        root.addWidget(self.summary_wrap, 1)

        # ==================== ACTION BUTTONS ====================
        btn_row = QHBoxLayout()
        btn_row.setSpacing(8)
        btn_row.addStretch(1)

        self.btn_secondary = QPushButton("Open Mod Manager")
        self.btn_secondary.setCursor(Qt.PointingHandCursor)
        self.btn_secondary.setVisible(False)
        self.btn_secondary.clicked.connect(self._go_mod_manager)
        btn_row.addWidget(self.btn_secondary)

        self.btn_primary = QPushButton("Troubleshoot Issues  →")
        self.btn_primary.setObjectName("PrimaryButton")
        self.btn_primary.setCursor(Qt.PointingHandCursor)
        self.btn_primary.setVisible(False)
        self.btn_primary.clicked.connect(self._on_primary_clicked)
        btn_row.addWidget(self.btn_primary)

        self._btn_row_widget = QWidget()
        self._btn_row_widget.setAttribute(Qt.WA_TranslucentBackground, True)
        btn_row.setContentsMargins(0, 0, 0, 0)
        self._btn_row_widget.setLayout(btn_row)
        self._btn_row_widget.setVisible(False)
        root.addWidget(self._btn_row_widget)

    def _make_stat_tile(self, label: str, initial: str, color: str) -> tuple[QFrame, QLabel]:
        box = QFrame()
        box.setObjectName("ScanStatTile")
        box.setStyleSheet(
            "QFrame#ScanStatTile { background-color: #151722; border: 1px solid #24283a; border-radius: 10px; }"
        )
        apply_neumorphic_shadow(box, blur=6, offset_x=1, offset_y=2, alpha=45)
        lay = QVBoxLayout(box)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(2)
        val_lbl = QLabel(initial)
        val_lbl.setStyleSheet(f"font-size: 18px; font-weight: 800; color: {color};")
        cap_lbl = QLabel(label)
        cap_lbl.setStyleSheet("font-size: 11.5px; color: #8c93a8;")
        lay.addWidget(val_lbl)
        lay.addWidget(cap_lbl)
        return box, val_lbl

    def _animate_bar(self, target: int, duration_ms: int = 240) -> None:
        self._bar_anim.stop()
        self._bar_anim.setDuration(duration_ms)
        self._bar_anim.setStartValue(self.bar.value())
        self._bar_anim.setEndValue(max(0, min(1000, target)))
        self._bar_anim.start()

    def update_progress(self, current: int, total: int, message: str) -> None:
        if message:
            self.lbl_progress.setText(message)
        if total > 0:
            pct = int((current / total) * 900)
            self._animate_bar(max(140, pct), duration_ms=180)

    def show_error(self, message: str) -> None:
        self._animate_bar(1000, duration_ms=200)
        self.lbl_title.setText("Scan Failed")
        self.status_pill.setText("● Error")
        self.status_pill.setObjectName("ErrorPill")
        self.status_pill.style().unpolish(self.status_pill)
        self.status_pill.style().polish(self.status_pill)
        self.hdr_icon.setPixmap(render_svg_pixmap("alert_circle", size=20, color="#f28b9c"))
        self.lbl_progress.setText(message)

    def show_results(self, scan_result: ScanResult) -> None:
        self._animate_bar(1000, duration_ms=260)
        mods = scan_result.mods
        enabled = scan_result.enabled_mods
        real_issues = [i for i in scan_result.issues if i.code != "missing_mods_dir"]
        critical = [
            i for i in real_issues if i.severity in (IssueSeverity.CRITICAL, IssueSeverity.ERROR)
        ]
        self._has_issues = bool(real_issues)

        self.lbl_title.setText("Mod Scan Complete")
        self._stat_mods[1].setText(str(len(mods)))
        self._stat_enabled[1].setText(str(len(enabled)))
        self._stat_issues[1].setText(str(len(real_issues)))

        if not real_issues:
            self._stat_issues[1].setStyleSheet("font-size: 18px; font-weight: 800; color: #4ade80;")
            self.status_pill.setText("● Healthy")
            self.status_pill.setObjectName("HealthyPill")
            self.hdr_icon.setPixmap(render_svg_pixmap("check_circle", size=20, color="#4ade80"))
            self.lbl_progress.setText(
                f"Scanned {len(mods)} mod(s) — no compatibility issues or missing dependencies found."
            )
        elif critical:
            self._stat_issues[1].setStyleSheet("font-size: 18px; font-weight: 800; color: #f28b9c;")
            self.status_pill.setText(f"● {len(real_issues)} Issue{'s' if len(real_issues) != 1 else ''}")
            self.status_pill.setObjectName("ErrorPill")
            self.hdr_icon.setPixmap(render_svg_pixmap("alert_circle", size=20, color="#f28b9c"))
            self.lbl_progress.setText(
                f"Scanned {len(mods)} mod(s) and found {len(real_issues)} issue(s) that may affect Minecraft."
            )
        else:
            self._stat_issues[1].setStyleSheet("font-size: 18px; font-weight: 800; color: #f6c177;")
            self.status_pill.setText(f"● {len(real_issues)} Warning{'s' if len(real_issues) != 1 else ''}")
            self.status_pill.setObjectName("WarnPill")
            self.hdr_icon.setPixmap(render_svg_pixmap("warning_triangle", size=20, color="#f6c177"))
            self.lbl_progress.setText(
                f"Scanned {len(mods)} mod(s) and found {len(real_issues)} warning(s)."
            )

        self.status_pill.style().unpolish(self.status_pill)
        self.status_pill.style().polish(self.status_pill)

        # Clear prior findings if any
        while self.findings_lay.count():
            item = self.findings_lay.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()

        if not real_issues:
            ok_row = QHBoxLayout()
            ok_row.setSpacing(10)
            ic = QLabel()
            ic.setPixmap(render_svg_pixmap("check_circle", size=20, color="#4ade80"))
            txt = QLabel(
                f"Everything looks good! Your {len(mods)} installed mod(s) match "
                f"Minecraft {self._instance.mc_version or '?'} ({self._instance.loader.value})."
            )
            txt.setWordWrap(True)
            txt.setStyleSheet("font-size: 13px; color: #d4deea;")
            ok_row.addWidget(ic, 0, Qt.AlignTop)
            ok_row.addWidget(txt, 1)
            holder = QWidget()
            holder.setAttribute(Qt.WA_TranslucentBackground, True)
            holder.setLayout(ok_row)
            self.findings_lay.addWidget(holder)
        else:
            for issue in real_issues[:12]:
                is_err = issue.severity in (IssueSeverity.CRITICAL, IssueSeverity.ERROR)
                ic_name = "alert_circle" if is_err else "warning_triangle"
                ic_col = "#f28b9c" if is_err else "#f6c177"

                row_w = QFrame()
                row_w.setObjectName("ScanIssueRow")
                row_w.setStyleSheet(
                    "QFrame#ScanIssueRow { background-color: #11131b; border: 1px solid #222638; border-radius: 8px; }"
                )
                rl = QHBoxLayout(row_w)
                rl.setContentsMargins(10, 8, 10, 8)
                rl.setSpacing(9)

                ic = QLabel()
                ic.setPixmap(render_svg_pixmap(ic_name, size=16, color=ic_col))
                rl.addWidget(ic, 0, Qt.AlignTop)

                col = QVBoxLayout()
                col.setSpacing(2)
                t_lbl = QLabel(issue.title)
                t_lbl.setWordWrap(True)
                t_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #f0f2fa;")
                d_lbl = QLabel(issue.suggested_fix or issue.description)
                d_lbl.setWordWrap(True)
                d_lbl.setStyleSheet("font-size: 11.5px; color: #969db4;")
                col.addWidget(t_lbl)
                col.addWidget(d_lbl)
                rl.addLayout(col, 1)
                self.findings_lay.addWidget(row_w)
        self.findings_lay.addStretch(1)

        if not real_issues:
            self.findings_scroll.setMinimumHeight(88)
            self.findings_scroll.setMaximumHeight(120)
        else:
            # Show up to ~4 issue cards comfortably without cramping or requiring tiny-window scrolling
            ideal_h = min(340, max(180, len(real_issues) * 86 + 24))
            self.findings_scroll.setMinimumHeight(ideal_h)
            self.findings_scroll.setMaximumHeight(380)

        self.summary_wrap.setVisible(True)
        self._btn_row_widget.setVisible(True)
        self.btn_secondary.setVisible(self._has_issues)
        self.btn_primary.setVisible(True)
        if self._has_issues:
            self.btn_primary.setText("  Troubleshoot Issues  →")
            self.btn_primary.setIcon(make_icon("wrench", size=14, color="#11121a"))
            self.btn_primary.setIconSize(QSize(14, 14))
        else:
            self.btn_primary.setText("  Open Mod Manager  →")
            self.btn_primary.setIcon(make_icon("folder", size=14, color="#11121a"))
            self.btn_primary.setIconSize(QSize(14, 14))
        self.adjustSize()
        self.recenter_over_parent()

    def _go_mod_manager(self) -> None:
        self.accept()
        if self._on_navigate is not None:
            self._on_navigate(1)

    def _on_primary_clicked(self) -> None:
        self.accept()
        if self._on_navigate is not None:
            self._on_navigate(2 if self._has_issues else 1)
