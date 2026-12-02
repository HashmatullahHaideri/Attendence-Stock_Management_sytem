"""Monthly Register: an Excel-like grid with Att / OT columns for every day.

* Employee ID and Name are in a separate "frozen" table that scrolls
  vertically with the grid but not horizontally.
* Att cells accept P / A / L / HD / OFF (typing H or O is enough); OT cells
  accept 0-24 hours.  Every edit is saved immediately and the row totals update.
"""
from __future__ import annotations

import calendar
from datetime import date
from typing import Optional

from PyQt5.QtCore import QEvent, QObject, QRegularExpression, Qt
from PyQt5.QtGui import QColor, QFont, QRegularExpressionValidator
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app.database import Database, DatabaseError
from app.models import (
    KEY_SHORTCUTS,
    STATUS_COLORS,
    AttendanceRecord,
    Employee,
    format_hours,
    normalize_status,
)
from app.services import excel_io
from app.services.reports import StatusCounts, format_days, month_bounds, month_days
from app.ui.widgets import (
    NAVY_LIGHT,
    SUNDAY_CELL_BG,
    SUNDAY_HEADER_BG,
    TODAY_CELL_BG,
    TODAY_HEADER_BG,
    TOTAL_CELL_BG,
    GroupedHeader,
    Page,
    fill_month_combo,
    fill_year_combo,
    legend_widget,
    make_item,
    run_export,
)

TOTAL_LABELS = ("Present", "Half Day", "Absent", "Leave", "Off", "Days Worked", "OT hrs", "Att %")
FROZEN_HEADERS = ("#", "Employee ID", "Name")
FROZEN_WIDTHS = (38, 96, 190)
ATT_WIDTH, OT_WIDTH, TOTAL_WIDTH = 40, 36, 64
ROW_HEIGHT = 26
HEADER_HEIGHT = 58


class _RegisterDelegate(QStyledItemDelegate):
    """Validating editors: a short text box for Att, a spin box for OT."""

    def __init__(self, page: "MonthlyRegisterPage") -> None:
        super().__init__(page.table)
        self._page = page

    def createEditor(self, parent, option, index):  # noqa: N802
        kind = self._page.column_kind(index.column())
        if kind == "att":
            editor = QLineEdit(parent)
            pattern = QRegularExpression("^(P|A|L|H|HD|O|OF|OFF)?$", QRegularExpression.CaseInsensitiveOption)
            editor.setValidator(QRegularExpressionValidator(pattern, editor))
            editor.setAlignment(Qt.AlignCenter)
            editor.setMaxLength(3)
            editor.textEdited.connect(lambda text, e=editor: e.setText(text.upper()))
            return editor
        if kind == "ot":
            spin = QDoubleSpinBox(parent)
            spin.setRange(0, 24)
            spin.setSingleStep(0.5)
            spin.setDecimals(1)
            spin.setButtonSymbols(QDoubleSpinBox.NoButtons)
            spin.setAlignment(Qt.AlignCenter)
            return spin
        return None

    def setEditorData(self, editor, index) -> None:  # noqa: N802
        text = str(index.data() or "")
        if isinstance(editor, QLineEdit):
            editor.setText(text)
            editor.selectAll()
        elif isinstance(editor, QDoubleSpinBox):
            try:
                editor.setValue(float(text) if text else 0.0)
            except ValueError:
                editor.setValue(0.0)
            editor.selectAll()

    def setModelData(self, editor, model, index) -> None:  # noqa: N802
        if isinstance(editor, QLineEdit):
            try:
                code = normalize_status(editor.text())
            except ValueError:
                return
            model.setData(index, code or "", Qt.EditRole)
        elif isinstance(editor, QDoubleSpinBox):
            editor.interpretText()
            model.setData(index, format_hours(editor.value()), Qt.EditRole)


