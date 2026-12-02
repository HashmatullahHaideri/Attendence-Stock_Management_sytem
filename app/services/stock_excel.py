"""Stock management: import from an Excel register and formatted exports.

Import layout
-------------
Any sheet whose header row (found automatically within the first 30 rows)
contains at least an Item / Item Code column and a Quantity column, e.g.

    S.No | Date | Locator | Itemc Code | Item | Quantity | Request No | Machine No

Optional columns: Type (In/Out, Issued/Received), Unit, Remarks.  Rows without a
Type column are imported as the movement type chosen by the user (normally
"Stock Out" for an issue register).  Items that do not exist yet are created
from the Item Code / Item / Locator columns.  Re-importing the same sheet skips
movements that are already in the database.
"""
from __future__ import annotations

import calendar
import re
import warnings
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Optional, Sequence, Union

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Font
from openpyxl.worksheet.worksheet import Worksheet

from app.database import Database
from app.models import (
    STOCK_OUT,
    STOCK_STATUS_COLORS,
    STOCK_TYPE_COLORS,
    STOCK_TYPE_LABELS,
    StockItem,
    StockTransaction,
    normalize_stock_type,
)
from app.services.excel_io import (
    BOLD,
    BORDER,
    CENTER,
    LEFT,
    TOTAL_FILL,
    WorkbookFormatError,
    _autofit,
    _fill,
    _header_row,
    _safe_save,
    _text,
    _title,
    _to_date,
)
from app.services.reports import stock_year_summary

PathLike = Union[str, Path]
ProgressCallback = Callable[[int, str], None]

HEADER_SCAN_ROWS = 30
HEADER_SCAN_COLS = 60


@dataclass
class StockImportResult:
    """Totals reported to the user after a stock import."""

    items_added: int = 0
    movements_added: int = 0
    duplicates: int = 0
    sheet: str = ""
    header_row: int = 0
    columns: dict[str, str] = field(default_factory=dict)
    skipped: Counter = field(default_factory=Counter)
    date_range: tuple[str, str] = ("", "")

    @property
    def skipped_total(self) -> int:
        return sum(self.skipped.values())

    def summary_text(self) -> str:
        return (
            f"Imported {self.movements_added} stock movements and created {self.items_added} new items. "
            f"{self.duplicates} already in the database, {self.skipped_total} skipped."
        )

    def details_text(self) -> str:
        lines = [f'Sheet "{self.sheet}", header found in row {self.header_row}']
        if self.columns:
            lines.append("Columns used: " + ", ".join(f"{k} = {v}" for k, v in self.columns.items()))
        if self.date_range[0]:
            lines.append(f"Dates covered: {self.date_range[0]} to {self.date_range[1]}")
        if self.duplicates:
            lines.append(f"Already imported (skipped as duplicates): {self.duplicates}")
        if self.skipped:
            lines.append("")
            lines.append("Skipped:")
            for reason, count in self.skipped.most_common():
                lines.append(f"  - {reason}: {count}")
        return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Import
