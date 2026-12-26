"""Entry point for Vtuber Clip Studio."""

from __future__ import annotations

import logging
import sys

from PySide6.QtWidgets import QApplication

from vtuber_clip_studio import __app_name__
from vtuber_clip_studio.ui.main_window import MainWindow


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    app = QApplication(sys.argv)
    app.setApplicationName(__app_name__)
    window = MainWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
