"""Unit tests for the non-UI core (run: python -m unittest discover -s tests)."""
from __future__ import annotations

import re
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from openpyxl import Workbook, load_workbook  # noqa: E402

from app.database import Database, DatabaseError  # noqa: E402
from app.models import (  # noqa: E402
    STOCK_OUT,
    Employee,
    StockItem,
    StockTransaction,
    format_hours,
    normalize_employee_code,
    normalize_status,
)
from app.services import excel_io, stock_excel  # noqa: E402
from app.services.assistant import Assistant  # noqa: E402
from app.services.reports import (  # noqa: E402
    StatusCounts,
    attendance_percentage,
    employee_year_summary,
    format_days,
    format_percentage,
    status_text,
    stock_year_summary,
)


class ModelTests(unittest.TestCase):
    def test_normalize_code(self) -> None:
        self.assertEqual(normalize_employee_code(2302291.0), "2302291")
        self.assertEqual(normalize_employee_code("2302291.0"), "2302291")
        self.assertEqual(normalize_employee_code(" EMP030 "), "EMP030")
        self.assertEqual(normalize_employee_code(None), "")

    def test_normalize_status(self) -> None:
        self.assertEqual(normalize_status("p"), "P")
        self.assertEqual(normalize_status(" hd "), "HD")
        self.assertEqual(normalize_status("h"), "HD")
        self.assertEqual(normalize_status("off"), "OFF")
        self.assertEqual(normalize_status("Half Day"), "HD")
        self.assertIsNone(normalize_status(""))
        with self.assertRaises(ValueError):
            normalize_status("X")

    def test_format_hours(self) -> None:
        self.assertEqual(format_hours(0), "")
        self.assertEqual(format_hours(2.0), "2")
        self.assertEqual(format_hours(2.5), "2.5")


class ReportTests(unittest.TestCase):
    def test_percentage(self) -> None:
        self.assertAlmostEqual(attendance_percentage(8, 2, 1, 1), 75.0)
        self.assertIsNone(attendance_percentage(0, 0, 0, 0))
        self.assertEqual(format_percentage(None), "-")
        self.assertEqual(format_percentage(75.0), "75.0%")

    def test_off_excluded(self) -> None:
        counts = StatusCounts()
        for s in ("P", "P", "OFF", "OFF", "HD"):
            counts.add_status(s)
        self.assertAlmostEqual(counts.percentage, (2 + 0.5) / 3 * 100)
        self.assertEqual(counts.marked, 5)

    def test_two_half_days_equal_one_day(self) -> None:
        counts = StatusCounts()
        for s in ("P", "P", "P", "HD", "HD", "A"):
            counts.add_status(s)
        self.assertEqual(counts.half_day, 2)          # number of half-day entries
        self.assertEqual(counts.half_day_days, 1.0)   # expressed in days
        self.assertEqual(counts.worked_days, 4.0)     # 3 + 0.5 x 2
        self.assertEqual(counts.absent, 1)            # half days are not counted as absence
        self.assertEqual(format_days(counts.half_day_days), "1")
        counts.add_status("HD")
        self.assertEqual(format_days(counts.half_day_days), "1.5")
        self.assertEqual(format_days(counts.worked_days), "4.5")

    def test_status_text(self) -> None:
        today = date(2026, 5, 10)
        self.assertEqual(status_text("P", date(2026, 5, 1), today), "Present")
        self.assertEqual(status_text(None, date(2026, 5, 1), today), "Not marked")
        self.assertEqual(status_text(None, date(2026, 5, 10), today), "Not marked")
        self.assertEqual(status_text(None, date(2026, 5, 11), today), "")


class DatabaseTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_employee_crud_and_duplicates(self) -> None:
        emp_id = self.db.add_employee(Employee(employee_code="EMP001", name="Alice", department="HR"))
        self.assertTrue(self.db.code_exists("emp001"))  # case-insensitive
        self.assertFalse(self.db.code_exists("EMP001", exclude_id=emp_id))
        with self.assertRaises(DatabaseError):
            self.db.add_employee(Employee(employee_code="EMP001", name="Bob"))
        self.assertEqual(self.db.departments(), ["HR"])
        self.db.set_employee_active(emp_id, False)
        self.assertEqual(self.db.list_employees(active_only=True), [])
        self.db.set_status(emp_id, "2026-01-05", "P")
        self.assertEqual(self.db.attendance_count(emp_id), 1)
        self.db.delete_employee(emp_id)
        self.assertEqual(self.db.list_employees(), [])

    def test_attendance_upsert_and_cleanup(self) -> None:
        emp_id = self.db.add_employee(Employee(employee_code="1", name="A"))
        self.db.set_status(emp_id, "2026-02-01", "P")
        self.db.set_overtime(emp_id, "2026-02-01", 2.5)
        rec = self.db.get_day("2026-02-01")[emp_id]
        self.assertEqual((rec.status, rec.overtime_hours), ("P", 2.5))
        self.db.set_status(emp_id, "2026-02-01", None)
        self.assertIn(emp_id, self.db.get_day("2026-02-01"))  # OT still there
        self.db.set_overtime(emp_id, "2026-02-01", 0)
        self.assertNotIn(emp_id, self.db.get_day("2026-02-01"))  # empty row removed
        with self.assertRaises(DatabaseError):
            self.db.set_overtime(emp_id, "2026-02-01", 25)

    def test_bulk_copy_clear(self) -> None:
        ids = [self.db.add_employee(Employee(employee_code=str(i), name=f"E{i}")) for i in range(3)]
        self.db.bulk_set_status("2026-03-01", ids, "P")
        self.db.set_status(ids[0], "2026-03-01", "A")
        self.db.copy_statuses("2026-03-01", "2026-03-02", ids)
        day2 = self.db.get_day("2026-03-02")
        self.assertEqual([day2[i].status for i in ids], ["A", "P", "P"])
        self.db.clear_day("2026-03-02", ids)
        self.assertEqual(self.db.get_day("2026-03-02"), {})

    def test_backup_and_restore(self) -> None:
        emp_id = self.db.add_employee(Employee(employee_code="X", name="X"))
        copy = self.db.backup_to(Path(self.tmp.name) / "copy.db")
        self.db.delete_employee(emp_id)
        self.db.restore_from(copy)
        self.assertEqual([e.employee_code for e in self.db.list_employees()], ["X"])


def _sample_workbook(path: Path, id_formula: bool = False) -> None:
    """Workbook in the legacy layout (date columns start at K)."""
    wb = Workbook()
    reg = wb.active
    reg.title = "Employee Registration"
    for col, header in enumerate(["#", "Employee ID", "Name", "Department", "Designation",
                                  "Contact No.", "Joining Date"], start=2):
        reg.cell(row=6, column=col, value=header)
    rows = [
        (1, 2302291, "Ghulam Ali", "Production", "Operator", "0300-1234567", datetime(2023, 2, 1)),
        (2, "EMP030", "Sara Khan", "HR", "Officer", None, "15/03/2024"),
        (3, None, "No Id Person", None, None, None, None),
    ]
    for r, values in enumerate(rows, start=7):
        for col, value in enumerate(values, start=2):
            reg.cell(row=r, column=col, value=value)

    att = wb.create_sheet("Attendance")
    first_col = 11  # K
    days = [date(2026, 1, d) for d in (1, 2, 3)]
    for i, day in enumerate(days):
        col = first_col + 2 * i
        att.cell(row=4, column=col, value="Att")
        att.cell(row=4, column=col + 1, value="OT")
        att.cell(row=5, column=col, value=day)
    # row 6 <-> registration row 7, row 7 <-> registration row 8
    if id_formula:
        att.cell(row=6, column=2, value="='Employee Registration'!C7")
        att.cell(row=7, column=2, value="='Employee Registration'!C8")
    else:
        att.cell(row=6, column=2, value=2302291.0)
        att.cell(row=7, column=2, value="EMP030")
    att.cell(row=6, column=3, value="Ghulam Ali")
    att.cell(row=6, column=11, value="p")
    att.cell(row=6, column=12, value=2)
    att.cell(row=6, column=13, value="HD")
    att.cell(row=6, column=15, value="=IF(1,\"P\",\"\")")  # formula -> ignored
    att.cell(row=7, column=11, value="off")
    att.cell(row=7, column=13, value="X")  # invalid -> skipped
    att.cell(row=7, column=16, value=30)   # OT out of range -> skipped
    wb.save(path)


class ExcelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = Database(self.dir / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def _check_import(self, id_formula: bool) -> None:
        xlsx = self.dir / "Attendance_Dashboard.xlsx"
        _sample_workbook(xlsx, id_formula=id_formula)
        result = excel_io.import_workbook(self.db, xlsx)
        self.assertEqual(result.employees_total, 2)
        self.assertEqual(result.attendance_records, 3)
        self.assertEqual(result.overtime_entries, 1)
        self.assertEqual(result.first_date_column, "K")
        self.assertEqual(result.skipped_total, 3)  # no-ID employee, invalid status, OT>24
        self.assertEqual(result.notes["formula cells ignored"], 1)
        emp = self.db.get_employee_by_code("2302291")
        self.assertIsNotNone(emp)
        self.assertEqual(emp.joining_date, "2023-02-01")
        self.assertEqual(self.db.get_employee_by_code("EMP030").joining_date, "2024-03-15")
        day1 = self.db.get_day("2026-01-01")
        self.assertEqual(day1[emp.id].status, "P")
        self.assertEqual(day1[emp.id].overtime_hours, 2.0)

        again = excel_io.import_workbook(self.db, xlsx)  # idempotent
        self.assertEqual(again.employees_added, 0)
        self.assertEqual(len(self.db.list_employees()), 2)
        self.assertEqual(len(self.db.get_records("2026-01-01", "2026-01-31")), 3)

    def test_import_plain_ids(self) -> None:
        self._check_import(id_formula=False)

    def test_import_formula_ids_fall_back_to_registration_rows(self) -> None:
        self._check_import(id_formula=True)

    def test_exports(self) -> None:
        emp_id = self.db.add_employee(Employee(employee_code="7", name="Zed", department="Ops"))
        self.db.set_status(emp_id, "2026-01-05", "P")
        self.db.set_overtime(emp_id, "2026-01-05", 1.5)
        self.db.set_status(emp_id, "2026-01-06", "HD")

        path = excel_io.export_month_register(self.db, self.dir / "m.xlsx", 2026, 1)
        ws = load_workbook(path).active
        self.assertEqual(ws["A1"].value, "Monthly Attendance Register - January 2026")
        self.assertEqual(ws.cell(row=6, column=2).value, "7")
        totals_col = 4 + 2 * 31 + 1  # after #, ID, Name, Department and 31 Att/OT pairs
        headers = [ws.cell(row=4, column=totals_col + k).value for k in range(8)]
        values = [ws.cell(row=6, column=totals_col + k).value for k in range(7)]
        self.assertEqual(headers[1], "Half Day")
        self.assertEqual(headers[5], "Days Worked")
        self.assertEqual(values, [1, 0.5, 0, 0, 0, 1.5, 1.5])  # 1 HD = 0.5 day

        emp = self.db.get_employee(emp_id)
        path = excel_io.export_employee_report(self.db, self.dir / "e.xlsx", emp, 2026, 1)
        wb = load_workbook(path)
        self.assertEqual(wb.sheetnames, ["Monthly Detail", "Year Summary"])

        counts = StatusCounts(present=1)
        rows = [excel_io.DayRow(1, "7", "Zed", "Ops", "P", "Present", 1.5, "")]
        path = excel_io.export_date_view(self.dir / "d.xlsx", date(2026, 1, 5), rows, counts, 0)
        self.assertTrue(path.exists())

        months = employee_year_summary(self.db.get_records("2026-01-01", "2026-12-31", emp_id), 2026)
        self.assertEqual((months[0].present, months[0].half_day), (1, 1))


class StockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.db = Database(self.dir / "test.db")

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def test_items_movements_and_balance(self) -> None:
        item_id = self.db.add_stock_item(
            StockItem(item_code="71000.050363.02.000.0000", name="Dac Card", min_qty=2),
            opening_qty=5, opening_date="2026-01-01",
        )
        with self.assertRaises(DatabaseError):  # duplicate code (case-insensitive)
            self.db.add_stock_item(StockItem(item_code="71000.050363.02.000.0000", name="Other"))
        out_id = self.db.add_stock_transaction(StockTransaction(
            item_id=item_id, date="2026-03-25", type=STOCK_OUT, quantity=3,
            request_no="32780", machine_no="LM-02,K10"))
        item = self.db.get_stock_item(item_id)
        self.assertEqual((item.total_in, item.total_out, item.balance), (5, 3, 2))
        self.assertEqual(item.status, "Low")  # 2 <= min 2
        self.assertEqual(item.last_date, "2026-03-25")

        tx = self.db.get_stock_transaction(out_id)
        tx.quantity = 5
        self.db.update_stock_transaction(tx)
        self.assertEqual(self.db.get_stock_item(item_id).status, "Out of stock")
        self.db.delete_stock_transaction(out_id)
        self.assertEqual(self.db.get_stock_item(item_id).balance, 5)
        with self.assertRaises(DatabaseError):
            self.db.add_stock_transaction(StockTransaction(item_id=item_id, date="2026-03-25",
                                                           type=STOCK_OUT, quantity=0))

        out = self.db.list_stock_transactions(tx_type=STOCK_OUT)
        self.assertEqual(out, [])

        # month-by-month figures: opening Jan = 5 (opening stock on 1 Jan is inside the year -> received)
        self.db.add_stock_transaction(StockTransaction(item_id=item_id, date="2025-12-31", type="IN", quantity=2))
        self.db.add_stock_transaction(StockTransaction(item_id=item_id, date="2026-03-10", type="OUT", quantity=4))
        self.db.add_stock_transaction(StockTransaction(item_id=item_id, date="2026-03-20", type="IN", quantity=1))
        months = stock_year_summary(self.db.list_stock_transactions(item_id=item_id), 2026)
        self.assertEqual((months[0].opening, months[0].received, months[0].closing), (2, 5, 7))
        self.assertEqual((months[2].opening, months[2].received, months[2].issued, months[2].closing,
                          months[2].movements), (7, 1, 4, 4, 2))
        self.assertEqual(months[11].closing, 4)
        report = stock_excel.export_item_report(self.db, self.dir / "item.xlsx",
                                                self.db.get_stock_item(item_id), 2026, 3)
        self.assertEqual(load_workbook(report).sheetnames, ["Item Report", "Year Summary"])
        self.assertEqual(len(self.db.list_stock_transactions(start="2026-01-01", end="2026-01-01")), 1)
        self.db.delete_stock_item(item_id)
        self.assertEqual(self.db.list_stock_items(), [])

    def test_import_register_like_screenshot(self) -> None:
        wb = Workbook()
        ws = wb.active
        ws.title = "Issue Register"
        ws.append(["S.No", "Date", "Locator", "Itemc Code", "Item", "Quantity", "Request No", "Machine No"])
        ws.append([None, datetime(2026, 3, 25), None, "71000.050363.02.000.0000", "Dac Card", 1, 32780, "LM-02,K10"])
        ws.append([None, datetime(2026, 5, 16), None, "71000.046500.02.000.0000",
                   "CLEANNG PAPER FOR LENSES WHATMAN", 20, 39482, "LM-22,K10"])
        ws.append([2025, datetime(2026, 8, 5), "SGS.000.000.0000.None.0000.0000.0000",
                   "70100.015983.02.000.0000", "Rf Power Transistor 841-Mrfe6Vp61K25Hr5", 5, 10492329, None])
        ws.append([2025, "30-Aug", "SGS.000.000.0000.None.0000.0000.0000",
                   "70100.015983.02.000.0000", "Rf Power Transistor 841-Mrfe6Vp61K25Hr5", 1, 10513581, None])
        ws.append([None, datetime(2026, 9, 1), None, "X1", "Bad qty", "abc", None, None])
        path = self.dir / "stock.xlsx"
        wb.save(path)

        result = stock_excel.import_stock_workbook(self.db, path, "Issue Register", STOCK_OUT)
        self.assertEqual(result.header_row, 1)
        self.assertEqual(result.items_added, 3)
        self.assertEqual(result.movements_added, 4)
        self.assertEqual(result.skipped_total, 1)  # "abc" quantity
        rf = self.db.get_stock_item_by_code("70100.015983.02.000.0000")
        self.assertEqual(rf.total_out, 6)
        self.assertEqual(rf.locator, "SGS.000.000.0000.None.0000.0000.0000")
        movements = self.db.list_stock_transactions(item_id=rf.id)
        self.assertEqual(movements[0].request_no, "10492329")
        self.assertEqual(movements[1].date, f"{date.today().year}-08-30")  # "30-Aug" -> this year

        again = stock_excel.import_stock_workbook(self.db, path, "Issue Register", STOCK_OUT)
        self.assertEqual((again.items_added, again.movements_added, again.duplicates), (0, 0, 4))

        reg = stock_excel.export_stock_register(self.dir / "reg.xlsx", self.db.list_stock_transactions())
        self.assertEqual(load_workbook(reg).active.cell(row=5, column=5).value, "Item Code")
        bal = stock_excel.export_stock_balance(self.dir / "bal.xlsx", self.db.list_stock_items())
        self.assertTrue(bal.exists())


class AssistantTests(unittest.TestCase):
    """The chat assistant must give exactly the numbers stored in the database."""

    TODAY = date(2026, 11, 26)

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.db = Database(Path(self.tmp.name) / "test.db")
        self.ahsan = self.db.add_employee(Employee(employee_code="2302291", name="Ahsan Raza"))
        self.ali1 = self.db.add_employee(Employee(employee_code="EMP030", name="Ghulam Ali"))
        self.ali2 = self.db.add_employee(Employee(employee_code="2302293", name="Ali Haider"))
        statuses = {"2026-10-01": "P", "2026-10-02": "A", "2026-10-03": "HD", "2026-10-04": "OFF",
                    "2026-11-02": "P", "2026-11-03": "P", "2026-11-04": "HD", "2026-11-05": "L",
                    "2025-12-01": "P"}
        for day, status in statuses.items():
            self.db.set_status(self.ahsan, day, status)
        self.db.set_overtime(self.ahsan, "2026-11-02", 2.5)
        self.db.set_status(self.ali1, "2026-11-26", "A")
        self.item = self.db.add_stock_item(StockItem(item_code="71000.050363.02.000.0000", name="Dac Card",
                                                     min_qty=3), opening_qty=10, opening_date="2026-01-05")
        self.db.add_stock_item(StockItem(item_code="70400.033333.02.000.0000", name="Collimator Lens"))
        self.db.add_stock_item(StockItem(item_code="71000.046500.02.000.0000", name="Cleaning paper for lenses"))
        self.db.add_stock_transaction(StockTransaction(item_id=self.item, date="2026-11-10", type="OUT",
                                                       quantity=8, request_no="32780", machine_no="LM-02,K10"))
        self.bot = Assistant(self.db)

    def tearDown(self) -> None:
        self.db.close()
        self.tmp.cleanup()

    def ask(self, question: str) -> str:
        return re.sub(r"<[^>]+>", "", self.bot.ask(question, self.TODAY).html)

    def test_employee_totals(self) -> None:
        text = self.ask("what is ahsan total present day")
        self.assertIn("November 2026: Present days: 2", text)
        self.assertIn("2026 (year to date): Present days: 3", text)
        self.assertIn("All records: Present days: 4", text)
        self.assertIn("October 2026: Absent days: 1", self.ask("ahsan absent in october"))
        self.assertIn("Half days: 1 (0.5 day)", self.ask("ahsen half day last month"))  # typo tolerated
        self.assertIn("Overtime: 2.5 hours", self.ask("overtime of 2302291 this month"))

    def test_employee_day_and_ambiguity(self) -> None:
        self.assertIn("05-Nov-2026 (Thursday): Leave", self.ask("ahsan 5 nov"))
        self.assertIn("Not marked", self.ask("ahsan today"))
        self.assertIn("More than one employee", self.ask("ali present days"))
        self.assertIn("Absent (1): Ghulam Ali", self.ask("who is absent today"))

    def test_stock_answers(self) -> None:
        text = self.ask("dac card")
        self.assertIn("Balance: 2 pcs", text)
        self.assertIn("Status: Low", text)
        self.assertIn("Total issued (November 2026): 8 pcs", self.ask("dac card issued in november"))
        self.assertIn("2 items match", self.ask("lens"))
        self.assertIn("Dac Card", self.ask("low stock"))
        self.assertIn("Request 32780: 1 movement", self.ask("request 32780"))
        self.assertIn("total qty 8", self.ask("machine LM-02"))
        self.assertIn("could not find", self.ask("xyz"))


if __name__ == "__main__":
    unittest.main()
