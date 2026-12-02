"""Excel import (from the legacy ``Attendance_Dashboard.xlsx``) and formatted exports.

Import layout
-------------
Sheet "Employee Registration": header in row 6, data from row 7.
    B=#  C=Employee ID  D=Name  E=Department  F=Designation  G=Contact No.  H=Joining Date
Sheet "Attendance": data rows from row 6 (row N <-> registration row N+1).
    B=Employee ID, C=Name; row 4 holds "Att"/"OT" labels, hidden row 5 the real dates.
    Date columns start at K (J in older versions) - detected by scanning row 4 for "Att".
"""
from __future__ import annotations

import calendar
import warnings
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Any, Callable, Iterable, Optional, Sequence, Union

from openpyxl import Workbook, load_workbook
from openpyxl.cell.cell import MergedCell
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.datetime import from_excel
from openpyxl.worksheet.worksheet import Worksheet

from app import config
from app.database import Database
from app.models import (
    STATUS_CODES,
    STATUS_COLORS,
    STATUS_LABELS,
    AttendanceRecord,
    Employee,
    format_hours,
    normalize_employee_code,
    normalize_status,
)
from app.services.reports import (
    StatusCounts,
    day_number,
    employee_year_summary,
    month_bounds,
    month_days,
    status_text,
    summarize,
    total_of,
    year_bounds,
)

PathLike = Union[str, Path]
ProgressCallback = Callable[[int, str], None]

# ---- import layout --------------------------------------------------------- #
REG_SHEET = "Employee Registration"
ATT_SHEET = "Attendance"
REG_FIRST_ROW = 7
REG_COL_CODE, REG_COL_NAME, REG_COL_DEPT, REG_COL_DESIG, REG_COL_CONTACT, REG_COL_JOIN = 3, 4, 5, 6, 7, 8
ATT_LABEL_ROW = 4
ATT_DATE_ROW = 5
ATT_FIRST_ROW = 6
ATT_COL_CODE = 2

_DATE_FORMATS = ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%d-%b-%Y", "%d %b %Y",
                 "%d-%b-%y", "%d.%m.%Y", "%Y/%m/%d")


class WorkbookFormatError(Exception):
    """The workbook does not have the expected layout."""


