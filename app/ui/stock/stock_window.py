"""Stock Management module window."""
from __future__ import annotations

from app import config
from app.database import Database
from app.ui.assistant_page import AssistantPage
from app.ui.main_window import NavItem, ShellWindow
from app.ui.settings_page import SettingsPage
from app.ui.stock.dashboard_page import StockDashboardPage
from app.ui.stock.items_page import StockItemsPage
from app.ui.stock.register_page import StockRegisterPage

STOCK_NAV: tuple[NavItem, ...] = (
    ("Dashboard", 0xE80F, "⌂"),
    ("Stock Register", 0xE81C, "☰"),
    ("Items & Balance", 0xE7B8, "▣"),
    ("Ask Assistant", 0xE8BD, "✉"),
    ("Settings", 0xE713, "⚙"),
)


class StockWindow(ShellWindow):
    """Dashboard | Stock Register | Items & Balance | Settings."""

    def __init__(self, db: Database) -> None:
        pages = [
            StockDashboardPage(db),
            StockRegisterPage(db),
            StockItemsPage(db),
            AssistantPage(db, module="stock"),
            SettingsPage(db, module="stock"),
        ]
        super().__init__(
            db,
            brand="Stock Management",
            title=config.window_title("Stock Management"),
            nav_items=STOCK_NAV,
            pages=pages,
            settings_prefix="stock_window",
        )