# --------------------------------------------------------------------------- #
def sheet_names(xlsx_path: PathLike) -> list[str]:
    """Worksheet names of a workbook (read-only, fast)."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = load_workbook(str(xlsx_path), read_only=True)
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()


def _header_key(value: Any) -> str:
    return re.sub(r"[^a-z0-9]", "", str(value or "").lower())


def _field_for(key: str) -> Optional[str]:
    """Map a normalised header text to one of our fields."""
    if not key or key in ("sno", "srno", "serialno", "no", "sr"):
        return None
    if key.startswith("date"):
        return "date"
    if key.startswith("locat"):
        return "locator"
    if "code" in key:
        return "code"
    if key in ("item", "items", "itemname", "description", "itemdescription", "material", "materialname"):
        return "item"
    if key.startswith("quant") or key.startswith("qty"):
        return "quantity"
    if key.startswith("request") or key.startswith("req"):
        return "request"
    if key.startswith("machine") or key.startswith("mc"):
        return "machine"
    if key.startswith("remark") or key.startswith("note"):
        return "remarks"
    if key in ("type", "movement", "intout", "inout", "transaction"):
        return "type"
    if key in ("unit", "uom", "units"):
        return "unit"
    if key.startswith("reference") or key in ("ref", "pono", "po", "supplier", "grn"):
        return "reference"
    return None


def find_header(ws: Worksheet) -> tuple[int, dict[str, int]]:
    """Locate the header row and return ``(row, {field: column})``."""
    max_row = min(ws.max_row or 0, HEADER_SCAN_ROWS)
    max_col = min(ws.max_column or 0, HEADER_SCAN_COLS)
    for row in range(1, max_row + 1):
        found: dict[str, int] = {}
        for col in range(1, max_col + 1):
            name = _field_for(_header_key(ws.cell(row=row, column=col).value))
            if name and name not in found:
                found[name] = col
        if ("item" in found or "code" in found) and "quantity" in found:
            return row, found
    raise WorkbookFormatError(
        f'No header row with "Item" (or "Item Code") and "Quantity" columns was found in the first '
        f'{HEADER_SCAN_ROWS} rows of sheet "{ws.title}".'
    )


def _stock_date(value: Any) -> Optional[date]:
    """Like ``_to_date`` but also accepts "25-Mar" (no year -> current year)."""
    parsed = _to_date(value)
    if parsed is not None:
        return parsed
    if isinstance(value, str):
        text = value.strip()
        for fmt in ("%d-%b", "%d %b", "%d/%m"):
            try:
                day = datetime.strptime(text, fmt)
            except ValueError:
                continue
            return date(date.today().year, day.month, day.day)
    return None


def _quantity(value: Any) -> float:
    if isinstance(value, bool):
        raise ValueError
    if isinstance(value, (int, float)):
        return float(value)
    return float(str(value).strip().replace(",", ""))


def import_stock_workbook(
    db: Database,
    xlsx_path: PathLike,
    sheet: Optional[str] = None,
    default_type: str = STOCK_OUT,
    progress: Optional[ProgressCallback] = None,
) -> StockImportResult:
    """Import movements (and any new items) from one sheet of a workbook."""
    report = progress or (lambda _pct, _msg: None)
    result = StockImportResult()
    report(3, "Opening workbookâ€¦")
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        wb = load_workbook(str(xlsx_path), data_only=True)
    try:
        ws = wb[sheet] if sheet else wb.worksheets[0]
        result.sheet = ws.title
        header_row, cols = find_header(ws)
        result.header_row = header_row
        result.columns = {name: ws.cell(row=header_row, column=col).value for name, col in cols.items()}
        report(20, "Reading rowsâ€¦")

        def value(row: int, name: str) -> Any:
            col = cols.get(name)
            return ws.cell(row=row, column=col).value if col else None

        items: dict[str, StockItem] = {}
        movements: list[tuple[str, StockTransaction]] = []
        last_row = ws.max_row
        total = max(1, last_row - header_row)
        for index, row in enumerate(range(header_row + 1, last_row + 1)):
            if index % 25 == 0:
                report(20 + int(65 * index / total), f"Reading row {row} of {last_row}â€¦")
            code = _text(value(row, "code"))
            name = _text(value(row, "item"))
            raw_qty = value(row, "quantity")
            raw_date = value(row, "date")
            if not code and not name and raw_qty in (None, ""):
                continue  # blank row
            if not code:
                code = name  # sheets without a code column: the name is the identifier
            if not code:
                result.skipped["row without Item Code / Item"] += 1
                continue
            try:
                qty = _quantity(raw_qty)
            except (TypeError, ValueError):
                result.skipped["missing or invalid quantity"] += 1
                continue
            if qty <= 0:
                result.skipped["quantity is zero or negative"] += 1
                continue
            day = _stock_date(raw_date)
            if day is None:
                result.skipped["missing or invalid date"] += 1
                continue
            tx_type = default_type
            if "type" in cols:
                tx_type = normalize_stock_type(value(row, "type")) or default_type
            locator = _text(value(row, "locator"))

            key = code.casefold()
            if key not in items:
                items[key] = StockItem(
                    item_code=code,
                    name=name or code,
                    locator=locator,
                    unit=_text(value(row, "unit")) or "pcs",
                )
            elif locator and not items[key].locator:
                items[key].locator = locator
            movements.append(
                (
                    code,
                    StockTransaction(
                        item_id=0,
                        date=day.isoformat(),
                        type=tx_type,
                        quantity=qty,
                        locator=locator,
                        request_no=_text(value(row, "request")),
                        machine_no=_text(value(row, "machine")),
                        reference=_text(value(row, "reference")),
                        remarks=_text(value(row, "remarks")),
                    ),
                )
            )
    finally:
        wb.close()

    if movements:
        dates = sorted(tx.date for _code, tx in movements)
        result.date_range = (dates[0], dates[-1])
    report(90, "Savingâ€¦")
    added_items, added, duplicates = db.import_stock(list(items.values()), movements)
    result.items_added = added_items
    result.movements_added = added
    result.duplicates = duplicates
    report(100, "Import finished")
    return result


# --------------------------------------------------------------------------- #
# Exports
# --------------------------------------------------------------------------- #
REGISTER_HEADERS = (
    "S.No", "Date", "Type", "Locator", "Item Code", "Item", "Quantity",
    "Request No", "Machine No", "Reference", "Remarks",
)
BALANCE_HEADERS = (
    "#", "Item Code", "Item", "Locator", "Unit", "Min Qty", "Total In", "Total Out",
    "Balance", "Last Movement", "Status",
)


def _num(value: float) -> float | int:
    value = float(value)
    return int(value) if value.is_integer() else value


def export_stock_register(
    path: PathLike, movements: Sequence[StockTransaction], filter_text: str = ""
) -> Path:
    """The Stock Register as currently filtered on screen."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Stock Register"
    _title(ws, "Stock Register")
    if filter_text:
        ws["A3"] = f"Filter: {filter_text}"
    header = 5
    _header_row(ws, header, REGISTER_HEADERS)
    total_in = total_out = 0.0
    for number, tx in enumerate(movements, start=1):
        row = header + number
        values = (
            number, date.fromisoformat(tx.date), STOCK_TYPE_LABELS.get(tx.type, tx.type),
            tx.locator or None, tx.item_code, tx.item_name, _num(tx.quantity),
            tx.request_no or None, tx.machine_no or None, tx.reference or None, tx.remarks or None,
        )
        for col, val in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col, value=val)
            cell.border = BORDER
            cell.alignment = CENTER if col in (1, 2, 3, 7) else LEFT
        ws.cell(row=row, column=2).number_format = "dd-mmm-yyyy"
        bg, fg = STOCK_TYPE_COLORS.get(tx.type, ("FFFFFF", "000000"))
        type_cell = ws.cell(row=row, column=3)
        type_cell.fill = _fill(bg)
        type_cell.font = Font(bold=True, color=fg.lstrip("#"))
        if tx.type == "IN":
            total_in += tx.quantity
        else:
            total_out += tx.quantity
    summary = header + len(movements) + 2
    for offset, (label, val) in enumerate((("Total In", total_in), ("Total Out", total_out))):
        ws.cell(row=summary + offset, column=6, value=label).font = BOLD
        cell = ws.cell(row=summary + offset, column=7, value=_num(val))
        cell.font = BOLD
        cell.fill = TOTAL_FILL
        cell.alignment = CENTER
    _autofit(ws, from_row=header)
    ws.column_dimensions["B"].width = 13
    ws.freeze_panes = ws.cell(row=header + 1, column=1)
    ws.auto_filter.ref = f"A{header}:K{header + max(1, len(movements))}"
    return _safe_save(wb, path)


