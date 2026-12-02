"""Stock Register: every Stock In / Stock Out movement, like the Excel register.

Columns: S.No | Date | Type | Locator | Item Code | Item | Quantity | Request No |
Machine No | Reference | Remarks.  Add, edit, delete, filter, export, import.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Optional

from PyQt5.QtCore import QDate, Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDateEdit,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
)

from app import config
from app.database import Database
from app.models import STOCK_IN, STOCK_OUT, STOCK_TYPE_COLORS, STOCK_TYPE_LABELS, StockTransaction, format_qty
from app.services import stock_excel
from app.ui.settings_page import import_stock_excel
from app.ui.stock.dialogs import record_movement
from app.ui.widgets import Page, SortItem, make_item, run_export, setup_table, style_badge

HEADERS = ("S.No", "Date", "Type", "Locator", "Item Code", "Item", "Quantity",
           "Request No", "Machine No", "Reference", "Remarks")
COL_NO, COL_DATE, COL_TYPE, COL_LOCATOR, COL_CODE, COL_ITEM, COL_QTY = range(7)
PERIODS = ("All dates", "This month", "Last month", "Last 3 months", "This year", "Custom range")
TYPE_FILTERS = (("All movements", None), ("Stock Out (issued)", STOCK_OUT), ("Stock In (received)", STOCK_IN))


def period_bounds(period: str, custom_from: date, custom_to: date) -> tuple[Optional[str], Optional[str]]:
    """ISO start/end for a period name (``None`` = open-ended)."""
    today = date.today()
    first_this_month = today.replace(day=1)
    if period == "This month":
        next_month = (first_this_month + timedelta(days=32)).replace(day=1)
        return first_this_month.isoformat(), (next_month - timedelta(days=1)).isoformat()
    if period == "Last month":
        last_month_end = first_this_month - timedelta(days=1)
        return last_month_end.replace(day=1).isoformat(), last_month_end.isoformat()
    if period == "Last 3 months":
        month = first_this_month.month - 2
        year = first_this_month.year
        if month < 1:
            month, year = month + 12, year - 1
        return date(year, month, 1).isoformat(), None
    if period == "This year":
        return date(today.year, 1, 1).isoformat(), date(today.year, 12, 31).isoformat()
    if period == "Custom range":
        return custom_from.isoformat(), custom_to.isoformat()
    return None, None


class StockRegisterPage(Page):
    """List of stock movements with filters."""

    def __init__(self, db: Database, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._movements: list[StockTransaction] = []
        self._visible: list[StockTransaction] = []
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        actions = QHBoxLayout()
        out_btn = QPushButton("＋ Stock Out (Issue)")
        out_btn.setObjectName("Primary")
        out_btn.clicked.connect(lambda: self._add(STOCK_OUT))
        in_btn = QPushButton("＋ Stock In (Receive)")
        in_btn.setObjectName("Success")
        in_btn.clicked.connect(lambda: self._add(STOCK_IN))
        self.edit_btn = QPushButton("Edit")
        self.edit_btn.clicked.connect(self._edit)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setObjectName("Danger")
        self.delete_btn.clicked.connect(self._delete)
        for btn in (out_btn, in_btn, self.edit_btn, self.delete_btn):
            actions.addWidget(btn)
        actions.addStretch(1)
        import_btn = QPushButton("Import from Excel…")
        import_btn.clicked.connect(self._import)
        export_btn = QPushButton("Export to Excel")
        export_btn.setObjectName("Primary")
        export_btn.clicked.connect(self._export)
        actions.addWidget(import_btn)
        actions.addWidget(export_btn)
        root.addLayout(actions)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("Period:"))
        self.period_combo = QComboBox()
        self.period_combo.addItems(PERIODS)
        filters.addWidget(self.period_combo)
        today = QDate.currentDate()
        self.from_edit = QDateEdit(QDate(today.year(), today.month(), 1))
        self.to_edit = QDateEdit(today)
        for edit in (self.from_edit, self.to_edit):
            edit.setCalendarPopup(True)
            edit.setDisplayFormat(config.QT_DISPLAY_DATE_FMT)
            edit.setEnabled(False)
        filters.addWidget(self.from_edit)
        filters.addWidget(QLabel("to"))
        filters.addWidget(self.to_edit)
        filters.addSpacing(12)
        filters.addWidget(QLabel("Show:"))
        self.type_combo = QComboBox()
        for label, _code in TYPE_FILTERS:
            self.type_combo.addItem(label)
        filters.addWidget(self.type_combo)
        filters.addSpacing(12)
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search item code, item, locator, request no, machine no…")
        self.search.setClearButtonEnabled(True)
        filters.addWidget(self.search, 1)
        root.addLayout(filters)

        self.period_combo.currentIndexChanged.connect(self._on_period_changed)
        self.from_edit.dateChanged.connect(lambda _d: self._load())
        self.to_edit.dateChanged.connect(lambda _d: self._load())
        self.type_combo.currentIndexChanged.connect(lambda _i: self._load())
        self.search.textChanged.connect(lambda _t: self._apply_search())

        self.table = QTableWidget()
        setup_table(self.table, HEADERS, stretch_column=len(HEADERS) - 1)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.horizontalHeader().setSectionsClickable(True)
        widths = (52, 96, 84, 240, 190, 260, 70, 96, 110, 110)
        for col, width in enumerate(widths):
            self.table.setColumnWidth(col, width)
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.Interactive)
        self.table.doubleClicked.connect(lambda _i: self._edit())
        self.table.itemSelectionChanged.connect(self._update_buttons)
        root.addWidget(self.table, 1)

        self.summary = QLabel()
        self.summary.setObjectName("Hint")
        root.addWidget(self.summary)

    # ---------------------------------------------------------------- data
    def refresh(self) -> None:
        self._load()

    def _on_period_changed(self, _index: int) -> None:
        custom = self.period_combo.currentText() == "Custom range"
        self.from_edit.setEnabled(custom)
        self.to_edit.setEnabled(custom)
        self._load()

    def _load(self) -> None:
        start, end = period_bounds(
            self.period_combo.currentText(), self.from_edit.date().toPyDate(), self.to_edit.date().toPyDate()
        )
        _label, tx_type = TYPE_FILTERS[max(self.type_combo.currentIndex(), 0)]
        self._movements = self.db.list_stock_transactions(start, end, tx_type)
        self._apply_search()

    def _apply_search(self) -> None:
        needle = self.search.text().strip().casefold()
        if needle:
            rows = [
                tx for tx in self._movements
                if needle in " ".join((tx.item_code, tx.item_name, tx.locator, tx.request_no,
                                       tx.machine_no, tx.reference, tx.remarks)).casefold()
            ]
        else:
            rows = self._movements
        self._visible = rows
        self._fill(rows)

    def _fill(self, rows: list[StockTransaction]) -> None:
        selected = self._selected_ids()
        self.table.setSortingEnabled(False)
        self.table.setUpdatesEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        total_in = total_out = 0.0
        for row, tx in enumerate(rows):
            no_item = SortItem(str(row + 1), row + 1)
            no_item.setData(Qt.UserRole, tx.id)
            self.table.setItem(row, COL_NO, no_item)
            day = date.fromisoformat(tx.date)
            self.table.setItem(row, COL_DATE, SortItem(day.strftime(config.DISPLAY_DATE_FMT), tx.date))
            type_item = make_item(STOCK_TYPE_LABELS.get(tx.type, tx.type))
            style_badge(type_item, *STOCK_TYPE_COLORS.get(tx.type, ("#FFFFFF", "#000000")))
            self.table.setItem(row, COL_TYPE, type_item)
            self.table.setItem(row, COL_LOCATOR, make_item(tx.locator))
            self.table.setItem(row, COL_CODE, make_item(tx.item_code))
            self.table.setItem(row, COL_ITEM, make_item(tx.item_name))
            self.table.setItem(row, COL_QTY, SortItem(format_qty(tx.quantity), tx.quantity))
            for col, text in enumerate((tx.request_no, tx.machine_no, tx.reference, tx.remarks), start=7):
                self.table.setItem(row, col, make_item(text))
            if tx.type == STOCK_IN:
                total_in += tx.quantity
            else:
                total_out += tx.quantity
        self.table.setSortingEnabled(True)
        self.table.setUpdatesEnabled(True)
        for row in range(self.table.rowCount()):
            if self.table.item(row, COL_NO).data(Qt.UserRole) in selected:
                self.table.selectRow(row)
        self.summary.setText(
            f"{len(rows)} movement(s) shown  ·  Stock In: {format_qty(total_in)}  ·  "
            f"Stock Out: {format_qty(total_out)}  ·  Double-click a row to edit it."
        )
        self._update_buttons()

    def _selected_ids(self) -> list[int]:
        rows = {index.row() for index in self.table.selectionModel().selectedRows()}
        ids = []
        for row in sorted(rows):
            item = self.table.item(row, COL_NO)
            if item is not None and item.data(Qt.UserRole) is not None:
                ids.append(int(item.data(Qt.UserRole)))
        return ids

    def _update_buttons(self) -> None:
        count = len(self._selected_ids())
        self.edit_btn.setEnabled(count == 1)
        self.delete_btn.setEnabled(count >= 1)
        self.delete_btn.setText(f"Delete ({count})" if count > 1 else "Delete")

    # ------------------------------------------------------------- actions
    def _add(self, movement_type: str) -> None:
        if record_movement(self.db, self, movement_type):
            self._load()
            self.notify_saved(f"Saved ✓  {STOCK_TYPE_LABELS[movement_type]} recorded")

    def _edit(self) -> None:
        ids = self._selected_ids()
        if len(ids) != 1:
            return
        movement = self.db.get_stock_transaction(ids[0])
        if movement and record_movement(self.db, self, movement.type, movement=movement):
            self._load()
            self.notify_saved("Saved ✓  Movement updated")

    def _delete(self) -> None:
        ids = self._selected_ids()
        if not ids:
            return
        if len(ids) == 1:
            tx = self.db.get_stock_transaction(ids[0])
            what = (f"{STOCK_TYPE_LABELS[tx.type]} of {format_qty(tx.quantity)} × {tx.item_name} "
                    f"on {date.fromisoformat(tx.date):%d-%b-%Y}") if tx else "this movement"
        else:
            what = f"these {len(ids)} movements"
        answer = QMessageBox.question(
            self, "Delete movement", f"Delete {what}?\n\nThe item balances will be recalculated.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        for tx_id in ids:
            self.db.delete_stock_transaction(tx_id)
        self._load()
        self.notify_saved(f"Saved ✓  {len(ids)} movement(s) deleted")

    def _filter_text(self) -> str:
        parts = [self.period_combo.currentText()]
        if self.period_combo.currentText() == "Custom range":
            parts[-1] = (f"{self.from_edit.date().toString(config.QT_DISPLAY_DATE_FMT)} to "
                         f"{self.to_edit.date().toString(config.QT_DISPLAY_DATE_FMT)}")
        if self.type_combo.currentIndex() > 0:
            parts.append(self.type_combo.currentText())
        if self.search.text().strip():
            parts.append(f'search "{self.search.text().strip()}"')
        return ", ".join(parts)

    def _export(self) -> None:
        rows = list(self._visible)
        description = self._filter_text()
        run_export(
            self,
            "Export stock register",
            f"Stock_Register_{date.today():%Y-%m-%d}.xlsx",
            lambda path: stock_excel.export_stock_register(path, rows, description),
        )

    def _import(self) -> None:
        if import_stock_excel(self, self.db):
            self._load()
            self.notify_saved("Import complete ✓")
