"""Employees page: register, edit, (de)activate and delete employees."""
from __future__ import annotations

from datetime import date
from typing import Optional

from PyQt5.QtCore import QDate, Qt
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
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
from app.models import Employee
from app.ui.widgets import Page, make_item, setup_table

HEADERS = ("#", "Employee ID", "Name", "Department", "Designation", "Contact No.", "Joining Date", "Status")
COL_CODE = 1


class EmployeeDialog(QDialog):
    """Add / edit form with validation (required fields, unique Employee ID)."""

    def __init__(self, db: Database, employee: Optional[Employee] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.db = db
        self.employee = employee
        self.setWindowTitle("Edit employee" if employee else "Add employee")
        self.setMinimumWidth(440)

        form = QFormLayout()
        form.setLabelAlignment(Qt.AlignRight)
        self.code_edit = QLineEdit()
        self.code_edit.setPlaceholderText("e.g. 2302291 or EMP030")
        self.name_edit = QLineEdit()
        self.dept_combo = self._memory_combo(db.departments())
        self.desig_combo = self._memory_combo(db.designations())
        self.contact_edit = QLineEdit()

        self.join_check = QCheckBox("Known")
        self.join_date = QDateEdit(QDate.currentDate())
        self.join_date.setCalendarPopup(True)
        self.join_date.setDisplayFormat(config.QT_DISPLAY_DATE_FMT)
        self.join_check.toggled.connect(self.join_date.setEnabled)
        join_row = QHBoxLayout()
        join_row.addWidget(self.join_date, 1)
        join_row.addWidget(self.join_check)

        form.addRow("Employee ID *", self.code_edit)
        form.addRow("Name *", self.name_edit)
        form.addRow("Department", self.dept_combo)
        form.addRow("Designation", self.desig_combo)
        form.addRow("Contact No.", self.contact_edit)
        form.addRow("Joining Date", join_row)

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

        if employee:
            self.code_edit.setText(employee.employee_code)
            self.name_edit.setText(employee.name)
            self.dept_combo.setCurrentText(employee.department)
            self.desig_combo.setCurrentText(employee.designation)
            self.contact_edit.setText(employee.contact)
            if employee.joining_date:
                self.join_date.setDate(QDate.fromString(employee.joining_date, Qt.ISODate))
                self.join_check.setChecked(True)
            else:
                self.join_check.setChecked(False)
                self.join_date.setEnabled(False)
        else:
            self.join_check.setChecked(True)

    @staticmethod
    def _memory_combo(values: list[str]) -> QComboBox:
        """Editable combo pre-filled with previously used values."""
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.NoInsert)
        combo.addItem("")
        combo.addItems(values)
        combo.setCurrentIndex(0)
        if combo.completer():
            combo.completer().setCaseSensitivity(Qt.CaseInsensitive)
        return combo

    def _fail(self, message: str, widget: QWidget) -> None:
        self.error_label.setText(message)
        self.error_label.show()
        widget.setFocus()

    def accept(self) -> None:  # noqa: D401 - Qt override
        code = self.code_edit.text().strip()
        name = self.name_edit.text().strip()
        if not code:
            self._fail("Employee ID is required.", self.code_edit)
            return
        if not name:
            self._fail("Name is required.", self.name_edit)
            return
        exclude = self.employee.id if self.employee else None
        if self.db.code_exists(code, exclude_id=exclude):
            other = self.db.get_employee_by_code(code)
            who = f" by {other.name}" if other else ""
            self._fail(f"Employee ID '{code}' is already used{who}. Please enter a unique ID.", self.code_edit)
            return
        super().accept()

    def result_employee(self) -> Employee:
        base = self.employee
        return Employee(
            id=base.id if base else None,
            employee_code=self.code_edit.text().strip(),
            name=self.name_edit.text().strip(),
            department=self.dept_combo.currentText().strip(),
            designation=self.desig_combo.currentText().strip(),
            contact=self.contact_edit.text().strip(),
            joining_date=self.join_date.date().toString(Qt.ISODate) if self.join_check.isChecked() else None,
            active=base.active if base else True,
            created_at=base.created_at if base else None,
        )


