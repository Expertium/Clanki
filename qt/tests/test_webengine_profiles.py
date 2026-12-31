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
    it. The main webview must also not share with the default/auxiliary group,
    which hosts popups and add-on views."""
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
    default = _profile(page, AnkiWebViewKind.DEFAULT)

    assert top_toolbar is bottom_toolbar
    assert previewer is card_layout
    assert len({id(p) for p in (top_toolbar, main, previewer, editor, default)}) == 5
    assert main.interceptor[1] is False
    assert previewer.interceptor[1] is False
    assert default.interceptor[1] is False
    assert editor.interceptor[1] is True


def test_popup_window_keeps_the_openers_profile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """target="_blank" popups must open in the opener's profile group, not the
    default one, so a popup stays in the same failure domain as its opener."""
    created: list[AnkiWebViewKind | None] = []

    class _FakeWebView:
        def __init__(self, kind: AnkiWebViewKind | None = None) -> None:
            created.append(kind)

    opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
    opener._kind = AnkiWebViewKind.PREVIEWER
    monkeypatch.setattr(webview, "AnkiWebView", _FakeWebView)

    opener.createWindow(None)

    assert created == [AnkiWebViewKind.PREVIEWER]
