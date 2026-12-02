"""Pure calculation helpers for monthly / yearly attendance figures.

Nothing here touches the database or Qt, which keeps the rules easy to test.

Attendance % = (Present + 0.5 x Half Day) / (Present + Half Day + Absent + Leave)
OFF days are excluded; "-" is shown when the divisor is 0.
"""
from __future__ import annotations

import calendar
from dataclasses import dataclass
from datetime import date
from typing import Iterable, Optional

from app.models import NOT_MARKED, STATUS_LABELS, AttendanceRecord


def attendance_percentage(present: int, half_day: int, absent: int, leave: int) -> Optional[float]:
    """Attendance percentage (0-100) or ``None`` when there are no working days."""
    divisor = present + half_day + absent + leave
    if divisor == 0:
        return None
    return (present + 0.5 * half_day) / divisor * 100.0


def format_percentage(value: Optional[float]) -> str:
    """``92.3%`` or ``-``."""
    return "-" if value is None else f"{value:.1f}%"


def format_days(value: float) -> str:
    """Day totals that may contain halves: 1.0 -> "1", 1.5 -> "1.5", 0 -> "0"."""
    value = float(value)
    return str(int(value)) if value.is_integer() else f"{value:g}"


def day_number(value: float) -> float | int:
    """Numeric day total for Excel: whole numbers as int, halves as float."""
    value = float(value)
    return int(value) if value.is_integer() else value


@dataclass
class StatusCounts:
    """Totals of each status plus overtime hours."""

    present: int = 0
    half_day: int = 0
    absent: int = 0
    leave: int = 0
    off: int = 0
    overtime: float = 0.0

    def add_status(self, status: Optional[str]) -> None:
        if status == "P":
            self.present += 1
        elif status == "HD":
            self.half_day += 1
        elif status == "A":
            self.absent += 1
        elif status == "L":
            self.leave += 1
        elif status == "OFF":
            self.off += 1

    def add_record(self, record: AttendanceRecord) -> None:
        self.add_status(record.status)
        self.overtime += float(record.overtime_hours or 0)

    def merge(self, other: "StatusCounts") -> None:
        self.present += other.present
        self.half_day += other.half_day
        self.absent += other.absent
        self.leave += other.leave
        self.off += other.off
        self.overtime += other.overtime

    @property
    def marked(self) -> int:
        """Number of days that have any status."""
        return self.present + self.half_day + self.absent + self.leave + self.off

    @property
    def percentage(self) -> Optional[float]:
        return attendance_percentage(self.present, self.half_day, self.absent, self.leave)

    @property
    def percentage_text(self) -> str:
        return format_percentage(self.percentage)

    @property
    def half_day_days(self) -> float:
        """Half days expressed in days: two half days = 1 day."""
        return self.half_day * 0.5

    @property
    def worked_days(self) -> float:
        """Days worked = Present + 0.5 x Half Day."""
        return self.present + self.half_day_days


def summarize(records: Iterable[AttendanceRecord]) -> StatusCounts:
    """Sum a collection of attendance records."""
    counts = StatusCounts()
    for record in records:
        counts.add_record(record)
    return counts


def count_statuses(statuses: Iterable[Optional[str]]) -> tuple[StatusCounts, int]:
    """Count statuses for a list of employees on one day.

    Returns ``(counts, not_marked)`` where ``None`` entries are "not marked".
    """
    counts = StatusCounts()
    not_marked = 0
    for status in statuses:
        if status:
            counts.add_status(status)
        else:
            not_marked += 1
    return counts, not_marked


def employee_year_summary(records: Iterable[AttendanceRecord], year: int) -> list[StatusCounts]:
    """Twelve ``StatusCounts`` (January..December) for one employee's records."""
    months = [StatusCounts() for _ in range(12)]
    prefix = f"{year:04d}-"
    for record in records:
        if record.date.startswith(prefix):
            months[int(record.date[5:7]) - 1].add_record(record)
    return months


def total_of(items: Iterable[StatusCounts]) -> StatusCounts:
    total = StatusCounts()
    for item in items:
        total.merge(item)
    return total


# --------------------------------------------------------------------------- #
# Stock
# --------------------------------------------------------------------------- #
@dataclass
class StockPeriod:
    """Stock figures of one item for one period (e.g. a month)."""

    opening: float = 0.0
    received: float = 0.0
    issued: float = 0.0
    movements: int = 0

    @property
    def closing(self) -> float:
        return self.opening + self.received - self.issued


def stock_year_summary(movements: Iterable, year: int) -> list[StockPeriod]:
    """Twelve ``StockPeriod`` (Jan..Dec) for one item's movements (``StockTransaction``).

    The opening balance of January includes every movement before the year.
    """
    first_day = f"{year:04d}-01-01"
    prefix = f"{year:04d}-"
    months = [StockPeriod() for _ in range(12)]
    opening = 0.0
    for tx in movements:
        signed = tx.quantity if tx.type == "IN" else -tx.quantity
        if tx.date < first_day:
            opening += signed
        elif tx.date.startswith(prefix):
            period = months[int(tx.date[5:7]) - 1]
            period.movements += 1
            if tx.type == "IN":
                period.received += tx.quantity
            else:
                period.issued += tx.quantity
    running = opening
    for period in months:
        period.opening = running
        running = period.closing
    return months


# --------------------------------------------------------------------------- #
# Calendar helpers
# --------------------------------------------------------------------------- #
def month_days(year: int, month: int) -> list[date]:
    """Every date in the given month."""
    last = calendar.monthrange(year, month)[1]
    return [date(year, month, d) for d in range(1, last + 1)]


def month_bounds(year: int, month: int) -> tuple[str, str]:
    """ISO first and last date of a month."""
    last = calendar.monthrange(year, month)[1]
    return date(year, month, 1).isoformat(), date(year, month, last).isoformat()


def year_bounds(year: int) -> tuple[str, str]:
    return date(year, 1, 1).isoformat(), date(year, 12, 31).isoformat()


def status_text(status: Optional[str], day: date, today: Optional[date] = None) -> str:
    """Full word for a status; "Not marked" for unmarked past days; "" for the future."""
    if status:
        return STATUS_LABELS.get(status, status)
    today = today or date.today()
    return NOT_MARKED if day <= today else ""
