"""Frameless dark modal for displaying ModAnvil app updates and one-click installer downloads."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Optional

from PySide6.QtCore import QObject, QRunnable, Qt, QThreadPool, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QWidget,
)

from core.app_updater import AppUpdateInfo, AppUpdater
from ui.dialogs import FramelessDialog, ModAnvilMessageBox as QMessageBox
from ui.icons import make_icon


class _DownloadSignals(QObject):
    progress = Signal(int, int)
    finished = Signal(object)
    failed = Signal(str)
    cancelled = Signal()


class _InstallerDownloadWorker(QRunnable):
    """Streams the verified Windows setup installer off the GUI thread."""

    def __init__(
        self,
        updater: AppUpdater,
        update_info: AppUpdateInfo,
        cancel_event: threading.Event,
    ) -> None:
        super().__init__()
        self.updater = updater
        self.update_info = update_info
        self.cancel_event = cancel_event
        self.signals = _DownloadSignals()

    def run(self) -> None:
        try:
            path = self.updater.download_installer(
                self.update_info,
                progress_callback=lambda done, total: self.signals.progress.emit(done, total),
                cancel_check=self.cancel_event.is_set,
            )
        except RuntimeError as exc:
            if "cancelled" in str(exc).lower():
                self.signals.cancelled.emit()
            else:
                self.signals.failed.emit(str(exc))
        except Exception as exc:
            self.signals.failed.emit(str(exc))
        else:
            self.signals.finished.emit(path)


class AppUpdateDialog(FramelessDialog):
    """Obsidian + lavender modal presenting a new ModAnvil release with one-click installer upgrade."""

    def __init__(
        self,
        update_info: AppUpdateInfo,
        updater: AppUpdater,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(
            "ModAnvil Update Available",
            icon_name="updates",
            icon_color="#c5c0ff",
            show_header_bar=True,
            parent=parent,
        )
        self.update_info = update_info
        self.updater = updater
        self._cancel_event = threading.Event()
        self._downloading = False
        self._active_worker: Optional[_InstallerDownloadWorker] = None

        self.setModal(True)
        self.set_dialog_min_size(540, 410)
        self.resize(580, 460)

        # Version progression & metadata badges
        top_row = QHBoxLayout()
        top_row.setSpacing(8)

        ver_badge = QLabel(f"v{update_info.current_version}  →  v{update_info.latest_version}")
        ver_badge.setStyleSheet(
            "background-color: #212440; color: #cbc6ff; border: 1px solid #3c3a68; "
            "border-radius: 10px; padding: 4px 11px; font-size: 12px; font-weight: 700;"
        )
        top_row.addWidget(ver_badge)

        if update_info.asset_size > 0:
            size_mb = update_info.asset_size / (1024 * 1024)
            size_pill = QLabel(f"{size_mb:.1f} MB")
            size_pill.setStyleSheet(
                "background-color: #171a27; color: #9ea6bd; border: 1px solid #262b40; "
                "border-radius: 10px; padding: 4px 10px; font-size: 11.5px; font-weight: 600;"
            )
            top_row.addWidget(size_pill)

        if update_info.expected_sha256:
            verify_pill = QLabel("SHA-256 Verified")
            verify_pill.setObjectName("HealthyPill")
            top_row.addWidget(verify_pill)

        top_row.addStretch(1)
        self.body_layout.addLayout(top_row)

        lead = QLabel(
            f"A new version of ModAnvil ({update_info.release_name}) is ready to install. "
            "Your Minecraft instances, settings, and backups will be preserved."
        )
        lead.setWordWrap(True)
        lead.setStyleSheet("font-size: 12.5px; color: #c4cadc; line-height: 1.4;")
        self.body_layout.addWidget(lead)

        notes_hdr = QLabel("What's New")
        notes_hdr.setStyleSheet("font-size: 12px; font-weight: 700; color: #9ea6bd; margin-top: 2px;")
        self.body_layout.addWidget(notes_hdr)

        self.notes_view = QPlainTextEdit()
        self.notes_view.setReadOnly(True)
        self.notes_view.setPlainText(
            update_info.release_notes or "Bug fixes, improvements, and updated installer."
        )
        self.notes_view.setStyleSheet(
            "QPlainTextEdit {"
            "  background-color: #0c0e15;"
            "  color: #d6dce9;"
            "  border: 1px solid #24283e;"
            "  border-radius: 10px;"
            "  padding: 10px 12px;"
            "  font-size: 12px;"
            "}"
        )
        self.body_layout.addWidget(self.notes_view, 1)

        # Download progress section (hidden until user clicks Download & Install)
        self.lbl_progress = QLabel("")
        self.lbl_progress.setStyleSheet("font-size: 12px; color: #b5bce0;")
        self.lbl_progress.setVisible(False)
        self.body_layout.addWidget(self.lbl_progress)

        self.progress_bar = QProgressBar()
        self.progress_bar.setFixedHeight(8)
        self.progress_bar.setTextVisible(False)
        self.progress_bar.setRange(0, 100)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(False)
        self.body_layout.addWidget(self.progress_bar)

        # Action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(10)

        self.btn_github = QPushButton("  View on GitHub")
        self.btn_github.setIcon(make_icon("external", size=14, color="#cfd5e6"))
        self.btn_github.setCursor(Qt.PointingHandCursor)
        self.btn_github.setFixedHeight(36)
        self.btn_github.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl(self.update_info.release_url))
        )
        btn_row.addWidget(self.btn_github)

        btn_row.addStretch(1)

        self.btn_cancel = QPushButton("Cancel Download")
        self.btn_cancel.setCursor(Qt.PointingHandCursor)
        self.btn_cancel.setFixedHeight(36)
        self.btn_cancel.setVisible(False)
        self.btn_cancel.clicked.connect(self._cancel_download)
        btn_row.addWidget(self.btn_cancel)

        self.btn_download = QPushButton("  Download && Install")
        self.btn_download.setObjectName("PrimaryButton")
        self.btn_download.setIcon(make_icon("download", size=14, color="#11121a"))
        self.btn_download.setCursor(Qt.PointingHandCursor)
        self.btn_download.setFixedHeight(36)
        self.btn_download.setMinimumWidth(168)
        self.btn_download.setEnabled(bool(update_info.download_url))
        self.btn_download.clicked.connect(self._start_download)
        btn_row.addWidget(self.btn_download)

        self.body_layout.addLayout(btn_row)

    def _start_download(self) -> None:
        if self._downloading:
            return
        self._downloading = True
        self._cancel_event.clear()
        self.btn_download.setEnabled(False)
        self.btn_download.setText("  Downloading...")
        self.btn_cancel.setVisible(True)
        self.lbl_progress.setText(f"Downloading {self.update_info.asset_name or 'installer'}...")
        self.lbl_progress.setVisible(True)
        self.progress_bar.setRange(0, 100 if self.update_info.asset_size > 0 else 0)
        self.progress_bar.setValue(0)
        self.progress_bar.setVisible(True)

        worker = _InstallerDownloadWorker(self.updater, self.update_info, self._cancel_event)
        self._active_worker = worker
        worker.signals.progress.connect(self._on_progress)
        worker.signals.finished.connect(self._on_download_finished)
        worker.signals.failed.connect(self._on_download_failed)
        worker.signals.cancelled.connect(self._on_download_cancelled)
        QThreadPool.globalInstance().start(worker)

    def _cancel_download(self) -> None:
        self._cancel_event.set()
        self.btn_cancel.setEnabled(False)
        self.lbl_progress.setText("Cancelling download...")

    def _on_progress(self, downloaded: int, total: int) -> None:
        dl_mb = downloaded / (1024 * 1024)
        if total > 0:
            pct = min(100, int(downloaded * 100 / total))
            tot_mb = total / (1024 * 1024)
            self.progress_bar.setRange(0, 100)
            self.progress_bar.setValue(pct)
            if pct >= 100:
                self.lbl_progress.setText("Verifying SHA-256 checksum...")
            else:
                self.lbl_progress.setText(f"Downloading... {pct}% ({dl_mb:.1f} / {tot_mb:.1f} MB)")
        else:
            self.progress_bar.setRange(0, 0)
            self.lbl_progress.setText(f"Downloading... {dl_mb:.1f} MB")

    def _reset_download_ui(self) -> None:
        self._downloading = False
        self._active_worker = None
        self.btn_download.setEnabled(bool(self.update_info.download_url))
        self.btn_download.setText("  Download && Install")
        self.btn_cancel.setVisible(False)
        self.btn_cancel.setEnabled(True)
        self.progress_bar.setVisible(False)

    def _on_download_cancelled(self) -> None:
        self._reset_download_ui()
        self.lbl_progress.setText("Download cancelled.")

    def _on_download_failed(self, msg: str) -> None:
        self._reset_download_ui()
        self.lbl_progress.setVisible(False)
        QMessageBox.warning(self, "Update Download Failed", msg)

    def _on_download_finished(self, installer_path: Path) -> None:
        self._downloading = False
        self._active_worker = None
        self.lbl_progress.setText("Starting ModAnvil installer...")
        try:
            self.updater.launch_installer(installer_path)
        except Exception as exc:
            self._reset_download_ui()
            QMessageBox.critical(self, "Failed to Launch Installer", str(exc))
            return

        self.accept()
        app = QApplication.instance()
        if app is not None:
            app.quit()

    def reject(self) -> None:
        if self._downloading:
            self._cancel_event.set()
        super().reject()
