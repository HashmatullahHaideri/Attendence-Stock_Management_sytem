"""Date View: everyone's attendance on one day, picked from a calendar."""
from __future__ import annotations

from datetime import date
from typing import Optional

from PyQt5.QtCore import QDate, Qt
from PyQt5.QtGui import QColor, QFont, QTextCharFormat
from PyQt5.QtWidgets import (
    QCalendarWidget,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidget,
    QVBoxLayout,
)

from app.database import Database
from app.models import NOT_MARKED, format_hours
from app.services import excel_io
from app.services.excel_io import DayRow
from app.services.reports import StatusCounts, count_statuses, status_text
from app.ui.widgets import (
    Page,
    apply_status_style,
    make_item,
    not_marked_card,
    run_export,
    setup_table,
    status_card,
)

HEADERS = ("#", "Employee ID", "Name", "Department", "Status", "Overtime", "Remarks")
ALL = "All"
ALL_DEPARTMENTS = "All departments"
# Filter choices in the order requested: All / Present / Half Day / Absent / Leave / Off / Not marked
FILTER_CHOICES: tuple[tuple[str, Optional[str]], ...] = (
    (ALL, "*"),
    ("Present", "P"),
    ("Half Day", "HD"),
    ("Absent", "A"),
    ("Leave", "L"),
    ("Off", "OFF"),
    (NOT_MARKED, None),
)


