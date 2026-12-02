"""Offline assistant: answers plain-language questions about attendance and stock.

Everything is computed directly from the database with the same rules as the
rest of the app, so answers are exact.  No internet / AI service is used.

How a question is understood
----------------------------
1. Employees and stock items mentioned in the text are found (by ID / item
   code, full name, or individual words, tolerant of small typos).
2. The matched names are removed and the rest is searched for a period:
   today, yesterday, a date ("5 nov", "05/11/2026"), a month ("october",
   "nov 2026"), this/last month, this/last year, this week, a year ("2025"),
   or "all time / overall / till date".
3. Keywords pick what to report (present, absent, leave, half day, off,
   overtime, attendance %, days worked; balance, issued, received, history,
   locator, low stock, out of stock, machine, request).

Answers are small HTML snippets (bold, line breaks, simple tables) for a
``QTextBrowser``.
"""
from __future__ import annotations

import calendar
import difflib
import html
import re
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Iterable, Optional

from app.database import Database
from app.models import (
    STOCK_IN,
    STOCK_OUT,
    STOCK_TYPE_LABELS,
    Employee,
    StockItem,
    format_hours,
    format_qty,
)
from app.services.reports import StatusCounts, format_days, status_text, summarize

# --------------------------------------------------------------------------- #
# Text helpers
# --------------------------------------------------------------------------- #
MONTH_WORDS = {
    **{name.lower(): i for i, name in enumerate(calendar.month_name) if name},
    **{name.lower(): i for i, name in enumerate(calendar.month_abbr) if name},
    "sept": 9,
}
_MONTH_RE = (
    r"(january|february|march|april|june|july|august|september|october|november|december|"
    r"jan|feb|mar|apr|may|jun|jul|aug|sept|sep|oct|nov|dec)"
)

#: words that never identify an employee or an item
STOP_WORDS = set(
    """
    a an the of for in on at to is are was were be been am do does did has have had what whats what's
    which who whom whose how many much show tell me give list my our please kindly check find total
    number count days day present absent absence leave leaves half halfday hd off holiday holidays
    overtime ot hours hour hrs extra attendance percent percentage rate worked working summary report
    status employee employees staff today yesterday this last previous month year week all time overall
    till date ever so far current stock balance available quantity qty left remaining item items issued
    issue issues consumed used received receive receipt purchased inward history movements movement
    transactions log where locator location low out in machine request req and or with by from than
    detail details info information about any
    """.split()
)

ATTENDANCE_WORDS = re.compile(
    r"\b(present|absent|absence|leave|leaves|half\s*-?\s*days?|halfday|hd|off\s*days?|overtime|ot|"
    r"attendance|percent|percentage|worked|working days|employee|employees|staff|marked|unmarked|pending)\b|%"
)
STOCK_WORDS = re.compile(
    r"\b(stock|balance|available|quantity|qty|item|items|issued|issue|consumed|received|receive|"
    r"receipt|purchased|inward|locator|location|machine|request|req|history|movements?|remaining|left)\b"
)


