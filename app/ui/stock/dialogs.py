"""Dialogs of the stock module: add/edit item, record a movement, item history."""
from __future__ import annotations

from datetime import date
from typing import Optional

from PyQt5.QtCore import QDate, Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QCompleter,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.database import Database, DatabaseError
from app.models import (
    STOCK_IN,
    STOCK_OUT,
    STOCK_TYPE_COLORS,
    STOCK_TYPE_LABELS,
    StockItem,
    StockTransaction,
    format_qty,
)
from app.ui.widgets import SortItem, make_item, setup_table, style_badge

DEFAULT_UNITS = ("pcs", "nos", "set", "box", "pack", "pair", "roll", "kg", "g", "m", "ltr", "ml")


def editable_combo(values: list[str], current: str = "", contains: bool = True) -> QComboBox:
    """Editable combo that remembers values and filters suggestions while typing."""
    combo = QComboBox()
    combo.setEditable(True)
    combo.setInsertPolicy(QComboBox.NoInsert)
    combo.addItem("")
    combo.addItems(values)
    combo.setCurrentText(current)
    completer = combo.completer()
    if completer is not None:
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        if contains:
            completer.setFilterMode(Qt.MatchContains)
    return combo


def _qdate(iso: Optional[str]) -> QDate:
    return QDate.fromString(iso, Qt.ISODate) if iso else QDate.currentDate()


