"""Settings: data folder, backup / restore, Excel import and About.

The same page serves both modules; ``module`` selects which Excel importer the
"Import from Excel" box runs (attendance workbook or stock register).
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Callable, Optional

from PyQt5.QtCore import QSettings, Qt, QThread, pyqtSignal
from PyQt5.QtWidgets import (
    QButtonGroup,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QRadioButton,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.database import Database, DatabaseError
from app.models import STOCK_IN, STOCK_OUT
from app.services import backup
from app.services.excel_io import WorkbookFormatError, import_workbook
from app.services.stock_excel import import_stock_workbook, sheet_names
from app.ui.widgets import Page, open_path

log = logging.getLogger(__name__)

ImportJob = Callable[[Database, Callable[[int, str], None]], object]


class ImportWorker(QThread):
    """Runs an Excel import off the UI thread with its own DB connection.

    ``job(db, progress)`` does the work; by default it is the attendance import
    of ``xlsx_path``.
    """

    progress = pyqtSignal(int, str)
    succeeded = pyqtSignal(object)  # ImportResult / StockImportResult
    failed = pyqtSignal(str)

    def __init__(self, db_path: Path, xlsx_path: str = "", parent=None, job: Optional[ImportJob] = None) -> None:
        super().__init__(parent)
        self.db_path = db_path
        self.xlsx_path = xlsx_path
        self.job: ImportJob = job or (lambda db, report: import_workbook(db, self.xlsx_path, report))

    def run(self) -> None:  # executes in the worker thread
        db: Optional[Database] = None
        try:
            db = Database(self.db_path)
            result = self.job(db, self.progress.emit)
            self.succeeded.emit(result)
        except (WorkbookFormatError, DatabaseError) as exc:
            self.failed.emit(str(exc))
        except PermissionError:
            self.failed.emit("The workbook could not be opened. If it is open in Excel, close it and try again.")
        except Exception as exc:  # noqa: BLE001 - report everything to the user
            log.exception("Excel import failed")
            self.failed.emit(f"{type(exc).__name__}: {exc}")
        finally:
            if db is not None:
                db.close()


class ImportProgressDialog(QDialog):
    """Modal progress dialog that cannot be closed while the import runs."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Importing from Excel")
        self.setModal(True)
        self.setMinimumWidth(420)
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint & ~Qt.WindowCloseButtonHint)
        layout = QVBoxLayout(self)
        self.label = QLabel("Starting…")
        self.bar = QProgressBar()
        self.bar.setRange(0, 100)
        layout.addWidget(self.label)
        layout.addWidget(self.bar)
        self._done = False

    def set_progress(self, value: int, message: str) -> None:
        self.bar.setValue(value)
        self.label.setText(message)

    def finish(self) -> None:
        self._done = True
        self.accept()

    def reject(self) -> None:  # Esc / close: ignored while running
        if self._done:
            super().reject()

    def closeEvent(self, event) -> None:  # noqa: N802
        if self._done:
            event.accept()
        else:
            event.ignore()


