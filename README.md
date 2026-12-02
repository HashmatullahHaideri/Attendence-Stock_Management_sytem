# Attendance Manager

A Windows desktop app for employee attendance and overtime tracking, built with
Python 3.11+, PyQt5 and SQLite. It ships as a normal Windows installer, built
with PyInstaller and Inno Setup.

| Page | What it does |
|---|---|
| **Dashboard** | Pick one employee with search-as-you-type (name or ID). See their info, month summary cards, a daily detail table, a year summary, a monthly chart and an Excel export. |
| **Daily Attendance** | Mark every active employee for one date. Keyboard keys P/A/L/H/O, overtime spin boxes, remarks, *Mark all Present*, *Mark all OFF*, *Copy from previous day*, *Clear day*. |
| **Monthly Register** | An Excel-style grid with Att/OT columns for each day. Cells edit in place, with totals, frozen ID/Name columns, today in orange, Sundays in grey, and an Excel export. |
| **Date View** | Pick a date on the calendar to see everyone for that day, with counters, status and department filters, and an Excel export. |
| **Employees** | Add, edit, deactivate/activate or delete employees, with search and validation. |
| **Settings** | Data folder, backup now, restore, import from Excel, and About. |

Everything saves the moment you change it. There is no Save button.

When the app starts, a popup asks which module to open: **Attendance** or **Stock**
(press `1` or `2`, or click). Each module has a **Switch module** button at the bottom of
its sidebar that brings the popup back.

### Ask Assistant (chat)

Both modules have an **Ask Assistant** page. Type a question in plain words and the assistant
answers from your data. It works **offline**: no internet or AI service is used, and the numbers
come from the same calculations as the dashboards, so they are exact.

| You type | You get |
|---|---|
| `what is ahsan total present day` | Present days this month, this year and in all records |
| `ahsan absent in october`, `overtime of 2302291 this year`, `ahsan attendance %` | That number for that period |
| `was sara present yesterday`, `ahsan 5 nov` | That day's status, overtime and remarks |
| `who is absent today`, `not marked today`, `total overtime this month` | Team lists and totals |
| `dac card` (just an item name), `lens` (part of a name) | Balance, status, locator, totals, last movement, or a list of matching items |
| `dac card issued in november`, `rf transistor history`, `where is dac card` | Issues or receipts for that period, movement history, or the locator |
| `low stock`, `out of stock`, `machine LM-02`, `request 32780`, `stock this month` | Stock lists and lookups |

* **Names:** the assistant matches employee names or IDs and item names or codes, and allows small
  typos such as `ahsen`. If a name matches more than one employee, it asks which one you mean.
* **Periods:** it understands `today`, `yesterday`, a date (`5 nov`, `05/11/2026`), a month
  (`october`, `nov 2025`), `this/last month`, `this/last year`, `this week`, a year (`2025`) and
  `all time`.
* **Input box:** press ↑ / ↓ to bring back earlier questions, and click a suggestion chip to ask it.

### Stock module

| Page | What it does |
|---|---|
| **Dashboard** | Total items, items in stock, low stock, out of stock, and quantities issued and received this month. Shows which items need attention and the latest movements, with quick **Stock Out**, **Stock In** and **Add item** buttons. |
| **Stock Register** | Every movement, laid out like your Excel register: S.No, Date, Type, Locator, Item Code, Item, Quantity, Request No, Machine No, Reference, Remarks. You can add a Stock Out (issue) or Stock In (receive), edit, and delete one or several rows. Filter by period, type or search text. Import from and export to Excel. |
| **Items & Balance** | The item list with Total In, Total Out, **Balance** (In − Out), last movement and a status: OK, Low (at or below the minimum) or Out of stock. Add, edit or delete items. Record Stock In / Out for the selected item, see its **History** with a running balance, and export the stock list. |
| **Settings** | Backup and restore (shared with Attendance), plus import of your stock sheet. |

* A new item can be given an **opening quantity**, which is recorded as a Stock In.
* If you issue more than is in stock, the app warns you first and only continues if you confirm.
* An item that is no longer used can be made **inactive** instead of deleted, so its history is kept.

