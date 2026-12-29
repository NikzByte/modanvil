"""Troubleshoot page matching ModAnvil's structured AI chat, progress checklist, Issue Overview, and Quick Actions layout."""

from __future__ import annotations

import html
import math
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional
from urllib.parse import quote, urlencode, urlparse

from PySide6.QtCore import QEasingCurve, QPropertyAnimation, QSize, Qt, QThreadPool, QTimer, QUrl, Signal
from PySide6.QtGui import (
    QColor,
    QDesktopServices,
    QFont,
    QFontMetrics,
    QIcon,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
    QTextDocument,
)
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QGraphicsOpacityEffect,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from core.app_context import AppContext
from core.backup_manager import detect_running_minecraft
from core.log_analyzer import discover_instance_logs
from core.paths import get_resource_path
from database.models import (
    ConfidenceLevel,
    DiagnosticReport,
    IssueSeverity,
    MinecraftInstance,
    ModMetadata,
    RepairAction,
    RepairResult,
    ScanResult,
)
from ui.dialogs import FramelessDialog, ModAnvilMessageBox as QMessageBox
from ui.icons import make_icon, render_svg_pixmap
from ui.theme import apply_neumorphic_shadow
from ui.widgets import (
    CARD_GAP,
    PAGE_MARGINS,
    PAGE_SPACING,
    FlowLayout,
    build_page_header,
    set_table_pill,
    style_modern_table,
)
from ui.workers import FunctionWorker


