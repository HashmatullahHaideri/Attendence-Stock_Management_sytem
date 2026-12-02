"""Plain data classes plus the attendance codes, labels and colours used everywhere."""
from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date
from typing import Any, Optional

# --------------------------------------------------------------------------- #
# Attendance codes
# --------------------------------------------------------------------------- #
STATUS_CODES: tuple[str, ...] = ("P", "A", "L", "HD", "OFF")

STATUS_LABELS: dict[str, str] = {
    "P": "Present",
    "A": "Absent",
    "L": "Leave",
    "HD": "Half Day",
    "OFF": "Off",
}

#: (background, text) colour for each status - identical to the Excel register.
STATUS_COLORS: dict[str, tuple[str, str]] = {
    "P": ("#C6EFCE", "#375623"),
    "A": ("#FFC7CE", "#C00000"),
    "L": ("#FFEB9C", "#9C5700"),
    "HD": ("#D5F0F0", "#1F6F78"),
    "OFF": ("#E4DFEC", "#5B3C88"),
}

NOT_MARKED = "Not marked"
NOT_MARKED_COLORS: tuple[str, str] = ("#F2F2F2", "#7F7F7F")

#: Single keys accepted in the grids (H = Half Day, O = Off).
KEY_SHORTCUTS: dict[str, str] = {"P": "P", "A": "A", "L": "L", "H": "HD", "O": "OFF"}

_STATUS_ALIASES: dict[str, str] = {
    **{code: code for code in STATUS_CODES},
    **{label.upper(): code for code, label in STATUS_LABELS.items()},
    "H": "HD",
    "HALFDAY": "HD",
    "HALF-DAY": "HD",
    "O": "OFF",
    "OFFDAY": "OFF",
    "OFF DAY": "OFF",
}


def normalize_status(value: Any) -> Optional[str]:
    """Convert user/Excel input to a status code.

    Returns ``None`` for blank input and raises ``ValueError`` for anything that
    is not a known code or label (case-insensitive).
    """
    if value is None:
        return None
    text = str(value).strip().upper()
    if not text:
        return None
    code = _STATUS_ALIASES.get(text)
    if code is None:
        raise ValueError(f"Unknown attendance status: {value!r}. Use P, A, L, HD or OFF.")
    return code


_TRAILING_ZEROS = re.compile(r"^(-?\d+)\.0+$")


