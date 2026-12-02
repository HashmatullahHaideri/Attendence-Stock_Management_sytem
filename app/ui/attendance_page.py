"""Daily Attendance page: mark every active employee for one date.

Every change is written to the database immediately.

Keyboard: with a row selected, P / A / L / H (Half Day) / O (Off) set the
status and move to the next row; Delete clears the status.
"""
from __future__ import annotations

from datetime import date, timedelta
from functools import partial
from typing import Optional

from PyQt5.QtCore import QDate, QEvent, QObject, Qt
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QDateEdit,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
)

from app import config
from app.database import Database
from app.models import (
    KEY_SHORTCUTS,
    STATUS_CODES,
    STATUS_COLORS,
    STATUS_LABELS,
    AttendanceRecord,
    Employee,
)
from app.services.reports import count_statuses
from app.ui.widgets import (
    NoWheelComboBox,
    NoWheelDoubleSpinBox,
    Page,
    legend_widget,
    make_item,
    not_marked_card,
    setup_table,
    status_card,
)

COL_NO, COL_CODE, COL_NAME, COL_STATUS, COL_OT, COL_REMARKS = range(6)
HEADERS = ("#", "Employee ID", "Name", "Status", "Overtime (hrs)", "Remarks")

_BLANK_COMBO_STYLE = (
    "QComboBox { background: #FFFFFF; color: #7F7F7F; border: 1px solid #C9D2E3; "
    "border-radius: 3px; padding: 1px 6px; }"
)


def _combo_style(code: Optional[str]) -> str:
    if code not in STATUS_COLORS:
        return _BLANK_COMBO_STYLE
    bg, fg = STATUS_COLORS[code]
    return (
        f"QComboBox {{ background: {bg}; color: {fg}; font-weight: bold; "
        f"border: 1px solid {fg}; border-radius: 3px; padding: 1px 6px; }}"
    )


