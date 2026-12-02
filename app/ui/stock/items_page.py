"""Items & Balance: the item list with live stock levels (In − Out)."""
from __future__ import annotations

from datetime import date
from typing import Optional

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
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
from app.database import Database, DatabaseError
from app.models import STOCK_IN, STOCK_OUT, STOCK_STATUS_COLORS, StockItem, format_qty
from app.services import stock_excel
from app.ui.stock.dialogs import ItemDialog, ItemHistoryDialog, add_item_interactive, record_movement
from app.ui.widgets import Page, SortItem, make_item, run_export, setup_table, style_badge

HEADERS = ("#", "Item Code", "Item", "Locator", "Unit", "Min Qty", "Total In", "Total Out",
           "Balance", "Last Movement", "Status")
COL_NO, COL_CODE, COL_ITEM, COL_LOCATOR, COL_UNIT, COL_MIN, COL_IN, COL_OUT, COL_BAL, COL_LAST, COL_STATUS = range(11)
FILTERS = ("All items", "Low or out of stock", "Low stock", "Out of stock", "In stock", "Inactive items")


class StockItemsPage(Page):
    """Item master + current balance."""

    def __init__(self, db: Database, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._items: dict[int, StockItem] = {}
        self._visible: list[StockItem] = []
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        actions = QHBoxLayout()
        add_btn = QPushButton("＋ Add item")
        add_btn.setObjectName("Primary")
        add_btn.clicked.connect(self._add)
        self.edit_btn = QPushButton("Edit")
        self.edit_btn.clicked.connect(self._edit)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setObjectName("Danger")
        self.delete_btn.clicked.connect(self._delete)
        self.out_btn = QPushButton("Stock Out")
        self.out_btn.setToolTip("Issue the selected item")
        self.out_btn.clicked.connect(lambda: self._move(STOCK_OUT))
        self.in_btn = QPushButton("Stock In")
        self.in_btn.setToolTip("Receive the selected item")
        self.in_btn.clicked.connect(lambda: self._move(STOCK_IN))
        self.history_btn = QPushButton("History")
        self.history_btn.setToolTip("All movements of the selected item with a running balance")
        self.history_btn.clicked.connect(self._history)
        for btn in (add_btn, self.edit_btn, self.delete_btn, self.out_btn, self.in_btn, self.history_btn):
            actions.addWidget(btn)
        actions.addStretch(1)
        export_btn = QPushButton("Export stock list to Excel")
        export_btn.setObjectName("Primary")
        export_btn.clicked.connect(self._export)
        actions.addWidget(export_btn)
        root.addLayout(actions)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search item code, name or locator…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(lambda _t: self._apply_filter())
        filters.addWidget(self.search, 1)
        filters.addSpacing(12)
        filters.addWidget(QLabel("Show:"))
        self.filter_combo = QComboBox()
        self.filter_combo.addItems(FILTERS)
        self.filter_combo.currentIndexChanged.connect(lambda _i: self._apply_filter())
        filters.addWidget(self.filter_combo)
        root.addLayout(filters)

        self.table = QTableWidget()
        setup_table(self.table, HEADERS)
        self.table.setSortingEnabled(True)
        header = self.table.horizontalHeader()
        header.setSectionsClickable(True)
        header.setStretchLastSection(True)
        for col, width in ((COL_NO, 44), (COL_CODE, 190), (COL_ITEM, 300), (COL_LOCATOR, 250), (COL_UNIT, 56),
                           (COL_MIN, 66), (COL_IN, 70), (COL_OUT, 74), (COL_BAL, 74), (COL_LAST, 104)):
            self.table.setColumnWidth(col, width)
            header.setSectionResizeMode(col, QHeaderView.Interactive)
        self.table.doubleClicked.connect(lambda _i: self._history())
        self.table.itemSelectionChanged.connect(self._update_buttons)
        root.addWidget(self.table, 1)

        self.summary = QLabel()
        self.summary.setObjectName("Hint")
        root.addWidget(self.summary)

    # ---------------------------------------------------------------- data
    def refresh(self, select_id: Optional[int] = None) -> None:
        if select_id is None:
            select_id = self._selected_id()
        self._items = {int(i.id): i for i in self.db.list_stock_items() if i.id is not None}
        self._apply_filter(select_id)

    def _matches_filter(self, item: StockItem) -> bool:
        choice = self.filter_combo.currentText()
        if choice == "Inactive items":
            return not item.active
        if choice == "Low or out of stock":
            return item.status != "OK"
        if choice == "Low stock":
            return item.status == "Low"
        if choice == "Out of stock":
            return item.status == "Out of stock"
        if choice == "In stock":
            return item.balance > 0
        return True

    def _apply_filter(self, select_id: Optional[int] = None) -> None:
        if select_id is None:
            select_id = self._selected_id()
        needle = self.search.text().strip().casefold()
        rows = [
            item for item in self._items.values()
            if self._matches_filter(item)
            and (not needle or needle in f"{item.item_code} {item.name} {item.locator}".casefold())
        ]
        self._visible = rows
        self.table.setSortingEnabled(False)
        self.table.clearContents()
        self.table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            no = SortItem(str(row + 1), row + 1)
            no.setData(Qt.UserRole, item.id)
            self.table.setItem(row, COL_NO, no)
            self.table.setItem(row, COL_CODE, make_item(item.item_code))
            self.table.setItem(row, COL_ITEM, make_item(item.name))
            self.table.setItem(row, COL_LOCATOR, make_item(item.locator))
            self.table.setItem(row, COL_UNIT, make_item(item.unit, Qt.AlignCenter))
            self.table.setItem(row, COL_MIN, SortItem(format_qty(item.min_qty) if item.min_qty else "-", item.min_qty))
            self.table.setItem(row, COL_IN, SortItem(format_qty(item.total_in), item.total_in))
            self.table.setItem(row, COL_OUT, SortItem(format_qty(item.total_out), item.total_out))
            balance = SortItem(format_qty(item.balance), item.balance)
            font = balance.font()
            font.setBold(True)
            balance.setFont(font)
            if item.balance < 0:
                balance.setForeground(QColor("#C00000"))
            self.table.setItem(row, COL_BAL, balance)
            last = date.fromisoformat(item.last_date).strftime(config.DISPLAY_DATE_FMT) if item.last_date else ""
            self.table.setItem(row, COL_LAST, SortItem(last, item.last_date or ""))
            status = make_item(item.status)
            style_badge(status, *STOCK_STATUS_COLORS[item.status])
            self.table.setItem(row, COL_STATUS, status)
            if not item.active:
                for col in (COL_CODE, COL_ITEM, COL_LOCATOR):
                    self.table.item(row, col).setForeground(QColor("#8C8C8C"))
        self.table.setSortingEnabled(True)
        if select_id is not None:
            for row in range(self.table.rowCount()):
                if self.table.item(row, COL_NO).data(Qt.UserRole) == select_id:
                    self.table.selectRow(row)
                    self.table.scrollToItem(self.table.item(row, COL_NO))
                    break
        all_items = list(self._items.values())
        low = sum(1 for i in all_items if i.status == "Low")
        out = sum(1 for i in all_items if i.status == "Out of stock")
        self.summary.setText(
            f"Showing {len(rows)} of {len(all_items)} items  ·  {low} low stock  ·  {out} out of stock  ·  "
            "Balance = Total In − Total Out. Double-click an item to see its history."
        )
        self._update_buttons()

    def _selected_id(self) -> Optional[int]:
        row = self.table.currentRow()
        if row < 0 or not self.table.selectedItems():
            return None
        item = self.table.item(row, COL_NO)
        return int(item.data(Qt.UserRole)) if item and item.data(Qt.UserRole) is not None else None

    def _selected(self) -> Optional[StockItem]:
        item_id = self._selected_id()
        return self._items.get(item_id) if item_id is not None else None

    def _update_buttons(self) -> None:
        has = self._selected() is not None
        for btn in (self.edit_btn, self.delete_btn, self.out_btn, self.in_btn, self.history_btn):
            btn.setEnabled(has)

    # ------------------------------------------------------------- actions
    def _add(self) -> None:
        new_id = add_item_interactive(self.db, self)
        if new_id is not None:
            self.search.clear()
            self.filter_combo.setCurrentIndex(0)
            self.refresh(select_id=new_id)
            self.notify_saved("Saved ✓  Item added")

    def _edit(self) -> None:
        item = self._selected()
        if item is None:
            return
        dialog = ItemDialog(self.db, item, parent=self)
        if dialog.exec_() != QDialog.Accepted:
            return
        try:
            self.db.update_stock_item(dialog.result_item())
        except DatabaseError as exc:
            QMessageBox.warning(self, "Cannot save item", str(exc))
            return
        self.refresh(select_id=item.id)
        self.notify_saved("Saved ✓  Item updated")

    def _delete(self) -> None:
        item = self._selected()
        if item is None or item.id is None:
            return
        count = self.db.stock_transaction_count(item.id)
        message = f"Permanently delete {item.name} ({item.item_code})?"
        if count:
            message += (
                f"\n\n⚠ This item has {count} stock movement(s). They will be deleted too.\n\n"
                "Tip: Edit the item and untick 'Active' instead to keep its history."
            )
        answer = QMessageBox.warning(self, "Delete item", message, QMessageBox.Yes | QMessageBox.No, QMessageBox.No)
        if answer != QMessageBox.Yes:
            return
        self.db.delete_stock_item(item.id)
        self.refresh()
        self.notify_saved("Saved ✓  Item deleted")

    def _move(self, movement_type: str) -> None:
        item = self._selected()
        if item is None:
            return
        if record_movement(self.db, self, movement_type, item_id=item.id):
            self.refresh(select_id=item.id)
            self.notify_saved("Saved ✓  Stock updated")

    def _history(self) -> None:
        item = self._selected()
        if item is not None:
            ItemHistoryDialog(self.db, item, self).exec_()

    def _export(self) -> None:
        rows = list(self._visible)
        description = self.filter_combo.currentText()
        if self.search.text().strip():
            description += f', search "{self.search.text().strip()}"'
        run_export(
            self,
            "Export stock list",
            f"Stock_Balance_{date.today():%Y-%m-%d}.xlsx",
            lambda path: stock_excel.export_stock_balance(path, rows, description),
        )