def normalize(text: str) -> str:
    """Lower-case, keep letters/digits/dots/dashes, single spaces."""
    text = text.lower().replace("’", "'")
    text = re.sub(r"[^a-z0-9.\-%/' ]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _words(text: str) -> list[str]:
    return [w.strip(".-'") for w in text.split() if w.strip(".-'")]


def _similar(a: str, b: str) -> bool:
    """Typo-tolerant word match (``ahsen`` ~ ``ahsan``)."""
    if a == b:
        return True
    if len(a) < 4 or len(b) < 4:
        return False
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.8


def _esc(value: object) -> str:
    return html.escape(str(value))


def _fmt_date(day: date) -> str:
    return day.strftime("%d-%b-%Y")


def _table(headers: Iterable[str], rows: Iterable[Iterable[object]]) -> str:
    head = "".join(f"<th align='left' style='padding:2px 8px'>{_esc(h)}</th>" for h in headers)
    body = "".join(
        "<tr>" + "".join(f"<td style='padding:2px 8px'>{_esc(c)}</td>" for c in row) + "</tr>"
        for row in rows
    )
    return (f"<table cellspacing='0' style='margin-top:4px' border='1' bordercolor='#D0D7E5'>"
            f"<tr style='background:#DDEBF7'>{head}</tr>{body}</table>")


# --------------------------------------------------------------------------- #
# Periods
# --------------------------------------------------------------------------- #
@dataclass
class Period:
    """A date range; ``None`` bounds mean open-ended."""

    start: Optional[date]
    end: Optional[date]
    label: str

    @property
    def is_single_day(self) -> bool:
        return self.start is not None and self.start == self.end

    def iso(self) -> tuple[Optional[str], Optional[str]]:
        return (self.start.isoformat() if self.start else None, self.end.isoformat() if self.end else None)

    def contains(self, iso_day: str) -> bool:
        start, end = self.iso()
        return (start is None or iso_day >= start) and (end is None or iso_day <= end)


def _month_period(year: int, month: int) -> Period:
    last = calendar.monthrange(year, month)[1]
    return Period(date(year, month, 1), date(year, month, last), f"{calendar.month_name[month]} {year}")


def _safe_date(year: int, month: int, day: int) -> Optional[date]:
    try:
        return date(year, month, day)
    except ValueError:
        return None


def parse_period(text: str, today: date) -> tuple[Optional[Period], str]:
    """Find a period in ``text`` (already normalised). Returns (period, text without it)."""

    def cut(match: re.Match) -> str:
        return (text[: match.start()] + " " + text[match.end():]).strip()

    patterns: list[tuple[str, object]] = [
        (r"\b(all time|overall|till date|till now|up to date|so far|ever|lifetime|since joining)\b",
         lambda m: Period(None, None, "all records")),
        (r"\btoday\b", lambda m: Period(today, today, f"today ({_fmt_date(today)})")),
        (r"\byesterday\b", lambda m: Period(today - timedelta(days=1), today - timedelta(days=1),
                                            f"yesterday ({_fmt_date(today - timedelta(days=1))})")),
        (r"\b(this|current) week\b", lambda m: Period(today - timedelta(days=today.weekday()), today, "this week")),
        (r"\b(last|previous) week\b", lambda m: Period(
            today - timedelta(days=today.weekday() + 7), today - timedelta(days=today.weekday() + 1), "last week")),
        (r"\b(this|current) month\b", lambda m: _month_period(today.year, today.month)),
        (r"\b(last|previous) month\b", lambda m: _month_period(
            *((today.year, today.month - 1) if today.month > 1 else (today.year - 1, 12)))),
        (r"\b(this|current) year\b", lambda m: Period(date(today.year, 1, 1), date(today.year, 12, 31), str(today.year))),
        (r"\b(last|previous) year\b", lambda m: Period(
            date(today.year - 1, 1, 1), date(today.year - 1, 12, 31), str(today.year - 1))),
        # 2026-11-05
        (r"\b(20\d{2})-(\d{1,2})-(\d{1,2})\b", lambda m: _day(int(m[1]), int(m[2]), int(m[3]))),
        # 05/11/2026, 5-11-26, 5.11
        (r"\b(\d{1,2})[/.\-](\d{1,2})(?:[/.\-](\d{2,4}))?\b", lambda m: _day(
            _year(m[3], today), int(m[2]), int(m[1]))),
        # 5 nov 2026, 5th of november
        (r"\b(\d{1,2})(?:st|nd|rd|th)?\s+(?:of\s+)?" + _MONTH_RE + r"\b\.?(?:\s*,?\s*(20\d{2}))?",
         lambda m: _day(_year(m[3], today, MONTH_WORDS[m[2]]), MONTH_WORDS[m[2]], int(m[1]))),
        # nov 5 2026
        (r"\b" + _MONTH_RE + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?!\d)(?:\s*,?\s*(20\d{2}))?",
         lambda m: _day(_year(m[3], today, MONTH_WORDS[m[1]]), MONTH_WORDS[m[1]], int(m[2]))),
        # november 2026 / november
        (r"\b" + _MONTH_RE + r"\b(?:\s*,?\s*(20\d{2}))?",
         lambda m: _month_period(_year(m[2], today, MONTH_WORDS[m[1]]), MONTH_WORDS[m[1]])),
        # 2025
        (r"\b(20\d{2})\b", lambda m: Period(date(int(m[1]), 1, 1), date(int(m[1]), 12, 31), m[1])),
    ]
    for pattern, build in patterns:
        match = re.search(pattern, text)
        if match:
            period = build(match)  # type: ignore[operator]
            if period is not None:
                return period, cut(match)
    return None, text


