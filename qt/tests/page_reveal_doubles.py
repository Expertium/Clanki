# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock

from aqt.page_reveal import PageReveal, show_js


class NoTimerReveal(PageReveal):
    """PageReveal with no Qt timer: the test fires timeouts itself."""

    def __init__(self) -> None:
        super().__init__()
        self.timer_starts = 0

    def _restart_timer(self) -> None:
        self.timer_starts += 1


def fake_web() -> Any:
    page = SimpleNamespace(runJavaScript=MagicMock())
    return SimpleNamespace(
        page=lambda: page,
        eval=MagicMock(),
        update=MagicMock(),
        repaint=MagicMock(),
        setFixedHeight=MagicMock(),
        _onHeight=MagicMock(),
    )


def shown(web: Any, token: str) -> bool:
    return any(
        call.args == (show_js(token),)
        for call in web.page().runJavaScript.call_args_list
    )


def load_held(reveal: PageReveal, web: Any, *, signal: bool = False) -> str:
    """A held page drawn into `web`, as stdHtml() does it."""
    token = reveal.hold(web)
    if signal:
        reveal.wait_for_signal(web)
    reveal.load_started(web)
    return token
