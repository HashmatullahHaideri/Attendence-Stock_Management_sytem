"""Attendance Manager - application entry point.

Run from source:   python main.py
Built executable:  AttendanceManager.exe (see build.bat)
"""
from __future__ import annotations

import logging
import sys
import traceback
from logging.handlers import RotatingFileHandler

from typing import Optional

from PyQt5.QtCore import QSettings, Qt
from PyQt5.QtGui import QFont
from PyQt5.QtWidgets import QApplication, QMessageBox

from app import config
from app.database import Database
from app.services import backup
from app.ui.main_window import MainWindow, ShellWindow
from app.ui.module_chooser import ATTENDANCE, STOCK, ModuleChooserDialog
from app.ui.stock.stock_window import StockWindow
from app.ui.widgets import app_icon

log = logging.getLogger("attendance")


def _configure_logging() -> None:
    """Log to %APPDATA%\\AttendanceManager\\logs\\app.log (no console in the .exe)."""
    handler = RotatingFileHandler(
        config.log_dir() / "app.log", maxBytes=1_000_000, backupCount=3, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler])


def _install_exception_hook() -> None:
    """Show unexpected errors in a dialog instead of silently closing the app."""

    def hook(exc_type, exc, tb) -> None:
        if issubclass(exc_type, KeyboardInterrupt):
            sys.__excepthook__(exc_type, exc, tb)
            return
        details = "".join(traceback.format_exception(exc_type, exc, tb))
        log.critical("Unhandled exception:\n%s", details)
        if QApplication.instance() is not None:
            QMessageBox.critical(
                None,
                "Unexpected error",
                f"An unexpected error occurred:\n\n{exc}\n\n"
                f"Details were written to:\n{config.log_dir() / 'app.log'}",
            )

    sys.excepthook = hook


def _set_windows_app_id() -> None:
    """Give the process its own taskbar identity so our icon is shown."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(config.APP_USER_MODEL_ID)
    except (AttributeError, OSError):
        pass


def _load_stylesheet(app: QApplication) -> None:
    path = config.resource_path("style.qss")
    try:
        app.setStyleSheet(path.read_text(encoding="utf-8"))
    except OSError:
        log.warning("Stylesheet not found: %s", path)


def main() -> int:
    _configure_logging()
    _set_windows_app_id()

    QApplication.setAttribute(Qt.AA_EnableHighDpiScaling, True)
    QApplication.setAttribute(Qt.AA_UseHighDpiPixmaps, True)
    if hasattr(QApplication, "setHighDpiScaleFactorRoundingPolicy"):
        QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)

    app = QApplication(sys.argv)
    app.setApplicationName(config.APP_NAME)
    app.setOrganizationName(config.ORG_NAME)
    app.setApplicationVersion(config.APP_VERSION)
    app.setStyle("Fusion")
    app.setFont(QFont("Segoe UI", 9))
    app.setWindowIcon(app_icon())
    _load_stylesheet(app)
    _install_exception_hook()

    log.info("Starting %s %s", config.APP_NAME, config.APP_VERSION)
    try:
        db = Database(config.db_path())
    except Exception as exc:  # noqa: BLE001
        log.exception("Could not open database")
        QMessageBox.critical(None, config.APP_NAME, f"Could not open the database:\n{config.db_path()}\n\n{exc}")
        return 1

    try:
        backup.startup_backup(db)
    except Exception:  # noqa: BLE001 - a failed backup must not stop the app
        log.exception("Start-up backup failed")

    controller = ModuleController(db)
    if not controller.choose():
        db.close()
        log.info("No module chosen - exiting")
        return 0
    exit_code = app.exec_()
    db.close()
    log.info("Exited with code %s", exit_code)
    return exit_code


class ModuleController:
    """Shows the Attendance / Stock chooser and swaps the module windows."""

    def __init__(self, db: Database) -> None:
        self.db = db
        self.window: Optional[ShellWindow] = None
        self.settings = QSettings(config.ORG_NAME, config.APP_NAME)

    def choose(self) -> bool:
        """Ask which module to open. Returns False if the user closed the popup."""
        last = self.settings.value("module/last", ATTENDANCE, type=str)
        dialog = ModuleChooserDialog(last, self.window)
        if dialog.exec_() != dialog.Accepted or dialog.selected is None:
            return False
        self.settings.setValue("module/last", dialog.selected)
        new_window: ShellWindow = StockWindow(self.db) if dialog.selected == STOCK else MainWindow(self.db)
        new_window.switch_requested.connect(self.choose)
        new_window.show()  # show the new window before closing the old one (keeps the app alive)
        old, self.window = self.window, new_window
        if old is not None:
            old.close()
            old.deleteLater()
        log.info("Opened module: %s", dialog.selected)
        return True


if __name__ == "__main__":
    sys.exit(main())