def _year(raw: Optional[str], today: date, month: Optional[int] = None) -> int:
    """Explicit year, or the current year (last year if that month is still in the future)."""
    if raw:
        year = int(raw)
        return year + 2000 if year < 100 else year
    if month is not None and month > today.month:
        return today.year - 1
    return today.year


def _day(year: int, month: int, day: int) -> Optional[Period]:
    found = _safe_date(year, month, day)
    return Period(found, found, _fmt_date(found)) if found else None


# --------------------------------------------------------------------------- #
# Entity matching
# --------------------------------------------------------------------------- #
@dataclass
class Match:
    score: float
    obj: object
    text: str = ""  # matched text to remove from the question


def _match_employees(query: str, employees: list[Employee]) -> list[Match]:
    words = [w for w in _words(query) if w not in STOP_WORDS]
    matches: list[Match] = []
    for emp in employees:
        code = emp.employee_code.casefold()
        name = normalize(emp.name)
        if len(code) >= 3 and re.search(rf"(?<![\w.]){re.escape(code)}(?![\w.])", query):
            matches.append(Match(100, emp, code))
            continue
        if name and re.search(rf"\b{re.escape(name)}\b", query):
            matches.append(Match(90 + len(name) / 100, emp, name))
            continue
        name_words = [w for w in name.split() if len(w) >= 3]
        hits = [w for w in words if any(_similar(w, nw) for nw in name_words)]
        if hits:
            exact = sum(1 for w in hits if w in name_words)
            matches.append(Match(40 + 15 * len(hits) + 5 * exact, emp, " ".join(hits)))
    return sorted(matches, key=lambda m: -m.score)


def _match_items(query: str, items: list[StockItem]) -> list[Match]:
    words = [w for w in _words(query) if w not in STOP_WORDS and not re.fullmatch(r"\d{1,3}", w)]
    phrase = " ".join(words)
    matches: list[Match] = []
    for item in items:
        code = item.item_code.casefold()
        name = normalize(item.name)
        if len(code) >= 4 and code in query:
            matches.append(Match(100, item, code))
            continue
        if name and re.search(rf"\b{re.escape(name)}\b", query):
            matches.append(Match(90 + len(name) / 100, item, name))
            continue
        if not words:
            continue
        if len(phrase) >= 3 and phrase in name:
            matches.append(Match(75 + len(phrase) / 100, item, phrase))
            continue
        name_words = name.split()
        hits = [w for w in words if len(w) >= 3 and any(nw.startswith(w) or _similar(w, nw) for nw in name_words)]
        if hits:
            matches.append(Match(30 + 40 * len(hits) / len(words), item, " ".join(hits)))
    return sorted(matches, key=lambda m: -m.score)


def _top(matches: list[Match], tolerance: float = 0.5) -> list[Match]:
    """All matches that tie with the best score."""
    if not matches:
        return []
    best = matches[0].score
    return [m for m in matches if best - m.score <= tolerance]


def _remove(text: str, fragments: Iterable[str]) -> str:
    for fragment in fragments:
        if fragment:
            text = text.replace(fragment, " ")
    return re.sub(r"\s+", " ", text).strip()