class ItemDialog(QDialog):
    """Add / edit a stock item; new items may get an opening quantity."""

    def __init__(self, db: Database, item: Optional[StockItem] = None, parent: Optional[QWidget] = None,
                 code: str = "") -> None:
        super().__init__(parent)
        self.db = db
        self.item = item
        self.setWindowTitle("Edit item" if item else "Add item")
        self.setMinimumWidth(480)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        self.code_edit = QLineEdit(item.item_code if item else code)
        self.code_edit.setPlaceholderText("e.g. 71000.050363.02.000.0000")
        self.name_edit = QLineEdit(item.name if item else "")
        self.name_edit.setPlaceholderText("e.g. Dac Card")
        self.locator_combo = editable_combo(db.stock_locators(), item.locator if item else "")
        units = list(dict.fromkeys([*DEFAULT_UNITS, *db.stock_units()]))
        self.unit_combo = editable_combo(units, item.unit if item else "pcs", contains=False)
        self.min_spin = QDoubleSpinBox()
        self.min_spin.setRange(0, 10_000_000)
        self.min_spin.setDecimals(2)
        self.min_spin.setValue(item.min_qty if item else 0)
        self.min_spin.setToolTip("Items at or below this quantity are shown as Low stock. 0 = no alert.")
        self.active_check = QCheckBox("Active")
        self.active_check.setChecked(item.active if item else True)

        form.addRow("Item Code *", self.code_edit)
        form.addRow("Item Name *", self.name_edit)
        form.addRow("Locator", self.locator_combo)
        form.addRow("Unit", self.unit_combo)
        form.addRow("Minimum stock", self.min_spin)
        form.addRow("", self.active_check)

        self.opening_spin = QDoubleSpinBox()
        self.opening_date = QDateEdit(QDate.currentDate())
        if item is None:
            self.opening_spin.setRange(0, 10_000_000)
            self.opening_spin.setDecimals(2)
            self.opening_date.setCalendarPopup(True)
            self.opening_date.setDisplayFormat(config.QT_DISPLAY_DATE_FMT)
            opening = QHBoxLayout()
            opening.addWidget(self.opening_spin, 1)
            opening.addWidget(QLabel("on"))
            opening.addWidget(self.opening_date)
            form.addRow("Opening quantity", opening)
        else:
            balance = QLabel(f"<b>{format_qty(item.balance)} {item.unit}</b> in stock "
                             f"(in {format_qty(item.total_in)}, out {format_qty(item.total_out)})")
            form.addRow("Current stock", balance)

        self.error_label = QLabel()
        self.error_label.setStyleSheet("color: #C00000; font-weight: bold;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(QLabel("<small>* required</small>"))
        layout.addWidget(self.error_label)
        layout.addWidget(buttons)

    def _fail(self, message: str, widget: QWidget) -> None:
        self.error_label.setText(message)
        self.error_label.show()
        widget.setFocus()

    def accept(self) -> None:  # noqa: D401 - Qt override
        code = self.code_edit.text().strip()
        if not code:
            self._fail("Item Code is required.", self.code_edit)
            return
        if not self.name_edit.text().strip():
            self._fail("Item Name is required.", self.name_edit)
            return
        exclude = self.item.id if self.item else None
        if self.db.stock_code_exists(code, exclude_id=exclude):
            other = self.db.get_stock_item_by_code(code)
            who = f" by '{other.name}'" if other else ""
            self._fail(f"Item Code '{code}' is already used{who}.", self.code_edit)
            return
        super().accept()

    def result_item(self) -> StockItem:
        base = self.item
        return StockItem(
            id=base.id if base else None,
            item_code=self.code_edit.text().strip(),
            name=self.name_edit.text().strip(),
            locator=self.locator_combo.currentText().strip(),
            unit=self.unit_combo.currentText().strip() or "pcs",
            min_qty=self.min_spin.value(),
            active=self.active_check.isChecked(),
            created_at=base.created_at if base else None,
        )

    @property
    def opening_qty(self) -> float:
        return self.opening_spin.value() if self.item is None else 0.0

    @property
    def opening_iso(self) -> str:
        return self.opening_date.date().toString(Qt.ISODate)


def add_item_interactive(db: Database, parent: QWidget, code: str = "") -> Optional[int]:
    """Show the Add item dialog and save it. Returns the new item id."""
    dialog = ItemDialog(db, parent=parent, code=code)
    if dialog.exec_() != QDialog.Accepted:
        return None
    try:
        return db.add_stock_item(dialog.result_item(), dialog.opening_qty, dialog.opening_iso)
    except DatabaseError as exc:
        QMessageBox.warning(parent, "Cannot add item", str(exc))
        return None


class MovementDialog(QDialog):
    """Record or edit one Stock In (receive) / Stock Out (issue) movement."""

    def __init__(
        self,
        db: Database,
        movement_type: str = STOCK_OUT,
        movement: Optional[StockTransaction] = None,
        item_id: Optional[int] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self.db = db
        self.movement = movement
        self._auto_locator = ""
        self.setMinimumWidth(560)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        self.type_combo = QComboBox()
        self.type_combo.addItem("Stock Out  (issue / consume)", STOCK_OUT)
        self.type_combo.addItem("Stock In  (receive)", STOCK_IN)
        start_type = movement.type if movement else movement_type
        self.type_combo.setCurrentIndex(0 if start_type == STOCK_OUT else 1)
        self.type_combo.currentIndexChanged.connect(self._update_title)

        self.date_edit = QDateEdit(_qdate(movement.date if movement else None))
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat(config.QT_DISPLAY_DATE_FMT)

        self.item_combo = QComboBox()
        self.item_combo.setEditable(True)
        self.item_combo.setInsertPolicy(QComboBox.NoInsert)
        self.item_combo.lineEdit().setPlaceholderText("Type item code or name…")
        completer = self.item_combo.completer()
        completer.setCaseSensitivity(Qt.CaseInsensitive)
        completer.setFilterMode(Qt.MatchContains)
        completer.setCompletionMode(QCompleter.PopupCompletion)
        self.item_combo.currentIndexChanged.connect(self._on_item_changed)
        self.item_combo.editTextChanged.connect(self._on_item_changed)
        new_item_btn = QPushButton("＋ New item")
        new_item_btn.clicked.connect(self._new_item)
        item_row = QHBoxLayout()
        item_row.addWidget(self.item_combo, 1)
        item_row.addWidget(new_item_btn)
        self.item_info = QLabel()
        self.item_info.setObjectName("Hint")

        self.qty_spin = QDoubleSpinBox()
        self.qty_spin.setRange(0, 10_000_000)
        self.qty_spin.setDecimals(2)
        self.qty_spin.setValue(movement.quantity if movement else 1)
        self.locator_combo = editable_combo(db.stock_locators(), movement.locator if movement else "")
        self.request_edit = QLineEdit(movement.request_no if movement else "")
        self.machine_combo = editable_combo(db.stock_machines(), movement.machine_no if movement else "")
        self.reference_edit = QLineEdit(movement.reference if movement else "")
        self.reference_edit.setPlaceholderText("PO / GRN / supplier (optional)")
        self.remarks_edit = QLineEdit(movement.remarks if movement else "")

        form.addRow("Type", self.type_combo)
        form.addRow("Date", self.date_edit)
        form.addRow("Item *", item_row)
        form.addRow("", self.item_info)
        form.addRow("Quantity *", self.qty_spin)
        form.addRow("Locator", self.locator_combo)
        form.addRow("Request No", self.request_edit)
        form.addRow("Machine No", self.machine_combo)
        form.addRow("Reference", self.reference_edit)
        form.addRow("Remarks", self.remarks_edit)

        self.error_label = QLabel()
        self.error_label.setStyleSheet("color: #C00000; font-weight: bold;")
        self.error_label.setWordWrap(True)
        self.error_label.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.error_label)
        layout.addWidget(buttons)

        self._items: dict[int, StockItem] = {}
        self._load_items(movement.item_id if movement else item_id)
        self._update_title()

    # ---------------------------------------------------------------- items
    def _load_items(self, select_id: Optional[int] = None) -> None:
        self._items = {int(i.id): i for i in self.db.list_stock_items() if i.id is not None}
        self.item_combo.blockSignals(True)
        self.item_combo.clear()
        for item in self._items.values():
            if item.active or item.id == select_id:
                self.item_combo.addItem(item.label, item.id)
        index = self.item_combo.findData(select_id) if select_id is not None else -1
        self.item_combo.setCurrentIndex(index)
        if index < 0:
            self.item_combo.setEditText("")
        self.item_combo.blockSignals(False)
        self._on_item_changed()

    def selected_item(self) -> Optional[StockItem]:
        text = self.item_combo.currentText().strip()
        if not text:
            return None
        index = self.item_combo.findText(text, Qt.MatchFixedString)
        if index < 0:  # typed just the code
            for item in self._items.values():
                if item.item_code.casefold() == text.casefold():
                    return item
            return None
        return self._items.get(self.item_combo.itemData(index))

    def _available(self, item: StockItem) -> float:
        """Stock available for this movement (excluding the movement being edited)."""
        balance = item.balance
        old = self.movement
        if old is not None and old.item_id == item.id:
            balance += old.quantity if old.type == STOCK_OUT else -old.quantity
        return balance

    def _on_item_changed(self, *_args) -> None:
        item = self.selected_item()
        if item is None:
            self.item_info.setText("Choose an item from the list (type part of its code or name).")
            return
        self.item_info.setText(
            f"In stock: <b>{format_qty(self._available(item))} {item.unit}</b>"
            + (f"  ·  Locator: {item.locator}" if item.locator else "")
            + (f"  ·  Minimum: {format_qty(item.min_qty)}" if item.min_qty else "")
        )
        current = self.locator_combo.currentText().strip()
        if item.locator and (not current or current == self._auto_locator):
            self.locator_combo.setCurrentText(item.locator)
            self._auto_locator = item.locator

    def _new_item(self) -> None:
        typed = self.item_combo.currentText().strip()
        new_id = add_item_interactive(self.db, self, code=typed if self.selected_item() is None else "")
        if new_id is not None:
            self._load_items(new_id)

    # ------------------------------------------------------------- dialog
    @property
    def movement_type(self) -> str:
        return self.type_combo.currentData()

    def _update_title(self, *_args) -> None:
        if self.movement:
            self.setWindowTitle("Edit stock movement")
        elif self.movement_type == STOCK_OUT:
            self.setWindowTitle("Stock Out - issue item")
        else:
            self.setWindowTitle("Stock In - receive item")

    def _fail(self, message: str, widget: QWidget) -> None:
        self.error_label.setText(message)
        self.error_label.show()
        widget.setFocus()

    def accept(self) -> None:  # noqa: D401 - Qt override
        item = self.selected_item()
        if item is None:
            self._fail("Please choose an item from the list, or click '＋ New item'.", self.item_combo)
            return
        qty = self.qty_spin.value()
        if qty <= 0:
            self._fail("Quantity must be greater than zero.", self.qty_spin)
            return
        if self.movement_type == STOCK_OUT:
            available = self._available(item)
            if qty > available:
                answer = QMessageBox.question(
                    self,
                    "Not enough stock",
                    f"Only {format_qty(available)} {item.unit} of '{item.name}' is in stock.\n\n"
                    f"Issue {format_qty(qty)} anyway? The balance will become "
                    f"{format_qty(available - qty)}.",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return
        super().accept()

    def result_movement(self) -> StockTransaction:
        item = self.selected_item()
        assert item is not None and item.id is not None
        return StockTransaction(
            id=self.movement.id if self.movement else None,
            item_id=item.id,
            date=self.date_edit.date().toString(Qt.ISODate),
            type=self.movement_type,
            quantity=self.qty_spin.value(),
            locator=self.locator_combo.currentText().strip(),
            request_no=self.request_edit.text().strip(),
            machine_no=self.machine_combo.currentText().strip(),
            reference=self.reference_edit.text().strip(),
            remarks=self.remarks_edit.text().strip(),
        )


def record_movement(
    db: Database,
    parent: QWidget,
    movement_type: str = STOCK_OUT,
    item_id: Optional[int] = None,
    movement: Optional[StockTransaction] = None,
) -> bool:
    """Show the movement dialog and save it. Returns True when something was saved."""
    dialog = MovementDialog(db, movement_type, movement, item_id, parent)
    if dialog.exec_() != QDialog.Accepted:
        return False
    try:
        tx = dialog.result_movement()
        if movement is None:
            db.add_stock_transaction(tx)
        else:
            db.update_stock_transaction(tx)
    except DatabaseError as exc:
        QMessageBox.warning(parent, "Cannot save", str(exc))
        return False
    return True


class ItemHistoryDialog(QDialog):
    """All movements of one item with a running balance."""

    HEADERS = ("Date", "Type", "Quantity", "Balance", "Locator", "Request No", "Machine No", "Reference", "Remarks")

    def __init__(self, db: Database, item: StockItem, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(f"History - {item.item_code}  {item.name}")
        self.resize(980, 560)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(
            f"<b style='font-size:12pt'>{item.name}</b>  ({item.item_code})<br>"
            f"Locator: {item.locator or '-'}  ·  In: {format_qty(item.total_in)}  ·  "
            f"Out: {format_qty(item.total_out)}  ·  <b>Balance: {format_qty(item.balance)} {item.unit}</b>"
        ))
        table = QTableWidget()
        setup_table(table, self.HEADERS, stretch_column=8)
        movements = db.list_stock_transactions(item_id=item.id)
        table.setRowCount(len(movements))
        balance = 0.0
        for row, tx in enumerate(movements):
            balance += tx.quantity if tx.type == STOCK_IN else -tx.quantity
            day = date.fromisoformat(tx.date)
            table.setItem(row, 0, SortItem(day.strftime(config.DISPLAY_DATE_FMT), tx.date))
            type_item = make_item(STOCK_TYPE_LABELS[tx.type])
            style_badge(type_item, *STOCK_TYPE_COLORS[tx.type])
            table.setItem(row, 1, type_item)
            sign = "+" if tx.type == STOCK_IN else "−"
            table.setItem(row, 2, SortItem(f"{sign}{format_qty(tx.quantity)}", tx.quantity))
            bal_item = SortItem(format_qty(balance), balance)
            if balance < 0:
                bal_item.setForeground(QColor("#C00000"))
            table.setItem(row, 3, bal_item)
            for col, text in enumerate((tx.locator, tx.request_no, tx.machine_no, tx.reference, tx.remarks), 4):
                table.setItem(row, col, make_item(text))
        for col, width in ((0, 100), (1, 90), (2, 80), (3, 80), (4, 220), (5, 100), (6, 100), (7, 110)):
            table.setColumnWidth(col, width)
        if movements:
            table.scrollToBottom()
        layout.addWidget(table, 1)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