class AttendancePage(Page):
    """Daily marking screen."""

    def __init__(self, db: Database, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._employees: list[Employee] = []
        self._records: dict[int, AttendanceRecord] = {}
        self._loading = False
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        # Date bar
        bar = QHBoxLayout()
        bar.addWidget(QLabel("Date:"))
        self.date_edit = QDateEdit(QDate.currentDate())
        self.date_edit.setCalendarPopup(True)
        self.date_edit.setDisplayFormat(config.QT_DISPLAY_DATE_FMT)
        self.date_edit.setMinimumWidth(130)
        self.date_edit.dateChanged.connect(lambda _d: self._load())
        bar.addWidget(self.date_edit)
        self.day_label = QLabel()
        self.day_label.setObjectName("DayName")
        bar.addWidget(self.day_label)
        bar.addSpacing(12)
        prev_btn = QPushButton("◀ Previous day")
        prev_btn.clicked.connect(lambda: self._shift_day(-1))
        today_btn = QPushButton("Today")
        today_btn.clicked.connect(lambda: self.date_edit.setDate(QDate.currentDate()))
        next_btn = QPushButton("Next day ▶")
        next_btn.clicked.connect(lambda: self._shift_day(1))
        for btn in (prev_btn, today_btn, next_btn):
            bar.addWidget(btn)
        bar.addStretch(1)
        root.addLayout(bar)

        # Live counters
        counters = QHBoxLayout()
        counters.setSpacing(8)
        self.cards = {
            "P": status_card("P"),
            "HD": status_card("HD"),
            "A": status_card("A"),
            "L": status_card("L"),
            "OFF": status_card("OFF"),
            None: not_marked_card(),
        }
        for card in self.cards.values():
            counters.addWidget(card)
        root.addLayout(counters)

        # Toolbar
        tools = QHBoxLayout()
        all_present = QPushButton("✔ Mark all Present")
        all_present.setObjectName("Primary")
        all_present.clicked.connect(lambda: self._mark_all("P"))
        all_off = QPushButton("Mark all OFF")
        all_off.setToolTip("For weekly off days or holidays")
        all_off.clicked.connect(lambda: self._mark_all("OFF"))
        copy_prev = QPushButton("Copy from previous day")
        copy_prev.clicked.connect(self._copy_previous_day)
        clear = QPushButton("Clear day")
        clear.setObjectName("Danger")
        clear.clicked.connect(self._clear_day)
        for btn in (all_present, all_off, copy_prev, clear):
            tools.addWidget(btn)
        tools.addSpacing(16)
        tools.addWidget(legend_widget(), 1)
        root.addLayout(tools)

        hint = QLabel(
            "Tip: select a row and type <b>P</b>, <b>A</b>, <b>L</b>, <b>H</b> (Half Day) or "
            "<b>O</b> (Off) - the status is saved and the next row is selected. "
            "<b>Del</b> clears the status. Double-click Remarks to type a note."
        )
        hint.setObjectName("Hint")
        root.addWidget(hint)

        # Table
        self.table = QTableWidget()
        setup_table(self.table, HEADERS, stretch_column=COL_REMARKS, row_height=30)
        self.table.setEditTriggers(QAbstractItemView.DoubleClicked | QAbstractItemView.EditKeyPressed)
        header = self.table.horizontalHeader()
        for col, width in ((COL_NO, 44), (COL_CODE, 110), (COL_NAME, 230), (COL_STATUS, 150), (COL_OT, 120)):
            header.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        self.table.itemChanged.connect(self._on_item_changed)
        self.table.installEventFilter(self)
        root.addWidget(self.table, 1)

    # ---------------------------------------------------------------- data
    def current_day(self) -> date:
        return self.date_edit.date().toPyDate()

    def _iso(self) -> str:
        return self.current_day().isoformat()

    def refresh(self) -> None:
        self._load()

    def _shift_day(self, days: int) -> None:
        self.date_edit.setDate(self.date_edit.date().addDays(days))

    def _load(self) -> None:
        day = self.current_day()
        is_today = day == date.today()
        self.day_label.setText(f"{day:%A}" + ("  (today)" if is_today else ""))
        self.day_label.setStyleSheet("color: #C00000;" if day.weekday() == 6 else "")

        employees = self.db.list_employees(active_only=True)
        self._records = self.db.get_day(day.isoformat())
        self._loading = True
        self.table.setUpdatesEnabled(False)
        try:
            if [(e.id, e.employee_code, e.name) for e in employees] != [
                (e.id, e.employee_code, e.name) for e in self._employees
            ]:
                self._employees = employees
                self._build_rows()
            for row in range(len(self._employees)):
                self._apply_row(row)
        finally:
            self.table.setUpdatesEnabled(True)
            self._loading = False
        self._update_counters()

    def _build_rows(self) -> None:
        self.table.clearContents()
        self.table.setRowCount(len(self._employees))
        for row, emp in enumerate(self._employees):
            self.table.setItem(row, COL_NO, make_item(row + 1, Qt.AlignCenter))
            self.table.setItem(row, COL_CODE, make_item(emp.employee_code, user_data=emp.id))
            self.table.setItem(row, COL_NAME, make_item(emp.name))

            combo = NoWheelComboBox()
            combo.setFocusPolicy(Qt.NoFocus)  # keys stay with the table
            combo.addItem("—  not marked", None)
            for code in STATUS_CODES:
                combo.addItem(f"{code}  {STATUS_LABELS[code]}", code)
            combo.currentIndexChanged.connect(partial(self._on_status_combo, row))
            self.table.setCellWidget(row, COL_STATUS, combo)

            spin = NoWheelDoubleSpinBox()
            spin.setRange(0, 24)
            spin.setSingleStep(0.5)
            spin.setDecimals(1)
            spin.setAlignment(Qt.AlignCenter)
            spin.setSpecialValueText("-")  # shown for 0
            spin.valueChanged.connect(partial(self._on_overtime_changed, row))
            self.table.setCellWidget(row, COL_OT, spin)

            self.table.setItem(row, COL_REMARKS, make_item("", editable=True))

    def _apply_row(self, row: int) -> None:
        """Push the stored record for ``row`` into its widgets (no saving)."""
        emp = self._employees[row]
        rec = self._records.get(emp.id)
        combo = self._combo(row)
        index = 0 if not rec or not rec.status else STATUS_CODES.index(rec.status) + 1
        combo.blockSignals(True)
        combo.setCurrentIndex(index)
        combo.blockSignals(False)
        combo.setStyleSheet(_combo_style(rec.status if rec else None))
        spin = self._spin(row)
        spin.blockSignals(True)
        spin.setValue(rec.overtime_hours if rec else 0.0)
        spin.blockSignals(False)
        self.table.item(row, COL_REMARKS).setText(rec.remarks if rec else "")

    def _combo(self, row: int) -> NoWheelComboBox:
        return self.table.cellWidget(row, COL_STATUS)  # type: ignore[return-value]

    def _spin(self, row: int) -> NoWheelDoubleSpinBox:
        return self.table.cellWidget(row, COL_OT)  # type: ignore[return-value]

    def _record(self, emp_id: int) -> AttendanceRecord:
        rec = self._records.get(emp_id)
        if rec is None:
            rec = AttendanceRecord(employee_id=emp_id, date=self._iso())
            self._records[emp_id] = rec
        return rec

    def _update_counters(self) -> None:
        statuses = [self._records[e.id].status if e.id in self._records else None for e in self._employees]
        counts, not_marked = count_statuses(statuses)
        self.cards["P"].set_value(counts.present)
        self.cards["HD"].set_value(counts.half_day)
        self.cards["A"].set_value(counts.absent)
        self.cards["L"].set_value(counts.leave)
        self.cards["OFF"].set_value(counts.off)
        self.cards[None].set_value(not_marked)

    # ------------------------------------------------------------- editing
    def _on_status_combo(self, row: int, index: int) -> None:
        if self._loading:
            return
        code = self._combo(row).itemData(index)
        emp = self._employees[row]
        self.db.set_status(emp.id, self._iso(), code)
        self._record(emp.id).status = code
        self._combo(row).setStyleSheet(_combo_style(code))
        self._update_counters()
        self.table.selectRow(row)
        self.notify_saved()

    def _on_overtime_changed(self, row: int, value: float) -> None:
        if self._loading:
            return
        emp = self._employees[row]
        self.db.set_overtime(emp.id, self._iso(), value)
        self._record(emp.id).overtime_hours = value
        self.notify_saved()

    def _on_item_changed(self, item: QTableWidgetItem) -> None:
        if self._loading or item.column() != COL_REMARKS:
            return
        emp = self._employees[item.row()]
        remarks = item.text().strip()
        self.db.set_remarks(emp.id, self._iso(), remarks)
        self._record(emp.id).remarks = remarks
        self.notify_saved()

    def set_row_status(self, row: int, code: Optional[str]) -> None:
        """Change a row's status through its combo (which saves it)."""
        combo = self._combo(row)
        index = 0 if code is None else STATUS_CODES.index(code) + 1
        if combo.currentIndex() != index:
            combo.setCurrentIndex(index)

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if (
            obj is self.table
            and event.type() == QEvent.KeyPress
            and self.table.state() != QAbstractItemView.EditingState
        ):
            row = self.table.currentRow()
            if row < 0 and self.table.rowCount():
                row = 0
            key_text = event.text().upper()
            no_mods = not (event.modifiers() & (Qt.ControlModifier | Qt.AltModifier))
            if row >= 0 and no_mods and key_text in KEY_SHORTCUTS:
                self.set_row_status(row, KEY_SHORTCUTS[key_text])
                next_row = min(row + 1, self.table.rowCount() - 1)
                self.table.setCurrentCell(next_row, max(self.table.currentColumn(), COL_NAME))
                self.table.scrollToItem(self.table.item(next_row, COL_NAME))
                return True
            if row >= 0 and event.key() in (Qt.Key_Delete, Qt.Key_Backspace):
                self.set_row_status(row, None)
                return True
        return super().eventFilter(obj, event)

    # ------------------------------------------------------------- toolbar
    def _ids(self) -> list[int]:
        return [int(e.id) for e in self._employees if e.id is not None]

    def _mark_all(self, code: str) -> None:
        if not self._employees:
            return
        label = STATUS_LABELS[code]
        unmarked = [e.id for e in self._employees if not (self._records.get(e.id) and self._records[e.id].status)]
        different = [
            e.id for e in self._employees
            if self._records.get(e.id) and self._records[e.id].status not in (None, code)
        ]
        targets = unmarked
        if different:
            answer = QMessageBox.question(
                self,
                f"Mark all {label}",
                f"{len(different)} employee(s) already have a different status on this day.\n\n"
                f"Yes = overwrite them too\nNo = only mark the {len(unmarked)} unmarked employee(s)",
                QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
                QMessageBox.No,
            )
            if answer == QMessageBox.Cancel:
                return
            if answer == QMessageBox.Yes:
                targets = unmarked + different
        if not targets:
            return
        self.db.bulk_set_status(self._iso(), targets, code)
        self._load()
        self.notify_saved(f"Saved ✓  {len(targets)} employee(s) marked {label}")

    def _clear_day(self) -> None:
        day = self.current_day()
        answer = QMessageBox.question(
            self,
            "Clear day",
            f"Remove all statuses, overtime and remarks for {day:%A, %d %B %Y}?\n\nThis cannot be undone.",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        self.db.clear_day(day.isoformat(), self._ids())
        self._load()
        self.notify_saved("Saved ✓  Day cleared")

    def _copy_previous_day(self) -> None:
        day = self.current_day()
        previous = day - timedelta(days=1)
        source = self.db.get_day(previous.isoformat())
        if not any(rec.status for emp_id, rec in source.items() if emp_id in set(self._ids())):
            QMessageBox.information(self, "Copy from previous day",
                                    f"No attendance is marked on {previous:%A, %d %B %Y}.")
            return
        if any(rec.status for rec in self._records.values()):
            answer = QMessageBox.question(
                self,
                "Copy from previous day",
                f"Copy statuses from {previous:%d-%b-%Y}? Existing statuses on this day will be "
                "replaced (overtime and remarks are kept).",
                QMessageBox.Yes | QMessageBox.No,
                QMessageBox.Yes,
            )
            if answer != QMessageBox.Yes:
                return
        copied = self.db.copy_statuses(previous.isoformat(), day.isoformat(), self._ids())
        self._load()
        self.notify_saved(f"Saved ✓  {copied} status(es) copied from {previous:%d-%b-%Y}")