# --------------------------------------------------------------------------- #
# Assistant
# --------------------------------------------------------------------------- #
ATT_METRICS = (
    ("half_day", r"half\s*-?\s*days?|halfday|\bhd\b"),
    ("present", r"\bpresen(t|ce)\b"),
    ("absent", r"\babsen(t|ce|ces)\b"),
    ("leave", r"\bleaves?\b"),
    ("off", r"\boff\b|\bholidays?\b"),
    ("overtime", r"over\s*time|\bot\b|extra hours"),
    ("percentage", r"percent|%|attendance rate"),
    ("worked", r"\bworked\b|working days"),
)
METRIC_LABELS = {
    "present": "Present days", "absent": "Absent days", "leave": "Leave days",
    "half_day": "Half days", "off": "Off days", "overtime": "Overtime", "percentage": "Attendance %",
    "worked": "Days worked",
}

HELP = (
    "I can answer questions about <b>attendance</b> and <b>stock</b> from your data. Examples:<br>"
    "• <i>ahsan total present days</i> · <i>ahsan absent in october</i> · <i>overtime of 2302291 this year</i><br>"
    "• <i>was sara present yesterday</i> · <i>ahsan attendance %</i> · <i>who is absent today</i><br>"
    "• <i>dac card</i> (just an item name) · <i>lens</i> · <i>dac card issued in november</i><br>"
    "• <i>rf transistor history</i> · <i>low stock</i> · <i>out of stock</i> · <i>machine LM-02</i> · "
    "<i>request 32780</i>"
)


@dataclass
class Answer:
    html: str
    suggestions: list[str] = field(default_factory=list)