@dataclass
class ImportResult:
    """Totals reported to the user after an import."""

    employees_added: int = 0
    employees_updated: int = 0
    attendance_records: int = 0
    overtime_entries: int = 0
    skipped: Counter = field(default_factory=Counter)   # reason -> count
    notes: Counter = field(default_factory=Counter)     # informational, not skipped
    first_date_column: str = ""
    date_range: tuple[str, str] = ("", "")

    @property
    def employees_total(self) -> int:
        return self.employees_added + self.employees_updated

    @property
    def skipped_total(self) -> int:
        return sum(self.skipped.values())

    def summary_text(self) -> str:
        return (
            f"Imported {self.employees_total} employees, "
            f"{self.attendance_records} attendance records, "
            f"{self.overtime_entries} overtime entries, "
            f"{self.skipped_total} skipped."
        )

    def details_text(self) -> str:
        lines = [
            f"Employees: {self.employees_added} new, {self.employees_updated} updated",
        ]
        if self.first_date_column:
            lines.append(f"Date columns start at column {self.first_date_column}")
        if self.date_range[0]:
            lines.append(f"Dates covered: {self.date_range[0]} to {self.date_range[1]}")
        if self.skipped:
            lines.append("")
            lines.append("Skipped:")
            for reason, count in self.skipped.most_common():
                lines.append(f"  - {reason}: {count}")
        if self.notes:
            lines.append("")
            lines.append("Notes:")
            for reason, count in self.notes.most_common():
                lines.append(f"  - {reason}: {count}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Value helpers
# --------------------------------------------------------------------------- #
def _is_formula(value: Any) -> bool:
    """True for formula cells as returned by ``load_workbook(data_only=False)``."""
    if isinstance(value, str):
        return value.startswith("=")
    # ArrayFormula / DataTableFormula objects and anything else exotic.
    return value is not None and not isinstance(value, (int, float, datetime, date, time, bool))


def _is_blank(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _to_date(value: Any) -> Optional[date]:
    """Interpret an Excel cell value as a date (datetime, serial number or text)."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if 1 <= value < 2958466:  # Excel's valid serial range
            converted = from_excel(value)
            if isinstance(converted, datetime):
                return converted.date()
            if isinstance(converted, date):
                return converted
        return None
    if isinstance(value, str):
        text = value.strip()
        for fmt in _DATE_FORMATS:
            try:
                return datetime.strptime(text, fmt).date()
            except ValueError:
                continue
    return None


def _text(value: Any) -> str:
    """Cell value as clean text (numbers lose a trailing ``.0``)."""
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value).strip()


def _to_hours(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, (int, float)):
        return float(value)
    return float(str(value).strip().replace(",", "."))


def _cell(ws: Worksheet, row: int, col: int) -> Any:
    return ws.cell(row=row, column=col).value


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #
def import_workbook(
    db: Database, xlsx_path: PathLike, progress: Optional[ProgressCallback] = None
) -> ImportResult:
    """Import employees and attendance from the legacy workbook (idempotent upsert).

    Two copies of the workbook are opened: one with formulas (to ignore
    formula cells in the Att/OT grid) and one with cached values (to read the
    employee IDs and hidden dates, which are often formulas).
    """
    report = progress or (lambda _pct, _msg: None)
    result = ImportResult()

    report(2, "Opening workbook…")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")  # openpyxl warns about unsupported extensions
        wb_formulas = load_workbook(str(xlsx_path), data_only=False)
        report(15, "Reading calculated values…")
        wb_values = load_workbook(str(xlsx_path), data_only=True)

    try:
        missing = [s for s in (REG_SHEET, ATT_SHEET) if s not in wb_formulas.sheetnames]
        if missing:
            raise WorkbookFormatError(
                "Sheet(s) not found: " + ", ".join(f'"{m}"' for m in missing)
                + f".\nSheets in this workbook: {', '.join(wb_formulas.sheetnames)}"
            )
        report(30, "Importing employees…")
        reg_codes = _import_employees(db, wb_values[REG_SHEET], result)
        report(40, "Importing attendance…")
        _import_attendance(
            db, wb_formulas[ATT_SHEET], wb_values[ATT_SHEET], reg_codes, result, report
        )
    finally:
        wb_formulas.close()
        wb_values.close()
    report(100, "Import finished")
    return result


def _import_employees(db: Database, ws: Worksheet, result: ImportResult) -> dict[int, str]:
    """Upsert the registration sheet. Returns ``{sheet_row: employee_code}``."""
    employees: list[Employee] = []
    codes_by_row: dict[int, str] = {}
    seen: set[str] = set()

    for row in range(REG_FIRST_ROW, ws.max_row + 1):
        code = normalize_employee_code(_cell(ws, row, REG_COL_CODE))
        name = _text(_cell(ws, row, REG_COL_NAME))
        if not code and not name:
            continue  # blank row
        if not code:
            result.skipped["employee row without Employee ID"] += 1
            continue
        if not name:
            result.skipped["employee row without Name"] += 1
            continue
        key = code.casefold()
        codes_by_row[row] = code
        if key in seen:
            result.skipped["duplicate Employee ID in registration sheet"] += 1
            continue
        seen.add(key)

        joining_raw = _cell(ws, row, REG_COL_JOIN)
        joining = _to_date(joining_raw)
        if joining is None and not _is_blank(joining_raw):
            result.notes["joining date not understood (left blank)"] += 1

        employees.append(
            Employee(
                employee_code=code,
                name=name,
                department=_text(_cell(ws, row, REG_COL_DEPT)),
                designation=_text(_cell(ws, row, REG_COL_DESIG)),
                contact=_text(_cell(ws, row, REG_COL_CONTACT)),
                joining_date=joining.isoformat() if joining else None,
            )
        )

    added, updated, _ids = db.import_employees(employees)
    result.employees_added = added
    result.employees_updated = updated
    return codes_by_row


def _find_date_columns(
    ws_formulas: Worksheet, ws_values: Worksheet, result: ImportResult
) -> list[tuple[int, Optional[int], str]]:
    """Scan row 4 for "Att" labels -> ``[(att_col, ot_col_or_None, iso_date)]``."""
    columns: list[tuple[int, Optional[int], str]] = []
    max_col = max(ws_formulas.max_column, ws_values.max_column)
    for col in range(1, max_col + 1):
        label = _text(_cell(ws_values, ATT_LABEL_ROW, col)) or _text(_cell(ws_formulas, ATT_LABEL_ROW, col))
        if label.casefold() != "att":
            continue
        day = _to_date(_cell(ws_values, ATT_DATE_ROW, col)) or _to_date(
            _cell(ws_values, ATT_DATE_ROW, col + 1)
        )
        if day is None:
            result.skipped["date column without a readable date in row 5"] += 1
            continue
        next_label = _text(_cell(ws_values, ATT_LABEL_ROW, col + 1)) or _text(
            _cell(ws_formulas, ATT_LABEL_ROW, col + 1)
        )
        ot_col = col + 1 if next_label.casefold() == "ot" else None
        columns.append((col, ot_col, day.isoformat()))
    return columns


def _import_attendance(
    db: Database,
    ws_formulas: Worksheet,
    ws_values: Worksheet,
    reg_codes: dict[int, str],
    result: ImportResult,
    report: ProgressCallback,
) -> None:
    columns = _find_date_columns(ws_formulas, ws_values, result)
    if not columns:
        if result.skipped.get("date column without a readable date in row 5"):
            raise WorkbookFormatError(
                "The dates in hidden row 5 of the Attendance sheet could not be read.\n"
                "They are probably formulas without saved results: open the workbook in "
                "Excel, save it once, then import again."
            )
        raise WorkbookFormatError('No "Att" columns were found in row 4 of the Attendance sheet.')

    result.first_date_column = get_column_letter(columns[0][0])
    all_dates = sorted(c[2] for c in columns)
    result.date_range = (all_dates[0], all_dates[-1])

    id_map = db.employee_id_map()
    statuses: list[tuple[int, str, str]] = []
    overtime: list[tuple[int, str, float]] = []
    last_row = max(ws_formulas.max_row, ws_values.max_row)
    total_rows = max(1, last_row - ATT_FIRST_ROW + 1)

    for index, row in enumerate(range(ATT_FIRST_ROW, last_row + 1)):
        if index % 10 == 0:
            report(40 + int(50 * index / total_rows), f"Reading attendance row {row} of {last_row}…")

        # Employee ID: cached value of column B, else the matching registration row.
        code = normalize_employee_code(_cell(ws_values, row, ATT_COL_CODE))
        if not code or _is_formula(code):
            code = reg_codes.get(row + 1, "")

        row_status: list[tuple[str, str]] = []
        row_ot: list[tuple[str, float]] = []
        for att_col, ot_col, iso in columns:
            raw = _cell(ws_formulas, row, att_col)
            if not _is_blank(raw):
                if _is_formula(raw):
                    result.notes["formula cells ignored"] += 1
                else:
                    try:
                        status = normalize_status(raw)
                    except ValueError:
                        result.skipped[f"invalid status '{str(raw).strip()[:12]}'"] += 1
                    else:
                        if status:
                            row_status.append((iso, status))
            if ot_col is None:
                continue
            raw_ot = _cell(ws_formulas, row, ot_col)
            if _is_blank(raw_ot):
                continue
            if _is_formula(raw_ot):
                result.notes["formula cells ignored"] += 1
                continue
            try:
                hours = _to_hours(raw_ot)
            except (TypeError, ValueError):
                result.skipped[f"invalid overtime '{str(raw_ot).strip()[:12]}'"] += 1
                continue
            if not 0 <= hours <= 24:
                result.skipped["overtime outside 0-24 hours"] += 1
            elif hours > 0:
                row_ot.append((iso, hours))

        if not row_status and not row_ot:
            continue
        if not code:
            result.skipped["attendance row without Employee ID"] += 1
            continue
        emp_id = id_map.get(code.casefold())
        if emp_id is None:
            result.skipped[f"Employee ID {code} not in registration sheet"] += 1
            continue
        statuses.extend((emp_id, iso, status) for iso, status in row_status)
        overtime.extend((emp_id, iso, hours) for iso, hours in row_ot)

    report(92, "Saving attendance…")
    db.import_attendance(statuses, overtime)
    result.attendance_records = len(statuses)
    result.overtime_entries = len(overtime)


# --------------------------------------------------------------------------- #
# Export styling helpers
# --------------------------------------------------------------------------- #
NAVY = "1F3864"
_THIN = Side(style="thin", color="BFBFBF")
BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
HEADER_FILL = PatternFill("solid", start_color=NAVY, end_color=NAVY)
HEADER_FONT = Font(bold=True, color="FFFFFF")
TITLE_FONT = Font(bold=True, size=14, color=NAVY)
SUBTITLE_FONT = Font(italic=True, size=9, color="7F7F7F")
BOLD = Font(bold=True)
CENTER = Alignment(horizontal="center", vertical="center", wrap_text=True)
LEFT = Alignment(horizontal="left", vertical="center")
TOTAL_FILL = PatternFill("solid", start_color="DDEBF7", end_color="DDEBF7")
SUNDAY_FILL = PatternFill("solid", start_color="EDEDED", end_color="EDEDED")
SUNDAY_HEADER_FILL = PatternFill("solid", start_color="808080", end_color="808080")
TODAY_HEADER_FILL = PatternFill("solid", start_color="ED7D31", end_color="ED7D31")
NOT_MARKED_FONT = Font(italic=True, color="7F7F7F")


def _fill(hex_color: str) -> PatternFill:
    color = hex_color.lstrip("#")
    return PatternFill("solid", start_color=color, end_color=color)


def _style_status(cell, code: Optional[str]) -> None:
    if code in STATUS_COLORS:
        bg, fg = STATUS_COLORS[code]
        cell.fill = _fill(bg)
        cell.font = Font(bold=True, color=fg.lstrip("#"))


def _header_row(ws: Worksheet, row: int, headers: Sequence[str], start_col: int = 1) -> None:
    for offset, text in enumerate(headers):
        cell = ws.cell(row=row, column=start_col + offset, value=text)
        cell.fill = HEADER_FILL
        cell.font = HEADER_FONT
        cell.alignment = CENTER
        cell.border = BORDER


def _title(ws: Worksheet, title: str, subtitle: str = "") -> None:
    ws["A1"] = title
    ws["A1"].font = TITLE_FONT
    ws["A2"] = subtitle or f"Generated {datetime.now():%d-%b-%Y %H:%M} by {config.APP_NAME} {config.APP_VERSION}"
    ws["A2"].font = SUBTITLE_FONT


def _autofit(ws: Worksheet, from_row: int = 1, min_width: int = 6, max_width: int = 50,
             skip: Iterable[int] = ()) -> None:
    """Approximate Excel's auto column width from the cell contents."""
    skip_set = set(skip)
    widths: dict[int, int] = {}
    for row in ws.iter_rows(min_row=from_row):
        for cell in row:
            if isinstance(cell, MergedCell) or cell.value is None or cell.column in skip_set:
                continue
            value = cell.value
            if isinstance(value, (datetime, date)):
                length = 12
            elif isinstance(value, float) and cell.number_format.endswith("%"):
                length = 7
            else:
                length = max(len(line) for line in str(value).split("\n"))
            widths[cell.column] = max(widths.get(cell.column, 0), length)
    for col, width in widths.items():
        ws.column_dimensions[get_column_letter(col)].width = min(max(width + 2, min_width), max_width)


def _pct_cell(cell, counts: StatusCounts) -> None:
    pct = counts.percentage
    if pct is None:
        cell.value = "-"
    else:
        cell.value = pct / 100.0
        cell.number_format = "0.0%"


def _legend(ws: Worksheet, row: int, col: int = 2) -> None:
    ws.cell(row=row, column=col, value="Legend:").font = BOLD
    for offset, code in enumerate(STATUS_CODES, start=1):
        cell = ws.cell(row=row, column=col + offset * 2 - 1, value=f"{code} = {STATUS_LABELS[code]}")
        _style_status(cell, code)
        cell.alignment = LEFT


def _safe_save(wb: Workbook, path: PathLike) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    wb.save(str(path))
    return path


TOTAL_HEADERS = ("Present", "Half Day", "Absent", "Leave", "Off", "Days Worked", "OT hrs", "Attendance %")


def _total_values(counts: StatusCounts) -> list[Any]:
    """Values for TOTAL_HEADERS minus the final percentage (written by ``_pct_cell``).

    Half Day is in days (2 half days = 1); Days Worked = Present + 0.5 x Half Day.
    """
    return [counts.present, day_number(counts.half_day_days), counts.absent, counts.leave,
            counts.off, day_number(counts.worked_days), round(counts.overtime, 2)]


# --------------------------------------------------------------------------- #
# Exports
# --------------------------------------------------------------------------- #
def export_month_register(db: Database, path: PathLike, year: int, month: int) -> Path:
    """Excel copy of the Monthly Register grid (Att/OT per day + totals)."""
    days = month_days(year, month)
    start, end = month_bounds(year, month)
    employees = db.employees_for_period(start, end)
    records = {(r.employee_id, r.date): r for r in db.get_records(start, end)}
    today = date.today()

    wb = Workbook()
    ws = wb.active
    ws.title = f"{calendar.month_abbr[month]} {year}"
    _title(ws, f"Monthly Attendance Register - {calendar.month_name[month]} {year}")

    h1, h2, first = 4, 5, 6
    fixed = ("#", "Employee ID", "Name", "Department")
    for col, text in enumerate(fixed, start=1):
        _header_row(ws, h1, [text], col)
        _header_row(ws, h2, [""], col)
        ws.merge_cells(start_row=h1, start_column=col, end_row=h2, end_column=col)
    day_col = len(fixed) + 1
    for i, day in enumerate(days):
        col = day_col + 2 * i
        _header_row(ws, h1, [f"{day.day}\n{day:%a}", ""], col)
        _header_row(ws, h2, ["Att", "OT"], col)
        ws.merge_cells(start_row=h1, start_column=col, end_row=h1, end_column=col + 1)
        special = TODAY_HEADER_FILL if day == today else SUNDAY_HEADER_FILL if day.weekday() == 6 else None
        if special:
            for r in (h1, h2):
                for c in (col, col + 1):
                    ws.cell(row=r, column=c).fill = special
    total_col = day_col + 2 * len(days)
    for offset, text in enumerate(TOTAL_HEADERS):
        col = total_col + offset
        _header_row(ws, h1, [text], col)
        _header_row(ws, h2, [""], col)
        ws.merge_cells(start_row=h1, start_column=col, end_row=h2, end_column=col)
    ws.row_dimensions[h1].height = 30

    for n, emp in enumerate(employees, start=1):
        row = first + n - 1
        values = (n, emp.employee_code, emp.name, emp.department)
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col, value=value)
            cell.border = BORDER
            cell.alignment = CENTER if col == 1 else LEFT
        ws.cell(row=row, column=2).number_format = "@"
        counts = StatusCounts()
        for i, day in enumerate(days):
            col = day_col + 2 * i
            rec = records.get((emp.id, day.isoformat()))
            att = ws.cell(row=row, column=col)
            ot = ws.cell(row=row, column=col + 1)
            for cell in (att, ot):
                cell.border = BORDER
                cell.alignment = CENTER
                if day.weekday() == 6:
                    cell.fill = SUNDAY_FILL
            if rec is None:
                continue
            counts.add_record(rec)
            if rec.status:
                att.value = rec.status
                _style_status(att, rec.status)
            if rec.overtime_hours:
                ot.value = rec.overtime_hours
        for offset, value in enumerate(_total_values(counts)):
            cell = ws.cell(row=row, column=total_col + offset, value=value)
        _pct_cell(ws.cell(row=row, column=total_col + len(TOTAL_HEADERS) - 1), counts)
        for offset in range(len(TOTAL_HEADERS)):
            cell = ws.cell(row=row, column=total_col + offset)
            cell.fill = TOTAL_FILL
            cell.font = BOLD
            cell.border = BORDER
            cell.alignment = CENTER

    _legend(ws, first + len(employees) + 1)
    ws.column_dimensions["A"].width = 5
    ws.column_dimensions["B"].width = 14
    ws.column_dimensions["C"].width = 26
    ws.column_dimensions["D"].width = 16
    for i in range(len(days) * 2):
        ws.column_dimensions[get_column_letter(day_col + i)].width = 5
    for offset, text in enumerate(TOTAL_HEADERS):
        ws.column_dimensions[get_column_letter(total_col + offset)].width = max(9, len(text) + 2)
    ws.freeze_panes = ws.cell(row=first, column=day_col)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    return _safe_save(wb, path)


def export_employee_report(db: Database, path: PathLike, employee: Employee, year: int, month: int) -> Path:
    """One employee: info, month summary, daily detail and a year summary sheet."""
    assert employee.id is not None
    records = db.get_records(*year_bounds(year), employee_id=employee.id)
    by_date: dict[str, AttendanceRecord] = {r.date: r for r in records}
    month_prefix = f"{year:04d}-{month:02d}-"
    counts = summarize(r for r in records if r.date.startswith(month_prefix))
    today = date.today()

    wb = Workbook()
    ws = wb.active
    ws.title = "Monthly Detail"
    _title(ws, f"Employee Attendance Report - {calendar.month_name[month]} {year}")

    info = (
        ("Name", employee.name),
        ("Employee ID", employee.employee_code),
        ("Department", employee.department),
        ("Designation", employee.designation),
        ("Contact", employee.contact),
        ("Joining Date", _display_date(employee.joining_date)),
        ("Status", "Active" if employee.active else "Inactive"),
    )
    for offset, (label, value) in enumerate(info):
        ws.cell(row=4 + offset, column=1, value=label).font = BOLD
        cell = ws.cell(row=4 + offset, column=2, value=value or "")
        cell.alignment = LEFT

    summary_row = 4 + len(info) + 1
    headers = ("Days Marked", "Present", "Half Day", "Absent", "Leave", "Off", "Days Worked",
               "Overtime (hrs)", "Attendance %")
    _header_row(ws, summary_row, headers)
    values = [counts.marked, counts.present, day_number(counts.half_day_days), counts.absent,
              counts.leave, counts.off, day_number(counts.worked_days), round(counts.overtime, 2)]
    for col, value in enumerate(values, start=1):
        cell = ws.cell(row=summary_row + 1, column=col, value=value)
    _pct_cell(ws.cell(row=summary_row + 1, column=len(headers)), counts)
    for col in range(1, len(headers) + 1):
        cell = ws.cell(row=summary_row + 1, column=col)
        cell.font = BOLD
        cell.alignment = CENTER
        cell.border = BORDER
        cell.fill = TOTAL_FILL

    detail_row = summary_row + 3
    _header_row(ws, detail_row, ("Date", "Day", "Status", "Overtime (hrs)", "Remarks"))
    for offset, day in enumerate(month_days(year, month), start=1):
        row = detail_row + offset
        rec = by_date.get(day.isoformat())
        status = rec.status if rec else None
        ws.cell(row=row, column=1, value=day).number_format = "dd-mmm-yyyy"
        ws.cell(row=row, column=2, value=f"{day:%A}")
        status_cell = ws.cell(row=row, column=3, value=status_text(status, day, today))
        if status:
            _style_status(status_cell, status)
        elif status_cell.value:
            status_cell.font = NOT_MARKED_FONT
        ws.cell(row=row, column=4, value=rec.overtime_hours if rec and rec.overtime_hours else None)
        ws.cell(row=row, column=5, value=rec.remarks if rec else None)
        for col in range(1, 6):
            cell = ws.cell(row=row, column=col)
            cell.border = BORDER
            cell.alignment = LEFT if col in (2, 5) else CENTER
            if day.weekday() == 6 and not (col == 3 and status):
                cell.fill = SUNDAY_FILL
    _autofit(ws, from_row=4)
    ws.column_dimensions["A"].width = max(ws.column_dimensions["A"].width or 0, 14)

    # ---- Year summary sheet
    ys = wb.create_sheet("Year Summary")
    _title(ys, f"Year Summary {year} - {employee.name} ({employee.employee_code})")
    _header_row(ys, 4, ("Month",) + TOTAL_HEADERS)
    months = employee_year_summary(records, year)
    highlight = _fill("FFF2CC")
    for index, mc in enumerate(months, start=1):
        row = 4 + index
        ys.cell(row=row, column=1, value=calendar.month_name[index])
        for offset, value in enumerate(_total_values(mc), start=2):
            ys.cell(row=row, column=offset, value=value)
        _pct_cell(ys.cell(row=row, column=len(TOTAL_HEADERS) + 1), mc)
        for col in range(1, len(TOTAL_HEADERS) + 2):
            cell = ys.cell(row=row, column=col)
            cell.border = BORDER
            cell.alignment = LEFT if col == 1 else CENTER
            if index == month:
                cell.fill = highlight
                cell.font = BOLD
    total = total_of(months)
    row = 4 + 13
    ys.cell(row=row, column=1, value="TOTAL")
    for offset, value in enumerate(_total_values(total), start=2):
        ys.cell(row=row, column=offset, value=value)
    _pct_cell(ys.cell(row=row, column=len(TOTAL_HEADERS) + 1), total)
    for col in range(1, len(TOTAL_HEADERS) + 2):
        cell = ys.cell(row=row, column=col)
        cell.font = BOLD
        cell.fill = TOTAL_FILL
        cell.border = BORDER
        cell.alignment = LEFT if col == 1 else CENTER
    _autofit(ys, from_row=4)
    return _safe_save(wb, path)


@dataclass
class DayRow:
    """One line of the Date View table (also used for its export)."""

    number: int
    employee_code: str
    name: str
    department: str
    status: Optional[str]
    status_text: str
    overtime: float
    remarks: str


def export_date_view(
    path: PathLike,
    day: date,
    rows: Sequence[DayRow],
    counts: StatusCounts,
    not_marked: int,
    filter_text: str = "",
) -> Path:
    """Everyone's attendance on one day (rows as currently filtered in the UI)."""
    wb = Workbook()
    ws = wb.active
    ws.title = day.strftime("%d-%b-%Y")
    _title(ws, f"Daily Attendance - {day:%A, %d %B %Y}")

    summary = (
        ("Present", counts.present), ("Half Day", counts.half_day), ("Absent", counts.absent),
        ("Leave", counts.leave), ("Off", counts.off), ("Not marked", not_marked),
    )
    _header_row(ws, 4, [label for label, _ in summary])
    for col, (_label, value) in enumerate(summary, start=1):
        cell = ws.cell(row=5, column=col, value=value)
        cell.font = BOLD
        cell.alignment = CENTER
        cell.border = BORDER
        code = {"Present": "P", "Half Day": "HD", "Absent": "A", "Leave": "L", "Off": "OFF"}.get(_label)
        if code:
            _style_status(cell, code)
    if filter_text:
        ws.cell(row=6, column=1, value=f"Filter: {filter_text}").font = SUBTITLE_FONT

    header_row = 7
    _header_row(ws, header_row, ("#", "Employee ID", "Name", "Department", "Status", "Overtime (hrs)", "Remarks"))
    for offset, item in enumerate(rows, start=1):
        row = header_row + offset
        values = (item.number, item.employee_code, item.name, item.department, item.status_text,
                  item.overtime or None, item.remarks or None)
        for col, value in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col, value=value)
            cell.border = BORDER
            cell.alignment = CENTER if col in (1, 5, 6) else LEFT
        status_cell = ws.cell(row=row, column=5)
        if item.status:
            _style_status(status_cell, item.status)
        elif item.status_text:
            status_cell.font = NOT_MARKED_FONT
    _autofit(ws, from_row=4)
    ws.freeze_panes = ws.cell(row=header_row + 1, column=1)
    return _safe_save(wb, path)


def _display_date(iso: Optional[str]) -> str:
    if not iso:
        return ""
    try:
        return date.fromisoformat(iso).strftime(config.DISPLAY_DATE_FMT)
    except ValueError:
        return iso


__all__ = [
    "DayRow",
    "ImportResult",
    "WorkbookFormatError",
    "export_date_view",
    "export_employee_report",
    "export_month_register",
    "format_hours",
    "import_workbook",
]
