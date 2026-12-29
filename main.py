"""ModAnvil desktop application entry point."""

from __future__ import annotations

import os
import sys
from pathlib import Path

_SRC_DIR = str(Path(__file__).resolve().parent / "src")
if _SRC_DIR not in sys.path:
    sys.path.insert(0, _SRC_DIR)

if os.name == "nt":
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("NikzByte.ModAnvil.App")
    except Exception:
        pass

from PySide6.QtGui import QIcon
from PySide6.QtWidgets import QApplication, QDialog

from core.app_context import AppContext
from core.legal import has_accepted_terms, record_terms_acceptance
from core.paths import get_resource_path
from ui.main_window import MainWindow
from ui.terms_dialog import TermsDialog
from ui.theme import DARK_STYLESHEET


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("ModAnvil")
    app.setStyleSheet(DARK_STYLESHEET)

    ico_path = get_resource_path("resources/modanvil.ico")
    if ico_path.is_file():
        app.setWindowIcon(QIcon(str(ico_path)))

    context = AppContext()
    if not has_accepted_terms(context.db):
        terms_dialog = TermsDialog(require_acceptance=True)
        if terms_dialog.exec() != QDialog.Accepted:
            return 0
        record_terms_acceptance(context.db, source="in_app")

    window = MainWindow(context)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
