"""All SQLite access for the application.

Every query is parameterised (``?`` placeholders); no user value is ever
formatted into SQL text.  Each ``Database`` instance owns one connection, so a
background thread (e.g. the Excel importer) must create its own instance.
"""
from __future__ import annotations

import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Iterable, Optional, Sequence, Union

from app.models import STOCK_TYPES, AttendanceRecord, Employee, StockItem, StockTransaction

PathLike = Union[str, Path]

SCHEMA_VERSION = 2  # 1 = attendance, 2 = + stock management

_SCHEMA = """
CREATE TABLE IF NOT EXISTS employees (
    id            INTEGER PRIMARY KEY,
    employee_code TEXT UNIQUE NOT NULL COLLATE NOCASE,
    name          TEXT NOT NULL,
    department    TEXT,
    designation   TEXT,
    contact       TEXT,
    joining_date  TEXT,
    active        INTEGER DEFAULT 1,
    created_at    TEXT
);

CREATE TABLE IF NOT EXISTS attendance (
    id             INTEGER PRIMARY KEY,
    employee_id    INTEGER NOT NULL REFERENCES employees(id),
    date           TEXT NOT NULL,
    status         TEXT CHECK (status IN ('P', 'A', 'L', 'HD', 'OFF')),
    overtime_hours REAL DEFAULT 0 CHECK (overtime_hours BETWEEN 0 AND 24),
    remarks        TEXT,
    UNIQUE (employee_id, date)
);

CREATE INDEX IF NOT EXISTS idx_attendance_date     ON attendance(date);
CREATE INDEX IF NOT EXISTS idx_attendance_emp_date ON attendance(employee_id, date);

-- ---- Stock management (schema version 2) ----
CREATE TABLE IF NOT EXISTS stock_items (
    id         INTEGER PRIMARY KEY,
    item_code  TEXT UNIQUE NOT NULL COLLATE NOCASE,
    name       TEXT NOT NULL,
    locator    TEXT,
    unit       TEXT DEFAULT 'pcs',
    min_qty    REAL DEFAULT 0 CHECK (min_qty >= 0),
    active     INTEGER DEFAULT 1,
    created_at TEXT
);

CREATE TABLE IF NOT EXISTS stock_transactions (
    id         INTEGER PRIMARY KEY,
    item_id    INTEGER NOT NULL REFERENCES stock_items(id),
    date       TEXT NOT NULL,
    type       TEXT NOT NULL CHECK (type IN ('IN', 'OUT')),
    quantity   REAL NOT NULL CHECK (quantity > 0),
    locator    TEXT,
    request_no TEXT,
    machine_no TEXT,
    reference  TEXT,
    remarks    TEXT,
    created_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_stock_tx_date      ON stock_transactions(date);
CREATE INDEX IF NOT EXISTS idx_stock_tx_item_date ON stock_transactions(item_id, date);
"""

# ---- employees ------------------------------------------------------------ #
_EMP_SELECT = (
    "SELECT id, employee_code, name, department, designation, contact, "
    "joining_date, active, created_at FROM employees"
)
_EMP_LIST_ALL = _EMP_SELECT + " ORDER BY id"
_EMP_LIST_ACTIVE = _EMP_SELECT + " WHERE active = 1 ORDER BY id"
_EMP_FOR_PERIOD = (
    _EMP_SELECT
    + " WHERE active = 1 OR id IN "
    "(SELECT DISTINCT employee_id FROM attendance WHERE date BETWEEN ? AND ?) ORDER BY id"
)
_EMP_BY_ID = _EMP_SELECT + " WHERE id = ?"
_EMP_BY_CODE = _EMP_SELECT + " WHERE employee_code = ?"
_EMP_CODE_EXISTS = "SELECT 1 FROM employees WHERE employee_code = ? AND id IS NOT ? LIMIT 1"
_EMP_INSERT = (
    "INSERT INTO employees (employee_code, name, department, designation, contact, "
    "joining_date, active, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
)
_EMP_UPDATE = (
    "UPDATE employees SET employee_code = ?, name = ?, department = ?, designation = ?, "
    "contact = ?, joining_date = ?, active = ? WHERE id = ?"
)
# Import update: blanks in the workbook never wipe existing values.
_EMP_IMPORT_UPDATE = (
    "UPDATE employees SET name = ?, "
    "department = COALESCE(?, department), designation = COALESCE(?, designation), "
    "contact = COALESCE(?, contact), joining_date = COALESCE(?, joining_date) WHERE id = ?"
)
_EMP_SET_ACTIVE = "UPDATE employees SET active = ? WHERE id = ?"
_EMP_DELETE = "DELETE FROM employees WHERE id = ?"
_EMP_DEPARTMENTS = (
    "SELECT DISTINCT department FROM employees WHERE COALESCE(department, '') <> '' "
    "ORDER BY department COLLATE NOCASE"
)
_EMP_DESIGNATIONS = (
    "SELECT DISTINCT designation FROM employees WHERE COALESCE(designation, '') <> '' "
    "ORDER BY designation COLLATE NOCASE"
)

