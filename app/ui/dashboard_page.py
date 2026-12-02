"""Dashboard: everything about one employee for a selected month and year.

The search box uses a ``QCompleter`` with case-insensitive ``MatchStartsWith``
filtering: typing "G" immediately lists every name starting with G (A-Z), and
typing the start of an Employee ID (e.g. "2302") lists matching IDs.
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
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.database import Database
from app.models import STATUS_COLORS, Employee, format_hours
from app.services import excel_io
from app.services.reports import (
    employee_year_summary,
    format_days,
    month_days,
    status_text,
    summarize,
    total_of,
    year_bounds,
)
from app.ui.widgets import (
    HIGHLIGHT_BG,
    MONTH_NAMES,
    SUNDAY_CELL_BG,
    TOTAL_CELL_BG,
    MonthlyBarChart,
    Page,
    StatCard,
    apply_status_style,
    fill_month_combo,
    fill_year_combo,
    make_item,
    run_export,
    set_row_background,
    setup_table,
)

COMPLETION_ROLE = Qt.UserRole + 1   # text the completer matches against
EMPLOYEE_ROLE = Qt.UserRole + 2     # employee id

YEAR_HEADERS = ("Month", "Present", "Half Day", "Absent", "Leave", "Off", "Worked", "OT hrs", "Att %")


def _display_date(iso: Optional[str]) -> str:
    if not iso:
        return "-"
    try:
        return date.fromisoformat(iso).strftime(config.DISPLAY_DATE_FMT)
    except ValueError:
        return iso


class DashboardPage(Page):
    """Single-employee dashboard."""

    def __init__(self, db: Database, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._employees: dict[int, Employee] = {}
        self._current_id: Optional[int] = None
        self._build_ui()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 8)
        root.setSpacing(10)

        bar = QHBoxLayout()
        bar.addWidget(QLabel("Employee:"))
        self.search = QLineEdit()
        self.search.setPlaceholderText("Start typing a name or Employee ID…")
        self.search.setClearButtonEnabled(True)
        self.search.setMinimumWidth(340)
        self.completer_model = QStandardItemModel(self)
        self.completer = QCompleter(self.completer_model, self)
        self.completer.setCompletionRole(COMPLETION_ROLE)
        self.completer.setCaseSensitivity(Qt.CaseInsensitive)
        self.completer.setFilterMode(Qt.MatchStartsWith)
        self.completer.setCompletionMode(QCompleter.PopupCompletion)
        self.completer.setModelSorting(QCompleter.UnsortedModel)  # model is pre-sorted A-Z
        self.completer.setMaxVisibleItems(12)
        self.search.setCompleter(self.completer)
        self.completer.activated[QModelIndex].connect(self._on_suggestion_chosen)
        self.search.returnPressed.connect(self._on_return_pressed)
        bar.addWidget(self.search)
        bar.addSpacing(16)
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
        self.export_btn = QPushButton("Export employee report to Excel")
        self.export_btn.setObjectName("Primary")
        self.export_btn.clicked.connect(self._export)
        bar.addWidget(self.export_btn)
        root.addLayout(bar)
        self.year_combo.currentIndexChanged.connect(lambda _i: self._reload())
        self.month_combo.currentIndexChanged.connect(lambda _i: self._reload())

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        content.setObjectName("ScrollContent")
        scroll.setWidget(content)
        body = QVBoxLayout(content)
        body.setContentsMargins(0, 0, 4, 0)
        body.setSpacing(12)
        root.addWidget(scroll, 1)

        # --- employee info + summary cards
        top = QHBoxLayout()
        info_box = QGroupBox("Employee")
        info_form = QFormLayout(info_box)
        info_form.setLabelAlignment(Qt.AlignRight)
        info_form.setHorizontalSpacing(14)
        self.info_labels: dict[str, QLabel] = {}
        for key in ("Name", "Employee ID", "Department", "Designation", "Contact", "Joining Date"):
            value = QLabel("-")
            value.setTextInteractionFlags(Qt.TextSelectableByMouse)
            value.setObjectName("InfoValue")
            self.info_labels[key] = value
            info_form.addRow(f"{key}:", value)
        info_box.setMinimumWidth(300)
        top.addWidget(info_box)

        cards_box = QGroupBox("Selected month")
        cards = QGridLayout(cards_box)
        cards.setSpacing(8)
        spec = (
            ("marked", "Days Marked", "#DDEBF7", "#1F3864"),
            ("P", "Present", *STATUS_COLORS["P"]),
            ("HD", "Half Day", *STATUS_COLORS["HD"]),
            ("A", "Absent", *STATUS_COLORS["A"]),
            ("L", "Leave", *STATUS_COLORS["L"]),
            ("OFF", "Off", *STATUS_COLORS["OFF"]),
            ("worked", "Days Worked", "#D9EAD3", "#274E13"),
            ("ot", "Overtime (hrs)", "#FCE4D6", "#833C0B"),
            ("pct", "Attendance %", "#E2EFDA", "#2E5E1E"),
        )
        self.cards: dict[str, StatCard] = {}
        for index, (key, title, bg, fg) in enumerate(spec):
            card = StatCard(title, bg, fg)
            self.cards[key] = card
            cards.addWidget(card, index // 5, index % 5)
        self.cards["HD"].setToolTip("Half days counted in days: 2 half days = 1 day")
        self.cards["worked"].setToolTip("Present + 0.5 × Half Day")
        top.addWidget(cards_box, 1)
        body.addLayout(top)

        # --- daily detail + year summary / chart
        bottom = QHBoxLayout()
        bottom.setSpacing(12)
        daily_box = QGroupBox("Daily detail")
        daily_layout = QVBoxLayout(daily_box)
        self.daily_table = QTableWidget()
        setup_table(self.daily_table, ("Date", "Day", "Status", "Overtime", "Remarks"), stretch_column=4)
        for col, width in ((0, 100), (1, 92), (2, 100), (3, 74)):
            self.daily_table.setColumnWidth(col, width)
        self.daily_table.setMinimumHeight(430)
        daily_layout.addWidget(self.daily_table)
        bottom.addWidget(daily_box, 5)

        right = QVBoxLayout()
        right.setSpacing(12)
        year_box = QGroupBox("Year summary")
        year_layout = QVBoxLayout(year_box)
        self.year_table = QTableWidget()
        setup_table(self.year_table, YEAR_HEADERS, row_height=24)
        self.year_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.year_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeToContents)
        self.year_table.setRowCount(13)
        self.year_table.setFixedHeight(13 * 24 + self.year_table.horizontalHeader().sizeHint().height() + 6)
        self.year_table.cellClicked.connect(self._on_year_row_clicked)
        self.year_table.setToolTip("Click a month to show it")
        year_layout.addWidget(self.year_table)
        right.addWidget(year_box)

        chart_box = QGroupBox("Present / Absent / Leave by month")
        chart_layout = QVBoxLayout(chart_box)
        self.chart = MonthlyBarChart()
        chart_layout.addWidget(self.chart)
        right.addWidget(chart_box, 1)
        bottom.addLayout(right, 6)
        body.addLayout(bottom, 1)

        self.empty_label = QLabel()
        self.empty_label.setObjectName("Hint")
        root.insertWidget(1, self.empty_label)

    # ----------------------------------------------------------- completer
    def _rebuild_completer(self) -> None:
        """Two entries per employee: one matched by name, one by Employee ID."""
        self.completer_model.clear()
        employees = sorted(self._employees.values(), key=lambda e: e.name.casefold())
        by_code = sorted(self._employees.values(), key=lambda e: e.employee_code.casefold())
        for emp in employees:
            suffix = "" if emp.active else "   (inactive)"
            item = QStandardItem(f"{emp.name}   ·   {emp.employee_code}{suffix}")
            item.setData(emp.name, COMPLETION_ROLE)
            item.setData(emp.id, EMPLOYEE_ROLE)
            self.completer_model.appendRow(item)
        for emp in by_code:
            suffix = "" if emp.active else "   (inactive)"
            item = QStandardItem(f"{emp.employee_code}   ·   {emp.name}{suffix}")
            item.setData(emp.employee_code, COMPLETION_ROLE)
            item.setData(emp.id, EMPLOYEE_ROLE)
            self.completer_model.appendRow(item)

    def _on_suggestion_chosen(self, index: QModelIndex) -> None:
        emp_id = index.data(EMPLOYEE_ROLE)
        if emp_id is not None:
            # QLineEdit sets its own text right after this signal; override it afterwards.
            QTimer.singleShot(0, lambda: self.select_employee(int(emp_id)))

    def _on_return_pressed(self) -> None:
        if self.completer.popup().isVisible():
            return
        text = self.search.text().strip().casefold()
        if not text:
            return
        employees = sorted(self._employees.values(), key=lambda e: e.name.casefold())
        exact = [e for e in employees if text in (e.employee_code.casefold(), e.name.casefold(), e.label.casefold())]
        starts = [e for e in employees if e.name.casefold().startswith(text) or e.employee_code.casefold().startswith(text)]
        match = (exact or starts or [None])[0]
        if match is not None and match.id is not None:
            self.select_employee(match.id)

    def select_employee(self, employee_id: int) -> None:
        self._current_id = employee_id
        emp = self._employees.get(employee_id)
        if emp:
            self.search.setText(emp.label)
            self.search.setCursorPosition(0)
        self._reload()

    # ---------------------------------------------------------------- data
    def refresh(self) -> None:
        self._employees = {int(e.id): e for e in self.db.list_employees() if e.id is not None}
        self._rebuild_completer()
        if self._current_id not in self._employees:
            first = sorted(self._employees.values(), key=lambda e: e.name.casefold())
            self._current_id = first[0].id if first else None
            if first:
                self.search.setText(first[0].label)
                self.search.setCursorPosition(0)
            else:
                self.search.clear()
        self._reload()

    def _selected(self) -> tuple[int, int]:
        return int(self.year_combo.currentText()), self.month_combo.currentIndex() + 1

    def _reload(self) -> None:
        emp = self._employees.get(self._current_id) if self._current_id is not None else None
        self.export_btn.setEnabled(emp is not None)
        if emp is None:
            self.empty_label.setText(
                "No employees yet - add them on the Employees page or import your Excel workbook in Settings."
            )
            self.empty_label.show()
            self._clear()
            return
        self.empty_label.hide()
        year, month = self._selected()

        values = {
            "Name": emp.name + ("" if emp.active else "  (inactive)"),
            "Employee ID": emp.employee_code,
            "Department": emp.department or "-",
            "Designation": emp.designation or "-",
            "Contact": emp.contact or "-",
            "Joining Date": _display_date(emp.joining_date),
        }
        for key, value in values.items():
            self.info_labels[key].setText(value)

        records = self.db.get_records(*year_bounds(year), employee_id=emp.id)
        prefix = f"{year:04d}-{month:02d}-"
        month_records = [r for r in records if r.date.startswith(prefix)]
        counts = summarize(month_records)
        self.cards["marked"].set_value(counts.marked)
        self.cards["P"].set_value(counts.present)
        self.cards["HD"].set_value(format_days(counts.half_day_days))
        self.cards["worked"].set_value(format_days(counts.worked_days))
        self.cards["A"].set_value(counts.absent)
        self.cards["L"].set_value(counts.leave)
        self.cards["OFF"].set_value(counts.off)
        self.cards["ot"].set_value(format_hours(counts.overtime) or "0")
        self.cards["pct"].set_value(counts.percentage_text)

        self._fill_daily(year, month, {r.date: r for r in month_records})
        months = employee_year_summary(records, year)
        self._fill_year(months, month)
        self.chart.set_data([(m.present, m.absent, m.leave) for m in months], month)

    def _fill_daily(self, year: int, month: int, by_date: dict) -> None:
        today = date.today()
        days = month_days(year, month)
        self.daily_table.setRowCount(len(days))
        for row, day in enumerate(days):
            rec = by_date.get(day.isoformat())
            status = rec.status if rec else None
            sunday_bg = SUNDAY_CELL_BG if day.weekday() == 6 else None
            date_item = make_item(day.strftime(config.DISPLAY_DATE_FMT), Qt.AlignCenter)
            day_item = make_item(f"{day:%A}")
            status_item = make_item("")
            text = status_text(status, day, today)
            apply_status_style(status_item, status, text, not_marked=bool(text) and not status,
                               fallback_bg=sunday_bg)
            ot_item = make_item(format_hours(rec.overtime_hours) if rec else "", Qt.AlignCenter)
            remarks_item = make_item(rec.remarks if rec else "")
            for col, item in enumerate((date_item, day_item, status_item, ot_item, remarks_item)):
                self.daily_table.setItem(row, col, item)
            if sunday_bg:
                set_row_background(self.daily_table, row, sunday_bg, skip=(2,))
            if day == today:
                for col in (0, 1):
                    font = QFont(self.daily_table.item(row, col).font())
                    font.setBold(True)
                    self.daily_table.item(row, col).setFont(font)

    def _fill_year(self, months: list, selected_month: int) -> None:
        bold = QFont(self.year_table.font())
        bold.setBold(True)
        rows = [(MONTH_NAMES[i], m) for i, m in enumerate(months)] + [("TOTAL", total_of(months))]
        for row, (label, counts) in enumerate(rows):
            values = (
                label, counts.present, format_days(counts.half_day_days), counts.absent, counts.leave,
                counts.off, format_days(counts.worked_days), format_hours(counts.overtime) or "0",
                counts.percentage_text,
            )
            for col, value in enumerate(values):
                item = make_item(value, Qt.AlignLeft | Qt.AlignVCenter if col == 0 else Qt.AlignCenter)
                if row == 12:
                    item.setBackground(QColor(TOTAL_CELL_BG))
                    item.setFont(bold)
                elif row == selected_month - 1:
                    item.setBackground(QColor(HIGHLIGHT_BG))
                    item.setFont(bold)
                self.year_table.setItem(row, col, item)

    def _clear(self) -> None:
        for label in self.info_labels.values():
            label.setText("-")
        for card in self.cards.values():
            card.set_value("-")
        self.daily_table.setRowCount(0)
        self.year_table.clearContents()
        self.chart.set_data([(0, 0, 0)] * 12)

    def _on_year_row_clicked(self, row: int, _col: int) -> None:
        if 0 <= row < 12:
            self.month_combo.setCurrentIndex(row)

    # -------------------------------------------------------------- export
    def _export(self) -> None:
        emp = self._employees.get(self._current_id) if self._current_id is not None else None
        if emp is None:
            return
        year, month = self._selected()
        safe_name = "".join(ch for ch in emp.name if ch.isalnum() or ch in " _-").strip().replace(" ", "_")
        run_export(
            self,
            "Export employee report",
            f"Employee_{emp.employee_code}_{safe_name}_{year}-{month:02d}_{calendar.month_abbr[month]}.xlsx",
            lambda path: excel_io.export_employee_report(self.db, path, emp, year, month),
        )