def normalize_employee_code(value: Any) -> str:
    """Return an employee ID as clean text (``2302291.0`` -> ``"2302291"``)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value)
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else str(value)
    if isinstance(value, int):
        return str(value)
    text = str(value).strip()
    match = _TRAILING_ZEROS.match(text)
    return match.group(1) if match else text


def format_hours(hours: Optional[float]) -> str:
    """Format an hour value for display: 0 -> "", 2.0 -> "2", 2.5 -> "2.5"."""
    if not hours:
        return ""
    value = float(hours)
    return str(int(value)) if value.is_integer() else f"{value:g}"


def parse_iso(text: str) -> date:
    """Parse an ISO ``yyyy-mm-dd`` string into a ``date``."""
    return date.fromisoformat(text)


# --------------------------------------------------------------------------- #
# Data classes
# --------------------------------------------------------------------------- #
@dataclass
class Employee:
    """One row of the ``employees`` table."""

    employee_code: str
    name: str
    department: str = ""
    designation: str = ""
    contact: str = ""
    joining_date: Optional[str] = None  # ISO yyyy-mm-dd
    active: bool = True
    id: Optional[int] = None
    created_at: Optional[str] = None

    @property
    def label(self) -> str:
        """Human-friendly ``Name (ID)`` label."""
        return f"{self.name} ({self.employee_code})"


@dataclass
class AttendanceRecord:
    """One row of the ``attendance`` table (one employee on one date)."""

    employee_id: int
    date: str  # ISO yyyy-mm-dd
    status: Optional[str] = None
    overtime_hours: float = 0.0
    remarks: str = ""
    id: Optional[int] = None

    @property
    def is_empty(self) -> bool:
        """True when the record carries no information and can be deleted."""
        return self.status is None and not self.overtime_hours and not self.remarks


# --------------------------------------------------------------------------- #
# Stock management
# --------------------------------------------------------------------------- #
STOCK_IN = "IN"
STOCK_OUT = "OUT"
STOCK_TYPES: tuple[str, ...] = (STOCK_IN, STOCK_OUT)
STOCK_TYPE_LABELS: dict[str, str] = {STOCK_IN: "Stock In", STOCK_OUT: "Stock Out"}
#: (background, text) colours - green for receipts, red for issues.
STOCK_TYPE_COLORS: dict[str, tuple[str, str]] = {
    STOCK_IN: ("#C6EFCE", "#375623"),
    STOCK_OUT: ("#FFC7CE", "#C00000"),
}
STOCK_STATUS_COLORS: dict[str, tuple[str, str]] = {
    "OK": ("#C6EFCE", "#375623"),
    "Low": ("#FFEB9C", "#9C5700"),
    "Out of stock": ("#FFC7CE", "#C00000"),
}

_STOCK_TYPE_ALIASES = {
    "IN": STOCK_IN, "STOCK IN": STOCK_IN, "STOCKIN": STOCK_IN, "RECEIVE": STOCK_IN,
    "RECEIVED": STOCK_IN, "RECEIPT": STOCK_IN, "PURCHASE": STOCK_IN,
    "OUT": STOCK_OUT, "STOCK OUT": STOCK_OUT, "STOCKOUT": STOCK_OUT, "ISSUE": STOCK_OUT,
    "ISSUED": STOCK_OUT, "CONSUMED": STOCK_OUT,
}


def normalize_stock_type(value: Any) -> Optional[str]:
    """``"issued"`` -> ``"OUT"``, ``"Received"`` -> ``"IN"``; ``None`` if not recognised."""
    if value is None:
        return None
    return _STOCK_TYPE_ALIASES.get(str(value).strip().upper())


def format_qty(quantity: Optional[float]) -> str:
    """Quantity for display: 5.0 -> "5", 2.5 -> "2.5", 0 -> "0"."""
    value = float(quantity or 0)
    return str(int(value)) if value.is_integer() else f"{value:g}"


@dataclass
class StockItem:
    """One row of ``stock_items`` plus its computed totals."""

    item_code: str
    name: str
    locator: str = ""
    unit: str = "pcs"
    min_qty: float = 0.0
    active: bool = True
    id: Optional[int] = None
    created_at: Optional[str] = None
    # computed from stock_transactions (read-only)
    total_in: float = 0.0
    total_out: float = 0.0
    last_date: Optional[str] = None

    @property
    def balance(self) -> float:
        """Quantity currently in stock (received minus issued)."""
        return self.total_in - self.total_out

    @property
    def status(self) -> str:
        """``"Out of stock"``, ``"Low"`` (at or below the minimum level) or ``"OK"``."""
        if self.balance <= 0:
            return "Out of stock"
        if self.min_qty > 0 and self.balance <= self.min_qty:
            return "Low"
        return "OK"

    @property
    def label(self) -> str:
        return f"{self.item_code}  —  {self.name}"


@dataclass
class StockTransaction:
    """One stock movement: ``IN`` (received) or ``OUT`` (issued)."""

    item_id: int
    date: str  # ISO yyyy-mm-dd
    type: str  # STOCK_IN / STOCK_OUT
    quantity: float
    locator: str = ""
    request_no: str = ""
    machine_no: str = ""
    reference: str = ""  # PO / supplier / GRN for receipts
    remarks: str = ""
    id: Optional[int] = None
    created_at: Optional[str] = None
    # joined from stock_items (read-only)
    item_code: str = ""
    item_name: str = ""
