"""Main windows: a shared shell (navy sidebar + header + stacked pages + status
bar) used by both modules - Attendance and Stock Management."""
from __future__ import annotations

from datetime import date
from typing import Sequence

from PyQt5.QtCore import QByteArray, QSettings, QSize, Qt, pyqtSignal
from PyQt5.QtGui import QKeySequence
from PyQt5.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QPushButton,
    QShortcut,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from app import config
from app.database import Database
from app.ui.assistant_page import AssistantPage
from app.ui.attendance_page import AttendancePage
from app.ui.dashboard_page import DashboardPage
from app.ui.date_view_page import DateViewPage
from app.ui.monthly_register_page import MonthlyRegisterPage
from app.ui.registration_page import RegistrationPage
from app.ui.settings_page import SettingsPage
from app.ui.widgets import Page, app_icon, glyph_icon

#: (title, Segoe MDL2/Fluent icon code point, Unicode fallback)
NavItem = tuple[str, int, str]

ATTENDANCE_NAV: tuple[NavItem, ...] = (
    ("Dashboard", 0xE80F, "⌂"),
    ("Daily Attendance", 0xE73E, "✔"),
    ("Monthly Register", 0xE787, "▦"),
    ("Date View", 0xE8BF, "◷"),
    ("Employees", 0xE716, "☺"),
    ("Ask Assistant", 0xE8BD, "✉"),
    ("Settings", 0xE713, "⚙"),
)


class ShellWindow(QMainWindow):
    """Sidebar navigation window. Pages are refreshed every time they are shown."""

    #: emitted when the user clicks "Switch module"
    switch_requested = pyqtSignal()

    def __init__(
        self,
        db: Database,
        *,
        brand: str,
        title: str,
        nav_items: Sequence[NavItem],
        pages: Sequence[Page],
        settings_prefix: str,
    ) -> None:
        super().__init__()
        self.db = db
        self.nav_items = tuple(nav_items)
        self.pages = list(pages)
        self._prefix = settings_prefix
        self.settings = QSettings(config.ORG_NAME, config.APP_NAME)
        self.setWindowTitle(title)
        self.setWindowIcon(app_icon())
        self.setMinimumSize(1000, 640)
        self._build_ui(brand)
        self._restore_window_state()

    # ------------------------------------------------------------------ UI
    def _build_ui(self, brand_text: str) -> None:
        central = QWidget()
        central.setObjectName("Central")
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # Sidebar
        sidebar = QFrame()
        sidebar.setObjectName("Sidebar")
        sidebar.setFixedWidth(214)
        side = QVBoxLayout(sidebar)
        side.setContentsMargins(0, 0, 0, 10)
        side.setSpacing(0)
        brand = QLabel(brand_text)
        brand.setObjectName("Brand")
        brand.setWordWrap(True)
        side.addWidget(brand)
        self.nav = QListWidget()
        self.nav.setObjectName("NavList")
        self.nav.setIconSize(QSize(20, 20))
        self.nav.setFocusPolicy(Qt.NoFocus)
        for index, (title, codepoint, fallback) in enumerate(self.nav_items):
            item = QListWidgetItem(glyph_icon(codepoint, fallback), title)
            item.setToolTip(f"{title}  (Ctrl+{index + 1})")
            item.setSizeHint(QSize(200, 44))
            self.nav.addItem(item)
        side.addWidget(self.nav, 1)
        switch_btn = QPushButton("⇄  Switch module")
        switch_btn.setObjectName("SwitchButton")
        switch_btn.setToolTip("Go back to the Attendance / Stock choice")
        switch_btn.setCursor(Qt.PointingHandCursor)
        switch_btn.clicked.connect(self.switch_requested.emit)
        side.addWidget(switch_btn)
        version = QLabel(f"Version {config.APP_VERSION}")
        version.setObjectName("SidebarFooter")
        side.addWidget(version)
        outer.addWidget(sidebar)

        # Header + pages
        right = QVBoxLayout()
        right.setContentsMargins(0, 0, 0, 0)
        right.setSpacing(0)
        header = QFrame()
        header.setObjectName("Header")
        header.setFixedHeight(54)
        head = QHBoxLayout(header)
        head.setContentsMargins(20, 0, 20, 0)
        self.header_title = QLabel()
        self.header_title.setObjectName("HeaderTitle")
        head.addWidget(self.header_title)
        head.addStretch(1)
        today = QLabel(f"{date.today():%A, %d %B %Y}")
        today.setObjectName("HeaderDate")
        head.addWidget(today)
        right.addWidget(header)

        self.stack = QStackedWidget()
        self.stack.setObjectName("ContentArea")
        for page in self.pages:
            page.saved.connect(self.show_saved)
            self.stack.addWidget(page)
        right.addWidget(self.stack, 1)
        outer.addLayout(right, 1)
        self.setCentralWidget(central)

        # Status bar
        self.db_label = QLabel(f"Database: {self.db.path}")
        self.db_label.setObjectName("StatusPath")
        self.statusBar().addPermanentWidget(self.db_label)
        self.statusBar().showMessage("Ready", 2000)

        self.nav.currentRowChanged.connect(self.switch_page)
        for index in range(len(self.nav_items)):
            shortcut = QShortcut(QKeySequence(f"Ctrl+{index + 1}"), self)
            shortcut.activated.connect(lambda i=index: self.nav.setCurrentRow(i))

    # ------------------------------------------------------------- actions
    def switch_page(self, index: int) -> None:
        if not 0 <= index < len(self.pages):
            return
        self.stack.setCurrentIndex(index)
        self.header_title.setText(self.nav_items[index][0])
        self.pages[index].refresh()

    def show_saved(self, message: str = "Saved ✓") -> None:
        self.statusBar().showMessage(message, 3000)

    # --------------------------------------------------------- persistence
    def _restore_window_state(self) -> None:
        geometry = self.settings.value(f"{self._prefix}/geometry")
        if isinstance(geometry, QByteArray) and not geometry.isEmpty():
            self.restoreGeometry(geometry)
        else:
            self.resize(1360, 820)
        page = self.settings.value(f"{self._prefix}/page", 0, type=int)
        self.nav.setCurrentRow(page if 0 <= page < len(self.pages) else 0)

    def save_window_state(self) -> None:
        self.settings.setValue(f"{self._prefix}/geometry", self.saveGeometry())
        self.settings.setValue(f"{self._prefix}/page", self.nav.currentRow())

    def closeEvent(self, event) -> None:  # noqa: N802
        self.save_window_state()
        super().closeEvent(event)


class MainWindow(ShellWindow):
    """Attendance module window."""

    def __init__(self, db: Database) -> None:
        pages = [
            DashboardPage(db),
            AttendancePage(db),
            MonthlyRegisterPage(db),
            DateViewPage(db),
            RegistrationPage(db),
            AssistantPage(db, module="attendance"),
            SettingsPage(db, module="attendance"),
        ]
        super().__init__(
            db,
            brand=config.APP_NAME,
            title=config.window_title(),
            nav_items=ATTENDANCE_NAV,
            pages=pages,
            settings_prefix="window",  # same keys as v1.0, so saved size/position is kept
        )


AttendanceWindow = MainWindow