# ---- attendance ----------------------------------------------------------- #
_ATT_SELECT = (
    "SELECT id, employee_id, date, status, overtime_hours, remarks FROM attendance"
)
_ATT_RANGE = _ATT_SELECT + " WHERE date BETWEEN ? AND ? ORDER BY date, employee_id"
_ATT_RANGE_EMP = _ATT_SELECT + " WHERE employee_id = ? AND date BETWEEN ? AND ? ORDER BY date"
_ATT_DAY = _ATT_SELECT + " WHERE date = ?"
_ATT_COUNT_EMP = "SELECT COUNT(*) FROM attendance WHERE employee_id = ?"
_ATT_DELETE_EMP = "DELETE FROM attendance WHERE employee_id = ?"

_ATT_UPSERT_STATUS = (
    "INSERT INTO attendance (employee_id, date, status) VALUES (?, ?, ?) "
    "ON CONFLICT(employee_id, date) DO UPDATE SET status = excluded.status"
)
_ATT_UPSERT_OVERTIME = (
    "INSERT INTO attendance (employee_id, date, overtime_hours) VALUES (?, ?, ?) "
    "ON CONFLICT(employee_id, date) DO UPDATE SET overtime_hours = excluded.overtime_hours"
)
_ATT_UPSERT_REMARKS = (
    "INSERT INTO attendance (employee_id, date, remarks) VALUES (?, ?, ?) "
    "ON CONFLICT(employee_id, date) DO UPDATE SET remarks = excluded.remarks"
)
_ATT_DELETE_IF_EMPTY = (
    "DELETE FROM attendance WHERE employee_id = ? AND date = ? AND status IS NULL "
    "AND COALESCE(overtime_hours, 0) = 0 AND COALESCE(remarks, '') = ''"
)
_ATT_DELETE_DAY_EMP = "DELETE FROM attendance WHERE employee_id = ? AND date = ?"
_ATT_COPY_STATUS = (
    "INSERT INTO attendance (employee_id, date, status) "
    "SELECT employee_id, ?, status FROM attendance "
    "WHERE date = ? AND employee_id = ? AND status IS NOT NULL "
    "ON CONFLICT(employee_id, date) DO UPDATE SET status = excluded.status"
)


