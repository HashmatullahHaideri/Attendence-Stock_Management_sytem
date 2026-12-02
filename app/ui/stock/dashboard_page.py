"""Stock dashboard.

* With the search box empty it shows the store overview (key figures, items
  needing attention, recent movements).
* Typing in the search box works like the Attendance dashboard: a QCompleter
  with case-insensitive ``MatchStartsWith`` lists every item NAME that starts
  with the typed text (A-Z), and item codes typed from their start. Picking an
  item shows its details for the selected month and year.
"""
from __future__ import annotations

import calendar
from datetime import date
from typing import Optional

from PyQt5.QtCore import QModelIndex, Qt, QTimer
from PyQt5.QtGui import QColor, QFont, QStandardItem, QStandardItemModel
from PyQt5.QtWidgets import (
    QComboBox,
    QCompleter,
    QFormLayout,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.database import Database
from app.models import (
    STOCK_IN,
    STOCK_OUT,
    STOCK_STATUS_COLORS,
    STOCK_TYPE_COLORS,
    STOCK_TYPE_LABELS,
    StockItem,
    format_qty,
)
from app.services import stock_excel
from app.services.reports import stock_year_summary
from app.ui.stock.dialogs import add_item_interactive, record_movement
from app.ui.widgets import (
    HIGHLIGHT_BG,
    MONTH_NAMES,
    TOTAL_CELL_BG,
    MonthlyBarChart,
    Page,
    SortItem,
    StatCard,
    fill_month_combo,
    fill_year_combo,
    make_item,
    run_export,
    setup_table,
    style_badge,
)

COMPLETION_ROLE = Qt.UserRole + 1   # text the completer matches against
ITEM_ROLE = Qt.UserRole + 2         # stock item id

ATTENTION_HEADERS = ("Item", "Balance", "Min Qty", "Status")
RECENT_HEADERS = ("Date", "Type", "Item", "Quantity", "Request No", "Machine No")
MOVEMENT_HEADERS = ("Date", "Type", "Quantity", "Balance", "Request No", "Machine No", "Remarks")
YEAR_HEADERS = ("Month", "Opening", "In", "Out", "Closing", "Moves")


class StockDashboardPage(Page):
    """Store overview + single-item dashboard."""

    def __init__(self, db: Database, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._items: dict[int, StockItem] = {}
        self._current_id: Optional[int] = None
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        # --- search / filter bar (same behaviour as the Attendance dashboard)
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Item:"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Start typing an item name or item code…  (leave empty for the overview)")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(380)
        self.completer_model = QStandardItemModel(self)
        self.completer = QCompleter(self.completer_model, self)
        self.completer.setCompletionRole(COMPLETION_ROLE)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchStartsWith)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.completer.setModelSorting(QCompleter.UnsortedModel)  # model is pre-sorted A-Z
        self.completer.setMaxVisibleItems(14)
        self.search.setCompleter(self.completer)
        self.completer.activated[QModelIndex].connect(self._on_suggestion_chosen)
        self.search.returnPressed.connect(self._on_return_pressed)
        self.search.textChanged.connect(self._on_text_changed)
        bar.addWidget(self.search)
        bar.addSpacing(12)
        bar.addWidget(QLabel("Year:"))
        self.year_combo = QComboBox()
        fill_year_combo(self.year_combo)
        bar.addWidget(self.year_combo)
        bar.addWidget(QLabel("Month:"))
        self.month_combo = QComboBox()
        fill_month_combo(self.month_combo)
        self.month_combo.setMinimumWidth(120)
        bar.addWidget(self.month_combo)
        bar.addStretch(1)
        self.overview_btn = QPushButton("◀ Overview")
        self.overview_btn.setToolTip("Back to the store overview")
        self.overview_btn.clicked.connect(self.search.clear)
        self.export_btn = QPushButton("Export item report to Excel")
        self.export_btn.setObjectName("Primary")
        self.export_btn.clicked.connect(self._export)
        bar.addWidget(self.overview_btn)
        bar.addWidget(self.export_btn)
        root.addLayout(bar)
        self.year_combo.currentIndexChanged.connect(lambda _i: self._reload_item())
        self.month_combo.currentIndexChanged.connect(lambda _i: self._reload_item())

        # --- quick actions
        actions = QHBoxLayout()
        self.out_btn = QPushButton("＋ Stock Out (Issue)")
        self.out_btn.setObjectName("Primary")
        self.out_btn.clicked.connect(lambda: self._move(STOCK_OUT))
        self.in_btn = QPushButton("＋ Stock In (Receive)")
        self.in_btn.setObjectName("Success")
        self.in_btn.clicked.connect(lambda: self._move(STOCK_IN))
        item_btn = QPushButton("＋ Add item")
        item_btn.clicked.connect(self._add_item)
        for btn in (self.out_btn, self.in_btn, item_btn):
            actions.addWidget(btn)
        actions.addStretch(1)
        root.addLayout(actions)

        self.stack = QStackedWidget()
        self.stack.addWidget(self._build_overview())
        self.stack.addWidget(self._build_item_view())
        root.addWidget(self.stack, 1)

    def _build_overview(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        cards = QGridLayout()
        cards.setSpacing(8)
        spec = (
            ("items", "Total items", "#DDEBF7", "#1F3864"),
            ("in_stock", "Items in stock", *STOCK_STATUS_COLORS["OK"]),
            ("low", "Low stock", *STOCK_STATUS_COLORS["Low"]),
            ("out", "Out of stock", *STOCK_STATUS_COLORS["Out of stock"]),
            ("issued", f"Issued in {date.today():%B} (qty)", "#FCE4D6", "#833C0B"),
            ("received", f"Received in {date.today():%B} (qty)", "#E2EFDA", "#2E5E1E"),
        )
        self.cards: dict[str, StatCard] = {}
        for index, (key, title, bg, fg) in enumerate(spec):
            card = StatCard(title, bg, fg)
            self.cards[key] = card
            cards.addWidget(card, 0, index)
        layout.addLayout(cards)

        tables = QHBoxLayout()
        tables.setSpacing(12)
        attention_box = QGroupBox("Needs attention - low or out of stock")
        attention_layout = QVBoxLayout(attention_box)
        self.attention = QTableWidget()
        setup_table(self.attention, ATTENTION_HEADERS, stretch_column=0)
        for col, width in ((1, 70), (2, 70), (3, 100)):
            self.attention.setColumnWidth(col, width)
        self.attention.cellDoubleClicked.connect(lambda row, _c: self._open_from_table(self.attention, row))
        self.attention.setToolTip("Double-click an item to open its dashboard")
        attention_layout.addWidget(self.attention)
        tables.addWidget(attention_box, 1)

        recent_box = QGroupBox("Recent movements")
        recent_layout = QVBoxLayout(recent_box)
        self.recent = QTableWidget()
        setup_table(self.recent, RECENT_HEADERS, stretch_column=2)
        for col, width in ((0, 96), (1, 80), (3, 64), (4, 90), (5, 90)):
            self.recent.setColumnWidth(col, width)
        self.recent.cellDoubleClicked.connect(lambda row, _c: self._open_from_table(self.recent, row, col=2))
        self.recent.setToolTip("Double-click a movement to open its item")
        recent_layout.addWidget(self.recent)
        tables.addWidget(recent_box, 1)
        layout.addLayout(tables, 1)
        return page

    def _build_item_view(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        content.setObjectName("ScrollContent")
        scroll.setWidget(content)
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 4, 0)
        body.setSpacing(12)

        top = QHBoxLayout()
        info_box = QGroupBox("Item")
        info_form = QFormLayout(info_box)
        info_form.setLabelAlignment(Qt.AlignRight)
        info_form.setHorizontalSpacing(14)
        self.info_labels: dict[str, QLabel] = {}
        for key in ("Item Code", "Item", "Locator", "Unit", "Minimum stock", "Status"):
            value = QLabel("-")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setObjectName("InfoValue")
            value.setWordWrap(True)
            self.info_labels[key] = value
            info_form.addRow(f"{key}:", value)
        info_box.setMinimumWidth(360)
        top.addWidget(info_box)

        cards_box = QGroupBox("Selected month")
        cards = QGridLayout(cards_box)
        cards.setSpacing(8)
        spec = (
            ("opening", "Opening balance", "#DDEBF7", "#1F3864"),
            ("received", "Received (In)", *STOCK_TYPE_COLORS[STOCK_IN]),
            ("issued", "Issued (Out)", *STOCK_TYPE_COLORS[STOCK_OUT]),
            ("closing", "Closing balance", "#E4DFEC", "#5B3C88"),
            ("moves", "Movements", "#F2F2F2", "#404040"),
            ("current", "Current balance", "#FFF2CC", "#7F6000"),
        )
        self.item_cards: dict[str, StatCard] = {}
        for index, (key, title, bg, fg) in enumerate(spec):
            card = StatCard(title, bg, fg)
            self.item_cards[key] = card
            cards.addWidget(card, index // 3, index % 3)
        top.addWidget(cards_box, 1)
        body.addLayout(top)

        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        moves_box = QGroupBox("Movements in the selected month")
        moves_layout = QVBoxLayout(moves_box)
        self.moves_table = QTableWidget()
        setup_table(self.moves_table, MOVEMENT_HEADERS, stretch_column=6)
        for col, width in ((0, 92), (1, 76), (2, 60), (3, 60), (4, 76), (5, 76)):
            self.moves_table.setColumnWidth(col, width)
        self.moves_table.horizontalHeader().setMinimumSectionSize(40)
        self.moves_table.setMinimumHeight(360)
        moves_layout.addWidget(self.moves_table)
        self.moves_empty = QLabel()
        self.moves_empty.setObjectName("Hint")
        moves_layout.addWidget(self.moves_empty)
        bottom.addWidget(moves_box, 5)

        right = QVBoxLayout()
        right.setSpacing(12)
        year_box = QGroupBox("Year summary")
        year_layout = QVBoxLayout(year_box)
        self.year_table = QTableWidget()
        setup_table(self.year_table, YEAR_HEADERS, row_height=24)
        header = self.year_table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.year_table.setRowCount(13)
        self.year_table.setFixedHeight(13 * 24 + header.sizeHint().height() + 6)
        self.year_table.cellClicked.connect(self._on_year_row_clicked)
        self.year_table.setToolTip("Click a month to show it")
        year_layout.addWidget(self.year_table)
        right.addWidget(year_box)
        chart_box = QGroupBox("Received / Issued by month")
        chart_layout = QVBoxLayout(chart_box)
        self.chart = MonthlyBarChart(series=(("Received", "#5B9B45"), ("Issued", "#D9534F")))
        chart_layout.addWidget(self.chart)
        right.addWidget(chart_box, 1)
        bottom.addLayout(right, 5)
        body.addLayout(bottom, 1)
        return scroll

    # ----------------------------------------------------------- completer
    def _rebuild_completer(self) -> None:
        """Two entries per item: one matched by name (A-Z), one by item code."""
        self.completer_model.clear()
        by_name = sorted(self._items.values(), key=lambda i: i.name.casefold())
        by_code = sorted(self._items.values(), key=lambda i: i.item_code.casefold())
        for item in by_name:
            suffix = "" if item.active else "   (inactive)"
            entry = QStandardItem(f"{item.name}   ·   {item.item_code}   ·   {format_qty(item.balance)} in stock{suffix}")
            entry.setData(item.name, COMPLETION_ROLE)
            entry.setData(item.id, ITEM_ROLE)
            self.completer_model.appendRow(entry)
        for item in by_code:
            suffix = "" if item.active else "   (inactive)"
            entry = QStandardItem(f"{item.item_code}   ·   {item.name}{suffix}")
            entry.setData(item.item_code, COMPLETION_ROLE)
            entry.setData(item.id, ITEM_ROLE)
            self.completer_model.appendRow(entry)

    def _on_suggestion_chosen(self, index: QModelIndex) -> None:
        item_id = index.data(ITEM_ROLE)
        if item_id is not None:
            # QLineEdit sets its own text right after this signal; override it afterwards.
            QTimer.singleShot(0, lambda: self.select_item(int(item_id)))

    def _on_return_pressed(self) -> None:
        if self.completer.popup().isVisible():
            return
        text = self.search.text().strip().casefold()
        if not text:
            return
        items = sorted(self._items.values(), key=lambda i: i.name.casefold())
        exact = [i for i in items if text in (i.item_code.casefold(), i.name.casefold(), i.label.casefold())]
        starts = [i for i in items if i.name.casefold().startswith(text) or i.item_code.casefold().startswith(text)]
        match = (exact or starts or [None])[0]
        if match is not None and match.id is not None:
            self.select_item(match.id)

    def _on_text_changed(self, text: str) -> None:
        if not text.strip() and self._current_id is not None:
            self._current_id = None
            self._show_overview()

    def select_item(self, item_id: int) -> None:
        self._current_id = item_id
        item = self._items.get(item_id)
        if item:
            self.search.blockSignals(True)
            self.search.setText(f"{item.name}  ({item.item_code})")
            self.search.setCursorPosition(0)
            self.search.blockSignals(False)
        self._reload_item()

    def _open_from_table(self, table: QTableWidget, row: int, col: int = 0) -> None:
        cell = table.item(row, col)
        if cell is not None and cell.data(ITEM_ROLE) is not None:
            self.select_item(int(cell.data(ITEM_ROLE)))

    # ---------------------------------------------------------------- data
    def refresh(self) -> None:
        self._items = {int(i.id): i for i in self.db.list_stock_items() if i.id is not None}
        self._rebuild_completer()
        if self._current_id is not None and self._current_id in self._items:
            self._reload_item()
        else:
            self._current_id = None
            self._show_overview()

    def _show_overview(self) -> None:
        self.stack.setCurrentIndex(0)
        self.export_btn.setEnabled(False)
        self.overview_btn.setEnabled(False)
        self.year_combo.setEnabled(False)
        self.month_combo.setEnabled(False)
        items = list(self._items.values())
        active = [i for i in items if i.active]
        attention = [i for i in active if i.status != "OK"]
        attention.sort(key=lambda i: (i.status != "Out of stock", i.name.casefold()))
        today = date.today()
        this_month = self.db.list_stock_transactions(start=today.replace(day=1).isoformat(), end=today.isoformat())

        self.cards["items"].set_value(len(active))
        self.cards["in_stock"].set_value(sum(1 for i in active if i.balance > 0))
        self.cards["low"].set_value(sum(1 for i in active if i.status == "Low"))
        self.cards["out"].set_value(sum(1 for i in active if i.status == "Out of stock"))
        self.cards["issued"].set_value(format_qty(sum(t.quantity for t in this_month if t.type == STOCK_OUT)))
        self.cards["received"].set_value(format_qty(sum(t.quantity for t in this_month if t.type == STOCK_IN)))

        self.attention.setRowCount(len(attention))
        for row, item in enumerate(attention):
            name = make_item(item.name, user_data=item.id)
            name.setData(ITEM_ROLE, item.id)
            name.setToolTip(f"{item.item_code}\nLocator: {item.locator or '-'}")
            self.attention.setItem(row, 0, name)
            self.attention.setItem(row, 1, SortItem(format_qty(item.balance), item.balance))
            self.attention.setItem(row, 2, SortItem(format_qty(item.min_qty) if item.min_qty else "-", item.min_qty))
            status = make_item(item.status)
            style_badge(status, *STOCK_STATUS_COLORS[item.status])
            self.attention.setItem(row, 3, status)

        recent = self.db.recent_stock_transactions(25)
        self.recent.setRowCount(len(recent))
        for row, tx in enumerate(recent):
            day = date.fromisoformat(tx.date)
            self.recent.setItem(row, 0, make_item(day.strftime(config.DISPLAY_DATE_FMT), Qt.AlignCenter))
            type_item = make_item(STOCK_TYPE_LABELS[tx.type])
            style_badge(type_item, *STOCK_TYPE_COLORS[tx.type])
            self.recent.setItem(row, 1, type_item)
            name = make_item(tx.item_name)
            name.setData(ITEM_ROLE, tx.item_id)
            name.setToolTip(tx.item_code)
            self.recent.setItem(row, 2, name)
            self.recent.setItem(row, 3, make_item(format_qty(tx.quantity), Qt.AlignCenter))
            self.recent.setItem(row, 4, make_item(tx.request_no))
            self.recent.setItem(row, 5, make_item(tx.machine_no))

    def _selected_period(self) -> tuple[int, int]:
        return int(self.year_combo.currentText()), self.month_combo.currentIndex() + 1

    def _reload_item(self) -> None:
        item = self._items.get(self._current_id) if self._current_id is not None else None
        if item is None:
            return
        self.stack.setCurrentIndex(1)
        for widget in (self.export_btn, self.overview_btn, self.year_combo, self.month_combo):
            widget.setEnabled(True)
        year, month = self._selected_period()

        values = {
            "Item Code": item.item_code,
            "Item": item.name + ("" if item.active else "  (inactive)"),
            "Locator": item.locator or "-",
            "Unit": item.unit or "-",
            "Minimum stock": format_qty(item.min_qty) if item.min_qty else "-  (no alert)",
            "Status": item.status,
        }
        for key, text in values.items():
            self.info_labels[key].setText(text)
        bg, fg = STOCK_STATUS_COLORS[item.status]
        self.info_labels["Status"].setStyleSheet(
            f"background: {bg}; color: {fg}; border-radius: 3px; padding: 1px 8px;"
        )

        movements = self.db.list_stock_transactions(item_id=item.id)
        months = stock_year_summary(movements, year)
        period = months[month - 1]
        unit = f" {item.unit}" if item.unit else ""
        self.item_cards["opening"].set_value(format_qty(period.opening))
        self.item_cards["received"].set_value(format_qty(period.received))
        self.item_cards["issued"].set_value(format_qty(period.issued))
        self.item_cards["closing"].set_value(format_qty(period.closing))
        self.item_cards["moves"].set_value(period.movements)
        self.item_cards["current"].set_value(f"{format_qty(item.balance)}{unit}")

        self._fill_movements(movements, year, month, period.opening)
        self._fill_year(months, month)
        self.chart.set_data([(p.received, p.issued) for p in months], month)

    def _fill_movements(self, movements: list, year: int, month: int, opening: float) -> None:
        prefix = f"{year:04d}-{month:02d}-"
        rows = [tx for tx in movements if tx.date.startswith(prefix)]
        self.moves_table.setRowCount(len(rows))
        balance = opening
        for row, tx in enumerate(rows):
            balance += tx.quantity if tx.type == STOCK_IN else -tx.quantity
            day = date.fromisoformat(tx.date)
            self.moves_table.setItem(row, 0, make_item(day.strftime(config.DISPLAY_DATE_FMT), Qt.AlignCenter))
            type_item = make_item(STOCK_TYPE_LABELS[tx.type])
            style_badge(type_item, *STOCK_TYPE_COLORS[tx.type])
            self.moves_table.setItem(row, 1, type_item)
            sign = "+" if tx.type == STOCK_IN else "−"
            self.moves_table.setItem(row, 2, make_item(f"{sign}{format_qty(tx.quantity)}", Qt.AlignCenter))
            bal = make_item(format_qty(balance), Qt.AlignCenter)
            font = bal.font()
            font.setBold(True)
            bal.setFont(font)
            if balance < 0:
                bal.setForeground(QColor("#C00000"))
            self.moves_table.setItem(row, 3, bal)
            self.moves_table.setItem(row, 4, make_item(tx.request_no))
            self.moves_table.setItem(row, 5, make_item(tx.machine_no))
            self.moves_table.setItem(row, 6, make_item(tx.remarks or tx.reference))
        self.moves_empty.setText(
            "" if rows else f"No movements in {calendar.month_name[month]} {year}. "
            f"Opening and closing balance: {format_qty(opening)}."
        )
        self.moves_empty.setVisible(not rows)

    def _fill_year(self, months: list, selected_month: int) -> None:
        bold = QFont(self.year_table.font())
        bold.setBold(True)
        total_row = (
            "TOTAL", format_qty(months[0].opening), format_qty(sum(p.received for p in months)),
            format_qty(sum(p.issued for p in months)), format_qty(months[-1].closing),
            sum(p.movements for p in months),
        )
        rows = [
            (MONTH_NAMES[i], format_qty(p.opening), format_qty(p.received), format_qty(p.issued),
             format_qty(p.closing), p.movements)
            for i, p in enumerate(months)
        ] + [total_row]
        for row, values in enumerate(rows):
            for col, value in enumerate(values):
                cell = make_item(value, Qt.AlignLeft | Qt.AlignVCenter if col == 0 else Qt.AlignCenter)
                if row == 12:
                    cell.setBackground(QColor(TOTAL_CELL_BG))
                    cell.setFont(bold)
                elif row == selected_month - 1:
                    cell.setBackground(QColor(HIGHLIGHT_BG))
                    cell.setFont(bold)
                self.year_table.setItem(row, col, cell)

    def _on_year_row_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < 12:
            self.month_combo.setCurrentIndex(row)

    # ------------------------------------------------------------- actions
    def _move(self, movement_type: str) -> None:
        if record_movement(self.db, self, movement_type, item_id=self._current_id):
            self.refresh()
            self.notify_saved(f"Saved ✓  {STOCK_TYPE_LABELS[movement_type]} recorded")

    def _add_item(self) -> None:
        new_id = add_item_interactive(self.db, self)
        if new_id is not None:
            self.refresh()
            self.select_item(new_id)
            self.notify_saved("Saved ✓  Item added")

    def _export(self) -> None:
        item = self._items.get(self._current_id) if self._current_id is not None else None
        if item is None:
            return
        year, month = self._selected_period()
        safe = "".join(ch for ch in item.name if ch.isalnum() or ch in " _-").strip().replace(" ", "_")[:40]
        run_export(
            self,
            "Export item report",
            f"Item_{safe}_{year}-{month:02d}_{calendar.month_abbr[month]}.xlsx",
            lambda path: stock_excel.export_item_report(self.db, path, item, year, month),
        )
