"""ModAnvil desktop application entry point."""

from __future__ import annotations

import sys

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