class StockImportOptionsDialog(QDialog):
    """Choose the sheet and whether its rows are issues (Out) or receipts (In)."""

    def __init__(self, sheets: list[str], parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import stock from Excel")
        self.setMinimumWidth(440)
        form = QFormLayout()
        self.sheet_combo = QComboBox()
        self.sheet_combo.addItems(sheets)
        form.addRow("Sheet:", self.sheet_combo)
        self.out_radio = QRadioButton("Stock Out - items issued (request / machine register)")
        self.in_radio = QRadioButton("Stock In - items received")
        self.out_radio.setChecked(True)
        group = QButtonGroup(self)
        group.addButton(self.out_radio)
        group.addButton(self.in_radio)
        type_box = QVBoxLayout()
        type_box.addWidget(self.out_radio)
        type_box.addWidget(self.in_radio)
        form.addRow("Rows are:", type_box)
        note = QLabel(
            "Columns are found by their header names (Date, Locator, Item Code, Item, Quantity, "
            "Request No, Machine No …). A <i>Type</i> column (In / Out) overrides this choice per row. "
            "Items that do not exist yet are created automatically."
        )
        note.setWordWrap(True)
        note.setObjectName("Hint")
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Import")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(buttons)

    @property
    def sheet(self) -> str:
        return self.sheet_combo.currentText()

    @property
    def movement_type(self) -> str:
        return STOCK_IN if self.in_radio.isChecked() else STOCK_OUT


def _ask_workbook(parent: QWidget, title: str) -> Optional[str]:
    settings = QSettings(config.ORG_NAME, config.APP_NAME)
    start_dir = settings.value("import/last_dir", str(config.documents_dir()), type=str)
    path, _ = QFileDialog.getOpenFileName(parent, title, start_dir, "Excel workbook (*.xlsx *.xlsm)")
    if path:
        settings.setValue("import/last_dir", str(Path(path).parent))
    return path or None


def run_import(parent: QWidget, db: Database, job: ImportJob, backup_tag: str = "before-import") -> Optional[object]:
    """Back up, run ``job`` in a worker thread behind a progress dialog, show the summary."""
    try:
        backup.create_backup(db, tag=backup_tag)
    except Exception:  # noqa: BLE001 - a failed safety backup should not block the import
        log.exception("Pre-import backup failed")

    dialog = ImportProgressDialog(parent)
    worker = ImportWorker(db.path, parent=parent, job=job)
    outcome: dict[str, object] = {}
    worker.progress.connect(dialog.set_progress)
    worker.succeeded.connect(lambda result: outcome.__setitem__("result", result))
    worker.failed.connect(lambda message: outcome.__setitem__("error", message))
    worker.finished.connect(dialog.finish)
    worker.start()
    dialog.exec_()
    worker.wait()

    if "error" in outcome:
        QMessageBox.warning(parent, "Import failed", str(outcome["error"]))
        return None
    result = outcome.get("result")
    if result is not None:
        _show_import_summary(parent, result)
    return result


def _show_import_summary(parent: QWidget, result) -> None:
    box = QMessageBox(parent)
    box.setWindowTitle("Import complete")
    box.setIcon(QMessageBox.Information if not result.skipped_total else QMessageBox.Warning)
    box.setText(result.summary_text())
    details = result.details_text()
    box.setInformativeText(details if len(details) < 900 else details[:900] + "\n…(see details)")
    box.setDetailedText(details)
    box.exec_()


def import_stock_excel(parent: QWidget, db: Database) -> bool:
    """Full stock-import flow: pick file, choose sheet/type, import. True if data changed."""
    path = _ask_workbook(parent, "Import stock from Excel")
    if not path:
        return False
    try:
        sheets = sheet_names(path)
    except Exception as exc:  # noqa: BLE001
        QMessageBox.warning(parent, "Import", f"The workbook could not be opened:\n{exc}")
        return False
    options = StockImportOptionsDialog(sheets, parent)
    if options.exec_() != QDialog.Accepted:
        return False
    sheet, movement_type = options.sheet, options.movement_type
    result = run_import(
        parent, db,
        lambda job_db, report: import_stock_workbook(job_db, path, sheet, movement_type, report),
        backup_tag="before-stock-import",
    )
    return result is not None


class SettingsPage(Page):
    """Maintenance tasks and information."""

    def __init__(self, db: Database, parent=None, module: str = "attendance") -> None:
        super().__init__(parent)
        self.db = db
        self.module = module
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(14)

        # --- Database
        db_box = QGroupBox("Database")
        db_layout = QVBoxLayout(db_box)
        self.path_label = QLabel()
        self.path_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.path_label.setWordWrap(True)
        db_layout.addWidget(self.path_label)
        self.backup_label = QLabel()
        self.backup_label.setObjectName("Hint")
        self.backup_label.setWordWrap(True)
        db_layout.addWidget(self.backup_label)
        buttons = QHBoxLayout()
        open_btn = QPushButton("Open data folder")
        open_btn.clicked.connect(lambda: open_path(config.data_dir()))
        backup_btn = QPushButton("Backup now")
        backup_btn.setObjectName("Primary")
        backup_btn.clicked.connect(self._backup_now)
        restore_btn = QPushButton("Restore from backup…")
        restore_btn.setObjectName("Danger")
        restore_btn.clicked.connect(self._restore)
        for btn in (open_btn, backup_btn, restore_btn):
            buttons.addWidget(btn)
        buttons.addStretch(1)
        db_layout.addLayout(buttons)
        note = QLabel("Attendance and stock data are kept in the same database, so one backup covers both.")
        note.setObjectName("Hint")
        db_layout.addWidget(note)
        root.addWidget(db_box)

        # --- Import
        import_box = QGroupBox("Import from Excel")
        import_layout = QVBoxLayout(import_box)
        if self.module == "stock":
            text = QLabel(
                "Bring in your existing <b>stock register</b> (columns such as Date, Locator, Item Code, "
                "Item, Quantity, Request No, Machine No). You choose the sheet and whether the rows are "
                "<b>Stock Out</b> (issued) or <b>Stock In</b> (received).<br>"
                "Missing items are created automatically, and movements that were already imported are "
                "skipped, so importing the same sheet twice creates no duplicates. "
                "A backup is made automatically before importing."
            )
        else:
            text = QLabel(
                "Bring in data from your existing <b>Attendance_Dashboard.xlsx</b> workbook "
                "(sheets <i>Employee Registration</i> and <i>Attendance</i>).<br>"
                "Employees are matched by Employee ID and attendance by employee + date, so running "
                "the import again updates records instead of creating duplicates. "
                "A backup is made automatically before importing."
            )
        text.setWordWrap(True)
        import_layout.addWidget(text)
        import_row = QHBoxLayout()
        import_btn = QPushButton("Import from Excel…")
        import_btn.setObjectName("Primary")
        import_btn.clicked.connect(self._import_excel)
        import_row.addWidget(import_btn)
        import_row.addStretch(1)
        import_layout.addLayout(import_row)
        root.addWidget(import_box)

        # --- About
        about_box = QGroupBox("About")
        about_layout = QVBoxLayout(about_box)
        about = QLabel(
            f"<b style='font-size:13pt; color:#1F3864'>{config.APP_NAME}</b><br>"
            f"Version {config.APP_VERSION}<br><br>"
            "<b>Attendance</b> - employee attendance and overtime tracking.<br>"
            "Status codes: P = Present, A = Absent, L = Leave, HD = Half Day, OFF = Off day.<br>"
            "Attendance % = (Present + 0.5 × Half Day) ÷ (Present + Half Day + Absent + Leave).<br><br>"
            "<b>Stock</b> - item list, Stock In / Stock Out register and live balances.<br>"
            "Balance = total received − total issued.<br><br>"
            "<span style='color:#7F7F7F'>Built with Python, PyQt5, SQLite and openpyxl.</span>"
        )
        about.setWordWrap(True)
        about.setTextFormat(Qt.RichText)
        about_layout.addWidget(about)
        root.addWidget(about_box)
        root.addStretch(1)

    # ---------------------------------------------------------------- data
    def refresh(self) -> None:
        self.path_label.setText(f"<b>Database file:</b> {self.db.path}")
        backups = backup.list_backups()
        latest = backups[0].name if backups else "none yet"
        self.backup_label.setText(
            f"Backups folder: {config.backup_dir()}  ·  {len(backups)} backup(s), latest: {latest}  ·  "
            f"a backup is made automatically each day at start-up; the newest {config.BACKUP_KEEP} are kept."
        )

    # ------------------------------------------------------------- actions
    def _backup_now(self) -> None:
        try:
            path = backup.create_backup(self.db, tag="manual")
        except Exception as exc:  # noqa: BLE001
            log.exception("Manual backup failed")
            QMessageBox.critical(self, "Backup failed", str(exc))
            return
        self.refresh()
        self.notify_saved(f"Backup saved ✓  {path.name}")
        QMessageBox.information(self, "Backup complete", f"Backup saved to:\n{path}")

    def _restore(self) -> None:
        path, _ = QFileDialog.getOpenFileName(
            self, "Restore from backup", str(config.backup_dir()), "Database backups (*.db);;All files (*.*)"
        )
        if not path:
            return
        source = Path(path)
        if source.resolve() == self.db.path.resolve():
            QMessageBox.warning(self, "Restore", "That is the live database file. Please choose a backup.")
            return
        answer = QMessageBox.warning(
            self,
            "Restore from backup",
            f"Replace ALL current data (attendance and stock) with the contents of:\n{source.name}\n\n"
            "A safety copy of the current data is made first.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            safety = backup.restore_backup(self.db, source)
        except DatabaseError as exc:
            QMessageBox.warning(self, "Restore failed", str(exc))
            return
        except Exception as exc:  # noqa: BLE001
            log.exception("Restore failed")
            QMessageBox.critical(self, "Restore failed", str(exc))
            return
        self.refresh()
        self.notify_saved("Restore complete ✓")
        QMessageBox.information(
            self, "Restore complete",
            f"Data restored from {source.name}.\n\nThe previous data was saved as:\n{safety.name}",
        )

    def _import_excel(self) -> None:
        if self.module == "stock":
            changed = import_stock_excel(self, self.db)
        else:
            path = _ask_workbook(self, "Import from Excel")
            changed = bool(path) and run_import(
                self, self.db, lambda job_db, report: import_workbook(job_db, path, report)
            ) is not None
        if changed:
            self.notify_saved("Import complete ✓")
        self.refresh()
