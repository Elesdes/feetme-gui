"""`feetme-gui [--apk FILE] [--recordings DIR]` — PyQt6 front end for FeetMe insoles."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import pyqtgraph as pg
from PyQt6.QtWidgets import QApplication

from .backend import Backend
from .main_window import MainWindow


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(prog="feetme-gui")
    ap.add_argument("--apk", default=os.environ.get("FEETME_APK") or None,
                    help="FeetMe Evaluation APK to read sensor layouts from (or FEETME_APK)")
    ap.add_argument("--recordings", type=Path, default=Path(os.environ.get("FEETME_RECORDINGS_DIR", "recordings")),
                    help="folder for CSV recording sessions (or FEETME_RECORDINGS_DIR)")
    ap.add_argument("--no-auto-pair", action="store_true",
                    help="do not connect a left/right pair at launch (this run only)")
    args, qt_args = ap.parse_known_args(argv)
    pg.setConfigOptions(antialias=True)
    app = QApplication([sys.argv[0], *qt_args])
    app.setApplicationName("FeetMe GUI")
    win = MainWindow(Backend(args.recordings, args.apk), auto_pair=False if args.no_auto_pair else None)
    win.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()