**Importing your stock sheet** (Settings → Import from Excel…, or the button on the Stock Register):

* Choose the sheet, then choose whether its rows are **Stock Out** (issued) or **Stock In** (received).
* The header row is found automatically by its column names: Date, Locator, Item Code (or "Itemc Code"),
  Item, Quantity, Request No, Machine No. Optional columns are Type (In/Out), Unit, Reference and Remarks.
* Items that don't exist yet are created from the Item Code, Item and Locator columns.
* A date without a year, such as `30-Aug`, is taken as the current year.
* Rows that were already imported are skipped, so importing the same sheet twice creates no duplicates.

---

## 1. Run from source

```bat
cd attendance_app
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
python main.py
```

Run the tests with `python -m unittest discover -s tests -v`.

## 2. Build the .exe and the installer

Requirements:

* Python 3.11 or newer, 64-bit (from python.org, with "Add to PATH" ticked)
* [Inno Setup 6.3+](https://jrsoftware.org/isdl.php), only needed for the installer step

Then double-click **`build.bat`**, or run it from a command prompt. It does the
following:

1. creates `.venv` and installs `requirements.txt`
2. generates the icons if they are missing (`tools/make_icons.py`)
3. runs the unit tests
4. runs PyInstaller with `attendance_app.spec`, which writes `dist\AttendanceManager\AttendanceManager.exe`
5. runs Inno Setup with `installer.iss`, which writes `installer_output\AttendanceManager_Setup_<version>.exe`

If Inno Setup is not installed, the script stops after step 4 and tells you so.
To use a specific Python, set it first: `set PYTHON=C:\Python311\python.exe` and then run `build.bat`.

To release a new version, change `APP_VERSION` in `app/config.py`. The window
title, the About box and the installer file name all read it from there.

### Manual build commands

```bat
.venv\Scripts\python -m PyInstaller --noconfirm --clean attendance_app.spec
"C:\Program Files (x86)\Inno Setup 6\ISCC.exe" /DMyAppVersion=1.0.0 installer.iss
```

## 3. Where data is stored

| What | Location |
|---|---|
| Database | `%APPDATA%\AttendanceManager\attendance.db` |
| Backups | `%APPDATA%\AttendanceManager\backups\` |
| Log file | `%APPDATA%\AttendanceManager\logs\app.log` |

* The database is kept outside Program Files, which is read-only, and is created on first run.
* Each Windows user has their own database.
* Uninstalling the app leaves this folder in place, so reinstalling keeps every record.
* The window size and position, last page and last export folder are stored with `QSettings` in the registry, under `HKCU\Software\AttendanceManager`.
* For testing, or for a portable setup, set the environment variable
  `ATTENDANCE_DATA_DIR` to use a different folder.

### Backups

* At start-up the app copies the database to `backups\attendance_YYYY-MM-DD.db`.
  This happens once per day, so that file always holds the state from *before* that day's work.
* **Settings → Backup now** writes `attendance_YYYY-MM-DD_HHMMSS_manual.db`.
* Before an import or a restore, the app writes a safety copy first, tagged `before-import` or `before-restore`.
* The newest 30 backups are kept and older ones are deleted.
* **Settings → Restore from backup…** checks the chosen file, saves the current
  data as a safety copy, then replaces the data.

## 4. Attendance rules

| Code | Meaning | Colour |
|---|---|---|
| P | Present | green |
| A | Absent | red |
| L | Leave | amber |
| HD | Half Day | teal |
| OFF | Off day | purple |

* **Half Day** totals are shown in days: each half day counts as 0.5, so 2 half days = 1 day.
  (On the Daily Attendance and Date View counters, "Half Day" is the number of *people* on a half day that date.)
* **Days Worked** = Present + 0.5 × Half Day. Half days are not counted as absences.
* **Attendance %** = (Present + 0.5 × Half Day) ÷ (Present + Half Day + Absent + Leave).
  OFF days are left out. When the divisor is 0, the app shows "-".
* A past date (or today) with no record shows **Not marked**. Future dates are blank.
* Overtime is 0–24 hours, in 0.5-hour steps in the spin boxes.
* Inactive employees are hidden from daily marking. They still appear in the
  Monthly Register and Date View for any period where they have attendance, and on the Dashboard.

### Keyboard shortcuts

* **Daily Attendance:** select a row, then type `P`, `A`, `L`, `H` (Half Day) or `O` (Off).
  The status is saved and the next row is selected. `Del` clears the status.
  Double-click a Remarks cell, or press `F2`, to type a remark.
* **Monthly Register:** in an Att cell, type `P`/`A`/`L`/`H`/`O`. In an OT cell, type the hours.
  If you select several Att cells, one key sets all of them. `Del` clears the selected cells.
* **Anywhere:** `Ctrl+1` … `Ctrl+6` switch between pages.

## 5. Importing your existing Excel workbook

Go to **Settings → Import from Excel…** and choose `Attendance_Dashboard.xlsx`.
The import runs in the background with a progress bar. When it finishes, it shows
a summary such as *Imported X employees, Y attendance records, Z overtime entries,
N skipped*, with the reason for each skipped item.

The workbook needs this layout:

* **Employee Registration**: header in row 6, data from row 7.
  The columns are B `#`, C Employee ID, D Name, E Department, F Designation, G Contact No., H Joining Date.
  Employee IDs are always stored as text, so `2302291.0` becomes `2302291`.
* **Attendance**: data from row 6. Attendance row N belongs to registration row N+1.
  * Column B is the Employee ID, used for matching. If B is a formula with no saved value, the importer uses the registration row instead.
  * Row 4 holds the `Att`/`OT` labels. The first date column is found automatically (K, or J in older versions).
  * Hidden row 5 holds the real dates.
* Formula cells and blank cells in the grid are ignored. Status text is changed to upper case, and
  `H` and `O` are accepted as Half Day and Off.
* Employees are matched by ID and attendance by employee and date, so running the import twice
  creates no duplicates. A blank cell in the workbook never wipes data you already have.

> **Tip:** if the dates in row 5 are formulas, open the workbook in Excel and save it
> once before importing. That stores the calculated dates in the file, where the importer can read them.

## 6. Excel exports

Every export is a formatted `.xlsx` file with bold navy headers, colour-coded statuses
and auto-sized columns:

* **Monthly Register**: the full Att/OT grid with totals, frozen panes and a legend
* **Employee report**: the month detail plus a *Year Summary* sheet
* **Date View**: one day's attendance, exactly as filtered on screen

## 7. Project layout

```
attendance_app/
  main.py                    entry point (logging, styles, start-up backup)
  app/
    config.py                app name, version, paths
    database.py              all SQLite access (parameterised queries only)
    models.py                Employee / AttendanceRecord dataclasses, status codes & colours
    ui/
      main_window.py         sidebar navigation, header, status bar
      dashboard_page.py      single-employee dashboard
      attendance_page.py     daily marking
      monthly_register_page.py
      date_view_page.py
      registration_page.py   employees list + add/edit dialog
      settings_page.py       backup/restore/import/about (import runs in a QThread)
      widgets.py             stat cards, grouped header, bar chart, helpers
      module_chooser.py      start-up popup: Attendance or Stock
      assistant_page.py      Ask Assistant chat screen (both modules)
      stock/                 stock module: window, dashboard, register, items, dialogs
    services/
      excel_io.py            Excel import + formatted exports (attendance)
      stock_excel.py         stock sheet import + register / balance exports
      assistant.py           offline question answering for the chat
      backup.py              automatic / manual backups
      reports.py             monthly / yearly calculations
    resources/               icon.ico, icon.png, style.qss
  tests/test_core.py         unit tests (database, reports, import/export)
  tools/make_icons.py        regenerates the icons
  requirements.txt
  attendance_app.spec        PyInstaller (one-folder)
  installer.iss              Inno Setup 6
  build.bat                  one-click build
```

## 8. Troubleshooting

* **"File in use" during an export or import:** close the workbook in Excel and try again.
* **The app shows an error dialog:** the full details are in `%APPDATA%\AttendanceManager\logs\app.log`.
* **Antivirus flags the new .exe:** this sometimes happens with unsigned PyInstaller builds.
  Sign the executable, or add an exception.
