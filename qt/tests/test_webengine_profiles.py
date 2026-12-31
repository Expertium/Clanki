# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from typing import Any

import pytest

from aqt import webview
from aqt.webview import AnkiWebViewKind


class _FakeProfile:
    def __init__(self) -> None:
        self.interceptor: Any = None

    def setUrlRequestInterceptor(self, interceptor: Any) -> None:
        self.interceptor = interceptor


def _profile(
    page: webview.AnkiWebPage, kind: AnkiWebViewKind
) -> webview.QWebEngineProfile:
    return page._profileForPage(kind)


def test_webviews_are_grouped_by_failure_domain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Under --process-per-site, Chromium shares a renderer between pages of
    one profile. The toolbars may share one renderer, and the card previews
    may share another, but neither may share with the main webview: a card
    script that hangs or crashes a preview must not take the main window with
    it."""
    monkeypatch.setattr(webview, "QWebEngineProfile", _FakeProfile)
    monkeypatch.setattr(
        webview,
        "AuthInterceptor",
        lambda profile, api_enabled: (profile, api_enabled),
    )
    monkeypatch.setattr(webview, "_profile_cache", {})
    page = webview.AnkiWebPage.__new__(webview.AnkiWebPage)

    top_toolbar = _profile(page, AnkiWebViewKind.TOP_TOOLBAR)
    bottom_toolbar = _profile(page, AnkiWebViewKind.BOTTOM_TOOLBAR)
    main = _profile(page, AnkiWebViewKind.MAIN)
    previewer = _profile(page, AnkiWebViewKind.PREVIEWER)
    card_layout = _profile(page, AnkiWebViewKind.CARD_LAYOUT)
    editor = _profile(page, AnkiWebViewKind.EDITOR)

    assert top_toolbar is bottom_toolbar
    assert previewer is card_layout
    assert len({id(p) for p in (top_toolbar, main, previewer, editor)}) == 4
    assert main.interceptor[1] is False
    assert previewer.interceptor[1] is False
    assert editor.interceptor[1] is True
