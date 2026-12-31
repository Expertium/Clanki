# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from typing import Any

import pytest
from PyQt6.QtCore import QUrl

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


def test_popup_from_api_view_has_no_api_access(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A target="_blank" popup from an API-enabled view must not inherit the
    opener's authenticated profile. Qt cannot load a popup into a different
    profile, so createWindow() lets newWindowRequested open a non-API default
    popup and loads the requested URL explicitly."""
    monkeypatch.setattr(webview, "QWebEngineProfile", _FakeProfile)
    monkeypatch.setattr(
        webview,
        "AuthInterceptor",
        lambda profile, api_enabled: (profile, api_enabled),
    )
    monkeypatch.setattr(webview, "_profile_cache", {})
    created: list[Any] = []

    class _Signal:
        def __init__(self) -> None:
            self.slots: list[Any] = []

        def connect(self, slot: Any) -> None:
            self.slots.append(slot)

        def emit(self) -> None:
            for slot in self.slots:
                slot()

    class _FakeWebView:
        def __init__(
            self,
            parent: Any = None,
            kind: AnkiWebViewKind = AnkiWebViewKind.DEFAULT,
        ) -> None:
            self.parent = parent
            self.kind = kind
            self.loaded_urls: list[Any] = []
            self.visible = False
            self.geometry: Any = None
            self.destroyed = _Signal()
            created.append(self)

        def load(self, url: Any) -> None:
            self.loaded_urls.append(url)

        def show(self) -> None:
            self.visible = True

        def setAttribute(self, attribute: Any) -> None:
            self.attribute = attribute

        def setGeometry(self, geometry: Any) -> None:
            self.geometry = geometry

    class _FakePage:
        newWindowRequested = object()

    class _EmptyGeometry:
        def isEmpty(self) -> bool:
            return True

    opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
    opener._kind = AnkiWebViewKind.EDITOR
    monkeypatch.setattr(webview, "_POPUP_WINDOWS", set())
    monkeypatch.setattr(webview, "_is_internal_url", lambda _url: True)

    def _page() -> _FakePage:
        return _FakePage()

    monkeypatch.setattr(opener, "page", _page)
    monkeypatch.setattr(webview, "AnkiWebView", _FakeWebView)
    popup_url = QUrl("http://127.0.0.1/_anki/pages/popup")
    request = type(
        "_Request",
        (),
        {
            "requestedUrl": lambda self: popup_url,
            "requestedGeometry": lambda self: _EmptyGeometry(),
        },
    )()

    assert opener.createWindow(None) is None
    opener._open_api_popup(request)

    page = webview.AnkiWebPage.__new__(webview.AnkiWebPage)
    popup_profile = _profile(page, created[0].kind)
    editor_profile = _profile(page, AnkiWebViewKind.EDITOR)
    main_profile = _profile(page, AnkiWebViewKind.MAIN)

    assert len(created) == 1
    assert created[0].kind is AnkiWebViewKind.DEFAULT
    assert created[0].parent is None
    assert created[0].loaded_urls == [popup_url]
    assert created[0].visible is True
    assert created[0] in webview._POPUP_WINDOWS
    created[0].destroyed.emit()
    assert created[0] not in webview._POPUP_WINDOWS
    assert editor_profile.interceptor[1] is True
    assert popup_profile.interceptor[1] is False
    assert popup_profile is not editor_profile
    assert popup_profile is not main_profile


def test_popup_from_non_api_view_keeps_opener_kind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A non-API opener's popup keeps the opener's kind (and therefore its
    non-API profile), because Qt silently drops the popup URL when the popup
    uses a different profile."""
    created: list[AnkiWebViewKind] = []

    class _FakeWebView:
        def __init__(self, kind: AnkiWebViewKind = AnkiWebViewKind.DEFAULT) -> None:
            created.append(kind)
            self.visible = False

        def setAttribute(self, attribute: Any) -> None:
            self.attribute = attribute

        def show(self) -> None:
            self.visible = True

    opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
    opener._kind = AnkiWebViewKind.MAIN
    monkeypatch.setattr(webview, "AnkiWebView", _FakeWebView)

    popup = opener.createWindow(None)
    assert isinstance(popup, _FakeWebView)
    assert created == [AnkiWebViewKind.MAIN]
    assert popup.visible is True


@pytest.mark.parametrize(
    ("url", "opens_popup"),
    [
        ("", True),
        ("about:blank", True),
        ("data:text/html,<p>popup</p>", True),
        ("http://127.0.0.1/_anki/pages/popup", True),
        ("mailto:user@example.com", False),
        ("https://example.com/", False),
    ],
)
def test_api_popup_routes_urls_like_accept_navigation_request(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    opens_popup: bool,
) -> None:
    """Blank, data:, and allowed internal targets open in a non-API popup;
    other URLs go through the shared URL-scheme prompt."""
    from aqt import url_schemes

    shown: list[Any] = []
    opened: list[Any] = []
    opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
    opener._kind = AnkiWebViewKind.EDITOR
    monkeypatch.setattr(
        webview,
        "_is_internal_url",
        lambda candidate: (
            candidate.scheme() == "http" and candidate.authority() == "127.0.0.1"
        ),
    )

    def _record_popup(target: Any, geometry: Any = None) -> None:
        shown.append(target)

    def _record_scheme(target: Any) -> None:
        opened.append(target)

    monkeypatch.setattr(opener, "_show_popup", _record_popup)
    monkeypatch.setattr(url_schemes, "open_url_if_supported_scheme", _record_scheme)
    target = QUrl(url)
    request = type(
        "_Request",
        (),
        {
            "requestedUrl": lambda self: target,
            "requestedGeometry": lambda self: None,
        },
    )()
    opener._open_api_popup(request)
    if opens_popup:
        assert shown == [target]
        assert opened == []
    else:
        assert shown == []
        assert opened == [target]


def test_setup_popup_handler_connects_only_api_views(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The constructor handler connects newWindowRequested only for API views."""

    class _Signal:
        def __init__(self) -> None:
            self.slots: list[Any] = []

        def connect(self, slot: Any) -> None:
            self.slots.append(slot)

    class _Page:
        def __init__(self) -> None:
            self.newWindowRequested = _Signal()

    for kind, expected in (
        (AnkiWebViewKind.EDITOR, True),
        (AnkiWebViewKind.MAIN, False),
        (AnkiWebViewKind.DEFAULT, False),
    ):
        opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
        opener._kind = kind
        page = _Page()

        def _page(page: _Page = page) -> _Page:
            return page

        monkeypatch.setattr(opener, "page", _page)
        opener._setup_popup_handler()
        assert bool(page.newWindowRequested.slots) is expected
