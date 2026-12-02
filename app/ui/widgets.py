"""Reusable widgets and helpers shared by the UI pages."""
from __future__ import annotations

import calendar
import logging
import math
import os
from datetime import date
from pathlib import Path
from typing import Callable, Optional, Sequence

from PyQt5.QtCore import QRect, QSettings, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QColor, QFont, QFontDatabase, QIcon, QPainter, QPen, QPixmap
from PyQt5.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QSizePolicy,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.models import NOT_MARKED, NOT_MARKED_COLORS, STATUS_CODES, STATUS_COLORS, STATUS_LABELS

log = logging.getLogger(__name__)

NAVY = "#1F3864"
NAVY_LIGHT = "#2F5597"
MONTH_NAMES: list[str] = list(calendar.month_name)[1:]

TODAY_HEADER_BG = "#ED7D31"   # orange header for today's column
TODAY_CELL_BG = "#FCE4D6"     # light orange cells for today's column
SUNDAY_HEADER_BG = "#808080"
SUNDAY_CELL_BG = "#EDEDED"    # light grey Sundays
TOTAL_CELL_BG = "#DDEBF7"
HIGHLIGHT_BG = "#FFF2CC"      # selected month in year summary


# --------------------------------------------------------------------------- #
# Page base class
# --------------------------------------------------------------------------- #
class Page(QWidget):
    """Base class for the pages in the main window's stack.

    ``refresh()`` is called every time the page becomes visible, so each page
    always shows the latest data without explicit cross-page notifications.
    """

    saved = pyqtSignal(str)  # message for the status bar

    def refresh(self) -> None:  # pragma: no cover - overridden
        """Reload data from the database."""

    def notify_saved(self, message: str = "Saved ✓") -> None:
        self.saved.emit(message)