class MonthlyRegisterPage(Page):
    """Calendar grid for one month, editable in place."""

    def __init__(self, db: Database, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._employees: list[Employee] = []
        self._days: list[date] = []
        self._records: dict[tuple[int, str], AttendanceRecord] = {}
        self._loading = False
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Year:"))
        self.year_combo = QComboBox()
        fill_year_combo(self.year_combo)
        bar.addWidget(self.year_combo)
        bar.addSpacing(8)
        bar.addWidget(QLabel("Month:"))
        prev_btn = QPushButton("◀")
        prev_btn.setToolTip("Previous month")
        prev_btn.setFixedWidth(34)
        prev_btn.clicked.connect(lambda: self._shift_month(-1))
        self.month_combo = QComboBox()
        fill_month_combo(self.month_combo)
        self.month_combo.setMinimumWidth(120)
        next_btn = QPushButton("▶")
        next_btn.setToolTip("Next month")
        next_btn.setFixedWidth(34)
        next_btn.clicked.connect(lambda: self._shift_month(1))
        bar.addWidget(prev_btn)
        bar.addWidget(self.month_combo)
        bar.addWidget(next_btn)
        bar.addStretch(1)
        export_btn = QPushButton("Export this month to Excel")
        export_btn.setObjectName("Primary")
        export_btn.clicked.connect(self._export)
        bar.addWidget(export_btn)
        root.addLayout(bar)

        info = QHBoxLayout()
        info.addWidget(legend_widget(), 1)
        hint = QLabel("Type P/A/L/H/O in an Att cell, hours in an OT cell. Del clears. Saved instantly.")
        hint.setObjectName("Hint")
        info.addWidget(hint)
        root.addLayout(info)

        self.year_combo.currentIndexChanged.connect(lambda _i: self._load())
        self.month_combo.currentIndexChanged.connect(lambda _i: self._load())

        # Frozen (ID/Name) table + scrolling grid side by side
        grid = QHBoxLayout()
        grid.setSpacing(0)
        self.frozen = QTableWidget()
        self.frozen.setHorizontalHeader(GroupedHeader(self.frozen, HEADER_HEIGHT))
        self.frozen.setColumnCount(len(FROZEN_HEADERS))
        self.frozen.setHorizontalHeaderLabels(list(FROZEN_HEADERS))
        for col, width in enumerate(FROZEN_WIDTHS):
            self.frozen.setColumnWidth(col, width)
        self.frozen.setFixedWidth(sum(FROZEN_WIDTHS) + 2)
        self.frozen.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.frozen.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)  # keeps heights equal
        self.frozen.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.frozen.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.frozen.setSelectionMode(QAbstractItemView.SingleSelection)
        self.frozen.setFocusPolicy(Qt.NoFocus)
        self.frozen.setObjectName("FrozenTable")

        self.table = QTableWidget()
        self.header = GroupedHeader(self.table, HEADER_HEIGHT)
        self.table.setHorizontalHeader(self.header)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOn)
        self.table.setSelectionBehavior(QAbstractItemView.SelectItems)
        self.table.setSelectionMode(QAbstractItemView.ExtendedSelection)
        self.table.setEditTriggers(
            QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed | QAbstractItemView.AnyKeyPressed
        )
        self.table.setItemDelegate(_RegisterDelegate(self))
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.installEventFilter(self)

        for tbl in (self.frozen, self.table):
            tbl.verticalHeader().setVisible(False)
            tbl.verticalHeader().setDefaultSectionSize(ROW_HEIGHT)
            tbl.verticalHeader().setMinimumSectionSize(ROW_HEIGHT)
            tbl.setWordWrap(False)
            tbl.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        self.table.verticalScrollBar().valueChanged.connect(self.frozen.verticalScrollBar().setValue)
        self.frozen.verticalScrollBar().valueChanged.connect(self.table.verticalScrollBar().setValue)
        self.table.currentCellChanged.connect(self._sync_frozen_selection)
        self.frozen.cellClicked.connect(self._on_frozen_clicked)

        grid.addWidget(self.frozen)
        grid.addWidget(self.table, 1)
        root.addLayout(grid, 1)

    # ---------------------------------------------------------------- helpers
    def column_kind(self, col: int) -> str:
        """``"att"``, ``"ot"`` or ``"total"`` for a grid column."""
        if col < 2 * len(self._days):
            return "att" if col % 2 == 0 else "ot"
        return "total"

    def _year_month(self) -> tuple[int, int]:
        return int(self.year_combo.currentText()), self.month_combo.currentIndex() + 1

    def _shift_month(self, delta: int) -> None:
        year, month = self._year_month()
        month += delta
        if month < 1:
            month, year = 12, year - 1
        elif month > 12:
            month, year = 1, year + 1
        fill_year_combo(self.year_combo, year)
        self.month_combo.blockSignals(True)
        self.month_combo.setCurrentIndex(month - 1)
        self.month_combo.blockSignals(False)
        self._load()

    @staticmethod
    def _day_background(day: date) -> Optional[str]:
        if day == date.today():
            return TODAY_CELL_BG
        if day.weekday() == 6:
            return SUNDAY_CELL_BG
        return None

    def _style_att(self, item: QTableWidgetItem, day: date, code: Optional[str]) -> None:
        font = item.font()
        if code in STATUS_COLORS:
            bg, fg = STATUS_COLORS[code]
            item.setBackground(QColor(bg))
            item.setForeground(QColor(fg))
            font.setBold(True)
        else:
            day_bg = self._day_background(day)
            if day_bg:
                item.setBackground(QColor(day_bg))
            else:
                item.setData(Qt.BackgroundRole, None)
            item.setData(Qt.ForegroundRole, None)
            font.setBold(False)
        item.setFont(font)
        item.setTextAlignment(int(Qt.AlignCenter))

    def _style_ot(self, item: QTableWidgetItem, day: date) -> None:
        day_bg = self._day_background(day)
        if day_bg:
            item.setBackground(QColor(day_bg))
        item.setForeground(QColor("#833C0B"))
        item.setTextAlignment(int(Qt.AlignCenter))

    # ------------------------------------------------------------------- data
    def refresh(self) -> None:
        self._load()

    def _load(self) -> None:
        year, month = self._year_month()
        self._days = month_days(year, month)
        start, end = month_bounds(year, month)
        self._employees = self.db.employees_for_period(start, end)
        self._records = {(r.employee_id, r.date): r for r in self.db.get_records(start, end)}

        self._loading = True
        self.table.setUpdatesEnabled(False)
        try:
            self._setup_columns()
            self._fill_rows()
        finally:
            self.table.setUpdatesEnabled(True)
            self._loading = False
        self._scroll_to_today()

    def _setup_columns(self) -> None:
        n_days = len(self._days)
        self.table.clear()
        self.table.setColumnCount(2 * n_days + len(TOTAL_LABELS))
        self.table.setHorizontalHeaderLabels(["Att", "OT"] * n_days + list(TOTAL_LABELS))
        today = date.today()
        groups: dict[int, tuple[int, int, str]] = {}
        colors: dict[int, tuple[str, str]] = {}
        for i, day in enumerate(self._days):
            att, ot = 2 * i, 2 * i + 1
            groups[att] = groups[ot] = (att, ot, f"{day.day}\n{day:%a}")
            if day == today:
                colors[att] = colors[ot] = (TODAY_HEADER_BG, "#FFFFFF")
            elif day.weekday() == 6:
                colors[att] = colors[ot] = (SUNDAY_HEADER_BG, "#FFFFFF")
            self.table.setColumnWidth(att, ATT_WIDTH)
            self.table.setColumnWidth(ot, OT_WIDTH)
        for k in range(len(TOTAL_LABELS)):
            col = 2 * n_days + k
            colors[col] = (NAVY_LIGHT, "#FFFFFF")
            self.table.setColumnWidth(col, TOTAL_WIDTH)
        self.header.set_groups(groups)
        self.header.set_section_colors(colors)

    def _fill_rows(self) -> None:
        count = len(self._employees)
        self.table.setRowCount(count)
        self.frozen.clearContents()
        self.frozen.setRowCount(count)
        for row, emp in enumerate(self._employees):
            cells = (
                make_item(row + 1, Qt.AlignCenter),
                make_item(emp.employee_code),
                make_item(emp.name),
            )
            for col, item in enumerate(cells):
                if not emp.active:
                    item.setForeground(QColor("#7F7F7F"))
                    item.setToolTip("Inactive employee")
                self.frozen.setItem(row, col, item)

            for i, day in enumerate(self._days):
                rec = self._records.get((emp.id, day.isoformat()))
                att = QTableWidgetItem(rec.status if rec and rec.status else "")
                self._style_att(att, day, rec.status if rec else None)
                ot = QTableWidgetItem(format_hours(rec.overtime_hours) if rec else "")
                self._style_ot(ot, day)
                if rec and rec.remarks:
                    att.setToolTip(rec.remarks)
                self.table.setItem(row, 2 * i, att)
                self.table.setItem(row, 2 * i + 1, ot)
            self._update_totals(row)

    def _update_totals(self, row: int) -> None:
        emp = self._employees[row]
        counts = StatusCounts()
        for day in self._days:
            rec = self._records.get((emp.id, day.isoformat()))
            if rec:
                counts.add_record(rec)
        values = (
            counts.present, format_days(counts.half_day_days), counts.absent, counts.leave, counts.off,
            format_days(counts.worked_days), format_hours(counts.overtime) or "0", counts.percentage_text,
        )
        base = 2 * len(self._days)
        bold = QFont(self.table.font())
        bold.setBold(True)
        was_loading = self._loading
        self._loading = True
        try:
            for k, value in enumerate(values):
                item = make_item(value, Qt.AlignCenter)
                item.setBackground(QColor(TOTAL_CELL_BG))
                item.setFont(bold)
                self.table.setItem(row, base + k, item)
        finally:
            self._loading = was_loading

    def _scroll_to_today(self) -> None:
        today = date.today()
        if self._days and self._days[0].month == today.month and self._days[0].year == today.year:
            col = 2 * (today.day - 1)
            if self.table.rowCount():
                self.table.scrollToItem(self.table.item(0, col), QAbstractItemView.PositionAtCenter)
        else:
            self.table.horizontalScrollBar().setValue(0)

    # ---------------------------------------------------------------- editing
    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading:
            return
        row, col = item.row(), item.column()
        kind = self.column_kind(col)
        if kind == "total" or row >= len(self._employees):
            return
        emp = self._employees[row]
        day = self._days[col // 2]
        key = (int(emp.id), day.isoformat())
        rec = self._records.get(key) or AttendanceRecord(employee_id=int(emp.id), date=day.isoformat())
        try:
            if kind == "att":
                code = normalize_status(item.text())
                self.db.set_status(rec.employee_id, rec.date, code)
                rec.status = code
            else:
                text = item.text().strip().replace(",", ".")
                hours = float(text) if text else 0.0
                if not 0 <= hours <= 24:
                    raise ValueError("Overtime must be between 0 and 24 hours.")
                self.db.set_overtime(rec.employee_id, rec.date, hours)
                rec.overtime_hours = hours
        except (ValueError, DatabaseError) as exc:
            QMessageBox.warning(self, "Invalid value", str(exc))
            self._restore_cell(row, col)
            return

        if rec.is_empty:
            self._records.pop(key, None)
        else:
            self._records[key] = rec
        self._loading = True
        try:
            if kind == "att":
                item.setText(rec.status or "")
                self._style_att(item, day, rec.status)
            else:
                item.setText(format_hours(rec.overtime_hours))
        finally:
            self._loading = False
        self._update_totals(row)
        self.notify_saved()

    def _restore_cell(self, row: int, col: int) -> None:
        emp = self._employees[row]
        day = self._days[col // 2]
        rec = self._records.get((int(emp.id), day.isoformat()))
        item = self.table.item(row, col)
        self._loading = True
        try:
            if self.column_kind(col) == "att":
                item.setText(rec.status if rec and rec.status else "")
                self._style_att(item, day, rec.status if rec else None)
            else:
                item.setText(format_hours(rec.overtime_hours) if rec else "")
        finally:
            self._loading = False

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if (
            obj is self.table
            and event.type() == QEvent.KeyPress
            and self.table.state() != QAbstractItemView.EditingState
        ):
            key_text = event.text().upper()
            no_mods = not (event.modifiers() & (Qt.ControlModifier | Qt.AltModifier))
            col, row = self.table.currentColumn(), self.table.currentRow()
            if no_mods and key_text in KEY_SHORTCUTS and row >= 0 and self.column_kind(col) == "att":
                code = KEY_SHORTCUTS[key_text]
                targets = [i for i in self.table.selectedItems() if self.column_kind(i.column()) == "att"]
                if not targets:
                    targets = [self.table.item(row, col)]
                for item in targets:
                    item.setText(code)  # itemChanged saves it
                if len(targets) == 1 and row + 1 < self.table.rowCount():
                    self.table.setCurrentCell(row + 1, col)
                return True
            if event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
                for item in self.table.selectedItems():
                    if self.column_kind(item.column()) != "total" and item.text():
                        item.setText("")
                return True
        return super().eventFilter(obj, event)

    def _sync_frozen_selection(self, row: int, _col: int, _prev_row: int, _prev_col: int) -> None:
        if row >= 0:
            self.frozen.selectRow(row)

    def _on_frozen_clicked(self, row: int, _col: int) -> None:
        col = self.table.currentColumn()
        self.table.setCurrentCell(row, col if col >= 0 else 0)
        self.table.setFocus()

    # ----------------------------------------------------------------- export
    def _export(self) -> None:
        year, month = self._year_month()
        run_export(
            self,
            "Export month to Excel",
            f"Attendance_Register_{year}-{month:02d}_{calendar.month_abbr[month]}.xlsx",
            lambda path: excel_io.export_month_register(self.db, path, year, month),
        )