def export_item_report(db: Database, path: PathLike, item: StockItem, year: int, month: int) -> Path:
    """One item: details, month figures, month movements (running balance) and a year summary."""
    movements = db.list_stock_transactions(item_id=item.id)
    months = stock_year_summary(movements, year)
    period = months[month - 1]

    wb = Workbook()
    ws = wb.active
    ws.title = "Item Report"
    _title(ws, f"Stock Item Report - {calendar.month_name[month]} {year}")
    info = (
        ("Item Code", item.item_code), ("Item", item.name), ("Locator", item.locator),
        ("Unit", item.unit), ("Minimum stock", _num(item.min_qty)),
        ("Current balance", _num(item.balance)), ("Status", item.status),
    )
    for offset, (label, val) in enumerate(info):
        ws.cell(row=4 + offset, column=1, value=label).font = BOLD
        ws.cell(row=4 + offset, column=2, value=val).alignment = LEFT

    summary_row = 4 + len(info) + 1
    headers = ("Opening", "Received (In)", "Issued (Out)", "Closing", "Movements")
    _header_row(ws, summary_row, headers)
    for col, val in enumerate((period.opening, period.received, period.issued, period.closing,
                               period.movements), start=1):
        cell = ws.cell(row=summary_row + 1, column=col, value=_num(val))
        cell.font = BOLD
        cell.fill = TOTAL_FILL
        cell.border = BORDER
        cell.alignment = CENTER

    detail_row = summary_row + 3
    _header_row(ws, detail_row, ("Date", "Type", "Quantity", "Balance", "Locator", "Request No",
                                 "Machine No", "Reference", "Remarks"))
    prefix = f"{year:04d}-{month:02d}-"
    balance = period.opening
    row = detail_row
    for tx in movements:
        if not tx.date.startswith(prefix):
            continue
        row += 1
        balance += tx.quantity if tx.type == "IN" else -tx.quantity
        values = (date.fromisoformat(tx.date), STOCK_TYPE_LABELS[tx.type], _num(tx.quantity), _num(balance),
                  tx.locator or None, tx.request_no or None, tx.machine_no or None,
                  tx.reference or None, tx.remarks or None)
        for col, val in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col, value=val)
            cell.border = BORDER
            cell.alignment = CENTER if col <= 4 else LEFT
        ws.cell(row=row, column=1).number_format = "dd-mmm-yyyy"
        bg, fg = STOCK_TYPE_COLORS[tx.type]
        ws.cell(row=row, column=2).fill = _fill(bg)
        ws.cell(row=row, column=2).font = Font(bold=True, color=fg.lstrip("#"))
    if row == detail_row:
        ws.cell(row=row + 1, column=1, value="No movements in this month.").font = BOLD
    _autofit(ws, from_row=4)
    ws.column_dimensions["A"].width = max(ws.column_dimensions["A"].width or 0, 16)

    ys = wb.create_sheet("Year Summary")
    _title(ys, f"Year Summary {year} - {item.item_code} {item.name}")
    _header_row(ys, 4, ("Month", "Opening", "Received (In)", "Issued (Out)", "Closing", "Movements"))
    highlight = _fill("FFF2CC")
    for index, p in enumerate(months, start=1):
        r = 4 + index
        values = (calendar.month_name[index], _num(p.opening), _num(p.received), _num(p.issued),
                  _num(p.closing), p.movements)
        for col, val in enumerate(values, start=1):
            cell = ys.cell(row=r, column=col, value=val)
            cell.border = BORDER
            cell.alignment = LEFT if col == 1 else CENTER
            if index == month:
                cell.fill = highlight
                cell.font = BOLD
    total_row = 4 + 13
    totals = ("TOTAL", _num(months[0].opening), _num(sum(p.received for p in months)),
              _num(sum(p.issued for p in months)), _num(months[-1].closing), sum(p.movements for p in months))
    for col, val in enumerate(totals, start=1):
        cell = ys.cell(row=total_row, column=col, value=val)
        cell.font = BOLD
        cell.fill = TOTAL_FILL
        cell.border = BORDER
        cell.alignment = LEFT if col == 1 else CENTER
    _autofit(ys, from_row=4)
    return _safe_save(wb, path)