class Assistant:
    """Answers one question at a time. Create once; it re-reads the DB per question."""

    def __init__(self, db: Database) -> None:
        self.db = db

    # ------------------------------------------------------------- dispatch
    def ask(self, question: str, today: Optional[date] = None) -> Answer:
        today = today or date.today()
        query = normalize(question)
        if not query:
            return Answer(HELP)
        if re.fullmatch(r"(hi|hello|hey|salam|assalam.*|aoa|help|\?|what can you do.*)", query):
            return Answer("Hello! " + HELP)

        employees = self.db.list_employees()
        items = self.db.list_stock_items()
        emp_matches = _match_employees(query, employees)
        item_matches = _match_items(query, items)

        wants_attendance = bool(ATTENDANCE_WORDS.search(query))
        wants_stock = bool(STOCK_WORDS.search(query))
        emp_score = emp_matches[0].score + (15 if wants_attendance else 0) if emp_matches else 0
        item_score = item_matches[0].score + (15 if wants_stock else 0) if item_matches else 0

        # Stock lists / lookups that need no item name
        if re.search(r"\bout of stock\b", query):
            return self._stock_list("Out of stock", items)
        if re.search(r"\blow stock\b|\bshort(age)?\b|\breorder\b", query) and item_score < 80:
            return self._stock_list("Low", items)
        machine = re.search(r"\b(?:machine|m/c|mc)\b\.?\s*(?:no\.?\s*|number\s*)?([a-z]*[\-]?\d[a-z0-9\-,/]*)", query)
        if machine and item_score < 90:
            return self._machine(machine.group(1), query, today)
        request = re.search(r"\b(?:request|req)\b\.?\s*(?:no\.?\s*|number\s*|#\s*)?([a-z0-9\-/]*\d[a-z0-9\-/]*)", query)
        if request and item_score < 90:
            return self._request(request.group(1))

        if emp_score >= 45 and emp_score >= item_score:
            top = _top(emp_matches)
            if len(top) > 1 and top[0].score < 90:
                return self._which_employee(top, query)
            rest = _remove(query, [top[0].text])
            return self._employee(top[0].obj, rest, today)  # type: ignore[arg-type]
        if item_score >= 40:
            top = _top(item_matches, tolerance=0.01 if item_matches[0].score >= 90 else 0.5)
            rest = _remove(query, [top[0].text])
            if len(top) > 1:
                return self._item_list(query, [m.obj for m in top], rest, today)  # type: ignore[misc]
            return self._item(top[0].obj, rest, today)  # type: ignore[arg-type]

        # No name recognised
        if wants_attendance:
            return self._team(query, today)
        if wants_stock:
            return self._stock_overview(items, query, today)
        names = [e.name for e in employees] + [i.name for i in items]
        guess = difflib.get_close_matches(question.strip(), names, n=3, cutoff=0.5)
        hint = ("<br>Did you mean: " + ", ".join(f"<i>{_esc(g)}</i>" for g in guess) + "?") if guess else ""
        return Answer(f"Sorry, I could not find an employee or item matching “{_esc(question.strip())}”.{hint}"
                      f"<br><br>{HELP}", suggestions=guess)

    # ------------------------------------------------------------ attendance
    @staticmethod
    def _metrics(text: str) -> list[str]:
        found = [key for key, pattern in ATT_METRICS if re.search(pattern, text)]
        if "half_day" in found and "present" in found and re.search(r"half\s*-?\s*day\s+present", text):
            found.remove("present")
        return found

    def _counts(self, emp_id: int, period: Period) -> StatusCounts:
        start, end = period.iso()
        records = self.db.get_records(start or "0000-01-01", end or "9999-12-31", employee_id=emp_id)
        return summarize(records)

    @staticmethod
    def _metric_value(counts: StatusCounts, metric: str) -> str:
        return {
            "present": str(counts.present),
            "absent": str(counts.absent),
            "leave": str(counts.leave),
            "half_day": f"{counts.half_day} ({format_days(counts.half_day_days)} day)",
            "off": str(counts.off),
            "overtime": f"{format_hours(counts.overtime) or '0'} hours",
            "percentage": counts.percentage_text,
            "worked": format_days(counts.worked_days),
        }[metric]

    @staticmethod
    def _summary_line(counts: StatusCounts) -> str:
        return (
            f"Present <b>{counts.present}</b> · Half Day <b>{counts.half_day}</b> "
            f"({format_days(counts.half_day_days)} day) · Absent <b>{counts.absent}</b> · "
            f"Leave <b>{counts.leave}</b> · Off <b>{counts.off}</b> · "
            f"Days worked <b>{format_days(counts.worked_days)}</b> · "
            f"Overtime <b>{format_hours(counts.overtime) or '0'} h</b> · "
            f"Attendance <b>{counts.percentage_text}</b>"
        )

    def _employee(self, emp: Employee, rest: str, today: date) -> Answer:
        assert emp.id is not None
        period, rest = parse_period(rest, today)
        metrics = self._metrics(rest)
        who = f"<b>{_esc(emp.name)}</b> ({_esc(emp.employee_code)})"
        if emp.department:
            who += f" · {_esc(emp.department)}"
        if not emp.active:
            who += " · <i>inactive</i>"

        if period is not None and period.is_single_day:
            day = period.start
            assert day is not None
            record = self.db.get_day(day.isoformat()).get(emp.id)
            status = record.status if record else None
            text = status_text(status, day, today) or "not marked yet (future date)"
            line = f"{who}<br>{_fmt_date(day)} ({day:%A}): <b>{_esc(text)}</b>"
            if record and record.overtime_hours:
                line += f" · Overtime <b>{format_hours(record.overtime_hours)} h</b>"
            if record and record.remarks:
                line += f" · Remarks: {_esc(record.remarks)}"
            return Answer(line)

        periods = [period] if period is not None else self._default_periods(emp, today)
        lines = [who]
        for p in periods:
            counts = self._counts(emp.id, p)
            if metrics:
                values = " · ".join(f"{METRIC_LABELS[m]}: <b>{self._metric_value(counts, m)}</b>" for m in metrics)
                lines.append(f"{_esc(p.label.capitalize())}: {values}")
            else:
                lines.append(f"<u>{_esc(p.label.capitalize())}</u><br>{self._summary_line(counts)}")
        return Answer("<br>".join(lines))

    def _default_periods(self, emp: Employee, today: date) -> list[Period]:
        """No period asked: this month, this year and (if older data exists) all records."""
        periods = [_month_period(today.year, today.month),
                   Period(date(today.year, 1, 1), date(today.year, 12, 31), f"{today.year} (year to date)")]
        older = self.db.get_records("0000-01-01", f"{today.year - 1}-12-31", employee_id=emp.id)
        if older:
            periods.append(Period(None, None, "all records"))
        return periods

    def _which_employee(self, matches: list[Match], query: str) -> Answer:
        options = [m.obj for m in matches][:8]
        rest = _remove(query, [matches[0].text])
        lines = "".join(f"<br>• {_esc(e.name)} ({_esc(e.employee_code)})" for e in options)  # type: ignore[attr-defined]
        suggestions = [f"{e.employee_code} {rest}".strip() for e in options]  # type: ignore[attr-defined]
        return Answer(f"More than one employee matches. Which one do you mean?{lines}", suggestions)

    def _team(self, query: str, today: date) -> Answer:
        period, rest = parse_period(query, today)
        period = period or Period(today, today, f"today ({_fmt_date(today)})")
        metrics = self._metrics(rest)
        start, end = period.iso()
        if period.is_single_day:
            assert period.start is not None
            employees = self.db.employees_for_period(start, end)
            records = self.db.get_day(start)  # type: ignore[arg-type]
            groups: dict[str, list[str]] = {}
            for emp in employees:
                rec = records.get(emp.id)
                label = status_text(rec.status if rec else None, period.start, today) or "Not marked"
                groups.setdefault(label, []).append(emp.name)
            wanted = {
                "present": "Present", "absent": "Absent", "leave": "Leave", "half_day": "Half Day", "off": "Off",
            }
            asked = [wanted[m] for m in metrics if m in wanted]
            if re.search(r"not marked|unmarked|pending", rest):
                asked.append("Not marked")
            header = f"<b>Attendance {_esc(period.label)}</b> · {len(employees)} employees"
            counts = " · ".join(f"{k}: <b>{len(v)}</b>" for k, v in sorted(groups.items()))
            if not asked:
                return Answer(f"{header}<br>{counts or 'No employees.'}")
            parts = [header, counts]
            for label in asked:
                names = groups.get(label, [])
                parts.append(f"<b>{label}</b> ({len(names)}): " + (_esc(", ".join(names)) if names else "none"))
            return Answer("<br>".join(parts))

        # Several days: totals for everybody + top 5 for the metric asked
        records = self.db.get_records(start or "0000-01-01", end or "9999-12-31")
        employees = {e.id: e for e in self.db.list_employees()}
        per_emp: dict[int, StatusCounts] = {}
        for rec in records:
            per_emp.setdefault(rec.employee_id, StatusCounts()).add_record(rec)
        total = StatusCounts()
        for counts in per_emp.values():
            total.merge(counts)
        lines = [f"<b>All employees · {_esc(period.label)}</b>", self._summary_line(total)]
        metric = next((m for m in metrics if m != "percentage"), None)
        if metric and per_emp:
            key = {"present": lambda c: c.present, "absent": lambda c: c.absent, "leave": lambda c: c.leave,
                   "half_day": lambda c: c.half_day, "off": lambda c: c.off, "overtime": lambda c: c.overtime,
                   "worked": lambda c: c.worked_days}[metric]
            ranked = sorted(per_emp.items(), key=lambda kv: -key(kv[1]))[:5]
            rows = [(employees[eid].name if eid in employees else eid, self._metric_value(c, metric))
                    for eid, c in ranked if key(c)]
            if rows:
                lines.append(f"Top {len(rows)} by {METRIC_LABELS[metric].lower()}:" + _table(("Employee", METRIC_LABELS[metric]), rows))
        return Answer("<br>".join(lines))

    # ----------------------------------------------------------------- stock
    @staticmethod
    def _stock_intent(text: str) -> str:
        if re.search(r"\b(history|movements?|transactions?|log|ledger)\b", text):
            return "history"
        if re.search(r"\b(issued|issue|issues|consumed|consumption|used|stock out)\b", text):
            return "issued"
        if re.search(r"\b(received|receive|receipt|receipts|purchased|purchase|inward|stock in)\b", text):
            return "received"
        if re.search(r"\b(where|locator|location|rack|bin)\b", text):
            return "locator"
        return "info"

    def _item(self, item: StockItem, rest: str, today: date) -> Answer:
        assert item.id is not None
        period, rest = parse_period(rest, today)
        intent = self._stock_intent(rest)
        unit = f" {_esc(item.unit)}" if item.unit else ""
        head = f"<b>{_esc(item.name)}</b> ({_esc(item.item_code)})"
        if intent == "locator":
            return Answer(f"{head}<br>Locator: <b>{_esc(item.locator or 'not set')}</b> · "
                          f"Balance <b>{format_qty(item.balance)}{unit}</b>")

        start, end = period.iso() if period else (None, None)
        movements = self.db.list_stock_transactions(start, end, item_id=item.id)
        if intent in ("issued", "received"):
            kind = STOCK_OUT if intent == "issued" else STOCK_IN
            chosen = [m for m in movements if m.type == kind]
            label = period.label if period else "all records"
            qty = sum(m.quantity for m in chosen)
            word = "issued" if kind == STOCK_OUT else "received"
            lines = [f"{head}<br>Total {word} ({_esc(label)}): <b>{format_qty(qty)}{unit}</b> "
                     f"in {len(chosen)} movement(s) · Current balance <b>{format_qty(item.balance)}{unit}</b>"]
            if chosen:
                rows = [(_fmt_date(date.fromisoformat(m.date)), format_qty(m.quantity), m.request_no or "-",
                         m.machine_no or "-") for m in chosen[-10:]]
                lines.append(("Last 10:" if len(chosen) > 10 else "Movements:")
                             + _table(("Date", "Qty", "Request No", "Machine No"), rows))
            return Answer("<br>".join(lines))
        if intent == "history" or period is not None:
            label = period.label if period else "last 15 movements"
            shown = movements[-15:]
            if not shown:
                return Answer(f"{head}<br>No movements ({_esc(label)}). Balance <b>{format_qty(item.balance)}{unit}</b>.")
            rows = [(_fmt_date(date.fromisoformat(m.date)), STOCK_TYPE_LABELS[m.type], format_qty(m.quantity),
                     m.request_no or "-", m.machine_no or "-") for m in shown]
            received = sum(m.quantity for m in movements if m.type == STOCK_IN)
            issued = sum(m.quantity for m in movements if m.type == STOCK_OUT)
            return Answer(
                f"{head} · {_esc(label)}<br>Received <b>{format_qty(received)}</b> · Issued <b>{format_qty(issued)}</b>"
                f" · Current balance <b>{format_qty(item.balance)}{unit}</b>"
                + _table(("Date", "Type", "Qty", "Request No", "Machine No"), rows)
            )

        # General info (e.g. just the item name)
        month_start = today.replace(day=1).isoformat()
        this_month = [m for m in movements if m.date >= month_start]
        last = movements[-1] if movements else None
        lines = [
            head,
            f"Balance: <b>{format_qty(item.balance)}{unit}</b> · Status: <b>{_esc(item.status)}</b>"
            + (f" (minimum {format_qty(item.min_qty)})" if item.min_qty else ""),
            f"Locator: {_esc(item.locator or '-')}",
            f"Total received <b>{format_qty(item.total_in)}</b> · Total issued <b>{format_qty(item.total_out)}</b>",
            f"{today:%B}: received <b>{format_qty(sum(m.quantity for m in this_month if m.type == STOCK_IN))}</b> · "
            f"issued <b>{format_qty(sum(m.quantity for m in this_month if m.type == STOCK_OUT))}</b>",
        ]
        if last:
            extra = ", ".join(x for x in (f"Req {last.request_no}" if last.request_no else "",
                                          f"Machine {last.machine_no}" if last.machine_no else "") if x)
            lines.append(f"Last movement: {_fmt_date(date.fromisoformat(last.date))} · "
                         f"{STOCK_TYPE_LABELS[last.type]} {format_qty(last.quantity)}"
                         + (f" ({_esc(extra)})" if extra else ""))
        return Answer("<br>".join(lines), suggestions=[f"{item.name} history", f"{item.name} issued this year"])

    def _item_list(self, query: str, items: list[StockItem], rest: str, today: date) -> Answer:
        rows = [(i.item_code, i.name, f"{format_qty(i.balance)} {i.unit}".strip(), i.status) for i in items[:20]]
        more = f" (showing 20 of {len(items)})" if len(items) > 20 else ""
        return Answer(
            f"{len(items)} items match “{_esc(rest or query)}”{more}:" + _table(("Item Code", "Item", "Balance", "Status"), rows),
            suggestions=[i.name for i in items[:5]],
        )

    def _stock_list(self, status: str, items: list[StockItem]) -> Answer:
        if status == "Low":
            chosen = [i for i in items if i.active and i.status != "OK"]
            title = "Low or out of stock"
        else:
            chosen = [i for i in items if i.active and i.status == status]
            title = status
        if not chosen:
            return Answer(f"<b>{title}:</b> none. 👍")
        rows = [(i.item_code, i.name, format_qty(i.balance), format_qty(i.min_qty) if i.min_qty else "-", i.status)
                for i in chosen]
        return Answer(f"<b>{title}: {len(chosen)} item(s)</b>" + _table(("Item Code", "Item", "Balance", "Min", "Status"), rows))

    def _stock_overview(self, items: list[StockItem], query: str, today: date) -> Answer:
        period, _rest = parse_period(query, today)
        active = [i for i in items if i.active]
        lines = [f"<b>Stock overview</b> · {len(active)} active items · "
                 f"{sum(1 for i in active if i.balance > 0)} in stock · "
                 f"{sum(1 for i in active if i.status == 'Low')} low · "
                 f"{sum(1 for i in active if i.status == 'Out of stock')} out of stock"]
        period = period or _month_period(today.year, today.month)
        start, end = period.iso()
        movements = self.db.list_stock_transactions(start, end)
        issued = [m for m in movements if m.type == STOCK_OUT]
        received = [m for m in movements if m.type == STOCK_IN]
        lines.append(f"{_esc(period.label.capitalize())}: issued <b>{format_qty(sum(m.quantity for m in issued))}</b> "
                     f"({len(issued)} movements) · received <b>{format_qty(sum(m.quantity for m in received))}</b> "
                     f"({len(received)} movements)")
        totals: dict[str, float] = {}
        for m in issued:
            totals[m.item_name] = totals.get(m.item_name, 0) + m.quantity
        if totals:
            rows = sorted(totals.items(), key=lambda kv: -kv[1])[:5]
            lines.append("Most issued:" + _table(("Item", "Qty issued"), [(n, format_qty(q)) for n, q in rows]))
        return Answer("<br>".join(lines))

    def _machine(self, machine: str, query: str, today: date) -> Answer:
        period, _rest = parse_period(query.replace(machine, " "), today)
        start, end = period.iso() if period else (None, None)
        needle = machine.strip(",").casefold()
        movements = [m for m in self.db.list_stock_transactions(start, end, STOCK_OUT)
                     if needle in m.machine_no.casefold()]
        label = period.label if period else "all records"
        if not movements:
            return Answer(f"No items were issued to machine <b>{_esc(machine.upper())}</b> ({_esc(label)}).")
        rows = [(_fmt_date(date.fromisoformat(m.date)), m.item_name, format_qty(m.quantity), m.request_no or "-",
                 m.machine_no) for m in movements[-20:]]
        return Answer(f"<b>Issued to machine {_esc(machine.upper())}</b> ({_esc(label)}): {len(movements)} movement(s), "
                      f"total qty <b>{format_qty(sum(m.quantity for m in movements))}</b>"
                      + _table(("Date", "Item", "Qty", "Request No", "Machine No"), rows))

    def _request(self, number: str) -> Answer:
        movements = [m for m in self.db.list_stock_transactions() if m.request_no.casefold() == number.casefold()]
        if not movements:
            return Answer(f"No stock movement has request number <b>{_esc(number)}</b>.")
        rows = [(_fmt_date(date.fromisoformat(m.date)), STOCK_TYPE_LABELS[m.type], m.item_name,
                 format_qty(m.quantity), m.machine_no or "-") for m in movements]
        return Answer(f"<b>Request {_esc(number)}</b>: {len(movements)} movement(s)"
                      + _table(("Date", "Type", "Item", "Qty", "Machine No"), rows))


__all__ = ["Answer", "Assistant", "Period", "parse_period", "normalize"]