# ---- stock ---------------------------------------------------------------- #
_STOCK_ITEM_SELECT = (
    "SELECT i.id, i.item_code, i.name, i.locator, i.unit, i.min_qty, i.active, i.created_at, "
    "COALESCE(SUM(CASE WHEN t.type = 'IN' THEN t.quantity END), 0) AS total_in, "
    "COALESCE(SUM(CASE WHEN t.type = 'OUT' THEN t.quantity END), 0) AS total_out, "
    "MAX(t.date) AS last_date "
    "FROM stock_items i LEFT JOIN stock_transactions t ON t.item_id = i.id"
)
_STOCK_ITEM_LIST = _STOCK_ITEM_SELECT + " GROUP BY i.id ORDER BY i.item_code COLLATE NOCASE"
_STOCK_ITEM_BY_ID = _STOCK_ITEM_SELECT + " WHERE i.id = ? GROUP BY i.id"
_STOCK_ITEM_BY_CODE = _STOCK_ITEM_SELECT + " WHERE i.item_code = ? GROUP BY i.id"
_STOCK_CODE_EXISTS = "SELECT 1 FROM stock_items WHERE item_code = ? AND id IS NOT ? LIMIT 1"
_STOCK_ITEM_INSERT = (
    "INSERT INTO stock_items (item_code, name, locator, unit, min_qty, active, created_at) "
    "VALUES (?, ?, ?, ?, ?, ?, ?)"
)
_STOCK_ITEM_UPDATE = (
    "UPDATE stock_items SET item_code = ?, name = ?, locator = ?, unit = ?, min_qty = ?, active = ? "
    "WHERE id = ?"
)
_STOCK_ITEM_FILL_LOCATOR = (
    "UPDATE stock_items SET locator = ? WHERE id = ? AND COALESCE(locator, '') = ''"
)
_STOCK_ITEM_DELETE = "DELETE FROM stock_items WHERE id = ?"
_STOCK_ITEM_ID_BY_CODE = "SELECT id FROM stock_items WHERE item_code = ?"

_STOCK_TX_SELECT = (
    "SELECT t.id, t.item_id, t.date, t.type, t.quantity, t.locator, t.request_no, t.machine_no, "
    "t.reference, t.remarks, t.created_at, i.item_code, i.name AS item_name "
    "FROM stock_transactions t JOIN stock_items i ON i.id = t.item_id"
)
# Optional filters: a NULL parameter disables that condition.
_STOCK_TX_LIST = (
    _STOCK_TX_SELECT
    + " WHERE (?1 IS NULL OR t.date >= ?1) AND (?2 IS NULL OR t.date <= ?2)"
    " AND (?3 IS NULL OR t.type = ?3) AND (?4 IS NULL OR t.item_id = ?4)"
    " ORDER BY t.date, t.id"
)
_STOCK_TX_RECENT = _STOCK_TX_SELECT + " ORDER BY t.date DESC, t.id DESC LIMIT ?"
_STOCK_TX_BY_ID = _STOCK_TX_SELECT + " WHERE t.id = ?"
_STOCK_TX_INSERT = (
    "INSERT INTO stock_transactions (item_id, date, type, quantity, locator, request_no, "
    "machine_no, reference, remarks, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)"
)
_STOCK_TX_UPDATE = (
    "UPDATE stock_transactions SET item_id = ?, date = ?, type = ?, quantity = ?, locator = ?, "
    "request_no = ?, machine_no = ?, reference = ?, remarks = ? WHERE id = ?"
)
_STOCK_TX_DELETE = "DELETE FROM stock_transactions WHERE id = ?"
_STOCK_TX_DELETE_ITEM = "DELETE FROM stock_transactions WHERE item_id = ?"
_STOCK_TX_COUNT_ITEM = "SELECT COUNT(*) FROM stock_transactions WHERE item_id = ?"
_STOCK_TX_EXISTS = (
    "SELECT 1 FROM stock_transactions WHERE item_id = ? AND date = ? AND type = ? AND quantity = ? "
    "AND COALESCE(request_no, '') = ? AND COALESCE(machine_no, '') = ? "
    "AND COALESCE(locator, '') = ? LIMIT 1"
)
_STOCK_LOCATORS = (
    "SELECT locator FROM stock_items WHERE COALESCE(locator, '') <> '' "
    "UNION SELECT locator FROM stock_transactions WHERE COALESCE(locator, '') <> '' "
    "ORDER BY 1 COLLATE NOCASE"
)
_STOCK_MACHINES = (
    "SELECT DISTINCT machine_no FROM stock_transactions WHERE COALESCE(machine_no, '') <> '' "
    "ORDER BY 1 COLLATE NOCASE"
)
_STOCK_UNITS = (
    "SELECT DISTINCT unit FROM stock_items WHERE COALESCE(unit, '') <> '' ORDER BY 1 COLLATE NOCASE"
)


class DatabaseError(Exception):
    """Raised for invalid database files or rejected operations."""


