# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest


def make_browser(monkeypatch: pytest.MonkeyPatch) -> Any:
    """A Browser window with its real menus and stand-ins for the rest."""
    import aqt.forms
    from aqt.browser.browser import Browser
    from aqt.qt import QMainWindow, QWidget
    from aqt.utils import tr

    monkeypatch.setattr(tr, "_translate", lambda *args, **kwargs: "x")
    browser: Any = Browser.__new__(Browser)
    QMainWindow.__init__(browser)
    browser.form = aqt.forms.browser.Ui_Dialog()
    browser.form.setupUi(browser)
    browser._switch = QWidget(browser)
    browser.toolbar_modes = []
    browser.sidebar = SimpleNamespace(
        toolbar=SimpleNamespace(
            actions=lambda: [], apply_ui_mode=browser.toolbar_modes.append
        ),
        refresh=lambda: None,
    )
    browser.table = SimpleNamespace(
        is_notes_mode=lambda: False, apply_ui_mode=lambda: None
    )
    browser._setup_remove_leech_tag_action()
    return browser
