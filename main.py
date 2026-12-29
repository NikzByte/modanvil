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

from PySide6.QtWidgets import QApplication

from core.app_context import AppContext
from ui.main_window import MainWindow
from ui.theme import DARK_STYLESHEET


def main() -> int:
    app = QApplication(sys.argv)
    app.setApplicationName("ModAnvil")
    app.setStyleSheet(DARK_STYLESHEET)

    context = AppContext()
    window = MainWindow(context)
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