def export_stock_balance(path: PathLike, items: Sequence[StockItem], filter_text: str = "") -> Path:
    """Current stock of every item (as filtered on screen)."""
    wb = Workbook()
    ws = wb.active
    ws.title = "Stock Balance"
    _title(ws, f"Stock Balance as of {date.today():%d-%b-%Y}")
    if filter_text:
        ws["A3"] = f"Filter: {filter_text}"
    header = 5
    _header_row(ws, header, BALANCE_HEADERS)
    for number, item in enumerate(items, start=1):
        row = header + number
        last = date.fromisoformat(item.last_date) if item.last_date else None
        values = (
            number, item.item_code, item.name, item.locator or None, item.unit or None,
            _num(item.min_qty), _num(item.total_in), _num(item.total_out), _num(item.balance),
            last, item.status,
        )
        for col, val in enumerate(values, start=1):
            cell = ws.cell(row=row, column=col, value=val)
            cell.border = BORDER
            cell.alignment = LEFT if col in (2, 3, 4) else CENTER
        ws.cell(row=row, column=10).number_format = "dd-mmm-yyyy"
        ws.cell(row=row, column=9).font = BOLD
        bg, fg = STOCK_STATUS_COLORS[item.status]
        status = ws.cell(row=row, column=11)
        status.fill = _fill(bg)
        status.font = Font(bold=True, color=fg.lstrip("#"))
    _autofit(ws, from_row=header)
    ws.freeze_panes = ws.cell(row=header + 1, column=1)
    ws.auto_filter.ref = f"A{header}:K{header + max(1, len(items))}"
    return _safe_save(wb, path)