class DateViewPage(Page):
    """All employees for the date selected in the calendar."""

    def __init__(self, db: Database, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._rows: list[DayRow] = []
        self._visible_rows: list[DayRow] = []
        self._counts = StatusCounts()
        self._not_marked = 0
        self._build_ui()

    def _build_ui(self) -> None:
        root = QHBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(16)

        left = QVBoxLayout()
        self.calendar = QCalendarWidget()
        self.calendar.setGridVisible(True)
        self.calendar.setVerticalHeaderFormat(QCalendarWidget.NoVerticalHeader)
        self.calendar.setSelectedDate(QDate.currentDate())
        self.calendar.setFixedWidth(320)
        self.calendar.setMinimumHeight(260)
        today_format = QTextCharFormat()
        today_format.setForeground(QColor("#ED7D31"))
        today_format.setFontWeight(QFont.Bold)
        self.calendar.setDateTextFormat(QDate.currentDate(), today_format)
        self.calendar.selectionChanged.connect(self._load)
        left.addWidget(self.calendar)
        today_btn = QPushButton("Go to today")
        today_btn.clicked.connect(lambda: self.calendar.setSelectedDate(QDate.currentDate()))
        left.addWidget(today_btn)
        left.addStretch(1)
        root.addLayout(left)

        right = QVBoxLayout()
        right.setSpacing(10)
        self.title = QLabel()
        self.title.setObjectName("PageSubtitle")
        right.addWidget(self.title)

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
        right.addLayout(counters)

        filters = QHBoxLayout()
        filters.addWidget(QLabel("Show:"))
        self.status_filter = QComboBox()
        for label, _code in FILTER_CHOICES:
            self.status_filter.addItem(label)
        self.status_filter.currentIndexChanged.connect(lambda _i: self._apply_filters())
        filters.addWidget(self.status_filter)
        filters.addSpacing(12)
        filters.addWidget(QLabel("Department:"))
        self.dept_filter = QComboBox()
        self.dept_filter.setMinimumWidth(170)
        self.dept_filter.currentIndexChanged.connect(lambda _i: self._apply_filters())
        filters.addWidget(self.dept_filter)
        filters.addStretch(1)
        self.count_label = QLabel()
        self.count_label.setObjectName("Hint")
        filters.addWidget(self.count_label)
        export_btn = QPushButton("Export this day to Excel")
        export_btn.setObjectName("Primary")
        export_btn.clicked.connect(self._export)
        filters.addWidget(export_btn)
        right.addLayout(filters)

        self.table = QTableWidget()
        setup_table(self.table, HEADERS, stretch_column=6)
        for col, width in ((0, 44), (1, 110), (2, 220), (3, 150), (4, 110), (5, 80)):
            self.table.setColumnWidth(col, width)
        right.addWidget(self.table, 1)
        root.addLayout(right, 1)

    # ---------------------------------------------------------------- data
    def selected_day(self) -> date:
        return self.calendar.selectedDate().toPyDate()

    def refresh(self) -> None:
        current = self.dept_filter.currentText()
        self.dept_filter.blockSignals(True)
        self.dept_filter.clear()
        self.dept_filter.addItem(ALL_DEPARTMENTS)
        self.dept_filter.addItems(self.db.departments())
        index = self.dept_filter.findText(current)
        self.dept_filter.setCurrentIndex(max(index, 0))
        self.dept_filter.blockSignals(False)
        self._load()

    def _load(self) -> None:
        day = self.selected_day()
        iso = day.isoformat()
        self.title.setText(f"{day:%A, %d %B %Y}" + ("   (today)" if day == date.today() else ""))
        employees = self.db.employees_for_period(iso, iso)
        records = self.db.get_day(iso)
        today = date.today()
        self._rows = []
        for number, emp in enumerate(employees, start=1):
            rec = records.get(emp.id)
            status = rec.status if rec else None
            self._rows.append(
                DayRow(
                    number=number,
                    employee_code=emp.employee_code,
                    name=emp.name,
                    department=emp.department,
                    status=status,
                    status_text=status_text(status, day, today),
                    overtime=rec.overtime_hours if rec else 0.0,
                    remarks=rec.remarks if rec else "",
                )
            )
        counts, not_marked = count_statuses(r.status for r in self._rows)
        self._counts, self._not_marked = counts, (not_marked if day <= today else 0)
        self.cards["P"].set_value(counts.present)
        self.cards["HD"].set_value(counts.half_day)
        self.cards["A"].set_value(counts.absent)
        self.cards["L"].set_value(counts.leave)
        self.cards["OFF"].set_value(counts.off)
        self.cards[None].set_value(self._not_marked if day <= today else "-")
        self._apply_filters()

    def _apply_filters(self) -> None:
        _label, wanted = FILTER_CHOICES[max(self.status_filter.currentIndex(), 0)]
        dept = self.dept_filter.currentText()
        rows = self._rows
        if wanted != "*":
            rows = [r for r in rows if r.status == wanted]
        if dept and dept != ALL_DEPARTMENTS:
            rows = [r for r in rows if r.department == dept]
        self._visible_rows = rows

        self.table.setRowCount(len(rows))
        for row, item in enumerate(rows):
            self.table.setItem(row, 0, make_item(item.number, Qt.AlignCenter))
            self.table.setItem(row, 1, make_item(item.employee_code))
            self.table.setItem(row, 2, make_item(item.name))
            self.table.setItem(row, 3, make_item(item.department))
            status_item = make_item("")
            apply_status_style(status_item, item.status, item.status_text,
                               not_marked=bool(item.status_text) and not item.status)
            self.table.setItem(row, 4, status_item)
            self.table.setItem(row, 5, make_item(format_hours(item.overtime), Qt.AlignCenter))
            self.table.setItem(row, 6, make_item(item.remarks))
        self.count_label.setText(f"{len(rows)} of {len(self._rows)} employees")

    def _filter_description(self) -> str:
        parts = []
        if self.status_filter.currentIndex() > 0:
            parts.append(self.status_filter.currentText())
        if self.dept_filter.currentIndex() > 0:
            parts.append(f"Department = {self.dept_filter.currentText()}")
        return ", ".join(parts)

    def _export(self) -> None:
        day = self.selected_day()
        rows = list(self._visible_rows)
        counts, not_marked, description = self._counts, self._not_marked, self._filter_description()
        run_export(
            self,
            "Export day to Excel",
            f"Attendance_{day:%Y-%m-%d}.xlsx",
            lambda path: excel_io.export_date_view(path, day, rows, counts, not_marked, description),
        )
