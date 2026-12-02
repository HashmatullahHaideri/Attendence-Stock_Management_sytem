"""Automatic and manual database backups.

Backups are stored in ``%APPDATA%\\AttendanceManager\\backups`` and named
``attendance_YYYY-MM-DD.db`` (daily, made at start-up) or
``attendance_YYYY-MM-DD_HHMMSS_<tag>.db`` (manual / safety copies).
Only the newest ``config.BACKUP_KEEP`` files are kept.
"""
from __future__ import annotations

import logging
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from app import config
from app.database import Database

log = logging.getLogger(__name__)

BACKUP_GLOB = "attendance_*.db"


def list_backups() -> list[Path]:
    """Backup files, newest first (names start with the date, so name order works)."""
    return sorted(config.backup_dir().glob(BACKUP_GLOB), key=lambda p: p.name, reverse=True)


def prune_backups(keep: int = config.BACKUP_KEEP) -> int:
    """Delete all but the newest ``keep`` backups. Returns the number removed."""
    removed = 0
    for old in list_backups()[keep:]:
        try:
            old.unlink()
            removed += 1
        except OSError:
            log.warning("Could not delete old backup %s", old, exc_info=True)
    return removed


def create_backup(db: Database, tag: Optional[str] = None, prune: bool = True) -> Path:
    """Copy the live database into the backup folder and return the new file."""
    if tag:
        name = f"attendance_{datetime.now():%Y-%m-%d_%H%M%S}_{tag}.db"
    else:
        name = f"attendance_{date.today():%Y-%m-%d}.db"
    path = db.backup_to(config.backup_dir() / name)
    log.info("Backup written to %s", path)
    if prune:
        prune_backups()
    return path


def startup_backup(db: Database) -> Optional[Path]:
    """Daily backup made when the app starts.

    If today's file already exists it is left alone, so it always holds the
    state from *before* today's work (useful if something goes wrong).
    """
    today_file = config.backup_dir() / f"attendance_{date.today():%Y-%m-%d}.db"
    if today_file.exists():
        prune_backups()
        return None
    return create_backup(db)


def restore_backup(db: Database, source: Path) -> Path:
    """Restore ``source`` into the live database.

    A safety copy of the current data is written first and its path returned.
    """
    Database.validate_file(source)
    safety = create_backup(db, tag="before-restore", prune=False)
    db.restore_from(source)
    prune_backups()
    return safety
