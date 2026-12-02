"""Start-up popup: choose the Attendance or the Stock module."""
from __future__ import annotations

from typing import Optional

from PyQt5.QtCore import QSize, Qt
from PyQt5.QtWidgets import QDialog, QHBoxLayout, QLabel, QToolButton, QVBoxLayout, QWidget

from app import config
from app.ui.widgets import NAVY, app_icon, glyph_icon

ATTENDANCE = "attendance"
STOCK = "stock"

#: (key, title, description, icon code point, fallback glyph)
MODULES = (
    (ATTENDANCE, "Attendance", "Employees, daily marking,\nmonthly register, reports", 0xE716, "☺"),
    (STOCK, "Stock", "Items, Stock In / Stock Out,\nbalances, register", 0xE7B8, "▣"),
)


class ModuleChooserDialog(QDialog):
    """Two big buttons; keys 1 / 2 also work. ``selected`` holds the choice."""

    def __init__(self, last_choice: Optional[str] = None, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.selected: Optional[str] = None
        self.setObjectName("ModuleChooser")
        self.setWindowTitle(config.window_title())
        self.setWindowIcon(app_icon())
        self.setWindowFlags(self.windowFlags() & ~Qt.WindowContextHelpButtonHint)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(36, 28, 36, 28)
        layout.setSpacing(18)
        heading = QLabel(config.APP_NAME)
        heading.setObjectName("ChooserTitle")
        heading.setAlignment(Qt.AlignCenter)
        sub = QLabel("What would you like to open?")
        sub.setObjectName("ChooserSubtitle")
        sub.setAlignment(Qt.AlignCenter)
        layout.addWidget(heading)
        layout.addWidget(sub)

        row = QHBoxLayout()
        row.setSpacing(20)
        self.buttons: dict[str, QToolButton] = {}
        for number, (key, title, description, codepoint, fallback) in enumerate(MODULES, start=1):
            button = QToolButton()
            button.setObjectName("ModuleButton")
            button.setFixedSize(250, 210)
            inner = QVBoxLayout(button)
            inner.setContentsMargins(12, 18, 12, 16)
            inner.setSpacing(6)
            icon = QLabel()
            icon.setPixmap(glyph_icon(codepoint, fallback, color=NAVY, size=96).pixmap(QSize(56, 56)))
            name = QLabel(title)
            name.setObjectName("ModuleTitle")
            desc = QLabel(description)
            desc.setObjectName("ModuleDescription")
            for label in (icon, name, desc):
                label.setAlignment(Qt.AlignCenter)
                label.setAttribute(Qt.WA_TransparentForMouseEvents)
                inner.addWidget(label)
            inner.addStretch(1)
            button.setCursor(Qt.PointingHandCursor)
            button.setToolTip(f"Open {title}  (press {number})")
            button.clicked.connect(lambda _checked=False, k=key: self._choose(k))
            self.buttons[key] = button
            row.addWidget(button)
        layout.addLayout(row)
        hint = QLabel("Tip: press 1 for Attendance or 2 for Stock. Use “Switch module” in the sidebar to come back here.")
        hint.setObjectName("Hint")
        hint.setAlignment(Qt.AlignCenter)
        layout.addWidget(hint)

        focus = self.buttons.get(last_choice or ATTENDANCE) or self.buttons[ATTENDANCE]
        focus.setFocus()

    def _choose(self, key: str) -> None:
        self.selected = key
        self.accept()

    def keyPressEvent(self, event) -> None:  # noqa: N802
        if event.text() == "1":
            self._choose(ATTENDANCE)
        elif event.text() == "2":
            self._choose(STOCK)
        elif event.key() in (Qt.Key_Return, Qt.Key_Enter):
            focused = self.focusWidget()
            for key, button in self.buttons.items():
                if button is focused:
                    self._choose(key)
                    return
        else:
            super().keyPressEvent(event)