class RegistrationPage(Page):
    """Employee list with search and CRUD buttons."""

    def __init__(self, db: Database, parent=None) -> None:
        super().__init__(parent)
        self.db = db
        self._employees: dict[int, Employee] = {}
        self._build_ui()

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search by ID, name, department, designation or contact…")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self._apply_filter)
        bar.addWidget(self.search, 1)
        bar.addSpacing(12)
        self.add_btn = QPushButton("＋ Add")
        self.add_btn.setObjectName("Primary")
        self.add_btn.clicked.connect(self._add)
        self.edit_btn = QPushButton("Edit")
        self.edit_btn.clicked.connect(self._edit)
        self.toggle_btn = QPushButton("Deactivate")
        self.toggle_btn.clicked.connect(self._toggle_active)
        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setObjectName("Danger")
        self.delete_btn.clicked.connect(self._delete)
        for btn in (self.add_btn, self.edit_btn, self.toggle_btn, self.delete_btn):
            bar.addWidget(btn)
        root.addLayout(bar)

        self.table = QTableWidget()
        setup_table(self.table, HEADERS, stretch_column=2)
        self.table.setSortingEnabled(True)
        self.table.horizontalHeader().setSectionsClickable(True)
        for col, width in ((0, 44), (1, 110), (3, 150), (4, 150), (5, 120), (6, 110), (7, 80)):
            self.table.setColumnWidth(col, width)
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.Interactive)
        self.table.doubleClicked.connect(lambda _i: self._edit())
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        root.addWidget(self.table, 1)

        self.count_label = QLabel()
        self.count_label.setObjectName("Hint")
        root.addWidget(self.count_label)

    # ---------------------------------------------------------------- data
    def refresh(self, select_id: Optional[int] = None) -> None:
        if select_id is None:
            select_id = self._selected_id()
        employees = self.db.list_employees()
        self._employees = {int(e.id): e for e in employees if e.id is not None}
        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(employees))
        for row, emp in enumerate(employees):
            joining = ""
            if emp.joining_date:
                try:
                    joining = date.fromisoformat(emp.joining_date).strftime(config.DISPLAY_DATE_FMT)
                except ValueError:
                    joining = emp.joining_date
            values = (row + 1, emp.employee_code, emp.name, emp.department, emp.designation,
                      emp.contact, joining, "Active" if emp.active else "Inactive")
            for col, value in enumerate(values):
                align = Qt.AlignCenter if col in (0, 6, 7) else Qt.AlignLeft | Qt.AlignVCenter
                item = make_item(value, align, user_data=emp.id)
                if not emp.active:
                    item.setForeground(QColor("#8C8C8C"))
                if col == 7:
                    item.setForeground(QColor("#375623" if emp.active else "#C00000"))
                self.table.setItem(row, col, item)
        self.table.setSortingEnabled(True)
        self._apply_filter()
        if select_id is not None:
            self._select(select_id)
        self._update_buttons()

    def _selected_id(self) -> Optional[int]:
        row = self.table.currentRow()
        if row < 0 or not self.table.selectedItems():
            return None
        item = self.table.item(row, COL_CODE)
        return int(item.data(Qt.UserRole)) if item else None

    def _selected(self) -> Optional[Employee]:
        emp_id = self._selected_id()
        return self._employees.get(emp_id) if emp_id is not None else None

    def _select(self, emp_id: int) -> None:
        for row in range(self.table.rowCount()):
            item = self.table.item(row, COL_CODE)
            if item and item.data(Qt.UserRole) == emp_id and not self.table.isRowHidden(row):
                self.table.selectRow(row)
                self.table.scrollToItem(item)
                return

    def _apply_filter(self) -> None:
        needle = self.search.text().strip().casefold()
        shown = 0
        for row in range(self.table.rowCount()):
            haystack = " ".join(
                (self.table.item(row, col).text() if self.table.item(row, col) else "")
                for col in range(1, 7)
            ).casefold()
            hidden = bool(needle) and needle not in haystack
            self.table.setRowHidden(row, hidden)
            shown += 0 if hidden else 1
        active = sum(1 for e in self._employees.values() if e.active)
        self.count_label.setText(
            f"Showing {shown} of {len(self._employees)} employees  ·  {active} active, "
            f"{len(self._employees) - active} inactive (inactive employees are hidden from daily marking "
            "but kept in reports)"
        )

    def _update_buttons(self) -> None:
        emp = self._selected()
        for btn in (self.edit_btn, self.toggle_btn, self.delete_btn):
            btn.setEnabled(emp is not None)
        self.toggle_btn.setText("Activate" if emp and not emp.active else "Deactivate")

    # ------------------------------------------------------------- actions
    def _add(self) -> None:
        dialog = EmployeeDialog(self.db, parent=self)
        if dialog.exec_() != QDialog.Accepted:
            return
        try:
            new_id = self.db.add_employee(dialog.result_employee())
        except DatabaseError as exc:
            QMessageBox.warning(self, "Cannot add employee", str(exc))
            return
        self.search.clear()
        self.refresh(select_id=new_id)
        self.notify_saved("Saved ✓  Employee added")

    def _edit(self) -> None:
        emp = self._selected()
        if emp is None:
            return
        dialog = EmployeeDialog(self.db, emp, parent=self)
        if dialog.exec_() != QDialog.Accepted:
            return
        try:
            self.db.update_employee(dialog.result_employee())
        except DatabaseError as exc:
            QMessageBox.warning(self, "Cannot save employee", str(exc))
            return
        self.refresh(select_id=emp.id)
        self.notify_saved("Saved ✓  Employee updated")

    def _toggle_active(self) -> None:
        emp = self._selected()
        if emp is None or emp.id is None:
            return
        self.db.set_employee_active(emp.id, not emp.active)
        self.refresh(select_id=emp.id)
        self.notify_saved(f"Saved ✓  {emp.name} {'deactivated' if emp.active else 'activated'}")

    def _delete(self) -> None:
        emp = self._selected()
        if emp is None or emp.id is None:
            return
        records = self.db.attendance_count(emp.id)
        message = f"Permanently delete {emp.name} ({emp.employee_code})?"
        if records:
            message += (
                f"\n\n⚠ This employee has {records} attendance record(s). They will be deleted too "
                "and removed from all reports.\n\nTip: use Deactivate instead to keep the history."
            )
        answer = QMessageBox.warning(
            self, "Delete employee", message, QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        )
        if answer != QMessageBox.Yes:
            return
        self.db.delete_employee(emp.id)
        self.refresh()
        self.notify_saved("Saved ✓  Employee deleted")
