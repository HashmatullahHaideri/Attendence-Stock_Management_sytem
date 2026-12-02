"""Ask Assistant: a chat screen that answers attendance and stock questions.

The answers come from ``app.services.assistant`` (offline, computed from the
database), so they are always exact and up to date.
"""
from __future__ import annotations

import html
import logging

from PyQt5.QtCore import QEvent, QObject, Qt
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
)

from app.database import Database
from app.services.assistant import HELP, Assistant
from app.ui.widgets import Page

log = logging.getLogger(__name__)

EXAMPLES = {
    "attendance": ("who is absent today", "total overtime this month", "attendance today"),
    "stock": ("low stock", "out of stock", "stock this month"),
}


class AssistantPage(Page):
    """Chat transcript + question box + clickable suggestions."""

    def __init__(self, db: Database, parent=None, module: str = "attendance") -> None:
        super().__init__(parent)
        self.assistant = Assistant(db)
        self.module = module
        self._history: list[str] = []
        self._history_pos = 0
        self._build_ui()
        self._greet()

    # ------------------------------------------------------------------ UI
    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(16, 14, 16, 12)
        root.setSpacing(10)

        intro = QLabel(
            "Ask about <b>attendance</b> or <b>stock</b> in plain words - e.g. <i>ahsan total present days</i>, "
            "<i>was sara absent yesterday</i>, or just an item name like <i>dac card</i>. "
            "Answers are calculated from your data, offline."
        )
        intro.setWordWrap(True)
        intro.setObjectName("Hint")
        root.addWidget(intro)

        self.view = QTextBrowser()
        self.view.setObjectName("ChatView")
        self.view.setOpenLinks(False)
        root.addWidget(self.view, 1)

        self.chips = QHBoxLayout()
        self.chips.setSpacing(6)
        root.addLayout(self.chips)

        row = QHBoxLayout()
        self.input = QLineEdit()
        self.input.setObjectName("ChatInput")
        self.input.setPlaceholderText("Type a question and press Enter…  (↑ / ↓ = previous questions)")
        self.input.returnPressed.connect(self._send)
        self.input.installEventFilter(self)
        send = QPushButton("Send")
        send.setObjectName("Primary")
        send.clicked.connect(self._send)
        clear = QPushButton("Clear chat")
        clear.clicked.connect(self._clear)
        row.addWidget(self.input, 1)
        row.addWidget(send)
        row.addWidget(clear)
        root.addLayout(row)

    def refresh(self) -> None:
        self.input.setFocus()

    # ---------------------------------------------------------------- chat
    def _greet(self) -> None:
        self._bot("Hello! " + HELP)
        self._set_chips(list(EXAMPLES.get(self.module, ())) + list(
            EXAMPLES["stock" if self.module == "attendance" else "attendance"][:1]))

    def _clear(self) -> None:
        self.view.clear()
        self._greet()
        self.input.setFocus()

    def ask(self, question: str) -> None:
        """Show ``question`` and its answer in the transcript."""
        question = question.strip()
        if not question:
            return
        self._user(question)
        if not self._history or self._history[-1] != question:
            self._history.append(question)
        self._history_pos = len(self._history)
        try:
            answer = self.assistant.ask(question)
        except Exception as exc:  # noqa: BLE001 - never crash the chat
            log.exception("Assistant failed for %r", question)
            self._bot(f"Sorry, something went wrong while answering: {html.escape(str(exc))}")
            return
        self._bot(answer.html)
        self._set_chips(answer.suggestions)

    def _send(self) -> None:
        text = self.input.text()
        self.input.clear()
        self.ask(text)
        self.input.setFocus()

    def _user(self, text: str) -> None:
        self.view.append(
            "<table width='100%' cellspacing='0' cellpadding='0'><tr><td width='25%'></td><td align='right'>"
            "<table cellpadding='8' cellspacing='0' bgcolor='#2F5597'><tr><td>"
            f"<span style='color:#FFFFFF'>{html.escape(text)}</span></td></tr></table>"
            "</td></tr></table>"
        )
        self._scroll_down()

    def _bot(self, html_text: str) -> None:
        self.view.append(
            "<table width='100%' cellspacing='0' cellpadding='0'><tr><td>"
            "<table cellpadding='8' cellspacing='0' bgcolor='#F3F6FB' border='0'><tr><td>"
            f"<span style='color:#1F2937'>{html_text}</span></td></tr></table>"
            "</td><td width='15%'></td></tr></table>"
        )
        self._scroll_down()

    def _scroll_down(self) -> None:
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum())

    def _set_chips(self, suggestions: list[str]) -> None:
        while self.chips.count():
            child = self.chips.takeAt(0)
            if child.widget() is not None:
                child.widget().deleteLater()
        if not suggestions:
            return
        self.chips.addWidget(QLabel("Try:"))
        for text in suggestions[:6]:
            chip = QPushButton(text)
            chip.setObjectName("Chip")
            chip.setCursor(Qt.PointingHandCursor)
            chip.clicked.connect(lambda _checked=False, t=text: self.ask(t))
            self.chips.addWidget(chip)
        self.chips.addStretch(1)

    # ------------------------------------------------------- input history
    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if obj is self.input and event.type() == QEvent.KeyPress and self._history:
            if event.key() == Qt.Key_Up:
                self._history_pos = max(0, self._history_pos - 1)
                self.input.setText(self._history[self._history_pos])
                return True
            if event.key() == Qt.Key_Down:
                self._history_pos = min(len(self._history), self._history_pos + 1)
                self.input.setText(self._history[self._history_pos] if self._history_pos < len(self._history) else "")
                return True
        return super().eventFilter(obj, event)