class RepairPreviewDialog(FramelessDialog):
    """Displays proposed automatic repair changes, affected files, and asks explicit confirmation."""

    def __init__(self, action: RepairAction, parent: Optional[QWidget] = None) -> None:
        super().__init__(
            f"Confirm Automatic Repair — {action.action_type}",
            icon_name="wrench",
            parent=parent,
        )
        self.set_dialog_width(520)
        layout = self.body_layout

        title = QLabel(action.title)
        title.setObjectName("SectionTitle")
        layout.addWidget(title)

        details = QTextEdit()
        details.setReadOnly(True)
        lines = [
            f"Operation Type: {action.action_type} (predefined safe operation)",
            "",
            "Why Recommended:",
            action.reason,
            "",
            "Affected Mods:",
            *(f"  - {m}" for m in (action.affected_mods or ["(Resolved at execution)"])),
            "",
            "Affected Files:",
            *(f"  - {f}" for f in (action.affected_files or ["(Determined from repository / mods folder)"])),
            "",
            "Safety Guarantee:",
            "  - A backup or reversible rename will be created before any modification.",
            "  - Your world saves, screenshots, and resource packs will never be touched.",
            "  - The instance will be rescanned afterward and you can roll back this change.",
        ]
        details.setPlainText("\n".join(lines))
        layout.addWidget(details)

        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        if ok_btn:
            ok_btn.setText("Approve && Apply Fix")
            ok_btn.setObjectName("PrimaryButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)


class PasteLogDialog(FramelessDialog):
    """Modal dialog for pasting raw Minecraft error text or crash reports cleanly."""

    def __init__(self, initial_text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(
            "Paste Crash Report or Error Log",
            icon_name="paperclip",
            parent=parent,
        )
        self.set_dialog_min_size(600, 420)
        layout = self.body_layout
        layout.addWidget(
            QLabel("Paste crash report text or error lines below. It will be attached to your next diagnosis:")
        )
        self.editor = QPlainTextEdit()
        self.editor.setPlainText(initial_text)
        self.editor.setPlaceholderText("Paste Minecraft crash report or stack trace here...")
        layout.addWidget(self.editor, 1)

        btn_row = QHBoxLayout()
        btn_clear = QPushButton("Clear")
        btn_clear.clicked.connect(self.editor.clear)
        btn_row.addWidget(btn_clear)
        btn_row.addStretch()
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        ok_btn = buttons.button(QDialogButtonBox.Ok)
        if ok_btn:
            ok_btn.setObjectName("PrimaryButton")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        btn_row.addWidget(buttons)
        layout.addLayout(btn_row)

    def get_text(self) -> str:
        return self.editor.toPlainText().strip()


def _highlight_guide_html(text: str) -> str:
    """Turn plain troubleshooting text into scannable HTML with subtle highlights for quoted terms & MC versions."""
    escaped = html.escape(text)
    # Highlight single-quoted mod / button names ('Fabric API', 'Rescan Mods')
    escaped = re.sub(
        r"&#x27;([^&#]{1,64})&#x27;",
        r"<span style='color:#f5f7ff; font-weight:600;'>\1</span>",
        escaped,
    )
    # Highlight Minecraft version numbers like 1.21.11 or 1.21.4
    escaped = re.sub(
        r"\b(1\.\d{1,2}(?:\.\d{1,2})?)\b",
        r"<span style='color:#d4d0ff; font-weight:600;'>\1</span>",
        escaped,
    )
    return escaped


def _parse_guide_step(raw_step: str) -> tuple[str, str, str, str]:
    """Parse a manual guide step into (tone, badge_text, title, body)."""
    s = raw_step.strip()
    m = re.match(r"^\[Confirmed\s*[—\-–]\s*(.+?)\]:\s*(.+)$", s, flags=re.IGNORECASE)
    if m:
        return "confirmed", "CONFIRMED ISSUE", m.group(1).strip(), m.group(2).strip()

    m = re.match(r"^\[Suspected\s*[—\-–]\s*(.+?)\]:\s*(.+)$", s, flags=re.IGNORECASE)
    if m:
        return "suspected", "SUSPECTED CAUSE", m.group(1).strip(), m.group(2).strip()

    m = re.match(r"^\[AI Suggestion\]:\s*(.+)$", s, flags=re.IGNORECASE)
    if m:
        return "recommended", "RECOMMENDED", "", m.group(1).strip()

    low = s.lower()
    if low.startswith("close minecraft"):
        return "prep", "BEFORE YOU START", "Close Minecraft and its launcher", s
    if low.startswith("after applying changes"):
        return "verify", "VERIFY FIX", "Rescan & test in Minecraft", s
    if low.startswith("if the issue persists"):
        return "info", "IF STILL BROKEN", "Collect extra diagnostics", s
    if low.startswith("no confirmed errors"):
        return "info", "STATUS", "No confirmed errors found", s
    return "info", "STEP", "", s


_TRUSTED_GUIDE_HOSTS = frozenset(
    {
        "modrinth.com",
        "adoptium.net",
        "fabricmc.net",
        "neoforged.net",
        "files.minecraftforge.net",
        "quiltmc.org",
    }
)

_VERIFIED_MODRINTH_IDS: dict[str, tuple[str, str]] = {
    "fabric-api": ("Fabric API", "P7dR8mSH"),
    "fabric": ("Fabric API", "P7dR8mSH"),
    "sodium": ("Sodium", "AANobbMI"),
    "cloth-config": ("Cloth Config API", "9s6osm5g"),
    "cloth-config2": ("Cloth Config API", "9s6osm5g"),
    "lambdynlights": ("LambDynamicLights", "yBW8D80W"),
}

_NON_MOD_QUOTED_TERMS = frozenset(
    {
        "rescan mods",
        "logs/latest.log",
        "crash-reports/",
        "latest.log",
        "mods",
        "minecraft",
        "java",
        "fabricloader",
        "forge",
        "neoforge",
        "quilt_loader",
    }
)


def _open_trusted_guide_url(url: str) -> bool:
    """Open an allowlisted HTTPS download URL in the user's default browser."""
    parsed = urlparse(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme != "https" or host not in _TRUSTED_GUIDE_HOSTS:
        return False
    return QDesktopServices.openUrl(QUrl(url))


def _build_modrinth_download_url(
    query_name: str,
    *,
    project_id: Optional[str] = None,
    mc_version: Optional[str] = None,
    loader: Optional[str] = None,
) -> str:
    clean_mc = (mc_version or "").strip()
    clean_loader = (loader or "").strip().lower()
    if clean_loader in ("unknown", "vanilla", "all", ""):
        clean_loader = ""

    if project_id:
        params: list[tuple[str, str]] = []
        if clean_mc:
            params.append(("g", clean_mc))
        if clean_loader:
            params.append(("l", clean_loader))
        base = f"https://modrinth.com/mod/{quote(project_id, safe='')}/versions"
        return f"{base}?{urlencode(params)}" if params else base

    params = [("q", query_name.strip())]
    if clean_mc:
        params.append(("v", clean_mc))
    if clean_loader:
        params.append(("g", f"categories:{clean_loader}"))
    return f"https://modrinth.com/mods?{urlencode(params)}"


def _resolve_guide_step_links(
    tone: str,
    title: str,
    body: str,
    *,
    installed_mods: list[ModMetadata],
    report: Optional[DiagnosticReport],
    instance: Optional[MinecraftInstance],
) -> list[dict[str, str]]:
    """Identify trusted 'Download here' links relevant to a Guide Me troubleshooting step."""
    if tone in ("prep", "verify"):
        return []

    mc_ver = instance.mc_version if instance else None
    loader = instance.loader.value if instance else None
    combined = f"{title} {body}"
    low = combined.lower()

    links: list[dict[str, str]] = []
    seen_keys: set[str] = set()

    def _add_mod_link(
        display: str,
        *,
        project_id: Optional[str] = None,
        sha512: str = "",
        key_hint: str = "",
    ) -> None:
        key = (key_hint or project_id or display).strip().lower()
        if not key or key in seen_keys:
            return
        if not project_id and key in _VERIFIED_MODRINTH_IDS:
            v_name, v_pid = _VERIFIED_MODRINTH_IDS[key]
            project_id = v_pid
            if display.lower() == key:
                display = v_name
        seen_keys.add(key)
        url = _build_modrinth_download_url(
            display, project_id=project_id, mc_version=mc_ver, loader=loader
        )
        links.append(
            {
                "label": f"Download {display} here",
                "url": url,
                "sha512": sha512,
                "display": display,
            }
        )

    # 1. Check matching DiagnosticFinding (exact affected mods / missing dependency)
    if report and title:
        for finding in (*report.confirmed_findings, *report.suspected_findings):
            if finding.title.strip().lower() != title.strip().lower():
                continue
            dep_q = str(finding.repair_parameters.get("dependency_query") or "").strip()
            if dep_q:
                if dep_q.lower() in _VERIFIED_MODRINTH_IDS:
                    v_name, v_pid = _VERIFIED_MODRINTH_IDS[dep_q.lower()]
                    _add_mod_link(v_name, project_id=v_pid, key_hint=dep_q)
                else:
                    _add_mod_link(dep_q, key_hint=dep_q)
            for mod_ident in finding.affected_mods:
                matched_mod = next(
                    (
                        m
                        for m in installed_mods
                        if m.mod_id.lower() == mod_ident.lower()
                        or m.name.lower() == mod_ident.lower()
                    ),
                    None,
                )
                if matched_mod is not None:
                    _add_mod_link(
                        matched_mod.name,
                        project_id=matched_mod.project_id,
                        sha512=matched_mod.sha512,
                        key_hint=matched_mod.mod_id,
                    )

    # 2. Match installed mods mentioned directly by name or mod_id in the step text
    sorted_mods = sorted(installed_mods, key=lambda m: len(m.name), reverse=True)
    for m in sorted_mods:
        name_l = (m.name or "").strip().lower()
        id_l = (m.mod_id or "").strip().lower()
        if (len(name_l) >= 3 and name_l in low) or (len(id_l) >= 4 and id_l in low):
            _add_mod_link(
                m.name,
                project_id=m.project_id,
                sha512=m.sha512,
                key_hint=m.mod_id,
            )

    # 3. Match single-quoted mod names in action steps (e.g., "Install 'geckolib'")
    if any(w in low for w in ("install", "replace", "update", "download", "missing", "mod page")):
        for q_match in re.findall(r"'([^']{2,48})'", combined):
            q_clean = q_match.strip()
            if q_clean.lower() in _NON_MOD_QUOTED_TERMS:
                continue
            if not any(q_clean.lower() == lk["display"].lower() for lk in links):
                _add_mod_link(q_clean, key_hint=q_clean)

    # 4. Special runtime / loader links when relevant
    if "fabric api" in low and not any("fabric" in lk["display"].lower() for lk in links):
        _add_mod_link("Fabric API", project_id="P7dR8mSH", key_hint="fabric-api")

    if any(k in low for k in ("java version", "unsupported java", "install java", "java 21", "java 17")):
        links.append(
            {
                "label": "Download Java (Adoptium) here",
                "url": "https://adoptium.net/temurin/releases/",
                "sha512": "",
                "display": "Java (Adoptium)",
            }
        )
    elif "fabric loader" in low and any(w in low for w in ("update", "install", "upgrade")):
        links.append(
            {
                "label": "Download Fabric Loader here",
                "url": "https://fabricmc.net/use/installer/",
                "sha512": "",
                "display": "Fabric Loader",
            }
        )
    elif "neoforge" in low and any(w in low for w in ("update", "install", "upgrade")):
        links.append(
            {
                "label": "Download NeoForge here",
                "url": "https://neoforged.net/",
                "sha512": "",
                "display": "NeoForge",
            }
        )

    return links


class _GuideStepCard(QFrame):
    """Readable, interactive numbered troubleshooting step card with check-off toggle and download links."""

    toggled = Signal(bool)

    _TONES: dict[str, tuple[str, str, str, str]] = {
        # tone: (left_accent, badge_bg, badge_border, badge_fg)
        "confirmed": ("#e06c80", "#33161f", "#5e2536", "#f8a8b7"),
        "suspected": ("#e0a84c", "#332613", "#5c431f", "#f6cb7d"),
        "recommended": ("#a9a3ff", "#232042", "#3f3975", "#d4d0ff"),
        "prep": ("#68a8f0", "#17263a", "#29466b", "#9fd0ff"),
        "verify": ("#4ade80", "#142e20", "#23543a", "#7bf0a8"),
        "info": ("#7d859e", "#1c202e", "#2f354a", "#c0c7dc"),
    }

    def __init__(
        self,
        step_num: int,
        raw_step: str,
        *,
        download_links: Optional[list[dict[str, str]]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._step_num = step_num
        self._done = False
        self._link_entries: list[tuple[QPushButton, dict[str, str]]] = []
        tone, badge_text, title, body = _parse_guide_step(raw_step)
        self._accent, badge_bg, badge_border, badge_fg = self._TONES.get(tone, self._TONES["info"])

        self.setObjectName("GuideStepCard")
        self._apply_card_style()

        outer = QHBoxLayout(self)
        outer.setContentsMargins(14, 12, 14, 12)
        outer.setSpacing(13)

        # Interactive step number / check circle
        self.btn_check = QPushButton(str(step_num))
        self.btn_check.setFixedSize(30, 30)
        self.btn_check.setCursor(Qt.PointingHandCursor)
        self.btn_check.setToolTip("Mark step as done")
        self.btn_check.clicked.connect(self._toggle_done)
        self._apply_check_style()
        outer.addWidget(self.btn_check, 0, Qt.AlignTop)

        content = QVBoxLayout()
        content.setContentsMargins(0, 0, 0, 0)
        content.setSpacing(5)

        badge_row = QHBoxLayout()
        badge_row.setContentsMargins(0, 0, 0, 0)
        badge_row.setSpacing(8)
        badge = QLabel(badge_text)
        badge.setStyleSheet(
            f"background-color: {badge_bg}; border: 1px solid {badge_border}; color: {badge_fg}; "
            "border-radius: 6px; padding: 2px 8px; font-size: 10px; font-weight: 700; letter-spacing: 0.4px;"
        )
        badge_row.addWidget(badge)
        badge_row.addStretch(1)
        content.addLayout(badge_row)

        self._title_lbl: Optional[QLabel] = None
        if title:
            self._title_lbl = QLabel(title)
            self._title_lbl.setWordWrap(True)
            self._title_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            self._title_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #f4f6fc;")
            content.addWidget(self._title_lbl)

        self._body_lbl = QLabel(
            f"<div style='line-height: 1.48;'>{_highlight_guide_html(body)}</div>"
        )
        self._body_lbl.setTextFormat(Qt.RichText)
        self._body_lbl.setWordWrap(True)
        self._body_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._body_lbl.setStyleSheet("font-size: 12.8px; color: #cdd3e6;")
        content.addWidget(self._body_lbl)

        if download_links:
            links_host = QWidget()
            links_host.setAttribute(Qt.WA_TranslucentBackground, True)
            links_host.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
            flow = FlowLayout(links_host, h_spacing=8, v_spacing=6)
            flow.setContentsMargins(0, 4, 0, 0)

            link_css = (
                "QPushButton { background-color: #1d1b36; border: 1px solid #3c3770; color: #dcd8ff; "
                "border-radius: 8px; padding: 5px 11px; font-size: 12px; font-weight: 600; }"
                "QPushButton:hover { background-color: #292550; border-color: #b8b3ff; color: #ffffff; }"
                "QPushButton:pressed { background-color: #17152c; }"
            )
            for entry in download_links:
                meta = dict(entry)
                btn = QPushButton(f"  {meta['label']}  ↗")
                btn.setIcon(make_icon("download", size=13, color="#c9c4ff", active_color="#ffffff"))
                btn.setIconSize(QSize(13, 13))
                btn.setCursor(Qt.PointingHandCursor)
                btn.setToolTip(f"Open download page:\n{meta['url']}")
                btn.setStyleSheet(link_css)
                btn.clicked.connect(lambda _c=False, m=meta: _open_trusted_guide_url(m["url"]))
                flow.addWidget(btn)
                self._link_entries.append((btn, meta))

            content.addWidget(links_host)

        outer.addLayout(content, 1)

    def upgrade_link_for_sha512(self, sha512: str, new_url: str) -> None:
        """Upgrade a mod search link to a direct Modrinth project versions URL once resolved by hash."""
        for btn, meta in self._link_entries:
            if meta.get("sha512") == sha512 and new_url:
                meta["url"] = new_url
                btn.setToolTip(f"Open download page:\n{new_url}")

    def get_links(self) -> list[dict[str, str]]:
        return [meta for _btn, meta in self._link_entries]

    @property
    def is_done(self) -> bool:
        return self._done

    def _toggle_done(self) -> None:
        self._done = not self._done
        self._apply_card_style()
        self._apply_check_style()
        if self._title_lbl is not None:
            self._title_lbl.setStyleSheet(
                "font-size: 13.5px; font-weight: 700; color: #7e859c; text-decoration: line-through;"
                if self._done
                else "font-size: 13.5px; font-weight: 700; color: #f4f6fc;"
            )
        self._body_lbl.setStyleSheet(
            "font-size: 12.8px; color: #737a91;" if self._done else "font-size: 12.8px; color: #cdd3e6;"
        )
        self.toggled.emit(self._done)

    def _apply_card_style(self) -> None:
        if self._done:
            self.setStyleSheet(
                "QFrame#GuideStepCard { background-color: #11131d; border: 1px solid #1e2233; "
                "border-left: 3px solid #2b6b46; border-radius: 11px; }"
            )
        else:
            self.setStyleSheet(
                f"QFrame#GuideStepCard {{ background-color: #151824; border: 1px solid #24283c; "
                f"border-left: 3px solid {self._accent}; border-radius: 11px; }}"
            )

    def _apply_check_style(self) -> None:
        if self._done:
            self.btn_check.setText("")
            self.btn_check.setIcon(make_icon("check", size=15, color="#0d1a13"))
            self.btn_check.setStyleSheet(
                "QPushButton { background-color: #4ade80; border: 1px solid #6ee7a8; border-radius: 15px; padding: 0px; }"
                "QPushButton:hover { background-color: #63e693; }"
            )
        else:
            self.btn_check.setIcon(QIcon())
            self.btn_check.setText(str(self._step_num))
            self.btn_check.setStyleSheet(
                "QPushButton { background-color: #1b1f2e; border: 1px solid #323750; color: #e2e6f5; "
                "border-radius: 15px; font-size: 12.5px; font-weight: 700; padding: 0px; }"
                "QPushButton:hover { background-color: #252a40; border-color: #b8b3ff; color: #ffffff; }"
            )


class LogSourcesDialog(FramelessDialog):
    """Dedicated frameless popup for managing attached Minecraft logs, crash reports, and pasted error text."""

    def __init__(
        self,
        *,
        log_paths: list[Path],
        checked_paths: set[Path],
        pasted_text: str,
        on_add_external: Callable[[], list[Path]],
        on_run_rules_only: Callable[[], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            "Log Sources & Crash Reports",
            icon_name="folder",
            parent=parent,
        )
        self.set_dialog_min_size(640, 480)
        self._log_paths = list(log_paths)
        self._on_add_external = on_add_external
        self._on_run_rules_only = on_run_rules_only

        lay = self.body_layout

        top_row = QHBoxLayout()
        top_row.setSpacing(8)
        lbl = QLabel("Select Minecraft logs and crash reports to analyze:")
        lbl.setStyleSheet("font-size: 12.5px; color: #c9cfe2; font-weight: 600;")
        top_row.addWidget(lbl, 1)

        btn_add = QPushButton("  Upload Log File...")
        btn_add.setIcon(make_icon("paperclip", size=14, color="#cfd5e6"))
        btn_add.setCursor(Qt.PointingHandCursor)
        btn_add.clicked.connect(self._add_files)
        top_row.addWidget(btn_add)

        btn_rules = QPushButton("  Run Rule Scan")
        btn_rules.setObjectName("PrimaryButton")
        btn_rules.setIcon(make_icon("search", size=14, color="#11121a"))
        btn_rules.setCursor(Qt.PointingHandCursor)
        btn_rules.clicked.connect(self._trigger_rules)
        top_row.addWidget(btn_rules)
        lay.addLayout(top_row)

        self.logs_list = QListWidget()
        self.logs_list.setMaximumHeight(180)
        self.logs_list.setStyleSheet(
            "QListWidget { background-color: #141724; border: 1px solid #24283c; border-radius: 10px; padding: 6px; }"
            "QListWidget::item { padding: 5px 6px; border-radius: 6px; }"
        )
        for p in self._log_paths:
            item = QListWidgetItem(f"{p.parent.name}/{p.name}")
            item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
            item.setCheckState(Qt.Checked if p in checked_paths else Qt.Unchecked)
            self.logs_list.addItem(item)
        if not self._log_paths:
            empty_item = QListWidgetItem("No log files discovered yet — click 'Upload Log File...' or paste text below.")
            empty_item.setFlags(Qt.NoItemFlags)
            self.logs_list.addItem(empty_item)
        lay.addWidget(self.logs_list)

        paste_lbl = QLabel("Or Paste Error / Crash Report Text:")
        paste_lbl.setStyleSheet("font-size: 12.5px; color: #c9cfe2; font-weight: 600; margin-top: 2px;")
        lay.addWidget(paste_lbl)

        self.pasted_edit = QPlainTextEdit()
        self.pasted_edit.setPlainText(pasted_text)
        self.pasted_edit.setPlaceholderText("Paste Minecraft crash snippet or stack trace here...")
        lay.addWidget(self.pasted_edit, 1)

    def _add_files(self) -> None:
        added = self._on_add_external()
        if added and self.logs_list.count() == 1 and self.logs_list.item(0).flags() == Qt.NoItemFlags:
            self.logs_list.clear()
        for p in added:
            if p not in self._log_paths:
                self._log_paths.append(p)
                item = QListWidgetItem(f"[Attached] {p.name}")
                item.setFlags(item.flags() | Qt.ItemIsUserCheckable)
                item.setCheckState(Qt.Checked)
                self.logs_list.addItem(item)

    def _trigger_rules(self) -> None:
        self.accept()
        self._on_run_rules_only()

    def get_checked_paths(self) -> set[Path]:
        out: set[Path] = set()
        for idx in range(self.logs_list.count()):
            item = self.logs_list.item(idx)
            if (item.flags() & Qt.ItemIsUserCheckable) and item.checkState() == Qt.Checked and idx < len(self._log_paths):
                out.add(self._log_paths[idx])
        return out

    def get_pasted_text(self) -> str:
        return self.pasted_edit.toPlainText().strip()


class FixItDialog(FramelessDialog):
    """Dedicated live-updating frameless popup for applying safe repairs and rolling back history."""

    def __init__(
        self,
        *,
        proposed_repairs: list[RepairAction],
        repair_history: list[dict[str, Any]],
        on_apply_repair: Callable[[RepairAction, QWidget], None],
        on_rollback_repair: Callable[[int, QWidget], None],
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            "Fix It For Me & Rollback",
            icon_name="wrench",
            parent=parent,
        )
        self.set_dialog_min_size(740, 560)
        self._proposed_repairs: list[RepairAction] = []
        self._repair_history: list[dict[str, Any]] = []
        self._busy = False
        self._on_apply_repair = on_apply_repair
        self._on_rollback_repair = on_rollback_repair

        lay = self.body_layout

        # Section 1: Remaining Safe Repairs
        rem_hdr = QHBoxLayout()
        rem_hdr.setSpacing(8)
        rem_lbl = QLabel("Remaining Safe Repairs")
        rem_lbl.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #f2f4fc;")
        rem_hdr.addWidget(rem_lbl)

        self._rem_badge = QLabel("0 remaining")
        rem_hdr.addWidget(self._rem_badge)
        rem_hdr.addStretch(1)

        self._busy_pill = QLabel("")
        self._busy_pill.setStyleSheet(
            "background-color: #211f3d; border: 1px solid #3c3770; color: #d6d2ff; "
            "border-radius: 8px; padding: 3px 10px; font-size: 11.5px; font-weight: 600;"
        )
        self._busy_pill.setVisible(False)
        rem_hdr.addWidget(self._busy_pill)
        lay.addLayout(rem_hdr)

        self.repairs_list = QListWidget()
        self.repairs_list.setWordWrap(True)
        self.repairs_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.repairs_list.setSpacing(4)
        self.repairs_list.setStyleSheet(
            "QListWidget { background-color: #141724; border: 1px solid #24283c; border-radius: 10px; padding: 6px; }"
            "QListWidget::item { background-color: #181c2b; border: 1px solid #262b40; border-radius: 8px; "
            "padding: 10px 12px; color: #e5e9f6; }"
            "QListWidget::item:selected { background-color: #242142; border: 1px solid #7d77d9; color: #ffffff; }"
            "QListWidget::item:hover { background-color: #1d2133; }"
        )
        self.repairs_list.currentRowChanged.connect(lambda _r: self._sync_button_states())
        lay.addWidget(self.repairs_list, 5)

        self.btn_apply = QPushButton("  Preview && Apply Selected Repair")
        self.btn_apply.setObjectName("PrimaryButton")
        self.btn_apply.setIcon(make_icon("wrench", size=14, color="#11121a"))
        self.btn_apply.setFixedHeight(38)
        self.btn_apply.setCursor(Qt.PointingHandCursor)
        self.btn_apply.clicked.connect(self._apply_selected)
        lay.addWidget(self.btn_apply)

        # Section 2: Applied Repairs History (Reversible)
        hist_hdr = QHBoxLayout()
        hist_hdr.setSpacing(8)
        hist_lbl = QLabel("Applied Repairs History (Reversible)")
        hist_lbl.setStyleSheet("font-size: 13px; font-weight: 700; color: #dbe0f0; margin-top: 4px;")
        hist_hdr.addWidget(hist_lbl)

        self._hist_badge = QLabel("0")
        self._hist_badge.setStyleSheet(
            "background-color: #1b1e2d; border: 1px solid #2d3248; color: #9ea6bf; "
            "border-radius: 8px; padding: 2px 8px; font-size: 11px; font-weight: 700;"
        )
        hist_hdr.addWidget(self._hist_badge)
        hist_hdr.addStretch(1)
        lay.addLayout(hist_hdr)

        self.hist_table = QTableWidget(0, 4)
        self.hist_table.setHorizontalHeaderLabels(["ID", "Timestamp", "Repair", "Status"])
        style_modern_table(self.hist_table)
        self.hist_table.setSelectionMode(QTableWidget.SingleSelection)
        self.hist_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.hist_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeToContents)
        self.hist_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.Stretch)
        self.hist_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeToContents)
        self.hist_table.itemSelectionChanged.connect(self._sync_button_states)
        lay.addWidget(self.hist_table, 4)

        self.btn_rb = QPushButton("Rollback Selected Repair")
        self.btn_rb.setFixedHeight(36)
        self.btn_rb.setCursor(Qt.PointingHandCursor)
        self.btn_rb.clicked.connect(self._rollback_selected)
        lay.addWidget(self.btn_rb)

        self.refresh_state(proposed_repairs, repair_history)

    def set_busy(self, busy: bool, status_text: str = "") -> None:
        self._busy = busy
        self._busy_pill.setText(status_text)
        self._busy_pill.setVisible(busy and bool(status_text))
        self._sync_button_states()

    def refresh_state(
        self,
        proposed_repairs: list[RepairAction],
        repair_history: list[dict[str, Any]],
    ) -> None:
        """Update remaining repairs and history table live after applying or rolling back a fix."""
        self._proposed_repairs = list(proposed_repairs)
        self._repair_history = list(repair_history)

        n = len(self._proposed_repairs)
        if n > 0:
            self._rem_badge.setText(f"{n} remaining")
            self._rem_badge.setStyleSheet(
                "background-color: #232042; border: 1px solid #3f3975; color: #d4d0ff; "
                "border-radius: 8px; padding: 2px 9px; font-size: 11px; font-weight: 700;"
            )
        else:
            self._rem_badge.setText("All Fixed")
            self._rem_badge.setStyleSheet(
                "background-color: #142e20; border: 1px solid #24573c; color: #7bf0a8; "
                "border-radius: 8px; padding: 2px 9px; font-size: 11px; font-weight: 700;"
            )

        self.repairs_list.clear()
        if self._proposed_repairs:
            for act in self._proposed_repairs:
                nice_type = act.action_type.replace("_", " ").title()
                item = QListWidgetItem(f"{act.title}\n{nice_type}  ·  {act.reason}")
                self.repairs_list.addItem(item)
            self.repairs_list.setCurrentRow(0)
        else:
            done_item = QListWidgetItem("✓  No remaining automatic repairs needed — all detected issues are resolved!")
            done_item.setFlags(Qt.NoItemFlags)
            done_item.setForeground(QColor("#7bf0a8"))
            self.repairs_list.addItem(done_item)

        self._hist_badge.setText(str(len(self._repair_history)))
        self.hist_table.clearContents()
        self.hist_table.setRowCount(len(self._repair_history))
        for r, rec in enumerate(self._repair_history):
            id_item = QTableWidgetItem(f"#{rec['id']}")
            id_item.setForeground(QColor("#9aa2ba"))
            self.hist_table.setItem(r, 0, id_item)

            ts_item = QTableWidgetItem(str(rec["created_at"])[:19].replace("T", " "))
            ts_item.setForeground(QColor("#a8b0c7"))
            self.hist_table.setItem(r, 1, ts_item)

            title_item = QTableWidgetItem(str(rec["title"]))
            title_item.setForeground(QColor("#eef1fa"))
            self.hist_table.setItem(r, 2, title_item)

            is_rb = bool(rec["rolled_back"])
            set_table_pill(
                self.hist_table,
                r,
                3,
                "Rolled Back" if is_rb else "Applied",
                "neutral" if is_rb else "healthy",
            )

        self._sync_button_states()

    def _sync_button_states(self) -> None:
        has_repair = 0 <= self.repairs_list.currentRow() < len(self._proposed_repairs)
        self.btn_apply.setEnabled((not self._busy) and has_repair)

        h_row = self.hist_table.currentRow()
        can_rb = (
            (not self._busy)
            and 0 <= h_row < len(self._repair_history)
            and not bool(self._repair_history[h_row]["rolled_back"])
        )
        self.btn_rb.setEnabled(can_rb)

    def _apply_selected(self) -> None:
        row = self.repairs_list.currentRow()
        if not (0 <= row < len(self._proposed_repairs)):
            QMessageBox.information(self, "Select Repair", "Select a remaining repair first.")
            return
        self._on_apply_repair(self._proposed_repairs[row], self)

    def _rollback_selected(self) -> None:
        row = self.hist_table.currentRow()
        if not (0 <= row < len(self._repair_history)):
            QMessageBox.information(self, "Select Repair", "Select an applied repair to roll back.")
            return
        rec = self._repair_history[row]
        if rec["rolled_back"]:
            QMessageBox.information(self, "Already Rolled Back", "This repair was already rolled back.")
            return
        self._on_rollback_repair(int(rec["id"]), self)


class GuideMeDialog(FramelessDialog):
    """Dedicated frameless popup for the interactive Step-by-Step Manual Guide with download links."""

    def __init__(
        self,
        *,
        report: Optional[DiagnosticReport],
        installed_mods: Optional[list[ModMetadata]] = None,
        instance: Optional[MinecraftInstance] = None,
        mod_repository: Any = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            "Step-by-Step Manual Guide",
            icon_name="bulb",
            parent=parent,
        )
        self.set_dialog_min_size(740, 560)
        self._installed_mods = list(installed_mods or [])
        self._instance = instance
        self._mod_repository = mod_repository
        self._link_workers: list[FunctionWorker] = []
        self._guide_cards: list[_GuideStepCard] = []

        gl = self.body_layout
        steps = list(report.manual_guide_steps) if (report and report.manual_guide_steps) else []

        if steps:
            g_hdr = QHBoxLayout()
            g_hdr.setSpacing(10)

            g_sub = QLabel("Follow each step in order — click any step number to check it off as you go.")
            g_sub.setStyleSheet("font-size: 12.2px; color: #959db5;")
            g_hdr.addWidget(g_sub, 1)

            self._guide_progress_lbl = QLabel(f"0 / {len(steps)} done")
            self._guide_progress_lbl.setStyleSheet(
                "background-color: #1b1e2d; border: 1px solid #2d3248; color: #c5c0ff; "
                "border-radius: 9px; padding: 4px 10px; font-size: 11.5px; font-weight: 700;"
            )
            g_hdr.addWidget(self._guide_progress_lbl, 0, Qt.AlignVCenter)

            self._btn_copy_guide = QPushButton("  Copy Guide")
            self._btn_copy_guide.setIcon(make_icon("copy", size=14, color="#d0d6e8"))
            self._btn_copy_guide.setCursor(Qt.PointingHandCursor)
            self._btn_copy_guide.setFixedHeight(32)
            self._btn_copy_guide.clicked.connect(lambda: self._copy_guide_steps(steps))
            g_hdr.addWidget(self._btn_copy_guide, 0, Qt.AlignVCenter)
            gl.addLayout(g_hdr)

            self._guide_progress_bar = QProgressBar()
            self._guide_progress_bar.setRange(0, len(steps))
            self._guide_progress_bar.setValue(0)
            self._guide_progress_bar.setTextVisible(False)
            self._guide_progress_bar.setFixedHeight(6)
            self._guide_progress_bar.setStyleSheet(
                "QProgressBar { background-color: #181b28; border: none; border-radius: 3px; }"
                "QProgressBar::chunk { background-color: #a9a3ff; border-radius: 3px; }"
            )
            gl.addWidget(self._guide_progress_bar)

            guide_scroll = QScrollArea()
            guide_scroll.setObjectName("GuideScroll")
            guide_scroll.setWidgetResizable(True)
            guide_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
            guide_scroll.setFrameShape(QFrame.NoFrame)
            guide_scroll.setStyleSheet("QScrollArea#GuideScroll { background: transparent; border: none; }")

            guide_body = QWidget()
            guide_body.setObjectName("GuideBody")
            guide_body.setStyleSheet("QWidget#GuideBody { background: transparent; }")
            guide_body_lay = QVBoxLayout(guide_body)
            guide_body_lay.setContentsMargins(2, 2, 6, 4)
            guide_body_lay.setSpacing(9)

            missing_hashes: list[str] = []
            for idx, raw_step in enumerate(steps, start=1):
                tone, _badge, title, body = _parse_guide_step(raw_step)
                step_links = _resolve_guide_step_links(
                    tone,
                    title,
                    body,
                    installed_mods=self._installed_mods,
                    report=report,
                    instance=self._instance,
                )
                for lk in step_links:
                    if lk.get("sha512") and "/mods?" in lk.get("url", ""):
                        missing_hashes.append(lk["sha512"])
                card = _GuideStepCard(idx, raw_step, download_links=step_links)
                card.toggled.connect(self._update_guide_progress)
                self._guide_cards.append(card)
                guide_body_lay.addWidget(card)

            if missing_hashes and self._mod_repository is not None:
                self._upgrade_guide_links_by_hash(list(dict.fromkeys(missing_hashes)))

            guide_body_lay.addStretch(1)
            guide_scroll.setWidget(guide_body)
            gl.addWidget(guide_scroll, 1)
        else:
            empty_card = QFrame()
            empty_card.setObjectName("GuideEmptyCard")
            empty_card.setStyleSheet(
                "QFrame#GuideEmptyCard { background-color: #141724; border: 1px solid #24283c; border-radius: 12px; }"
            )
            ec_lay = QVBoxLayout(empty_card)
            ec_lay.setContentsMargins(24, 32, 24, 32)
            ec_lay.setSpacing(8)
            ec_ic = QLabel()
            ec_ic.setAlignment(Qt.AlignCenter)
            ec_ic.setPixmap(render_svg_pixmap("bulb", size=28, color="#b8b3ff"))
            ec_t = QLabel("No troubleshooting guide yet")
            ec_t.setAlignment(Qt.AlignCenter)
            ec_t.setStyleSheet("font-size: 14.5px; font-weight: 700; color: #eef1fa;")
            ec_s = QLabel("Describe your issue or analyze your logs in Troubleshoot to generate step-by-step instructions.")
            ec_s.setAlignment(Qt.AlignCenter)
            ec_s.setWordWrap(True)
            ec_s.setStyleSheet("font-size: 12.5px; color: #8c93a8;")
            ec_lay.addWidget(ec_ic)
            ec_lay.addWidget(ec_t)
            ec_lay.addWidget(ec_s)
            gl.addWidget(empty_card)
            gl.addStretch(1)

    def _update_guide_progress(self, _checked: bool = False) -> None:
        total = len(self._guide_cards)
        done = sum(1 for c in self._guide_cards if c.is_done)
        if hasattr(self, "_guide_progress_bar"):
            self._guide_progress_bar.setValue(done)
            chunk = "#4ade80" if done == total and total > 0 else "#a9a3ff"
            self._guide_progress_bar.setStyleSheet(
                "QProgressBar { background-color: #181b28; border: none; border-radius: 3px; }"
                f"QProgressBar::chunk {{ background-color: {chunk}; border-radius: 3px; }}"
            )
        if hasattr(self, "_guide_progress_lbl"):
            if done == total and total > 0:
                self._guide_progress_lbl.setText(f"All {total} done")
                self._guide_progress_lbl.setStyleSheet(
                    "background-color: #142e20; border: 1px solid #24573c; color: #7bf0a8; "
                    "border-radius: 9px; padding: 4px 10px; font-size: 11.5px; font-weight: 700;"
                )
            else:
                self._guide_progress_lbl.setText(f"{done} / {total} done")
                self._guide_progress_lbl.setStyleSheet(
                    "background-color: #1b1e2d; border: 1px solid #2d3248; color: #c5c0ff; "
                    "border-radius: 9px; padding: 4px 10px; font-size: 11.5px; font-weight: 700;"
                )

    def _upgrade_guide_links_by_hash(self, hashes: list[str]) -> None:
        """Silently batch-resolve unlinked installed mod hashes to direct Modrinth project download URLs."""
        fetcher = getattr(self._mod_repository, "get_versions_by_hashes", None)
        if fetcher is None or not hashes:
            return
        mc_ver = self._instance.mc_version if self._instance else None
        loader = self._instance.loader.value if self._instance else None

        worker = FunctionWorker(fetcher, hashes, algorithm="sha512")
        self._link_workers.append(worker)

        def _done(mapping: dict[str, Any]) -> None:
            if not isinstance(mapping, dict):
                return
            for sha, ver in mapping.items():
                pid = getattr(ver, "project_id", None)
                if not pid:
                    continue
                direct_url = _build_modrinth_download_url(
                    "", project_id=pid, mc_version=mc_ver, loader=loader
                )
                for card in self._guide_cards:
                    card.upgrade_link_for_sha512(sha, direct_url)

        def _cleanup() -> None:
            if worker in self._link_workers:
                self._link_workers.remove(worker)

        worker.signals.result.connect(_done)
        worker.signals.finished.connect(_cleanup)
        QThreadPool.globalInstance().start(worker)

    def _copy_guide_steps(self, steps: list[str]) -> None:
        lines: list[str] = []
        for idx, raw in enumerate(steps, start=1):
            _tone, _badge, title, body = _parse_guide_step(raw)
            if title and title.lower() not in body.lower():
                lines.append(f"{idx}. {title}: {body}")
            else:
                lines.append(f"{idx}. {body}")
            if idx - 1 < len(self._guide_cards):
                for lk in self._guide_cards[idx - 1].get_links():
                    lines.append(f"   {lk['label']}: {lk['url']}")
        cb = QApplication.clipboard()
        if cb is not None:
            cb.setText("\n".join(lines))
        if hasattr(self, "_btn_copy_guide"):
            self._btn_copy_guide.setText("  Copied!")
            self._btn_copy_guide.setIcon(make_icon("check", size=14, color="#6ee7a8"))
            QTimer.singleShot(1600, self._reset_copy_guide_btn)

    def _reset_copy_guide_btn(self) -> None:
        if hasattr(self, "_btn_copy_guide"):
            self._btn_copy_guide.setText("  Copy Guide")
            self._btn_copy_guide.setIcon(make_icon("copy", size=14, color="#d0d6e8"))


class _ChatLineInput(QPlainTextEdit):
    """Sleek single-row expanding chat input: Enter sends, Shift+Enter newline."""

    send_requested = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setPlaceholderText("Ask another question or describe the issue...")
        self.setFixedHeight(36)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setStyleSheet(
            "QPlainTextEdit { background: transparent; border: none; color: #eceef6; "
            "padding: 6px 4px; font-size: 13px; }"
        )

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (
            event.modifiers() & Qt.ShiftModifier
        ):
            event.accept()
            self.send_requested.emit()
            return
        super().keyPressEvent(event)


def _make_avatar(icon_name: str, *, is_ai: bool = False) -> QFrame:
    box = QFrame()
    box.setObjectName("AvatarBox")
    box.setFixedSize(36, 36)
    if is_ai:
        box.setStyleSheet(
            "QFrame#AvatarBox { background-color: #1c1a30; border: 1px solid #353159; border-radius: 10px; }"
        )
        color = "#d1ccff"
    else:
        box.setStyleSheet(
            "QFrame#AvatarBox { background-color: #1c1f2b; border: 1px solid #2b2f40; border-radius: 18px; }"
        )
        color = "#cfd5e6"
    lay = QVBoxLayout(box)
    lay.setContentsMargins(0, 0, 0, 0)
    lbl = QLabel()
    lbl.setAlignment(Qt.AlignCenter)
    lbl.setPixmap(render_svg_pixmap(icon_name, size=18, color=color))
    lay.addWidget(lbl)
    return box


_GREETING_EXACT = {
    "hi", "hello", "hey", "yo", "sup", "hola", "heyo", "hii", "hiii",
    "hey there", "hi there", "hello there", "good morning", "good afternoon",
    "good evening", "good night", "gm", "gn", "whats up", "what s up",
    "wassup", "wsp", "how are you", "how r u", "how are u", "how r you",
    "hru", "how you doing", "how u doing", "how is it going", "hows it going",
    "how s it going", "how do you do", "wyd", "what are you doing",
    "are you there", "u there", "you there", "hello there", "ping",
}
_ABOUT_EXACT = {
    "who are you", "who r u", "who are u", "what are you", "what r u",
    "what can you do", "what do you do", "how do you work", "what is modanvil",
    "what is this", "are you an ai", "are you ai", "are you real",
    "are you a bot", "help", "help me", "can you help", "can you help me",
}
_CHITCHAT_EXACT = {
    "thanks", "thank you", "ty", "thx", "tysm", "thanks a lot", "thank you so much",
    "got it", "got it thanks", "ok thanks", "okay thanks", "awesome thanks",
    "appreciate it", "ok", "okay", "k", "kk", "cool", "nice", "good", "great",
    "awesome", "alright", "sure", "yep", "yup", "yeah", "yes", "no", "nope",
    "nah", "idk", "i dont know", "i don t know", "maybe", "nothing", "wait",
    "hold on", "nvm", "never mind", "nevermind", "bye", "goodbye", "see ya",
    "cya", "later", "lol", "lmao", "lmfao", "haha", "hahaha", "xd", "omg",
    "wow", "oof", "rip", "bruh", "bro", "test", "testing", "bored",
}
_MC_TROUBLESHOOT_KEYWORDS = {
    # Core Minecraft & mod loader terms
    "mc", "minecraft", "mod", "mods", "modpack", "modpacks", "modrinth", "curseforge",
    "fabric", "forge", "neoforge", "quilt", "mixin", "mixins", "loader", "launcher",
    "prism", "instance", "profile", "jar", "jars", "config", "configs", "datapack",
    "resourcepack", "shader", "shaders", "optifine", "sodium", "iris", "lithium",
    "jei", "rei", "emi", "api", "gui", "hud", "f3", "jvm", "jdk", "jre", "java",
    # Technical errors & crash symptoms
    "crash", "crashes", "crashed", "crashing", "error", "errors", "err", "exception",
    "bug", "bugs", "glitch", "glitches", "glitching", "freeze", "freezes", "froze",
    "freezing", "frozen", "lag", "lags", "lagging", "laggy", "stutter", "stuttering",
    "fps", "ram", "memory", "oom", "heap", "exit", "code", "stack", "trace",
    "log", "logs", "report", "conflict", "conflicts", "incompatible", "compatibility",
    "dependency", "dependencies", "missing", "duplicate", "corrupt", "corrupted",
    "broken", "fail", "fails", "failed", "failing", "stuck", "hang", "hangs",
    "slow", "flicker", "flickering", "invisible", "purple", "pink", "black", "white",
    "screen", "texture", "textures", "lighting", "light", "dark", "shadow", "shadows",
    "sound", "audio", "skin", "cape", "render", "rendering", "opengl", "vulkan",
    # Gameplay & launcher actions / states
    "launch", "launching", "start", "starting", "startup", "boot", "open", "opening",
    "load", "loading", "join", "joining", "world", "save", "saves", "server", "realm",
    "multiplayer", "singleplayer", "disconnect", "disconnected", "kick", "kicked",
    "timeout", "chunk", "chunks", "block", "blocks", "item", "items", "inventory",
    "chest", "village", "nether", "end", "biome", "mob", "mobs", "entity", "entities",
    "player", "craft", "crafting", "menu", "title", "game", "client",
    # Troubleshooting actions
    "fix", "repair", "solve", "troubleshoot", "diagnose", "diagnosis", "scan", "rescan",
    "analyze", "check", "update", "upgrade", "downgrade", "version", "versions",
    "install", "installed", "installing", "uninstall", "remove", "delete", "disable",
    "enable", "issue", "issues", "problem", "problems", "working", "work", "wont",
    "cannot", "cant", "why",
}
_VOWELS = set("aeiouy")


def _token_looks_gibberish(token: str, known_mod_tokens: set[str]) -> bool:
    """Return True if a single alphabetic token looks like random keyboard mash."""
    low = token.lower()
    if low in known_mod_tokens or low in _MC_TROUBLESHOOT_KEYWORDS:
        return False
    letters = [c for c in low if c.isalpha()]
    if not letters:
        return True
    if len(letters) < 5:
        # Very short pure-consonant mash like "dkjf" or "asdf"
        if low in ("asdf", "sdfg", "dfgh", "fghj", "ghjk", "hjkl", "qwer", "zxcv"):
            return True
        if len(letters) >= 4 and not any(c in _VOWELS for c in letters):
            return True
        return False
    # Repeated single character spam like "aaaaaa" or "hhhhhh"
    if len(set(letters)) <= 2 and len(letters) >= 6:
        return True
    # Longest consecutive consonant streak (e.g. "dksjfkfhjkshfe" has 13!)
    max_cons = 0
    cur_cons = 0
    vowel_count = 0
    for c in letters:
        if c in _VOWELS:
            vowel_count += 1
            cur_cons = 0
        else:
            cur_cons += 1
            if cur_cons > max_cons:
                max_cons = cur_cons
    if max_cons >= 5:
        return True
    if (vowel_count / len(letters)) < 0.14:
        return True
    return False


def classify_chat_intent(
    message: str,
    installed_mods: Optional[list[ModMetadata]] = None,
    *,
    has_pasted_log: bool = False,
    has_active_diagnosis: bool = False,
) -> str:
    """Classify user input so greetings, small talk, off-topic questions, and gibberish never trigger fake crash scans."""
    text = (message or "").strip()
    if has_pasted_log:
        return "diagnose"
    cleaned = re.sub(r"[^a-zA-Z0-9\s]", " ", text).strip().lower()
    tokens = [t for t in cleaned.split() if t]
    if not tokens:
        return "unclear"

    joined = " ".join(tokens)

    # 1. Greetings & casual how-are-you small talk (never trigger a crash scan!)
    if joined in _GREETING_EXACT or re.match(
        r"^(?:hi|hey|hello|yo|sup)\b.*(?:\bhow\s+(?:are|r)\s+(?:you|u)\b|\bwhats?\s+up\b|\bthere\b)?$",
        joined,
    ) and len(tokens) <= 5 and not any(t in _MC_TROUBLESHOOT_KEYWORDS for t in tokens):
        return "greeting"

    # 2. Meta / identity questions ("who are you", "what can you do", bare "help")
    if joined in _ABOUT_EXACT and not (has_active_diagnosis and joined in ("help", "help me")):
        return "about"

    # 3. Brief reactions, gratitude, acknowledgements, farewells
    if joined in _CHITCHAT_EXACT:
        return "chitchat"

    known_mod_tokens: set[str] = set()
    for m in installed_mods or []:
        known_mod_tokens.add(m.mod_id.lower())
        for part in re.split(r"[^a-z0-9]+", m.name.lower()):
            if part:
                known_mod_tokens.add(part)

    # 4. If ANY token matches an installed mod or Minecraft/troubleshooting keyword -> diagnose
    if any(t in known_mod_tokens or t in _MC_TROUBLESHOOT_KEYWORDS for t in tokens):
        return "diagnose"
    # Also recognize Minecraft version numbers like 1.21.4 or 1.20.1
    if re.search(r"\b1\.\d{1,2}(?:\.\d{1,2})?\b", text):
        return "diagnose"

    # 5. If every token looks like keyboard mash / symbols / bare numbers -> unclear
    alpha_tokens = [t for t in tokens if any(c.isalpha() for c in t)]
    if not alpha_tokens:
        return "unclear"
    if all(_token_looks_gibberish(t, known_mod_tokens) for t in alpha_tokens):
        return "unclear"

    # 6. Single very short meaningless word (1-2 chars like "a", "x", "zz")
    if len(tokens) == 1 and len(tokens[0]) <= 2:
        return "unclear"

    # 7. During an active troubleshooting conversation, allow natural follow-ups through
    if has_active_diagnosis:
        return "diagnose"

    # 8. On a fresh chat, messages with zero Minecraft/mod/problem terms are off-topic / small talk
    return "offtopic"


def _sanitize_provider_branding(text: str) -> str:
    """Ensure internal AI model/vendor names never leak into user-facing chat text."""
    out = re.sub(r"\bgemini[-\w.]*\b", "ModAnvil AI", text, flags=re.IGNORECASE)
    out = re.sub(r"\bModAnvil AI\s+API\b", "ModAnvil AI", out, flags=re.IGNORECASE)
    return out


_GRATITUDE_EXACT = frozenset(
    {
        "thanks",
        "thank you",
        "thx",
        "ty",
        "tysm",
        "thanks a lot",
        "thank you so much",
        "got it",
        "got it thanks",
        "ok thanks",
        "okay thanks",
        "awesome thanks",
        "appreciate it",
    }
)


def _is_full_reanalyze_request(message: str) -> bool:
    """Return True when the user explicitly asks to re-run a full mod/log scan diagnosis."""
    low = (message or "").strip().lower()
    triggers = (
        "analyze my attached",
        "analyze my logs",
        "analyze logs",
        "rescan",
        "re-scan",
        "reanalyze",
        "re-analyze",
        "scan again",
        "check again",
        "check my mods",
        "check my logs",
        "run diagnosis",
        "new crash",
        "crashed again",
        "still crashing after",
    )
    return any(t in low for t in triggers)


class _ThinkingBubbleRow(QWidget):
    """Lightweight animated 'Thinking...' AI chat bubble used for conversational follow-up turns."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._dots = 1

        outer = QHBoxLayout(self)
        outer.setContentsMargins(4, 2, 12, 4)
        outer.setSpacing(10)

        outer.addWidget(_make_avatar("anvil", is_ai=True), 0, Qt.AlignTop)

        pill = QFrame()
        pill.setObjectName("AIBubble")
        pill.setStyleSheet(
            "QFrame#AIBubble { background-color: #161824; border: 1px solid #282b3e; "
            "border-top-left-radius: 14px; border-top-right-radius: 14px; "
            "border-bottom-right-radius: 14px; border-bottom-left-radius: 4px; }"
        )
        pl = QHBoxLayout(pill)
        pl.setContentsMargins(14, 9, 16, 9)
        pl.setSpacing(8)

        sp = QLabel()
        sp.setPixmap(render_svg_pixmap("sparkle", size=14, color="#b8b3ff"))
        pl.addWidget(sp)

        self._lbl = QLabel("Thinking.")
        self._lbl.setStyleSheet("font-size: 13px; color: #a9b0c7; font-style: italic;")
        pl.addWidget(self._lbl)

        outer.addWidget(pill, 0, Qt.AlignTop)
        outer.addStretch(1)

        self._timer = QTimer(self)
        self._timer.timeout.connect(self._tick)
        self._timer.start(360)

    def _tick(self) -> None:
        self._dots = (self._dots % 3) + 1
        self._lbl.setText("Thinking" + "." * self._dots)

    def stop(self) -> None:
        self._timer.stop()


class _AnalysisProgressRow(QWidget):
    """Live ModAnvil analysis checklist card with silky 60fps progress bar easing."""

    STEPS = (
        "Reading latest crash report & logs",
        "Scanning installed mods",
        "Checking for known issues",
        "Finding the most likely cause...",
    )
    STEP_TARGETS = (220, 480, 740, 910)

    def __init__(self, mode_label: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self._step_icons: list[QLabel] = []
        self._step_labels: list[QLabel] = []
        self._step_idx = 0

        outer = QHBoxLayout(self)
        outer.setContentsMargins(4, 4, 4, 6)
        outer.setSpacing(12)

        outer.addWidget(_make_avatar("anvil", is_ai=True), 0, Qt.AlignTop)

        self.card = QFrame()
        self.card.setObjectName("ProgressCard")
        self.card.setStyleSheet(
            "QFrame#ProgressCard { background-color: #151722; border: 1px solid #25283a; border-radius: 12px; }"
        )
        apply_neumorphic_shadow(self.card, blur=10, offset_x=2, offset_y=2, alpha=65)
        cl = QVBoxLayout(self.card)
        cl.setContentsMargins(16, 12, 16, 10)
        cl.setSpacing(6)

        hdr = QLabel()
        hdr.setTextFormat(Qt.RichText)
        hdr.setText(
            f"<b style='color:#f0f2fa;'>ModAnvil</b>  "
            f"<span style='color:#939ab2;'>·  {html.escape(mode_label)}</span>"
        )
        self.hdr_label = hdr
        cl.addWidget(hdr)

        for text in self.STEPS:
            row = QHBoxLayout()
            row.setSpacing(9)
            ic = QLabel()
            ic.setFixedSize(16, 16)
            lbl = QLabel(text)
            lbl.setStyleSheet("font-size: 12.5px; color: #c7cde0;")
            row.addWidget(ic)
            row.addWidget(lbl, 1)
            cl.addLayout(row)
            self._step_icons.append(ic)
            self._step_labels.append(lbl)

        cl.addSpacing(4)
        self.bar = QProgressBar()
        self.bar.setFixedHeight(4)
        self.bar.setTextVisible(False)
        self.bar.setRange(0, 1000)
        self.bar.setValue(40)
        self.bar.setStyleSheet(
            "QProgressBar { background-color: #202332; border: none; border-radius: 2px; }"
            "QProgressBar::chunk { background-color: #b8b3ff; border-radius: 2px; }"
        )
        cl.addWidget(self.bar)

        outer.addWidget(self.card, 1)

        self._bar_anim = QPropertyAnimation(self.bar, b"value", self)
        self._bar_anim.setEasingCurve(QEasingCurve.InOutCubic)

        self._update_step_visuals(active_idx=0)
        self._animate_bar_to(self.STEP_TARGETS[0], duration_ms=520)
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._advance_step)
        self._timer.start(580)

    def _animate_bar_to(self, target: int, duration_ms: int = 500) -> None:
        self._bar_anim.stop()
        self._bar_anim.setDuration(duration_ms)
        self._bar_anim.setStartValue(self.bar.value())
        self._bar_anim.setEndValue(target)
        self._bar_anim.start()

    def _update_step_visuals(self, active_idx: int) -> None:
        for i in range(len(self.STEPS)):
            if i < active_idx:
                self._step_icons[i].setPixmap(render_svg_pixmap("check_circle", size=15, color="#b8b3ff"))
                self._step_labels[i].setStyleSheet("font-size: 12.5px; color: #d8ddf0;")
            elif i == active_idx:
                self._step_icons[i].setPixmap(render_svg_pixmap("circle_ring", size=15, color="#c8c3ff"))
                self._step_labels[i].setStyleSheet("font-size: 12.5px; color: #ffffff; font-weight: 600;")
            else:
                self._step_icons[i].setPixmap(render_svg_pixmap("circle_empty", size=15, color="#585e73"))
                self._step_labels[i].setStyleSheet("font-size: 12.5px; color: #7e859c;")

    def _advance_step(self) -> None:
        if self._step_idx < len(self.STEPS) - 1:
            self._step_idx += 1
            self._update_step_visuals(self._step_idx)
            self._animate_bar_to(self.STEP_TARGETS[self._step_idx], duration_ms=540)

    def mark_complete(self, summary_note: str = "Analysis complete.") -> None:
        self._timer.stop()
        self._update_step_visuals(len(self.STEPS))
        self._bar_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._animate_bar_to(1000, duration_ms=300)
        self.hdr_label.setText(
            f"<b style='color:#f0f2fa;'>ModAnvil</b>  "
            f"<span style='color:#9ba1b8;'>·  {html.escape(summary_note)}</span>"
        )


class _ProTipCard(QFrame):
    """Bottom-right Pro Tip card with grass block icon and subtle creeper pixel watermark."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("StatusCard")
        apply_neumorphic_shadow(self, blur=10, offset_x=2, offset_y=2, alpha=65)

        row = QHBoxLayout(self)
        row.setContentsMargins(16, 14, 16, 14)
        row.setSpacing(12)

        icon_lbl = QLabel()
        grass_path = get_resource_path("resources/grass_block.png")
        if grass_path.is_file():
            pm = QPixmap(str(grass_path))
            if not pm.isNull():
                icon_lbl.setPixmap(pm.scaled(36, 36, Qt.KeepAspectRatio, Qt.SmoothTransformation))
        else:
            icon_lbl.setPixmap(render_svg_pixmap("cube", size=30, color="#58c775"))
        icon_lbl.setAlignment(Qt.AlignTop)
        row.addWidget(icon_lbl)

        col = QVBoxLayout()
        col.setSpacing(3)
        hdr = QLabel("Pro Tip!")
        hdr.setStyleSheet("font-size: 13.5px; font-weight: 700; color: #f0f2fa;")
        self.tip_label = QLabel("Keep your mods updated for the best compatibility.")
        self.tip_label.setWordWrap(True)
        self.tip_label.setStyleSheet("font-size: 12px; color: #949bb0;")
        col.addWidget(hdr)
        col.addWidget(self.tip_label)
        row.addLayout(col, 1)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        painter = QPainter(self)
        c = QColor(184, 179, 255, 13)
        u = 7
        x0 = self.width() - (u * 8) - 10
        y0 = self.height() - (u * 7) - 8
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


class ChatBubbleRow(QWidget):
    """Crisply sized chat row for User (RIGHT), AI fallback (LEFT), and System (CENTER) messages."""

    def __init__(
        self,
        sender: str,
        body_html: str,
        *,
        role: str = "user",
        badge_text: str = "",
        max_bubble_width: int = 520,
        plain_text: Optional[str] = None,
        footer_widgets: Optional[list[QWidget]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.role = role
        self._plain_text = plain_text
        self._body_html = body_html
        self._footer_min_width = 0
        self.setAttribute(Qt.WA_TranslucentBackground, True)

        outer = QHBoxLayout(self)
        outer.setContentsMargins(4, 2, 12, 4)
        outer.setSpacing(10)

        self.bubble = QFrame()
        self.bubble.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Maximum)

        if role == "user":
            self.bubble.setObjectName("UserBubble")
            self.bubble.setStyleSheet(
                "QFrame#UserBubble { background-color: #191c26; border: 1px solid #292d3f; "
                "border-top-left-radius: 14px; border-top-right-radius: 14px; "
                "border-bottom-left-radius: 14px; border-bottom-right-radius: 4px; }"
            )
            apply_neumorphic_shadow(self.bubble, blur=8, offset_x=1, offset_y=2, alpha=55)
        elif role == "ai":
            self.bubble.setObjectName("AIBubble")
            self.bubble.setStyleSheet(
                "QFrame#AIBubble { background-color: #161824; border: 1px solid #282b3e; "
                "border-top-left-radius: 14px; border-top-right-radius: 14px; "
                "border-bottom-right-radius: 14px; border-bottom-left-radius: 4px; }"
            )
        else:
            self.bubble.setObjectName("SystemBubble")
            self.bubble.setStyleSheet(
                "QFrame#SystemBubble { background-color: #151822; border: 1px solid #25283a; border-radius: 10px; }"
            )

        bl = QVBoxLayout(self.bubble)
        bl.setContentsMargins(14, 10, 14, 10)
        bl.setSpacing(10 if footer_widgets else 0)

        self._body_label = QLabel()
        self._body_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self._body_label.setStyleSheet(
            "QLabel { color: #eceef6; font-size: 13px; background: transparent; border: none; }"
        )
        if plain_text is not None:
            self._body_label.setTextFormat(Qt.PlainText)
            self._body_label.setText(plain_text)
        else:
            self._body_label.setTextFormat(Qt.RichText)
            self._body_label.setText(body_html)
        bl.addWidget(self._body_label)

        if footer_widgets:
            foot = QHBoxLayout()
            foot.setContentsMargins(0, 2, 0, 0)
            foot.setSpacing(8)
            total_fw = 28
            for fw in footer_widgets:
                foot.addWidget(fw)
                total_fw += fw.sizeHint().width() + 10
            foot.addStretch(1)
            bl.addLayout(foot)
            self._footer_min_width = total_fw

        self.set_max_bubble_width(max_bubble_width)

        stamp = QLabel(datetime.now().strftime("%I:%M %p").lstrip("0"))
        stamp.setStyleSheet("QLabel { color: #6b7288; font-size: 11px; background: transparent; border: none; }")

        if role == "user":
            outer.addStretch(1)
            outer.addWidget(stamp, 0, Qt.AlignBottom)
            outer.addWidget(self.bubble, 0, Qt.AlignTop)
            outer.addWidget(_make_avatar("user", is_ai=False), 0, Qt.AlignTop)
        elif role == "ai":
            outer.addWidget(_make_avatar("anvil", is_ai=True), 0, Qt.AlignTop)
            outer.addWidget(self.bubble, 0, Qt.AlignTop)
            outer.addWidget(stamp, 0, Qt.AlignBottom)
            outer.addStretch(1)
        else:
            outer.addStretch(1)
            outer.addWidget(self.bubble, 0, Qt.AlignCenter)
            outer.addStretch(1)

    def _measure_natural_text_width(self) -> int:
        font = QFont(self._body_label.font())
        font.setPixelSize(13)
        if self._plain_text is not None:
            fm = QFontMetrics(font)
            lines = self._plain_text.splitlines() or [self._plain_text]
            return max(fm.horizontalAdvance(line) for line in lines)
        doc = QTextDocument()
        doc.setDocumentMargin(0)
        doc.setDefaultFont(font)
        doc.setHtml(self._body_html)
        return int(math.ceil(doc.idealWidth()))

    def set_max_bubble_width(self, width: int) -> None:
        capped = max(220, width)
        needed = max(self._measure_natural_text_width() + 34, self._footer_min_width)
        if needed <= capped:
            self._body_label.setWordWrap(False)
            self.bubble.setMinimumWidth(self._footer_min_width if self._footer_min_width else 0)
            self.bubble.setMaximumWidth(needed + 4)
        else:
            self._body_label.setWordWrap(True)
            self.bubble.setMinimumWidth(capped)
            self.bubble.setMaximumWidth(capped)
        self.bubble.updateGeometry()


class TroubleshootPage(QWidget):
    """Structured AI troubleshooting page with checklist progress, diagnosis cards, Issue Overview, and Quick Actions."""

    def __init__(
        self,
        context: AppContext,
        on_scan_requested: Callable[[], None],
        run_background: Callable[..., Any],
        on_navigate: Optional[Callable[[int], None]] = None,
        on_check_updates: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.context = context
        self.on_scan_requested = on_scan_requested
        self.run_background = run_background
        self.on_navigate = on_navigate
        self.on_check_updates = on_check_updates
        self._instance: Optional[MinecraftInstance] = None
        self._scan_result: Optional[ScanResult] = None
        self._log_paths: list[Path] = []
        self._checked_log_paths: set[Path] = set()
        self._pasted_log_text: str = ""
        self._latest_report: Optional[DiagnosticReport] = None
        self._proposed_repairs: list[RepairAction] = []
        self._repair_history: list[dict[str, Any]] = []
        self._chat_history: list[dict[str, str]] = []
        self._bubble_rows: list[ChatBubbleRow] = []
        self._fix_buttons: list[QPushButton] = []
        self._active_fix_dialog: Optional[FixItDialog] = None
        self._active_progress_row: Optional[_AnalysisProgressRow] = None
        self._active_thinking_row: Optional[_ThinkingBubbleRow] = None
        self._logs_changed_since_diag: bool = False
        self._is_busy: bool = False
        self._auto_scroll_pending: bool = False
        self._scroll_anim: Optional[QPropertyAnimation] = None
        self._conf_anim: Optional[QPropertyAnimation] = None
        self._active_fade_anims: list[QPropertyAnimation] = []
        self._build_ui()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Draw subtle pixel grid & creeper silhouette in top-right background."""
        super().paintEvent(event)
        painter = QPainter(self)
        c = QColor(184, 179, 255, 11)
        u = 12
        x0 = self.width() - (u * 8) - 18
        y0 = 10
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

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(*PAGE_MARGINS)
        root.setSpacing(PAGE_SPACING)

        # ==================== TOP HEADER ====================
        self.btn_view_logs = QPushButton("  View Logs")
        self.btn_view_logs.setIcon(make_icon("folder", size=15, color="#cfd5e6"))
        self.btn_view_logs.setCursor(Qt.PointingHandCursor)
        self.btn_view_logs.clicked.connect(self._open_log_sources_dialog)

        self.btn_new_chat = QPushButton("  New Chat")
        self.btn_new_chat.setObjectName("PrimaryButton")
        self.btn_new_chat.setIcon(make_icon("plus", size=15, color="#11121a"))
        self.btn_new_chat.setCursor(Qt.PointingHandCursor)
        self.btn_new_chat.clicked.connect(self._reset_chat)

        root.addLayout(
            build_page_header(
                "wrench",
                "Troubleshoot",
                right_widgets=[self.btn_view_logs, self.btn_new_chat],
            )
        )

        # ==================== BODY: CHAT CONTAINER (LEFT) + SIDEBAR CARDS (RIGHT) ====================
        body = QHBoxLayout()
        body.setSpacing(PAGE_SPACING)

        # --- LEFT: Unified Dark Chat Container ---
        chat_frame = QFrame()
        chat_frame.setStyleSheet(
            "QFrame#MainChatFrame { background-color: #11131b; border: 1px solid #222636; border-radius: 14px; }"
        )
        chat_frame.setObjectName("MainChatFrame")
        apply_neumorphic_shadow(chat_frame, blur=10, offset_x=2, offset_y=2, alpha=65)
        cf_lay = QVBoxLayout(chat_frame)
        cf_lay.setContentsMargins(14, 14, 14, 14)
        cf_lay.setSpacing(10)

        # Scrollable chat stream
        self.chat_scroll = QScrollArea()
        self.chat_scroll.setObjectName("ChatScroll")
        self.chat_scroll.setWidgetResizable(True)
        self.chat_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.chat_scroll.setFrameShape(QFrame.NoFrame)
        self.chat_scroll.setStyleSheet("QScrollArea#ChatScroll { background: transparent; border: none; }")

        self.chat_container = QWidget()
        self.chat_container.setObjectName("ChatContainer")
        self.chat_container.setStyleSheet("QWidget#ChatContainer { background: transparent; }")
        self.chat_messages_layout = QVBoxLayout(self.chat_container)
        self.chat_messages_layout.setContentsMargins(4, 4, 8, 16)
        self.chat_messages_layout.setSpacing(12)
        self.chat_messages_layout.addStretch()
        self.chat_scroll.setWidget(self.chat_container)
        self.chat_scroll.verticalScrollBar().rangeChanged.connect(self._on_chat_range_changed)
        cf_lay.addWidget(self.chat_scroll, 1)

        # Bottom Integrated Pill Chat Bar (matching mockup!)
        input_bar = QFrame()
        input_bar.setObjectName("ChatInputBar")
        input_bar.setStyleSheet(
            "QFrame#ChatInputBar { background-color: #151722; border: 1px solid #282c3f; border-radius: 12px; }"
        )
        ib_lay = QHBoxLayout(input_bar)
        ib_lay.setContentsMargins(12, 6, 6, 6)
        ib_lay.setSpacing(8)

        sparkle_lbl = QLabel()
        sparkle_lbl.setPixmap(render_svg_pixmap("sparkle", size=17, color="#b8b3ff"))
        ib_lay.addWidget(sparkle_lbl)

        self.chat_input = _ChatLineInput()
        self.chat_input.send_requested.connect(self._on_send_chat)
        ib_lay.addWidget(self.chat_input, 1)

        btn_attach_inline = QPushButton()
        btn_attach_inline.setToolTip("Attach a Minecraft log or crash report file")
        btn_attach_inline.setIcon(make_icon("paperclip", size=16, color="#939ab2"))
        btn_attach_inline.setFixedSize(32, 32)
        btn_attach_inline.setCursor(Qt.PointingHandCursor)
        btn_attach_inline.setStyleSheet(
            "QPushButton { background: transparent; border: none; border-radius: 8px; }"
            "QPushButton:hover { background-color: #212536; }"
        )
        btn_attach_inline.clicked.connect(self._attach_log_file_inline)
        ib_lay.addWidget(btn_attach_inline)

        self.btn_send = QPushButton()
        self.btn_send.setObjectName("PrimaryButton")
        self.btn_send.setIcon(make_icon("send", size=16, color="#11121a"))
        self.btn_send.setIconSize(QSize(16, 16))
        self.btn_send.setFixedSize(38, 34)
        self.btn_send.setCursor(Qt.PointingHandCursor)
        self.btn_send.setToolTip("Send message")
        self.btn_send.clicked.connect(self._on_send_chat)
        ib_lay.addWidget(self.btn_send)

        cf_lay.addWidget(input_bar)
        body.addWidget(chat_frame, 5)

        # --- RIGHT: 3 STACKED INSIGHT & ACTION CARDS ---
        right_col = QVBoxLayout()
        right_col.setSpacing(CARD_GAP)

        # 1. Issue Overview Card
        overview_card = QFrame()
        overview_card.setObjectName("StatusCard")
        overview_card.setMinimumWidth(280)
        overview_card.setMaximumWidth(430)
        apply_neumorphic_shadow(overview_card, blur=8, offset_x=1, offset_y=2, alpha=60)
        ov_lay = QVBoxLayout(overview_card)
        ov_lay.setContentsMargins(16, 14, 16, 14)
        ov_lay.setSpacing(10)

        ov_hdr = QHBoxLayout()
        ov_ic = QLabel()
        ov_ic.setPixmap(render_svg_pixmap("chart", size=18, color="#b8b3ff"))
        ov_hdr.addWidget(ov_ic)
        ov_title = QLabel("Issue Overview")
        ov_title.setStyleSheet("font-size: 14.5px; font-weight: 700; color: #f0f2fa;")
        ov_hdr.addWidget(ov_title)
        ov_hdr.addStretch()

        self.risk_pill = QLabel("Ready")
        self.risk_pill.setStyleSheet(
            "background-color: #24223d; color: #c9c4ff; border: 1px solid #3c3769; "
            "border-radius: 10px; padding: 3px 10px; font-size: 11.5px; font-weight: 600;"
        )
        ov_hdr.addWidget(self.risk_pill)
        ov_lay.addLayout(ov_hdr)

        grid = QGridLayout()
        grid.setHorizontalSpacing(10)
        grid.setVerticalSpacing(9)

        def _meta_row(row_i: int, icon_k: str, label_txt: str) -> QLabel:
            l_wrap = QHBoxLayout()
            l_wrap.setSpacing(7)
            ic_l = QLabel()
            ic_l.setPixmap(render_svg_pixmap(icon_k, size=14, color="#838aa2"))
            txt_l = QLabel(label_txt)
            txt_l.setStyleSheet("font-size: 12px; color: #8c93a8;")
            l_wrap.addWidget(ic_l)
            l_wrap.addWidget(txt_l)
            l_wrap.addStretch()
            holder = QWidget()
            holder.setAttribute(Qt.WA_TranslucentBackground, True)
            holder.setLayout(l_wrap)
            grid.addWidget(holder, row_i, 0)

            val_lbl = QLabel("—")
            val_lbl.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #eceef6;")
            val_lbl.setWordWrap(True)
            grid.addWidget(val_lbl, row_i, 1)
            return val_lbl

        self.lbl_ov_area = _meta_row(0, "settings", "Affected Area")
        self.lbl_ov_cause = _meta_row(1, "info_circle", "Likely Cause")
        self.lbl_ov_conf = _meta_row(2, "check_circle", "Confidence")
        grid.setColumnStretch(1, 1)
        ov_lay.addLayout(grid)

        self.conf_bar = QProgressBar()
        self.conf_bar.setFixedHeight(6)
        self.conf_bar.setTextVisible(False)
        self.conf_bar.setRange(0, 1000)
        self.conf_bar.setValue(0)
        self.conf_bar.setStyleSheet(
            "QProgressBar { background-color: #1f2230; border: none; border-radius: 3px; }"
            "QProgressBar::chunk { background-color: #b8b3ff; border-radius: 3px; }"
        )
        ov_lay.addWidget(self.conf_bar)
        self._conf_anim = QPropertyAnimation(self.conf_bar, b"value", self)
        self._conf_anim.setDuration(420)
        self._conf_anim.setEasingCurve(QEasingCurve.OutCubic)
        right_col.addWidget(overview_card)

        # 2. Quick Actions Card
        actions_card = QFrame()
        actions_card.setObjectName("StatusCard")
        actions_card.setMinimumWidth(280)
        actions_card.setMaximumWidth(430)
        apply_neumorphic_shadow(actions_card, blur=8, offset_x=1, offset_y=2, alpha=60)
        ac_lay = QVBoxLayout(actions_card)
        ac_lay.setContentsMargins(16, 14, 16, 14)
        ac_lay.setSpacing(10)

        ac_hdr = QHBoxLayout()
        ac_ic = QLabel()
        ac_ic.setPixmap(render_svg_pixmap("bolt", size=18, color="#b8b3ff"))
        ac_hdr.addWidget(ac_ic)
        ac_title = QLabel("Quick Actions")
        ac_title.setStyleSheet("font-size: 14.5px; font-weight: 700; color: #f0f2fa;")
        ac_hdr.addWidget(ac_title)
        ac_hdr.addStretch()
        ac_lay.addLayout(ac_hdr)

        self.btn_primary_action = QPushButton("  Analyze Logs && Mods")
        self.btn_primary_action.setObjectName("PrimaryButton")
        self.btn_primary_action.setIcon(make_icon("search", size=15, color="#11121a"))
        self.btn_primary_action.setFixedHeight(38)
        self.btn_primary_action.setCursor(Qt.PointingHandCursor)
        self.btn_primary_action.clicked.connect(self._on_primary_quick_action)
        ac_lay.addWidget(self.btn_primary_action)

        btn_qa_updates = QPushButton("  Check for Updates")
        btn_qa_updates.setIcon(make_icon("updates", size=15, color="#d6dbe8"))
        btn_qa_updates.setFixedHeight(36)
        btn_qa_updates.setCursor(Qt.PointingHandCursor)
        btn_qa_updates.clicked.connect(self._go_to_updates)
        ac_lay.addWidget(btn_qa_updates)

        btn_qa_mods = QPushButton("  View Mod Details")
        btn_qa_mods.setIcon(make_icon("external", size=15, color="#d6dbe8"))
        btn_qa_mods.setFixedHeight(36)
        btn_qa_mods.setCursor(Qt.PointingHandCursor)
        btn_qa_mods.clicked.connect(self._go_to_mod_manager)
        ac_lay.addWidget(btn_qa_mods)

        btn_qa_rescan = QPushButton("  Rescan Mods Folder")
        btn_qa_rescan.setIcon(make_icon("updates", size=15, color="#d6dbe8"))
        btn_qa_rescan.setFixedHeight(36)
        btn_qa_rescan.setCursor(Qt.PointingHandCursor)
        btn_qa_rescan.clicked.connect(self._rescan_mods_only)
        ac_lay.addWidget(btn_qa_rescan)

        right_col.addWidget(actions_card)

        # 3. Pro Tip Card
        self.pro_tip_card = _ProTipCard()
        self.pro_tip_card.setMinimumWidth(280)
        self.pro_tip_card.setMaximumWidth(430)
        right_col.addWidget(self.pro_tip_card)
        right_col.addStretch(1)

        body.addLayout(right_col, 2)
        root.addLayout(body, 1)

        self._show_welcome_card()

    # --- Helpers ---

    def _compute_bubble_max_width(self, role: str) -> int:
        vp_w = self.chat_scroll.viewport().width()
        if vp_w < 360:
            vp_w = 640
        # Leave explicit room for avatar (36px) + timestamp (56px) + margins
        max_safe = max(220, vp_w - 135)
        ratio = 0.50 if role in ("user", "ai") else 0.72
        return min(max_safe, max(240, int(vp_w * ratio)))

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        for row in self._bubble_rows:
            row.set_max_bubble_width(self._compute_bubble_max_width(row.role))

    def _clear_chat_widgets(self) -> None:
        while self.chat_messages_layout.count() > 1:
            item = self.chat_messages_layout.takeAt(0)
            w = item.widget()
            if w is not None:
                w.hide()
                w.setParent(None)
                w.deleteLater()
        self._bubble_rows.clear()
        self._active_progress_row = None

    def _fade_in_widget(self, widget: QWidget) -> None:
        """Smoothly fade a newly added chat row into view without leaving a lingering graphics effect."""
        if not self.isVisible():
            return
        effect = QGraphicsOpacityEffect(widget)
        effect.setOpacity(0.0)
        widget.setGraphicsEffect(effect)
        anim = QPropertyAnimation(effect, b"opacity", self)
        anim.setDuration(220)
        anim.setStartValue(0.0)
        anim.setEndValue(1.0)
        anim.setEasingCurve(QEasingCurve.OutCubic)

        def _cleanup() -> None:
            if widget.graphicsEffect() is effect:
                widget.setGraphicsEffect(None)
            if anim in self._active_fade_anims:
                self._active_fade_anims.remove(anim)

        anim.finished.connect(_cleanup)
        self._active_fade_anims.append(anim)
        anim.start()

    def _insert_chat_widget(self, widget: QWidget, *, animate: bool = True) -> None:
        idx = max(0, self.chat_messages_layout.count() - 1)
        self.chat_messages_layout.insertWidget(idx, widget)
        if isinstance(widget, ChatBubbleRow):
            self._bubble_rows.append(widget)
        if animate:
            self._fade_in_widget(widget)
        self._auto_scroll_pending = True
        QTimer.singleShot(50, self._scroll_chat_to_bottom)

    def _on_chat_range_changed(self, _minimum: int, maximum: int) -> None:
        if self._auto_scroll_pending and maximum > 0:
            self._scroll_chat_to_bottom(target=maximum)

    def _scroll_chat_to_bottom(self, target: Optional[int] = None) -> None:
        bar = self.chat_scroll.verticalScrollBar()
        dest = bar.maximum() if target is None else target
        self._auto_scroll_pending = False
        if dest <= bar.value():
            bar.setValue(dest)
            return
        if self._scroll_anim is not None:
            self._scroll_anim.stop()
        anim = QPropertyAnimation(bar, b"value", self)
        anim.setDuration(280)
        anim.setStartValue(bar.value())
        anim.setEndValue(dest)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        self._scroll_anim = anim
        anim.start()

    def _set_busy(self, busy: bool) -> None:
        self._is_busy = busy
        self.btn_send.setEnabled(not busy)
        self.chat_input.setEnabled(not busy)

    def _show_welcome_card(self) -> None:
        self._clear_chat_widgets()
        inst_text = (
            f"{self._instance.name} (MC {self._instance.mc_version or '?'}, {self._instance.loader.value})"
            if self._instance
            else "No instance selected yet — add one in Settings."
        )
        ai_ready = bool(self.context.ai_provider and self.context.ai_provider.is_configured())
        ai_note = (
            "ModAnvil AI is ready."
            if ai_ready
            else "Offline rule-based diagnostics active."
        )

        # Sleek welcome card with quick starter chips inside
        wrap = QWidget()
        wrap.setAttribute(Qt.WA_TranslucentBackground, True)
        row = QHBoxLayout(wrap)
        row.setContentsMargins(4, 4, 4, 6)
        row.setSpacing(12)
        row.addWidget(_make_avatar("anvil", is_ai=True), 0, Qt.AlignTop)

        card = QFrame()
        card.setObjectName("WelcomeCard")
        card.setStyleSheet(
            "QFrame#WelcomeCard { background-color: #151722; border: 1px solid #25283a; border-radius: 12px; }"
        )
        cl = QVBoxLayout(card)
        cl.setContentsMargins(16, 14, 16, 14)
        cl.setSpacing(10)

        hdr = QLabel("How can ModAnvil help?")
        hdr.setStyleSheet("font-size: 14.5px; font-weight: 700; color: #f2f4fb;")
        cl.addWidget(hdr)

        info = QLabel(
            f"Tell me what happens in Minecraft and I'll inspect your logs, crash reports, and installed mods.\n"
            f"Instance: {inst_text}  ·  {ai_note}"
        )
        info.setWordWrap(True)
        info.setStyleSheet("font-size: 12.5px; color: #9aa1b6;")
        cl.addWidget(info)

        chips = QHBoxLayout()
        chips.setSpacing(8)
        for lbl, prompt in (
            ("Won't Launch", "Minecraft won't launch after installing new mods."),
            ("Inventory Crash", "Minecraft crashes whenever I open my inventory."),
            ("World Join Crash", "My game crashes whenever I join a world."),
        ):
            btn = QPushButton(lbl)
            btn.setObjectName("ChipButton")
            btn.setCursor(Qt.PointingHandCursor)
            btn.clicked.connect(lambda _c=False, p=prompt: self._send_quick_prompt(p))
            chips.addWidget(btn)
        chips.addStretch()
        cl.addLayout(chips)

        row.addWidget(card, 1)
        self._insert_chat_widget(wrap, animate=False)

    def _reset_chat(self) -> None:
        self._chat_history.clear()
        self._fix_buttons.clear()
        self._pasted_log_text = ""
        self._latest_report = None
        self._proposed_repairs = []
        self._logs_changed_since_diag = False
        self._update_overview_idle()
        self._update_logs_button_badge()
        self._show_welcome_card()

    def _update_overview_idle(self) -> None:
        self.risk_pill.setText("Ready")
        self.risk_pill.setStyleSheet(
            "background-color: #24223d; color: #c9c4ff; border: 1px solid #3c3769; "
            "border-radius: 10px; padding: 3px 10px; font-size: 11.5px; font-weight: 600;"
        )
        self.lbl_ov_area.setText("Pending Analysis")
        self.lbl_ov_cause.setText("—")
        self.lbl_ov_conf.setText("—")
        if self._conf_anim is not None:
            self._conf_anim.stop()
        self.conf_bar.setValue(0)
        self.btn_primary_action.setText("  Analyze Logs && Mods")
        self.btn_primary_action.setIcon(make_icon("search", size=15, color="#11121a"))

    # --- Lifecycle & Logs ---

    def refresh(
        self,
        instance: Optional[MinecraftInstance],
        scan_result: Optional[ScanResult],
    ) -> None:
        changed = (self._instance.id if self._instance else None) != (
            instance.id if instance else None
        )
        self._instance = instance
        self._scan_result = scan_result
        self._refresh_repair_history()
        if changed:
            self._discover_logs()
            self._reset_chat()
        else:
            self._update_logs_button_badge()
            if self._latest_report is not None and scan_result is not None:
                self._sync_live_repairs_from_scan()

    def _discover_logs(self) -> None:
        self._log_paths = []
        self._checked_log_paths = set()
        if self._instance:
            discovered = discover_instance_logs(self._instance)
            for idx, p in enumerate(discovered):
                self._log_paths.append(p)
                if p.name.lower() == "latest.log" or idx == 0 or (idx == 1 and "crash" in p.parent.name.lower()):
                    self._checked_log_paths.add(p)
        self._update_logs_button_badge()

    def _update_logs_button_badge(self) -> None:
        count = len(self._checked_log_paths) + (1 if self._pasted_log_text else 0)
        self.btn_view_logs.setText(f"  View Logs ({count})" if count else "  View Logs")

    def _add_external_log_files(self) -> list[Path]:
        files, _ = QFileDialog.getOpenFileNames(
            self,
            "Select Minecraft Log or Crash Report",
            "",
            "Log Files (*.log *.txt *.gz);;All Files (*)",
        )
        added: list[Path] = []
        for f in files:
            p = Path(f)
            if p not in self._log_paths:
                self._log_paths.append(p)
            self._checked_log_paths.add(p)
            added.append(p)
        self._update_logs_button_badge()
        return added

    def _attach_log_file_inline(self) -> None:
        added = self._add_external_log_files()
        if added:
            self._logs_changed_since_diag = True
            names = ", ".join(p.name for p in added[:3])
            self._insert_chat_widget(
                ChatBubbleRow(
                    "Attached",
                    f"<div>Attached log file(s): <b>{html.escape(names)}</b></div>",
                    role="system",
                    max_bubble_width=self._compute_bubble_max_width("system"),
                )
            )

    def _register_fix_button(self, btn: QPushButton) -> None:
        """Track a 'Fix It For Me (N)' button so its count updates live as repairs complete or roll back."""
        self._fix_buttons.append(btn)
        self._apply_fix_button_state(btn, len(self._proposed_repairs))

    def _apply_fix_button_state(self, btn: QPushButton, remaining: int) -> None:
        if remaining > 0:
            btn.setText(f"Fix It For Me ({remaining})")
            btn.setObjectName("PrimaryButton")
            btn.setStyleSheet("")
        else:
            btn.setText("✓  All Fixed")
            btn.setObjectName("")
            btn.setStyleSheet(
                "QPushButton { background-color: #142e20; border: 1px solid #285c40; color: #7bf0a8; "
                "border-radius: 9px; padding: 6px 14px; font-weight: 700; font-size: 13px; }"
                "QPushButton:hover { background-color: #193b29; border-color: #4ade80; }"
            )
        btn.style().unpolish(btn)
        btn.style().polish(btn)

    def _sync_live_fix_ui(self) -> None:
        """Push live remaining repair count and history to all chat buttons, sidebar cards, and open FixItDialog."""
        remaining = len(self._proposed_repairs)
        alive: list[QPushButton] = []
        for btn in self._fix_buttons:
            try:
                self._apply_fix_button_state(btn, remaining)
                alive.append(btn)
            except RuntimeError:
                pass
        self._fix_buttons = alive

        if self._latest_report is not None:
            self._update_right_panel(self._latest_report, self._proposed_repairs)
        if self._active_fix_dialog is not None:
            try:
                self._active_fix_dialog.refresh_state(self._proposed_repairs, self._repair_history)
            except RuntimeError:
                self._active_fix_dialog = None

    def _sync_live_repairs_from_scan(self) -> None:
        """Recompute live findings & remaining safe repairs from the latest mod scan."""
        if not self._instance or self._scan_result is None:
            return
        selected_logs = [p for p in self._log_paths if p in self._checked_log_paths]
        user_desc = self._latest_report.user_description if self._latest_report else ""
        fresh_report = self.context.diagnostic_engine.run_diagnosis(
            self._instance,
            user_description=user_desc,
            log_files=selected_logs,
            pasted_log_text=self._pasted_log_text,
            scan_result=self._scan_result,
            use_ai=False,
            persist=False,
        )
        fresh_repairs = self.context.repair_manager.propose_repairs(
            self._instance, fresh_report, scan_result=self._scan_result
        )
        self._latest_report = fresh_report
        self._proposed_repairs = fresh_repairs
        self._refresh_repair_history()
        self._sync_live_fix_ui()

    def _open_log_sources_dialog(self) -> None:
        dlg = LogSourcesDialog(
            log_paths=self._log_paths,
            checked_paths=self._checked_log_paths,
            pasted_text=self._pasted_log_text,
            on_add_external=self._add_external_log_files,
            on_run_rules_only=self._run_rule_based_check,
            parent=self,
        )
        dlg.exec()
        new_checked = dlg.get_checked_paths()
        new_pasted = dlg.get_pasted_text()
        if new_checked != self._checked_log_paths or new_pasted != self._pasted_log_text:
            self._logs_changed_since_diag = True
        self._checked_log_paths = new_checked
        self._pasted_log_text = new_pasted
        self._update_logs_button_badge()

    def _open_fix_dialog(self) -> None:
        self._refresh_repair_history()
        dlg = FixItDialog(
            proposed_repairs=self._proposed_repairs,
            repair_history=self._repair_history,
            on_apply_repair=self._apply_repair_action,
            on_rollback_repair=self._rollback_repair_by_id,
            parent=self,
        )
        self._active_fix_dialog = dlg
        try:
            dlg.exec()
        finally:
            if self._active_fix_dialog is dlg:
                self._active_fix_dialog = None

    def _open_guide_dialog(self) -> None:
        dlg = GuideMeDialog(
            report=self._latest_report,
            installed_mods=list(self._scan_result.mods) if self._scan_result else [],
            instance=self._instance,
            mod_repository=self.context.mod_repository,
            parent=self,
        )
        dlg.exec()

    def _refresh_repair_history(self) -> None:
        self._repair_history = (
            self.context.db.list_repair_history(self._instance.id)
            if self._instance and self._instance.id is not None
            else []
        )

    # --- Chat Send & Diagnosis Execution ---

    def _send_quick_prompt(self, prompt_text: str) -> None:
        if self._is_busy:
            return
        self.chat_input.setPlainText(prompt_text)
        self._on_send_chat()

    def _on_send_chat(self) -> None:
        if self._is_busy:
            return
        message = self.chat_input.toPlainText().strip()
        if not message:
            return
        self.chat_input.clear()
        use_ai = bool(self.context.ai_provider and self.context.ai_provider.is_configured())
        self._submit_diagnostic_turn(message, use_ai=use_ai)

    def _run_rule_based_check(self) -> None:
        if self._is_busy:
            return
        msg = self.chat_input.toPlainText().strip() or "Analyze my logs and installed mods."
        self.chat_input.clear()
        self._submit_diagnostic_turn(msg, use_ai=False)

    def _submit_diagnostic_turn(self, user_message: str, *, use_ai: bool) -> None:
        if not self._instance:
            QMessageBox.information(self, "No Instance", "Select a Minecraft instance first.")
            return

        inst = self._instance
        selected_logs = [p for p in self._log_paths if p in self._checked_log_paths]
        pasted = self._pasted_log_text
        prior_history = list(self._chat_history)

        # User bubble on RIGHT (exact single-line or clean wrapped width, never clipping avatar)
        self._insert_chat_widget(
            ChatBubbleRow(
                "You",
                "",
                role="user",
                plain_text=user_message,
                max_bubble_width=self._compute_bubble_max_width("user"),
            )
        )

        # Guard against small talk, off-topic questions, or gibberish so we never trigger fake crash scans
        installed = self._scan_result.mods if self._scan_result else []
        intent = classify_chat_intent(
            user_message,
            installed,
            has_pasted_log=bool(pasted),
            has_active_diagnosis=self._latest_report is not None,
        )
        inst_desc = f"{inst.name} (MC {inst.mc_version or '?'}, {inst.loader.value})"

        if intent == "greeting":
            low_msg = user_message.lower()
            opener = (
                "Doing great, thanks for asking!"
                if any(k in low_msg for k in ("how are", "how r", "hru", "how's", "hows", "how you"))
                else "Hey!"
            )
            reply_html = (
                f"{opener} I'm monitoring <b>{html.escape(inst_desc)}</b>.<br>"
                "Tell me about any Minecraft crash, freeze, or mod issue you're running into — "
                "or click <b>Analyze Logs &amp; Mods</b> on the right to run a full check."
            )
            self._insert_chat_widget(
                ChatBubbleRow(
                    "ModAnvil",
                    reply_html,
                    role="ai",
                    max_bubble_width=self._compute_bubble_max_width("ai"),
                )
            )
            return

        if intent == "about":
            reply_html = (
                f"I'm <b>ModAnvil</b>, your Minecraft mod troubleshooting assistant for <b>{html.escape(inst_desc)}</b>.<br><br>"
                "Describe a problem (like crashes on launch, freezes, or missing textures) and I can analyze your logs, "
                "spot incompatible or missing mods, walk you through manual fixes, or propose safe reversible repairs."
            )
            self._insert_chat_widget(
                ChatBubbleRow(
                    "ModAnvil",
                    reply_html,
                    role="ai",
                    max_bubble_width=self._compute_bubble_max_width("ai"),
                )
            )
            return

        if intent == "chitchat":
            cleaned_norm = re.sub(r"[^a-zA-Z0-9\s]", "", user_message).strip().lower()
            if cleaned_norm in _GRATITUDE_EXACT:
                reply_html = "You're welcome! Let me know if anything else comes up or if you want me to re-check after updating your mods."
            elif cleaned_norm in ("bye", "goodbye", "see ya", "cya", "later"):
                reply_html = "See you later! Happy crafting."
            else:
                reply_html = (
                    "Got it! Whenever you're ready, describe a Minecraft mod issue or click "
                    "<b>Analyze Logs &amp; Mods</b> on the right."
                )
            self._insert_chat_widget(
                ChatBubbleRow(
                    "ModAnvil",
                    reply_html,
                    role="ai",
                    max_bubble_width=self._compute_bubble_max_width("ai"),
                )
            )
            return

        if intent == "offtopic":
            reply_html = (
                f"I'm specialized in Minecraft mod troubleshooting for <b>{html.escape(inst_desc)}</b>.<br>"
                "Tell me if your game is crashing, lagging, or throwing mod errors — or click "
                "<b>Analyze Logs &amp; Mods</b> on the right to inspect your current setup."
            )
            self._insert_chat_widget(
                ChatBubbleRow(
                    "ModAnvil",
                    reply_html,
                    role="ai",
                    max_bubble_width=self._compute_bubble_max_width("ai"),
                )
            )
            return

        if intent == "unclear":
            reply_html = (
                "I didn't quite understand that message.<br>"
                "Try describing what's happening in Minecraft (for example, "
                "<i>\"Minecraft crashes when I open my inventory\"</i> or <i>\"game won't launch\"</i>), "
                "or click <b>Analyze Logs &amp; Mods</b> on the right to inspect your setup."
            )
            self._insert_chat_widget(
                ChatBubbleRow(
                    "ModAnvil",
                    reply_html,
                    role="ai",
                    max_bubble_width=self._compute_bubble_max_width("ai"),
                )
            )
            return

        self._chat_history.append({"role": "user", "content": user_message})

        # Conversational follow-up when a diagnosis is already on screen and no new logs/rescan was requested
        is_followup = (
            self._latest_report is not None
            and not self._logs_changed_since_diag
            and not _is_full_reanalyze_request(user_message)
        )

        if is_followup:
            thinking = _ThinkingBubbleRow()
            self._active_thinking_row = thinking
            self._insert_chat_widget(thinking)
        else:
            mode_lbl = (
                "Analyzing your mods, logs, and error patterns..."
                if use_ai
                else "Running offline rule-based log and mod analysis..."
            )
            progress_row = _AnalysisProgressRow(mode_lbl)
            self._active_progress_row = progress_row
            self._insert_chat_widget(progress_row)
        self._set_busy(True)

        def _work() -> tuple[DiagnosticReport, list[RepairAction]]:
            report = self.context.diagnostic_engine.run_diagnosis(
                inst,
                user_description=user_message,
                log_files=selected_logs,
                pasted_log_text=pasted,
                scan_result=self._scan_result,
                use_ai=use_ai,
                followup_history=prior_history,
                persist=not is_followup,
            )
            repairs = self.context.repair_manager.propose_repairs(
                inst, report, scan_result=self._scan_result
            )
            return report, repairs

        def _clear_thinking() -> None:
            if self._active_thinking_row is not None:
                row = self._active_thinking_row
                self._active_thinking_row = None
                row.stop()
                row.hide()
                row.setParent(None)
                row.deleteLater()

        def _done(res: tuple[DiagnosticReport, list[RepairAction]]) -> None:
            self._set_busy(False)
            report, repairs = res
            self._latest_report = report
            self._proposed_repairs = repairs
            if is_followup:
                _clear_thinking()
                self._render_followup_reply(report, repairs, user_message=user_message)
            else:
                self._logs_changed_since_diag = False
                if self._active_progress_row is not None:
                    done_lbl = (
                        "Analysis complete"
                        if report.ai_response
                        else "Rule-based analysis complete"
                    )
                    self._active_progress_row.mark_complete(done_lbl)
                    self._active_progress_row = None
                self._render_turn_result(report, repairs, requested_ai=use_ai)

        def _err(err_msg: str) -> None:
            self._set_busy(False)
            _clear_thinking()
            if self._active_progress_row is not None:
                self._active_progress_row.mark_complete("Diagnosis encountered an error")
                self._active_progress_row = None
            safe_err = _sanitize_provider_branding(err_msg)
            self._insert_chat_widget(
                ChatBubbleRow(
                    "ModAnvil",
                    f"<div style='color:#f29aa8;'>Error during analysis:<br>{html.escape(safe_err)}</div>",
                    role="ai",
                    max_bubble_width=self._compute_bubble_max_width("ai"),
                )
            )

        label = "Answering follow-up" if is_followup else ("Analyzing with ModAnvil AI" if use_ai else "Analyzing logs & mods")
        self.run_background(label, _work, on_result=_done, on_error=_err, show_toast=not is_followup)

    def _render_followup_reply(
        self,
        report: DiagnosticReport,
        repairs: list[RepairAction],
        *,
        user_message: str,
    ) -> None:
        """Render a clean, natural AI chat bubble for follow-up questions instead of dumping a duplicate card."""
        ai = report.ai_response
        parts: list[str] = []
        history_chunks: list[str] = []

        if ai and ai.summary:
            summary_clean = _sanitize_provider_branding(ai.summary.strip())
            history_chunks.append(summary_clean)
            paragraphs = [p.strip() for p in re.split(r"\n{2,}", summary_clean) if p.strip()]
            for p in paragraphs:
                p_html = _highlight_guide_html(p).replace("\n", "<br>")
                parts.append(f"<div style='margin-bottom:8px; line-height:1.5;'>{p_html}</div>")

            # Add concise numbered steps from recommended_actions when distinct from summary
            summary_low = summary_clean.lower()
            step_items: list[str] = []
            for act in ai.recommended_actions[:5]:
                desc = _sanitize_provider_branding(
                    str(act.get("description") or act.get("title") or "").strip()
                )
                if not desc:
                    continue
                if desc.lower() in summary_low:
                    continue
                step_items.append(desc)
                history_chunks.append(desc)
            if step_items:
                li_html = "".join(
                    f"<div style='margin:4px 0 4px 2px; line-height:1.45;'>"
                    f"<span style='color:#c5c0ff; font-weight:700;'>{i}.</span> "
                    f"{_highlight_guide_html(st)}</div>"
                    for i, st in enumerate(step_items, start=1)
                )
                parts.append(f"<div style='margin-top:4px; margin-bottom:6px;'>{li_html}</div>")

            if ai.additional_information_needed:
                need = "; ".join(
                    _sanitize_provider_branding(q) for q in ai.additional_information_needed[:2]
                )
                parts.append(
                    f"<div style='color:#939ab2; font-size:12px; margin-top:6px;'>"
                    f"<b>Tip:</b> {html.escape(need)}</div>"
                )
        else:
            # Clean offline conversational fallback using manual guide steps
            steps = report.manual_guide_steps or []
            if steps:
                parts.append(
                    "<div style='margin-bottom:6px; line-height:1.48;'>"
                    "Here are the quickest ways to fix the issues detected in your setup:</div>"
                )
                for i, raw in enumerate(steps[:6], start=1):
                    _t, _b, title, body = _parse_guide_step(raw)
                    txt = f"{title}: {body}" if (title and title.lower() not in body.lower()) else body
                    history_chunks.append(txt)
                    parts.append(
                        f"<div style='margin:4px 0 4px 2px; line-height:1.45;'>"
                        f"<span style='color:#c5c0ff; font-weight:700;'>{i}.</span> "
                        f"{_highlight_guide_html(txt)}</div>"
                    )
            else:
                fallback = (
                    "No issues were detected in your current mods or logs. "
                    "If Minecraft is still crashing, attach your latest crash report via View Logs."
                )
                history_chunks.append(fallback)
                parts.append(f"<div style='line-height:1.48;'>{html.escape(fallback)}</div>")

        # Offer compact inline Fix It For Me / Guide Me buttons when the follow-up is about fixing or has repairs
        msg_low = user_message.lower()
        wants_fix_actions = any(
            k in msg_low
            for k in ("fix", "how", "repair", "solve", "update", "replace", "remove", "disable", "install", "guide", "help", "what should", "what do")
        )
        footer_btns: list[QWidget] = []
        if wants_fix_actions and (repairs or report.manual_guide_steps):
            if repairs:
                btn_fix = QPushButton(f"Fix It For Me ({len(repairs)})")
                btn_fix.setObjectName("PrimaryButton")
                btn_fix.setCursor(Qt.PointingHandCursor)
                btn_fix.setFixedHeight(32)
                btn_fix.clicked.connect(self._open_fix_dialog)
                self._register_fix_button(btn_fix)
                footer_btns.append(btn_fix)

            btn_guide = QPushButton("Guide Me")
            btn_guide.setObjectName("ChipButton")
            btn_guide.setCursor(Qt.PointingHandCursor)
            btn_guide.setFixedHeight(32)
            btn_guide.clicked.connect(self._open_guide_dialog)
            footer_btns.append(btn_guide)

        bubble_html = "".join(parts)
        self._insert_chat_widget(
            ChatBubbleRow(
                "ModAnvil",
                bubble_html,
                role="ai",
                max_bubble_width=self._compute_bubble_max_width("ai"),
                footer_widgets=footer_btns or None,
            )
        )
        self._update_right_panel(report, repairs)

        self._chat_history.append(
            {
                "role": "assistant",
                "content": " ".join(history_chunks)[:1800] or "Provided follow-up guidance.",
            }
        )

    def _render_turn_result(
        self,
        report: DiagnosticReport,
        repairs: list[RepairAction],
        *,
        requested_ai: bool,
    ) -> None:
        """Render the structured diagnosis card inside the chat stream and update right-side cards."""
        card_widget = self._build_diagnosis_card(report, repairs, requested_ai=requested_ai)
        self._insert_chat_widget(card_widget)
        self._update_right_panel(report, repairs)

        # Record rich summary + recommended steps into chat history so follow-up turns don't repeat themselves
        if report.ai_response:
            hist_parts = [report.ai_response.summary]
            for act in report.ai_response.recommended_actions[:4]:
                desc = str(act.get("description") or act.get("title") or "").strip()
                if desc:
                    hist_parts.append(f"- {desc}")
            self._chat_history.append({"role": "assistant", "content": "\n".join(hist_parts)[:1800]})
        else:
            titles = ", ".join(f.title for f in report.confirmed_findings[:4])
            self._chat_history.append(
                {
                    "role": "assistant",
                    "content": f"Confirmed {len(report.confirmed_findings)} issue(s): {titles}."
                    if titles
                    else f"Confirmed {len(report.confirmed_findings)} and suspected {len(report.suspected_findings)} issue(s).",
                }
            )

    def _build_diagnosis_card(
        self,
        report: DiagnosticReport,
        repairs: list[RepairAction],
        *,
        requested_ai: bool,
    ) -> QWidget:
        """Construct the mockup-style Diagnosis Card (title, summary, Potentially Relevant Mods table, Recommended Actions)."""
        wrap = QWidget()
        wrap.setAttribute(Qt.WA_TranslucentBackground, True)
        outer = QHBoxLayout(wrap)
        outer.setContentsMargins(4, 2, 4, 6)
        outer.setSpacing(12)

        # Spacer aligning seamlessly under the ModAnvil Anvil avatar column
        spacer = QWidget()
        spacer.setFixedWidth(36)
        spacer.setAttribute(Qt.WA_TranslucentBackground, True)
        outer.addWidget(spacer, 0, Qt.AlignTop)

        card = QFrame()
        card.setStyleSheet(
            "QFrame#DiagCard { background-color: #161823; border: 1px solid #272b3e; border-radius: 14px; }"
        )
        card.setObjectName("DiagCard")
        apply_neumorphic_shadow(card, blur=10, offset_x=2, offset_y=3, alpha=70)
        cl = QVBoxLayout(card)
        cl.setContentsMargins(18, 16, 18, 16)
        cl.setSpacing(12)

        # 1. Headline + Icon
        ai = report.ai_response
        confirmed = report.confirmed_findings
        suspected = report.suspected_findings

        if confirmed:
            headline = f"Confirmed Issue: {confirmed[0].title}"
            icon_key, icon_col = "warning_triangle", "#f5a55d"
        elif ai and ai.suspected_causes:
            first_c = ai.suspected_causes[0]
            prefix = "Confirmed Cause" if first_c.get("status") == "confirmed" else "Suspected Cause"
            headline = f"{prefix}: {first_c.get('title', 'Mod Issue')}"
            icon_key, icon_col = "warning_triangle", "#f5b85d"
        elif suspected:
            headline = f"Suspected Cause: {suspected[0].title}"
            icon_key, icon_col = "warning_triangle", "#f5b85d"
        else:
            headline = "No Confirmed Errors Detected"
            icon_key, icon_col = "check_circle", "#4ade80"

        hdr_row = QHBoxLayout()
        hdr_row.setSpacing(10)
        ic_lbl = QLabel()
        ic_lbl.setPixmap(render_svg_pixmap(icon_key, size=22, color=icon_col))
        hdr_row.addWidget(ic_lbl)
        h_lbl = QLabel(headline)
        h_lbl.setWordWrap(True)
        h_lbl.setStyleSheet("font-size: 16px; font-weight: 700; color: #f4f6fc;")
        hdr_row.addWidget(h_lbl, 1)
        cl.addLayout(hdr_row)

        # 2. Summary Explanation
        if ai:
            summary_txt = ai.summary
        elif confirmed:
            summary_txt = "\n".join(f"• {f.likely_cause}" for f in confirmed[:3])
        elif suspected:
            summary_txt = "\n".join(f"• {f.likely_cause}" for f in suspected[:3])
        else:
            summary_txt = (
                "No confirmed errors were found in the attached logs or installed mods. "
                "Attach your latest crash report via 'View Logs' or describe the exact moment the crash happens."
            )
        sum_lbl = QLabel(summary_txt)
        sum_lbl.setWordWrap(True)
        sum_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
        sum_lbl.setStyleSheet("font-size: 13px; color: #c7cde0; line-height: 1.45;")
        cl.addWidget(sum_lbl)

        # 3. Potentially Relevant Mods table (matching mockup!)
        relevant_mods = self._collect_relevant_mods(report)
        if relevant_mods:
            sec_lbl = QLabel("Potentially Relevant Mods")
            sec_lbl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #e2e6f2; margin-top: 2px;")
            cl.addWidget(sec_lbl)

            mods_box = QFrame()
            mods_box.setObjectName("RelevantModsBox")
            mods_box.setStyleSheet(
                "QFrame#RelevantModsBox { background-color: #11131c; border: 1px solid #222638; border-radius: 10px; }"
            )
            ml = QVBoxLayout(mods_box)
            ml.setContentsMargins(10, 8, 10, 8)
            ml.setSpacing(6)

            for mod_name, ver_str, badge_txt, is_high in relevant_mods[:5]:
                mrow = QHBoxLayout()
                mrow.setSpacing(10)
                mic = QLabel()
                mic.setPixmap(render_svg_pixmap("cube", size=18, color="#b8b3ff" if is_high else "#8a92aa"))
                mrow.addWidget(mic)

                name_l = QLabel(mod_name)
                name_l.setStyleSheet("font-size: 12.5px; font-weight: 600; color: #eceef6; border: none;")
                mrow.addWidget(name_l, 2)

                ver_l = QLabel(ver_str)
                ver_l.setStyleSheet("font-size: 12px; color: #8b92a8; border: none;")
                mrow.addWidget(ver_l, 1)

                pill = QLabel(badge_txt)
                if is_high:
                    pill.setStyleSheet(
                        "background-color: #2c2850; color: #d1ccff; border: 1px solid #494280; "
                        "border-radius: 8px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
                    )
                else:
                    pill.setStyleSheet(
                        "background-color: #1d2030; color: #aeb6cf; border: 1px solid #2e334a; "
                        "border-radius: 8px; padding: 2px 9px; font-size: 11px; font-weight: 600;"
                    )
                mrow.addWidget(pill)
                ml.addLayout(mrow)
            cl.addWidget(mods_box)

        # 4. Evidence snippet (compact deduplicated monospace block if present)
        ev_items: list[str] = []
        if ai and ai.evidence:
            for e in ai.evidence:
                if e and e not in ev_items:
                    ev_items.append(e)
                if len(ev_items) >= 3:
                    break
        else:
            for f in [*confirmed, *suspected]:
                if f.evidence and f.evidence[0] not in ev_items:
                    ev_items.append(f.evidence[0])
                if len(ev_items) >= 3:
                    break
        if ev_items:
            ev_lbl = QLabel("\n".join(ev_items))
            ev_lbl.setWordWrap(True)
            ev_lbl.setTextInteractionFlags(Qt.TextSelectableByMouse)
            ev_lbl.setStyleSheet(
                "background-color: #0e1017; border: 1px solid #212536; border-radius: 8px; "
                "padding: 7px 10px; font-family: Consolas, monospace; font-size: 11.5px; color: #9fa8c2;"
            )
            cl.addWidget(ev_lbl)

        # 5. Recommended Actions checklist with green checkmarks (matching mockup!)
        rec_steps: list[str] = []
        if ai and ai.recommended_actions:
            rec_steps = [
                str(a.get("description") or a.get("title") or "").strip()
                for a in ai.recommended_actions
                if (a.get("description") or a.get("title"))
            ]
        elif report.manual_guide_steps:
            rec_steps = [s for s in report.manual_guide_steps[:4]]

        if rec_steps:
            rec_hdr = QHBoxLayout()
            rec_hdr.setSpacing(6)
            bulb = QLabel()
            bulb.setPixmap(render_svg_pixmap("bulb", size=15, color="#f5d06c"))
            rec_hdr.addWidget(bulb)
            rl = QLabel("Recommended Actions")
            rl.setStyleSheet("font-size: 12.5px; font-weight: 700; color: #e2e6f2;")
            rec_hdr.addWidget(rl)
            rec_hdr.addStretch()
            cl.addLayout(rec_hdr)

            for step in rec_steps[:4]:
                srow = QHBoxLayout()
                srow.setSpacing(8)
                chk = QLabel()
                chk.setPixmap(render_svg_pixmap("check", size=14, color="#4ade80"))
                chk.setAlignment(Qt.AlignTop)
                sl = QLabel(step)
                sl.setWordWrap(True)
                sl.setStyleSheet("font-size: 12.5px; color: #c7cde0;")
                srow.addWidget(chk)
                srow.addWidget(sl, 1)
                cl.addLayout(srow)

        # 6. Optional AI fallback note or follow-up questions
        if ai and ai.additional_information_needed:
            q_lbl = QLabel(
                "To investigate further: " + " · ".join(ai.additional_information_needed[:2])
            )
            q_lbl.setWordWrap(True)
            q_lbl.setStyleSheet("font-size: 12px; color: #9ea6bf;")
            cl.addWidget(q_lbl)
        elif report.ai_error:
            err_lbl = QLabel(f"Note: {_sanitize_provider_branding(report.ai_error)}")
            err_lbl.setWordWrap(True)
            err_lbl.setStyleSheet("font-size: 12px; color: #e6bf7e;")
            cl.addWidget(err_lbl)

        # 7. Compact inline footer buttons for full repairs list / Guide Me / rollback
        foot = QHBoxLayout()
        foot.setSpacing(8)
        if repairs:
            btn_fix = QPushButton(f"Fix It For Me ({len(repairs)})")
            btn_fix.setObjectName("PrimaryButton")
            btn_fix.setCursor(Qt.PointingHandCursor)
            btn_fix.clicked.connect(self._open_fix_dialog)
            self._register_fix_button(btn_fix)
            foot.addWidget(btn_fix)

        btn_guide = QPushButton("Guide Me")
        btn_guide.setObjectName("ChipButton")
        btn_guide.setCursor(Qt.PointingHandCursor)
        btn_guide.clicked.connect(self._open_guide_dialog)
        foot.addWidget(btn_guide)

        if self._repair_history:
            btn_rb = QPushButton("Repair History / Rollback")
            btn_rb.setObjectName("ChipButton")
            btn_rb.setCursor(Qt.PointingHandCursor)
            btn_rb.clicked.connect(self._open_fix_dialog)
            foot.addWidget(btn_rb)
        foot.addStretch()
        cl.addLayout(foot)

        outer.addWidget(card, 1)
        return wrap

    def _collect_relevant_mods(
        self, report: DiagnosticReport
    ) -> list[tuple[str, str, str, bool]]:
        """Return [(display_name, version_str, confidence_badge, is_high)] for mods implicated in the report."""
        mods_by_id: dict[str, ModMetadata] = {}
        if self._scan_result:
            for m in self._scan_result.mods:
                mods_by_id[m.mod_id.lower()] = m
                mods_by_id[m.name.lower()] = m

        seen: set[str] = set()
        rows: list[tuple[str, str, str, bool]] = []

        def _add_mod(ident: str, badge: str, high: bool) -> None:
            key = ident.strip().lower()
            if not key or key in seen:
                return
            seen.add(key)
            matched = mods_by_id.get(key)
            if matched:
                rows.append((matched.name, f"v{matched.version}", badge, high))
            else:
                rows.append((ident, "Not installed", badge, high))

        for f in report.confirmed_findings:
            for mid in f.affected_mods:
                _add_mod(mid, "High Confidence", True)
        if report.ai_response:
            is_high = report.ai_response.confidence == ConfidenceLevel.HIGH
            badge = "High Confidence" if is_high else "Possible Cause"
            for mid in report.ai_response.affected_mods:
                _add_mod(mid, badge, is_high)
        for f in report.suspected_findings:
            for mid in f.affected_mods:
                _add_mod(mid, "Possible Cause", False)

        return rows

    def _update_right_panel(
        self, report: DiagnosticReport, repairs: list[RepairAction]
    ) -> None:
        """Populate the Issue Overview card, Quick Actions primary button, and Pro Tip."""
        confirmed = report.confirmed_findings
        suspected = report.suspected_findings
        all_f = [*confirmed, *suspected]

        # 1. Risk level badge
        has_critical = any(f.severity == IssueSeverity.CRITICAL for f in confirmed)
        has_error = bool(confirmed)
        if has_critical:
            self.risk_pill.setText("High Risk")
            self.risk_pill.setStyleSheet(
                "background-color: #361920; color: #f595a6; border: 1px solid #632b38; "
                "border-radius: 10px; padding: 3px 10px; font-size: 11.5px; font-weight: 600;"
            )
        elif has_error or suspected or (report.ai_response and report.ai_response.suspected_causes):
            self.risk_pill.setText("Medium Risk")
            self.risk_pill.setStyleSheet(
                "background-color: #272347; color: #cfcaff; border: 1px solid #443d78; "
                "border-radius: 10px; padding: 3px 10px; font-size: 11.5px; font-weight: 600;"
            )
        else:
            self.risk_pill.setText("Healthy")
            self.risk_pill.setStyleSheet(
                "background-color: #132c22; color: #4ade80; border: 1px solid #1f4d3a; "
                "border-radius: 10px; padding: 3px 10px; font-size: 11.5px; font-weight: 600;"
            )

        # 2. Affected area & Likely cause
        cat_to_area = {
            "missing_dependency": ("Dependencies", "Missing Dependency"),
            "missing_fabric_api": ("Dependencies", "Missing Fabric API"),
            "dependency_version_mismatch": ("Dependencies", "Version Mismatch"),
            "incompatible_dependency_version": ("Dependencies", "Version Mismatch"),
            "incompatible_mc_version": ("Version Compatibility", "Wrong MC Version"),
            "incorrect_minecraft_version": ("Version Compatibility", "Wrong MC Version"),
            "wrong_loader": ("Mod Loader", "Wrong Mod Loader"),
            "incorrect_loader_version": ("Mod Loader", "Outdated Loader"),
            "duplicate_mod": ("Mod Setup", "Duplicate Mod"),
            "duplicate_jar": ("Mod Setup", "Duplicate JAR"),
            "duplicate_mod_id": ("Mod Setup", "Duplicate Mod ID"),
            "mod_incompatibility": ("Mod Compatibility", "Mod Conflict"),
            "mixin_error": ("Bytecode / Mixin", "Mixin Conflict"),
            "memory_error": ("JVM Runtime", "Out of Memory"),
            "unsupported_java_version": ("Java Runtime", "Wrong Java Version"),
            "corrupted_mod_file": ("Mod Files", "Corrupted JAR"),
            "corrupted_jar": ("Mod Files", "Corrupted JAR"),
            "registry_error": ("World / Registry", "Registry Conflict"),
            "missing_class": ("Mod Compatibility", "Missing Class / API"),
            "mod_initialization_error": ("Startup / Init", "Mod Init Failure"),
        }
        if all_f:
            area, cause = cat_to_area.get(all_f[0].category, ("Mod Setup", all_f[0].category.replace("_", " ").title()))
            self.lbl_ov_area.setText(area)
            self.lbl_ov_cause.setText(cause)
        elif report.ai_response and report.ai_response.suspected_causes:
            self.lbl_ov_area.setText("Gameplay / Mods")
            self.lbl_ov_cause.setText(str(report.ai_response.suspected_causes[0].get("title", "Mod Conflict"))[:28])
        else:
            self.lbl_ov_area.setText("None Detected")
            self.lbl_ov_cause.setText("Setup Healthy")

        # 3. Confidence score
        if confirmed:
            conf_pct = 92
        elif report.ai_response:
            conf_pct = {
                ConfidenceLevel.HIGH: 88,
                ConfidenceLevel.MEDIUM: 74,
                ConfidenceLevel.LOW: 42,
            }.get(report.ai_response.confidence, 50)
        elif suspected:
            conf_pct = 62
        else:
            conf_pct = 95
        self.lbl_ov_conf.setText(f"{conf_pct}%")
        if self._conf_anim is not None:
            self._conf_anim.stop()
            self._conf_anim.setStartValue(self.conf_bar.value())
            self._conf_anim.setEndValue(conf_pct * 10)
            self._conf_anim.start()
        else:
            self.conf_bar.setValue(conf_pct * 10)

        # 4. Primary Quick Action CTA
        if repairs:
            top = repairs[0]
            label_map = {
                "disable_mod": "  Disable Suspected Mod",
                "install_missing_dependency": "  Install Missing Dependency",
                "replace_incompatible_version": "  Replace Incompatible Mod",
                "quarantine_duplicate_mod": "  Quarantine Duplicate Mod",
                "restore_previous_version": "  Restore Previous Version",
                "update_mod": "  Update Affected Mod",
            }
            icon_map = {
                "disable_mod": "pause",
                "install_missing_dependency": "cube",
                "replace_incompatible_version": "updates",
                "quarantine_duplicate_mod": "cleanup",
                "restore_previous_version": "updates",
                "update_mod": "updates",
            }
            self.btn_primary_action.setText(label_map.get(top.action_type, f"  Apply Fix ({len(repairs)})"))
            self.btn_primary_action.setIcon(make_icon(icon_map.get(top.action_type, "wrench"), size=15, color="#11121a"))
        else:
            self.btn_primary_action.setText("  Analyze Logs && Mods")
            self.btn_primary_action.setIcon(make_icon("search", size=15, color="#11121a"))

        # 5. Contextual Pro Tip
        if confirmed and confirmed[0].category in ("incompatible_mc_version", "incorrect_minecraft_version"):
            self.pro_tip_card.tip_label.setText(
                "Match every mod's release to your exact Minecraft version and loader to prevent startup crashes."
            )
        elif repairs:
            self.pro_tip_card.tip_label.setText(
                "ModAnvil always creates a backup before applying any fix—you can roll back anytime."
            )
        else:
            self.pro_tip_card.tip_label.setText(
                "Keep your mods updated for the best compatibility."
            )

    # --- Quick Actions & Repair Handlers ---

    def _on_primary_quick_action(self) -> None:
        if self._proposed_repairs:
            if len(self._proposed_repairs) == 1:
                self._apply_repair_action(self._proposed_repairs[0])
            else:
                self._open_fix_dialog()
        else:
            self._send_quick_prompt("Analyze my attached Minecraft logs and installed mods for errors.")

    def _go_to_updates(self) -> None:
        if self.on_navigate:
            self.on_navigate(3)
        if self.on_check_updates:
            self.on_check_updates()

    def _go_to_mod_manager(self) -> None:
        if self.on_navigate:
            self.on_navigate(1)

    def _rescan_mods_only(self) -> None:
        self.on_scan_requested()
        self._discover_logs()

    def _apply_repair_action(
        self, action: RepairAction, dialog_parent: Optional[QWidget] = None
    ) -> None:
        if not self._instance:
            return
        parent_w = dialog_parent or self
        running = detect_running_minecraft()
        if running:
            reply = QMessageBox.warning(
                parent_w,
                "Minecraft Appears to Be Running",
                "Minecraft appears to be running:\n- "
                + "\n- ".join(running)
                + "\n\nClose Minecraft first to avoid file corruption. Proceed anyway?",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.No,
            )
            if reply != QMessageBox.Yes:
                return

        dlg = RepairPreviewDialog(action, parent=parent_w)
        if dlg.exec() != QDialog.Accepted:
            return

        inst = self._instance
        if self._active_fix_dialog is not None:
            self._active_fix_dialog.set_busy(True, "Applying repair...")

        def _work(progress_callback=None) -> tuple[RepairResult, ScanResult]:
            res = self.context.repair_manager.apply_repair(
                inst, action, progress_callback=progress_callback
            )
            fresh_scan = self.context.mod_scanner.scan_instance(inst, persist=True)
            return res, fresh_scan

        def _done(payload: tuple[RepairResult, ScanResult]) -> None:
            res, fresh_scan = payload
            self._scan_result = fresh_scan
            self._insert_chat_widget(
                ChatBubbleRow(
                    "Repair Applied",
                    f"<div><b>Repair Applied:</b> {html.escape(res.message)}</div>",
                    role="system",
                    max_bubble_width=self._compute_bubble_max_width("ai"),
                )
            )
            self._sync_live_repairs_from_scan()
            if self._active_fix_dialog is not None:
                self._active_fix_dialog.set_busy(False)
            self.on_scan_requested()

        def _err(msg: str) -> None:
            if self._active_fix_dialog is not None:
                self._active_fix_dialog.set_busy(False)
            QMessageBox.critical(parent_w, "Repair Failed", msg)

        self.run_background(
            f"Applying repair: {action.title}",
            _work,
            pass_progress=True,
            on_result=_done,
            on_error=_err,
        )

    def _rollback_repair_by_id(
        self, repair_id: int, dialog_parent: Optional[QWidget] = None
    ) -> None:
        if not self._instance:
            return
        parent_w = dialog_parent or self
        reply = QMessageBox.question(
            parent_w,
            "Confirm Rollback",
            f"Roll back repair #{repair_id}?",
        )
        if reply != QMessageBox.Yes:
            return
        if self._active_fix_dialog is not None:
            self._active_fix_dialog.set_busy(True, "Rolling back...")
        try:
            msg = self.context.repair_manager.rollback_repair(self._instance, repair_id)
            self._scan_result = self.context.mod_scanner.scan_instance(self._instance, persist=True)
            self._insert_chat_widget(
                ChatBubbleRow(
                    "Rollback",
                    f"<div><b>Rollback Complete:</b> {html.escape(msg)}</div>",
                    role="system",
                    max_bubble_width=self._compute_bubble_max_width("ai"),
                )
            )
            self._sync_live_repairs_from_scan()
            self.on_scan_requested()
        except Exception as exc:
            QMessageBox.critical(parent_w, "Rollback Failed", str(exc))
        finally:
            if self._active_fix_dialog is not None:
                self._active_fix_dialog.set_busy(False)