# --------------------------------------------------------------------------- #
# Stat card
# --------------------------------------------------------------------------- #
class StatCard(QFrame):
    """Small coloured card with a caption and a big number."""

    def __init__(self, title: str, bg: str, fg: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setObjectName("StatCard")
        border = QColor(fg)
        self.setStyleSheet(
            f"QFrame#StatCard {{ background: {bg}; border: 1px solid "
            f"rgba({border.red()}, {border.green()}, {border.blue()}, 90); border-radius: 8px; }}"
            f"QFrame#StatCard QLabel {{ color: {fg}; background: transparent; border: none; }}"
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(0)
        self.title_label = QLabel(title)
        title_font = QFont(self.font())
        title_font.setPointSizeF(8.5)
        title_font.setBold(True)
        self.title_label.setFont(title_font)
        self.value_label = QLabel("-")
        value_font = QFont(self.font())
        value_font.setPointSize(17)
        value_font.setBold(True)
        self.value_label.setFont(value_font)
        layout.addWidget(self.title_label)
        layout.addWidget(self.value_label)
        self.setMinimumWidth(104)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def set_value(self, value: object) -> None:
        self.value_label.setText(str(value))


def status_card(code: str, title: Optional[str] = None) -> StatCard:
    bg, fg = STATUS_COLORS[code]
    return StatCard(title or STATUS_LABELS[code], bg, fg)


def not_marked_card() -> StatCard:
    return StatCard(NOT_MARKED, *NOT_MARKED_COLORS)


# --------------------------------------------------------------------------- #
# Table helpers
# --------------------------------------------------------------------------- #
def setup_table(
    table: QTableWidget,
    headers: Sequence[str],
    *,
    stretch_column: Optional[int] = None,
    select_rows: bool = True,
    row_height: int = 26,
) -> None:
    """Apply the common look & behaviour to a read-only table."""
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(list(headers))
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(row_height)
    table.setSelectionBehavior(
        QAbstractItemView.SelectRows if select_rows else QAbstractItemView.SelectItems
    )
    table.setSelectionMode(QAbstractItemView.SingleSelection)
    table.setEditTriggers(QAbstractItemView.NoEditTriggers)
    table.horizontalHeader().setHighlightSections(False)
    table.horizontalHeader().setDefaultAlignment(Qt.AlignCenter)
    table.setWordWrap(False)
    if stretch_column is not None:
        table.horizontalHeader().setSectionResizeMode(stretch_column, QHeaderView.Stretch)


def make_item(
    value: object,
    align: int = Qt.AlignLeft | Qt.AlignVCenter,
    *,
    editable: bool = False,
    user_data: object = None,
) -> QTableWidgetItem:
    """Create a table item; ints are stored numerically so sorting works."""
    item = QTableWidgetItem()
    if isinstance(value, int) and not isinstance(value, bool):
        item.setData(Qt.DisplayRole, value)
    else:
        item.setText("" if value is None else str(value))
    if not editable:
        item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    item.setTextAlignment(int(align))
    if user_data is not None:
        item.setData(Qt.UserRole, user_data)
    return item


def apply_status_style(
    item: QTableWidgetItem,
    code: Optional[str],
    text: Optional[str] = None,
    *,
    not_marked: bool = False,
    fallback_bg: Optional[str] = None,
) -> None:
    """Colour an item for a status code (or "Not marked" / plain)."""
    font = item.font()
    if code in STATUS_COLORS:
        bg, fg = STATUS_COLORS[code]
        item.setText(STATUS_LABELS[code] if text is None else text)
        item.setBackground(QColor(bg))
        item.setForeground(QColor(fg))
        font.setBold(True)
        font.setItalic(False)
    elif not_marked:
        item.setText(NOT_MARKED if text is None else text)
        item.setBackground(QColor(fallback_bg or NOT_MARKED_COLORS[0]))
        item.setForeground(QColor(NOT_MARKED_COLORS[1]))
        font.setBold(False)
        font.setItalic(True)
    else:
        item.setText(text or "")
        if fallback_bg:
            item.setBackground(QColor(fallback_bg))
        else:
            item.setData(Qt.BackgroundRole, None)
        item.setData(Qt.ForegroundRole, None)
        font.setBold(False)
        font.setItalic(False)
    item.setFont(font)
    item.setTextAlignment(int(Qt.AlignCenter))


SORT_ROLE = Qt.UserRole + 10


class SortItem(QTableWidgetItem):
    """Read-only item that sorts by a hidden key (ISO date, number…) instead of its text."""

    def __init__(self, text: str, sort_key: object, align: int = Qt.AlignCenter) -> None:
        super().__init__(text)
        self.setData(SORT_ROLE, sort_key)
        self.setFlags(self.flags() & ~Qt.ItemIsEditable)
        self.setTextAlignment(int(align))

    def __lt__(self, other: QTableWidgetItem) -> bool:
        mine, theirs = self.data(SORT_ROLE), other.data(SORT_ROLE)
        if mine is None or theirs is None:
            return super().__lt__(other)
        try:
            return mine < theirs
        except TypeError:
            return str(mine) < str(theirs)


def style_badge(item: QTableWidgetItem, bg: str, fg: str, bold: bool = True) -> None:
    """Colour a cell like a status chip."""
    item.setBackground(QColor(bg))
    item.setForeground(QColor(fg))
    font = item.font()
    font.setBold(bold)
    item.setFont(font)
    item.setTextAlignment(int(Qt.AlignCenter))


def set_row_background(table: QTableWidget, row: int, color: str, skip: Sequence[int] = ()) -> None:
    for col in range(table.columnCount()):
        item = table.item(row, col)
        if item is not None and col not in skip:
            item.setBackground(QColor(color))


class NoWheelComboBox(QComboBox):
    """Combo box that ignores the mouse wheel so scrolling a table is safe."""

    def wheelEvent(self, event) -> None:  # noqa: N802 (Qt naming)
        event.ignore()


class NoWheelDoubleSpinBox(QDoubleSpinBox):
    """Spin box that only reacts to the wheel when it has keyboard focus."""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFocusPolicy(Qt.StrongFocus)

    def wheelEvent(self, event) -> None:  # noqa: N802
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()


def fill_year_combo(combo: QComboBox, selected: Optional[int] = None) -> None:
    """Current year +/- 5 (plus ``selected`` if it falls outside)."""
    this_year = date.today().year
    years = list(range(this_year - 5, this_year + 6))
    if selected and selected not in years:
        years.append(selected)
        years.sort()
    combo.blockSignals(True)
    combo.clear()
    combo.addItems([str(y) for y in years])
    combo.setCurrentText(str(selected or this_year))
    combo.blockSignals(False)


def fill_month_combo(combo: QComboBox, selected: Optional[int] = None) -> None:
    combo.blockSignals(True)
    combo.clear()
    combo.addItems(MONTH_NAMES)
    combo.setCurrentIndex((selected or date.today().month) - 1)
    combo.blockSignals(False)


def legend_widget() -> QWidget:
    """Row of coloured chips explaining the status codes."""
    widget = QWidget()
    layout = QHBoxLayout(widget)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(6)
    for code in STATUS_CODES:
        bg, fg = STATUS_COLORS[code]
        chip = QLabel(f"{code} = {STATUS_LABELS[code]}")
        chip.setStyleSheet(
            f"background: {bg}; color: {fg}; font-weight: bold; border-radius: 3px; padding: 2px 8px;"
        )
        layout.addWidget(chip)
    layout.addStretch(1)
    return widget


def hline() -> QFrame:
    line = QFrame()
    line.setFrameShape(QFrame.HLine)
    line.setStyleSheet("color: #D0D7E5;")
    return line


# --------------------------------------------------------------------------- #
# Icons
# --------------------------------------------------------------------------- #
def _icon_font_family() -> Optional[str]:
    families = set(QFontDatabase().families())
    for name in ("Segoe Fluent Icons", "Segoe MDL2 Assets"):
        if name in families:
            return name
    return None


def glyph_icon(codepoint: int, fallback: str, color: str = "#FFFFFF", size: int = 48) -> QIcon:
    """Draw a monochrome icon from the Windows icon font (or a Unicode fallback)."""
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.Antialiasing)
    painter.setRenderHint(QPainter.TextAntialiasing)
    family = _icon_font_family()
    if family:
        font, text = QFont(family), chr(codepoint)
    else:
        font, text = QFont("Segoe UI Symbol"), fallback
    font.setPixelSize(int(size * 0.62))
    painter.setFont(font)
    painter.setPen(QColor(color))
    painter.drawText(pixmap.rect(), Qt.AlignCenter, text)
    painter.end()
    icon = QIcon()
    for mode in (QIcon.Normal, QIcon.Selected, QIcon.Active):
        icon.addPixmap(pixmap, mode)
    return icon


def app_icon() -> QIcon:
    for name in ("icon.ico", "icon.png"):
        path = config.resource_path(name)
        if path.exists():
            return QIcon(str(path))
    return QIcon()


# --------------------------------------------------------------------------- #
# Export helpers
# --------------------------------------------------------------------------- #
def _settings() -> QSettings:
    return QSettings(config.ORG_NAME, config.APP_NAME)


def ask_save_path(parent: QWidget, title: str, default_name: str) -> Optional[str]:
    """Ask where to save an .xlsx file, remembering the last folder used."""
    settings = _settings()
    folder = settings.value("export/last_dir", str(config.documents_dir()), type=str)
    if not Path(folder).is_dir():
        folder = str(config.documents_dir())
    path, _ = QFileDialog.getSaveFileName(
        parent, title, str(Path(folder) / default_name), "Excel workbook (*.xlsx)"
    )
    if not path:
        return None
    if not path.lower().endswith(".xlsx"):
        path += ".xlsx"
    settings.setValue("export/last_dir", str(Path(path).parent))
    return path


def run_export(parent: QWidget, title: str, default_name: str, export: Callable[[str], object]) -> bool:
    """Ask for a file name, run ``export(path)`` with a busy cursor, offer to open it."""
    path = ask_save_path(parent, title, default_name)
    if not path:
        return False
    QApplication.setOverrideCursor(Qt.WaitCursor)
    try:
        export(path)
    except PermissionError:
        QApplication.restoreOverrideCursor()
        QMessageBox.warning(
            parent, "File in use",
            f"Could not write:\n{path}\n\nIf the file is open in Excel, close it and try again.",
        )
        return False
    except Exception as exc:  # noqa: BLE001 - show any failure to the user
        QApplication.restoreOverrideCursor()
        log.exception("Export failed")
        QMessageBox.critical(parent, "Export failed", f"The export failed:\n{exc}")
        return False
    QApplication.restoreOverrideCursor()
    answer = QMessageBox.question(
        parent, "Export complete", f"Saved to:\n{path}\n\nOpen it now?",
        QMessageBox.Yes | QMessageBox.No, QMessageBox.Yes,
    )
    if answer == QMessageBox.Yes:
        open_path(Path(path))
    return True


def open_path(path: Path) -> None:
    """Open a file or folder with its default Windows application."""
    try:
        os.startfile(str(path))  # type: ignore[attr-defined]  # Windows only
    except (AttributeError, OSError) as exc:
        QMessageBox.information(None, config.APP_NAME, f"Please open manually:\n{path}\n\n({exc})")


# --------------------------------------------------------------------------- #
# Two-level header for the Monthly Register (day number/name over Att | OT)
# --------------------------------------------------------------------------- #
class GroupedHeader(QHeaderView):
    """Horizontal header that can draw one caption across a pair of columns.

    ``set_groups({col: (first, last, caption)})`` - columns that belong to a
    group show the caption across the group's top area and their own model
    header label (e.g. "Att"/"OT") underneath. Other columns use full height.
    """

    def __init__(self, parent: Optional[QWidget] = None, height: int = 58) -> None:
        super().__init__(Qt.Horizontal, parent)
        self._height = height
        self._groups: dict[int, tuple[int, int, str]] = {}
        self._colors: dict[int, tuple[str, str]] = {}
        self.setSectionsClickable(False)
        self.setHighlightSections(False)
        self.setFixedHeight(height)

    def sizeHint(self) -> QSize:  # noqa: N802
        hint = super().sizeHint()
        hint.setHeight(self._height)
        return hint

    def set_groups(self, groups: dict[int, tuple[int, int, str]]) -> None:
        self._groups = groups
        self.viewport().update()

    def set_section_colors(self, colors: dict[int, tuple[str, str]]) -> None:
        self._colors = colors
        self.viewport().update()

    def paintSection(self, painter: QPainter, rect: QRect, logical_index: int) -> None:  # noqa: N802
        if not rect.isValid():
            return
        painter.save()
        bg, fg = self._colors.get(logical_index, (NAVY, "#FFFFFF"))
        grid = QPen(QColor("#5B77A8"))
        model = self.model()
        label = ""
        if model is not None:
            label = str(model.headerData(logical_index, Qt.Horizontal, Qt.DisplayRole) or "")
        font = QFont(painter.font())
        font.setBold(True)
        font.setPointSizeF(8)
        painter.setFont(font)

        group = self._groups.get(logical_index)
        if group:
            first, last, caption = group
            top_height = int(rect.height() * 0.64)
            x1 = self.sectionViewportPosition(first)
            x2 = self.sectionViewportPosition(last) + self.sectionSize(last)
            top = QRect(x1, rect.top(), x2 - x1, top_height)
            bottom = QRect(rect.left(), rect.top() + top_height, rect.width(), rect.height() - top_height)
            painter.fillRect(top, QColor(bg))
            painter.fillRect(bottom, QColor(bg).darker(115))
            painter.setPen(grid)
            painter.drawRect(top.adjusted(0, 0, -1, -1))
            painter.drawRect(bottom.adjusted(0, 0, -1, -1))
            painter.setPen(QColor(fg))
            painter.drawText(top, Qt.AlignCenter, caption)
            small = QFont(font)
            small.setPointSizeF(7.5)
            small.setBold(False)
            painter.setFont(small)
            painter.drawText(bottom, Qt.AlignCenter, label)
        else:
            painter.fillRect(rect, QColor(bg))
            painter.setPen(grid)
            painter.drawRect(rect.adjusted(0, 0, -1, -1))
            painter.setPen(QColor(fg))
            painter.drawText(rect.adjusted(3, 0, -3, 0), Qt.AlignCenter | Qt.TextWordWrap, label)
        painter.restore()


# --------------------------------------------------------------------------- #
# Lightweight bar chart (no matplotlib dependency)
# --------------------------------------------------------------------------- #
class MonthlyBarChart(QWidget):
    """Grouped bars per month (January..December).

    ``series`` is a list of ``(name, colour)``; each data point is a tuple with
    one value per series. Default: Present / Absent / Leave.
    """

    SERIES = (("Present", "#5B9B45"), ("Absent", "#D9534F"), ("Leave", "#E3A21A"))

    def __init__(self, parent: Optional[QWidget] = None,
                 series: Optional[Sequence[tuple[str, str]]] = None) -> None:
        super().__init__(parent)
        self.SERIES = tuple(series) if series else MonthlyBarChart.SERIES
        self._zero = tuple(0 for _ in self.SERIES)
        self._data: list[tuple] = [self._zero] * 12
        self._highlight: Optional[int] = None
        self.setMinimumHeight(230)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)

    def set_data(self, data: Sequence[tuple], highlight_month: Optional[int] = None) -> None:
        self._data = list(data)[:12] + [self._zero] * max(0, 12 - len(data))
        self._highlight = highlight_month
        self.update()

    def paintEvent(self, _event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))
        font = QFont(self.font())
        font.setPointSizeF(8)
        painter.setFont(font)
        metrics = painter.fontMetrics()

        left, right, top, bottom = 34, 10, 30, 24
        plot = QRect(left, top, max(10, self.width() - left - right), max(10, self.height() - top - bottom))
        max_value = max([max(group) for group in self._data] + [1])
        step = max(1, math.ceil(max_value / 4))
        axis_max = step * 4

        # grid + y labels
        for i in range(5):
            y = plot.bottom() - int(plot.height() * i / 4)
            painter.setPen(QPen(QColor("#E4E8F0"), 1))
            painter.drawLine(plot.left(), y, plot.right(), y)
            painter.setPen(QColor("#595959"))
            painter.drawText(QRect(0, y - 8, left - 6, 16), Qt.AlignRight | Qt.AlignVCenter, str(step * i))

        group_width = plot.width() / 12
        bar_width = max(2.0, group_width * 0.78 / max(1, len(self.SERIES)))
        for month_index, values in enumerate(self._data):
            gx = plot.left() + group_width * month_index
            if self._highlight == month_index + 1:
                painter.fillRect(QRect(int(gx), plot.top(), int(group_width), plot.height()), QColor("#FFF2CC"))
            for series_index, value in enumerate(values):
                if value <= 0:
                    continue
                height = plot.height() * value / axis_max
                x = gx + group_width * 0.11 + bar_width * series_index
                painter.fillRect(
                    QRect(int(x), int(plot.bottom() - height), max(1, int(bar_width) - 1), int(height)),
                    QColor(self.SERIES[series_index][1]),
                )
            painter.setPen(QColor("#404040"))
            painter.drawText(
                QRect(int(gx), plot.bottom() + 4, int(group_width), bottom - 4),
                Qt.AlignHCenter | Qt.AlignTop,
                calendar.month_abbr[month_index + 1],
            )
        painter.setPen(QPen(QColor("#A6A6A6"), 1))
        painter.drawLine(plot.left(), plot.bottom(), plot.right(), plot.bottom())

        # legend (top-right)
        x = self.width() - right
        for name, color in reversed(self.SERIES):
            text_width = metrics.horizontalAdvance(name)
            x -= text_width
            painter.setPen(QColor("#404040"))
            painter.drawText(QRect(x, 6, text_width, 16), Qt.AlignVCenter, name)
            x -= 16
            painter.fillRect(QRect(x, 9, 11, 11), QColor(color))
            x -= 14
        painter.end()
