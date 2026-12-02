"""Application-wide configuration: names, version and file-system locations.

Nothing in the app uses hard-coded absolute paths; everything is derived here
from environment variables (``%APPDATA%``) or from the location of the code /
PyInstaller bundle.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

APP_NAME = "Attendance Manager"
APP_VERSION = "1.1.0"  # 1.1: stock management module
ORG_NAME = "AttendanceManager"            # used by QSettings (registry key)
APP_USER_MODEL_ID = "AttendanceManager.Desktop.1"  # Windows taskbar grouping/icon

DATA_FOLDER_NAME = "AttendanceManager"
DB_FILENAME = "attendance.db"
BACKUP_KEEP = 30                           # number of backup files to retain

# Date formats used for display (storage is always ISO yyyy-mm-dd).
DISPLAY_DATE_FMT = "%d-%b-%Y"              # Python strftime
QT_DISPLAY_DATE_FMT = "dd-MMM-yyyy"        # Qt QDateEdit display format

# Optional override, handy for testing or portable installs.
DATA_DIR_ENV_VAR = "ATTENDANCE_DATA_DIR"


def window_title(module: str = "") -> str:
    """Window title, e.g. ``Attendance Manager v1.1`` or ``Attendance Manager v1.1 - Stock Management``."""
    major, minor = APP_VERSION.split(".")[:2]
    title = f"{APP_NAME} v{major}.{minor}"
    return f"{title} - {module}" if module else title


def base_dir() -> Path:
    """Folder that contains the ``app`` package (source tree or PyInstaller bundle)."""
    if getattr(sys, "frozen", False):
        # PyInstaller one-folder build: data files live in sys._MEIPASS (_internal).
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    return Path(__file__).resolve().parent.parent


def resource_path(name: str) -> Path:
    """Absolute path of a bundled, read-only resource (icons, stylesheet)."""
    return base_dir() / "app" / "resources" / name


def data_dir() -> Path:
    """Writable per-user data folder: ``%APPDATA%\\AttendanceManager`` (created on demand)."""
    override = os.environ.get(DATA_DIR_ENV_VAR)
    if override:
        path = Path(override)
    else:
        root = os.environ.get("APPDATA") or str(Path.home() / "AppData" / "Roaming")
        path = Path(root) / DATA_FOLDER_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    """Location of the SQLite database file."""
    return data_dir() / DB_FILENAME


def backup_dir() -> Path:
    """Folder holding automatic and manual database backups."""
    path = data_dir() / "backups"
    path.mkdir(parents=True, exist_ok=True)
    return path


def log_dir() -> Path:
    """Folder holding the application log file."""
    path = data_dir() / "logs"
    path.mkdir(parents=True, exist_ok=True)
    return path


def documents_dir() -> Path:
    """Default folder offered for Excel exports."""
    docs = Path.home() / "Documents"
    return docs if docs.is_dir() else Path.home()