def _row_to_employee(row: sqlite3.Row) -> Employee:
    return Employee(
        id=row["id"],
        employee_code=row["employee_code"],
        name=row["name"],
        department=row["department"] or "",
        designation=row["designation"] or "",
        contact=row["contact"] or "",
        joining_date=row["joining_date"] or None,
        active=bool(row["active"]),
        created_at=row["created_at"],
    )


def _row_to_record(row: sqlite3.Row) -> AttendanceRecord:
    return AttendanceRecord(
        id=row["id"],
        employee_id=row["employee_id"],
        date=row["date"],
        status=row["status"],
        overtime_hours=float(row["overtime_hours"] or 0),
        remarks=row["remarks"] or "",
    )


def _row_to_stock_item(row: sqlite3.Row) -> StockItem:
    return StockItem(
        id=row["id"],
        item_code=row["item_code"],
        name=row["name"],
        locator=row["locator"] or "",
        unit=row["unit"] or "",
        min_qty=float(row["min_qty"] or 0),
        active=bool(row["active"]),
        created_at=row["created_at"],
        total_in=float(row["total_in"] or 0),
        total_out=float(row["total_out"] or 0),
        last_date=row["last_date"],
    )


def _row_to_stock_tx(row: sqlite3.Row) -> StockTransaction:
    return StockTransaction(
        id=row["id"],
        item_id=row["item_id"],
        date=row["date"],
        type=row["type"],
        quantity=float(row["quantity"]),
        locator=row["locator"] or "",
        request_no=row["request_no"] or "",
        machine_no=row["machine_no"] or "",
        reference=row["reference"] or "",
        remarks=row["remarks"] or "",
        created_at=row["created_at"],
        item_code=row["item_code"],
        item_name=row["item_name"],
    )


def _check_stock_tx(tx: StockTransaction) -> None:
    if tx.type not in STOCK_TYPES:
        raise DatabaseError(f"Unknown stock movement type: {tx.type!r}")
    if not tx.quantity or float(tx.quantity) <= 0:
        raise DatabaseError("Quantity must be greater than zero.")


def _blank_to_none(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def _check_hours(hours: float) -> float:
    hours = float(hours or 0)
    if not 0 <= hours <= 24:
        raise DatabaseError("Overtime must be between 0 and 24 hours.")
    return hours


class Database:
    """Thin, typed wrapper around one SQLite connection."""

    def __init__(self, path: PathLike) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = self._connect()
        self._create_schema()

    # ------------------------------------------------------------------ setup
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = NORMAL")
        return conn

    def _create_schema(self) -> None:
        self.conn.executescript(_SCHEMA)
        self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION:d}")  # integer constant
        self.conn.commit()

    def close(self) -> None:
        """Close the connection (safe to call twice)."""
        try:
            self.conn.close()
        except sqlite3.Error:
            pass

    # -------------------------------------------------------------- employees
    def list_employees(self, active_only: bool = False) -> list[Employee]:
        """All employees in registration order (optionally only active ones)."""
        sql = _EMP_LIST_ACTIVE if active_only else _EMP_LIST_ALL
        return [_row_to_employee(r) for r in self.conn.execute(sql)]

    def employees_for_period(self, start: str, end: str) -> list[Employee]:
        """Active employees plus inactive ones that have attendance in the range."""
        return [_row_to_employee(r) for r in self.conn.execute(_EMP_FOR_PERIOD, (start, end))]

    def get_employee(self, employee_id: int) -> Optional[Employee]:
        row = self.conn.execute(_EMP_BY_ID, (employee_id,)).fetchone()
        return _row_to_employee(row) if row else None

    def get_employee_by_code(self, code: str) -> Optional[Employee]:
        row = self.conn.execute(_EMP_BY_CODE, (code.strip(),)).fetchone()
        return _row_to_employee(row) if row else None

    def code_exists(self, code: str, exclude_id: Optional[int] = None) -> bool:
        """True if another employee already uses ``code`` (case-insensitive)."""
        return self.conn.execute(_EMP_CODE_EXISTS, (code.strip(), exclude_id)).fetchone() is not None

    def add_employee(self, emp: Employee) -> int:
        """Insert an employee and return its new id."""
        if self.code_exists(emp.employee_code):
            raise DatabaseError(f"Employee ID '{emp.employee_code}' already exists.")
        with self.conn:
            cur = self.conn.execute(
                _EMP_INSERT,
                (
                    emp.employee_code.strip(),
                    emp.name.strip(),
                    _blank_to_none(emp.department),
                    _blank_to_none(emp.designation),
                    _blank_to_none(emp.contact),
                    emp.joining_date or None,
                    1 if emp.active else 0,
                    datetime.now().isoformat(timespec="seconds"),
                ),
            )
        emp.id = int(cur.lastrowid)
        return emp.id

    def update_employee(self, emp: Employee) -> None:
        if emp.id is None:
            raise DatabaseError("Cannot update an employee without an id.")
        if self.code_exists(emp.employee_code, exclude_id=emp.id):
            raise DatabaseError(f"Employee ID '{emp.employee_code}' already exists.")
        with self.conn:
            self.conn.execute(
                _EMP_UPDATE,
                (
                    emp.employee_code.strip(),
                    emp.name.strip(),
                    _blank_to_none(emp.department),
                    _blank_to_none(emp.designation),
                    _blank_to_none(emp.contact),
                    emp.joining_date or None,
                    1 if emp.active else 0,
                    emp.id,
                ),
            )

    def set_employee_active(self, employee_id: int, active: bool) -> None:
        with self.conn:
            self.conn.execute(_EMP_SET_ACTIVE, (1 if active else 0, employee_id))

    def attendance_count(self, employee_id: int) -> int:
        return int(self.conn.execute(_ATT_COUNT_EMP, (employee_id,)).fetchone()[0])

    def delete_employee(self, employee_id: int) -> None:
        """Delete an employee together with all of their attendance rows."""
        with self.conn:
            self.conn.execute(_ATT_DELETE_EMP, (employee_id,))
            self.conn.execute(_EMP_DELETE, (employee_id,))

    def departments(self) -> list[str]:
        return [r[0] for r in self.conn.execute(_EMP_DEPARTMENTS)]

    def designations(self) -> list[str]:
        return [r[0] for r in self.conn.execute(_EMP_DESIGNATIONS)]

    def import_employees(self, employees: Sequence[Employee]) -> tuple[int, int, dict[str, int]]:
        """Upsert employees by Employee ID.

        Returns ``(added, updated, {code.casefold(): id})``.  Existing employees
        keep their active flag and any field that is blank in the import.
        """
        added = updated = 0
        ids: dict[str, int] = {}
        now = datetime.now().isoformat(timespec="seconds")
        with self.conn:
            for emp in employees:
                row = self.conn.execute(_EMP_BY_CODE, (emp.employee_code,)).fetchone()
                if row is None:
                    cur = self.conn.execute(
                        _EMP_INSERT,
                        (
                            emp.employee_code,
                            emp.name,
                            _blank_to_none(emp.department),
                            _blank_to_none(emp.designation),
                            _blank_to_none(emp.contact),
                            emp.joining_date or None,
                            1,
                            now,
                        ),
                    )
                    emp_id = int(cur.lastrowid)
                    added += 1
                else:
                    emp_id = int(row["id"])
                    self.conn.execute(
                        _EMP_IMPORT_UPDATE,
                        (
                            emp.name,
                            _blank_to_none(emp.department),
                            _blank_to_none(emp.designation),
                            _blank_to_none(emp.contact),
                            emp.joining_date or None,
                            emp_id,
                        ),
                    )
                    updated += 1
                ids[emp.employee_code.casefold()] = emp_id
        return added, updated, ids

    def employee_id_map(self) -> dict[str, int]:
        """``{employee_code.casefold(): id}`` for every employee."""
        return {e.employee_code.casefold(): int(e.id) for e in self.list_employees() if e.id}

    # ------------------------------------------------------------- attendance
    def get_records(
        self, start: str, end: str, employee_id: Optional[int] = None
    ) -> list[AttendanceRecord]:
        """Attendance rows with ``start <= date <= end`` (ISO strings)."""
        if employee_id is None:
            cur = self.conn.execute(_ATT_RANGE, (start, end))
        else:
            cur = self.conn.execute(_ATT_RANGE_EMP, (employee_id, start, end))
        return [_row_to_record(r) for r in cur]

    def get_day(self, day: str) -> dict[int, AttendanceRecord]:
        """``{employee_id: record}`` for one ISO date."""
        return {r["employee_id"]: _row_to_record(r) for r in self.conn.execute(_ATT_DAY, (day,))}

    def set_status(self, employee_id: int, day: str, status: Optional[str]) -> None:
        """Set (or clear with ``None``) the status for one employee/day."""
        with self.conn:
            self.conn.execute(_ATT_UPSERT_STATUS, (employee_id, day, status))
            self.conn.execute(_ATT_DELETE_IF_EMPTY, (employee_id, day))

    def set_overtime(self, employee_id: int, day: str, hours: float) -> None:
        hours = _check_hours(hours)
        with self.conn:
            self.conn.execute(_ATT_UPSERT_OVERTIME, (employee_id, day, hours))
            self.conn.execute(_ATT_DELETE_IF_EMPTY, (employee_id, day))

    def set_remarks(self, employee_id: int, day: str, remarks: str) -> None:
        with self.conn:
            self.conn.execute(_ATT_UPSERT_REMARKS, (employee_id, day, _blank_to_none(remarks)))
            self.conn.execute(_ATT_DELETE_IF_EMPTY, (employee_id, day))

    def bulk_set_status(self, day: str, employee_ids: Iterable[int], status: str) -> int:
        """Set the same status for many employees on one day (keeps OT/remarks)."""
        rows = [(emp_id, day, status) for emp_id in employee_ids]
        with self.conn:
            self.conn.executemany(_ATT_UPSERT_STATUS, rows)
        return len(rows)

    def clear_day(self, day: str, employee_ids: Iterable[int]) -> int:
        """Delete status, overtime and remarks for the given employees on one day."""
        rows = [(emp_id, day) for emp_id in employee_ids]
        with self.conn:
            cur = self.conn.executemany(_ATT_DELETE_DAY_EMP, rows)
        return cur.rowcount

    def copy_statuses(self, source_day: str, target_day: str, employee_ids: Iterable[int]) -> int:
        """Copy each employee's status from ``source_day`` to ``target_day``."""
        rows = [(target_day, source_day, emp_id) for emp_id in employee_ids]
        with self.conn:
            cur = self.conn.executemany(_ATT_COPY_STATUS, rows)
        return cur.rowcount

    def import_attendance(
        self,
        statuses: Sequence[tuple[int, str, str]],
        overtime: Sequence[tuple[int, str, float]],
    ) -> None:
        """Bulk upsert ``(employee_id, date, status)`` and ``(employee_id, date, hours)``."""
        with self.conn:
            self.conn.executemany(_ATT_UPSERT_STATUS, statuses)
            self.conn.executemany(_ATT_UPSERT_OVERTIME, overtime)

    # ------------------------------------------------------------ maintenance
    def backup_to(self, destination: PathLike) -> Path:
        """Write a consistent copy of the live database to ``destination``."""
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if destination.exists():
            destination.unlink()
        dest = sqlite3.connect(str(destination))
        try:
            self.conn.backup(dest)
            dest.execute("PRAGMA journal_mode = DELETE")  # self-contained single file
        finally:
            dest.close()
        return destination

    @staticmethod
    def validate_file(path: PathLike) -> None:
        """Raise ``DatabaseError`` unless ``path`` is a healthy Attendance Manager DB."""
        path = Path(path)
        if not path.is_file():
            raise DatabaseError(f"File not found: {path}")
        try:
            src = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            try:
                result = src.execute("PRAGMA quick_check").fetchone()[0]
                tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            finally:
                src.close()
        except sqlite3.Error as exc:
            raise DatabaseError(f"Not a valid database file: {exc}") from exc
        if result != "ok":
            raise DatabaseError(f"The backup file is damaged ({result}).")
        if not {"employees", "attendance"} <= tables:
            raise DatabaseError("This file is not an Attendance Manager database.")

    def restore_from(self, source: PathLike) -> None:
        """Replace the live database contents with those of ``source``."""
        self.validate_file(source)
        src = sqlite3.connect(Path(source).as_uri() + "?mode=ro", uri=True)
        try:
            src.backup(self.conn)
        finally:
            src.close()
        self.conn.execute("PRAGMA foreign_keys = ON")
        self._create_schema()  # adds the stock tables when restoring an older backup

    # ================================================================== stock
    # ---------------------------------------------------------------- items
    def list_stock_items(self) -> list[StockItem]:
        """All stock items with their In / Out totals, sorted by item code."""
        return [_row_to_stock_item(r) for r in self.conn.execute(_STOCK_ITEM_LIST)]

    def get_stock_item(self, item_id: int) -> Optional[StockItem]:
        row = self.conn.execute(_STOCK_ITEM_BY_ID, (item_id,)).fetchone()
        return _row_to_stock_item(row) if row else None

    def get_stock_item_by_code(self, code: str) -> Optional[StockItem]:
        row = self.conn.execute(_STOCK_ITEM_BY_CODE, (code.strip(),)).fetchone()
        return _row_to_stock_item(row) if row else None

    def stock_code_exists(self, code: str, exclude_id: Optional[int] = None) -> bool:
        return self.conn.execute(_STOCK_CODE_EXISTS, (code.strip(), exclude_id)).fetchone() is not None

    def add_stock_item(
        self, item: StockItem, opening_qty: float = 0.0, opening_date: Optional[str] = None
    ) -> int:
        """Insert an item; an opening quantity is recorded as a Stock In movement."""
        if self.stock_code_exists(item.item_code):
            raise DatabaseError(f"Item code '{item.item_code}' already exists.")
        if opening_qty < 0:
            raise DatabaseError("Opening quantity cannot be negative.")
        now = datetime.now().isoformat(timespec="seconds")
        with self.conn:
            cur = self.conn.execute(
                _STOCK_ITEM_INSERT,
                (
                    item.item_code.strip(),
                    item.name.strip(),
                    _blank_to_none(item.locator),
                    _blank_to_none(item.unit),
                    float(item.min_qty or 0),
                    1 if item.active else 0,
                    now,
                ),
            )
            item_id = int(cur.lastrowid)
            if opening_qty > 0:
                self.conn.execute(
                    _STOCK_TX_INSERT,
                    (item_id, opening_date or datetime.now().date().isoformat(), "IN", float(opening_qty),
                     _blank_to_none(item.locator), None, None, "Opening stock", None, now),
                )
        item.id = item_id
        return item_id

    def update_stock_item(self, item: StockItem) -> None:
        if item.id is None:
            raise DatabaseError("Cannot update an item without an id.")
        if self.stock_code_exists(item.item_code, exclude_id=item.id):
            raise DatabaseError(f"Item code '{item.item_code}' already exists.")
        with self.conn:
            self.conn.execute(
                _STOCK_ITEM_UPDATE,
                (
                    item.item_code.strip(),
                    item.name.strip(),
                    _blank_to_none(item.locator),
                    _blank_to_none(item.unit),
                    float(item.min_qty or 0),
                    1 if item.active else 0,
                    item.id,
                ),
            )

    def stock_transaction_count(self, item_id: int) -> int:
        return int(self.conn.execute(_STOCK_TX_COUNT_ITEM, (item_id,)).fetchone()[0])

    def delete_stock_item(self, item_id: int) -> None:
        """Delete an item together with all of its stock movements."""
        with self.conn:
            self.conn.execute(_STOCK_TX_DELETE_ITEM, (item_id,))
            self.conn.execute(_STOCK_ITEM_DELETE, (item_id,))

    def stock_locators(self) -> list[str]:
        return [r[0] for r in self.conn.execute(_STOCK_LOCATORS)]

    def stock_machines(self) -> list[str]:
        return [r[0] for r in self.conn.execute(_STOCK_MACHINES)]

    def stock_units(self) -> list[str]:
        return [r[0] for r in self.conn.execute(_STOCK_UNITS)]

    # --------------------------------------------------------- transactions
    def list_stock_transactions(
        self,
        start: Optional[str] = None,
        end: Optional[str] = None,
        tx_type: Optional[str] = None,
        item_id: Optional[int] = None,
    ) -> list[StockTransaction]:
        """Movements, oldest first. Each argument left as ``None`` is not filtered on."""
        cur = self.conn.execute(_STOCK_TX_LIST, (start, end, tx_type, item_id))
        return [_row_to_stock_tx(r) for r in cur]

    def recent_stock_transactions(self, limit: int = 15) -> list[StockTransaction]:
        return [_row_to_stock_tx(r) for r in self.conn.execute(_STOCK_TX_RECENT, (limit,))]

    def get_stock_transaction(self, tx_id: int) -> Optional[StockTransaction]:
        row = self.conn.execute(_STOCK_TX_BY_ID, (tx_id,)).fetchone()
        return _row_to_stock_tx(row) if row else None

    @staticmethod
    def _stock_tx_values(tx: StockTransaction) -> tuple:
        return (
            tx.item_id,
            tx.date,
            tx.type,
            float(tx.quantity),
            _blank_to_none(tx.locator),
            _blank_to_none(tx.request_no),
            _blank_to_none(tx.machine_no),
            _blank_to_none(tx.reference),
            _blank_to_none(tx.remarks),
        )

    def add_stock_transaction(self, tx: StockTransaction) -> int:
        _check_stock_tx(tx)
        with self.conn:
            cur = self.conn.execute(
                _STOCK_TX_INSERT,
                self._stock_tx_values(tx) + (datetime.now().isoformat(timespec="seconds"),),
            )
        tx.id = int(cur.lastrowid)
        return tx.id

    def update_stock_transaction(self, tx: StockTransaction) -> None:
        if tx.id is None:
            raise DatabaseError("Cannot update a movement without an id.")
        _check_stock_tx(tx)
        with self.conn:
            self.conn.execute(_STOCK_TX_UPDATE, self._stock_tx_values(tx) + (tx.id,))

    def delete_stock_transaction(self, tx_id: int) -> None:
        with self.conn:
            self.conn.execute(_STOCK_TX_DELETE, (tx_id,))

    def import_stock(
        self,
        items: Sequence[StockItem],
        movements: Sequence[tuple[str, StockTransaction]],
    ) -> tuple[int, int, int]:
        """Create missing items and add movements, skipping exact duplicates.

        ``movements`` pairs an item code with a transaction (its ``item_id`` is
        filled in here). Returns ``(items_added, movements_added, duplicates)``.
        """
        items_added = movements_added = duplicates = 0
        ids: dict[str, int] = {}
        now = datetime.now().isoformat(timespec="seconds")
        with self.conn:
            for item in items:
                row = self.conn.execute(_STOCK_ITEM_ID_BY_CODE, (item.item_code,)).fetchone()
                if row is None:
                    cur = self.conn.execute(
                        _STOCK_ITEM_INSERT,
                        (item.item_code, item.name, _blank_to_none(item.locator),
                         _blank_to_none(item.unit), float(item.min_qty or 0), 1, now),
                    )
                    ids[item.item_code.casefold()] = int(cur.lastrowid)
                    items_added += 1
                else:
                    ids[item.item_code.casefold()] = int(row["id"])
                    if item.locator:
                        self.conn.execute(_STOCK_ITEM_FILL_LOCATOR, (item.locator, int(row["id"])))
            for code, tx in movements:
                tx.item_id = ids[code.casefold()]
                _check_stock_tx(tx)
                exists = self.conn.execute(
                    _STOCK_TX_EXISTS,
                    (tx.item_id, tx.date, tx.type, float(tx.quantity), tx.request_no or "",
                     tx.machine_no or "", tx.locator or ""),
                ).fetchone()
                if exists:
                    duplicates += 1
                    continue
                self.conn.execute(_STOCK_TX_INSERT, self._stock_tx_values(tx) + (now,))
                movements_added += 1
        return items_added, movements_added, duplicates
