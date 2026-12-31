# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from typing import Any

import pytest
from PyQt6.QtCore import QUrl

from aqt import webview
from aqt.webview import AnkiWebViewKind


class _FakeProfile:
    pass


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
    it. The main webview must also not share with the default/auxiliary group."""
    monkeypatch.setattr(webview, "QWebEngineProfile", _FakeProfile)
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


class _Signal:
    def __init__(self) -> None:
        self.slots: list[Any] = []

    def connect(self, slot: Any) -> None:
        self.slots.append(slot)

    def emit(self) -> None:
        for slot in self.slots:
            slot()


class _EmptyGeometry:
    def isEmpty(self) -> bool:
        return True


def _make_request(
    url: str,
    opened_in: list[Any],
) -> Any:
    target = QUrl(url)
    return type(
        "_Request",
        (),
        {
            "requestedUrl": lambda self: target,
            "requestedGeometry": lambda self: _EmptyGeometry(),
            "openIn": lambda self, page: opened_in.append(page),
        },
    )()


def _run_new_window_request(
    monkeypatch: pytest.MonkeyPatch,
    opener_kind: AnkiWebViewKind,
    url: str,
) -> tuple[list[Any], list[Any], Any]:
    created: list[Any] = []
    opened_in: list[Any] = []
    profile = object()
    popup_page = object()

    class _FakeWebView:
        def __init__(
            self,
            parent: Any = None,
            kind: AnkiWebViewKind = AnkiWebViewKind.DEFAULT,
            profile: Any = None,
            api_access: bool | None = None,
        ) -> None:
            self.parent = parent
            self.kind = kind
            self.profile = profile
            self.api_access = api_access
            self.visible = False
            self.destroyed = _Signal()
            created.append(self)

        def page(self) -> Any:
            return popup_page

        def show(self) -> None:
            self.visible = True

        def setAttribute(self, attribute: Any) -> None:
            self.attribute = attribute

        def setGeometry(self, geometry: Any) -> None:
            self.geometry = geometry

    class _OpenerPage:
        def profile(self) -> Any:
            return profile

    opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
    opener._kind = opener_kind
    opener_page = _OpenerPage()

    def _page() -> _OpenerPage:
        return opener_page

    monkeypatch.setattr(opener, "page", _page, raising=False)
    monkeypatch.setattr(webview, "_POPUP_WINDOWS", set())
    monkeypatch.setattr(webview, "AnkiWebView", _FakeWebView)
    monkeypatch.setattr(
        webview,
        "_is_internal_url",
        lambda candidate: (
            candidate.scheme() == "http" and candidate.authority() == "127.0.0.1"
        ),
    )
    request = _make_request(url, opened_in)
    opener._open_popup(request)
    return created, opened_in, profile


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
@pytest.mark.parametrize("opener_kind", [AnkiWebViewKind.EDITOR, AnkiWebViewKind.MAIN])
def test_new_window_request_uses_same_profile_without_api_access(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    opens_popup: bool,
    opener_kind: AnkiWebViewKind,
) -> None:
    """Allowed targets open in a popup sharing the opener's profile so Qt can
    hand the request to it, with API access disabled on the popup page. Other
    URLs use the shared URL-scheme prompt and never create a blank window."""
    from aqt import url_schemes

    opened: list[Any] = []

    def _record_opened(target: Any) -> None:
        opened.append(target)

    monkeypatch.setattr(
        url_schemes,
        "open_url_if_supported_scheme",
        _record_opened,
    )

    created, opened_in, profile = _run_new_window_request(monkeypatch, opener_kind, url)
    target = QUrl(url)
    if opens_popup:
        assert len(created) == 1
        popup = created[0]
        assert popup.kind is AnkiWebViewKind.DEFAULT
        assert popup.profile is profile
        assert popup.api_access is False
        assert popup.visible is True
        assert popup in webview._POPUP_WINDOWS
        assert opened_in == [popup.page()]
        assert opened == []
        popup.destroyed.emit()
        assert popup not in webview._POPUP_WINDOWS
    else:
        assert created == []
        assert opened_in == []
        assert opened == [target]


def test_create_window_always_hands_requests_to_new_window_requested() -> None:
    opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
    opener._kind = AnkiWebViewKind.MAIN
    assert opener.createWindow(None) is None


def test_setup_popup_handler_connects_every_view(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _Page:
        def __init__(self) -> None:
            self.newWindowRequested = _Signal()

    for kind in (
        AnkiWebViewKind.EDITOR,
        AnkiWebViewKind.MAIN,
        AnkiWebViewKind.DEFAULT,
    ):
        opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
        opener._kind = kind
        page = _Page()
        monkeypatch.setattr(opener, "page", lambda page=page: page)
        opener._setup_popup_handler()
        assert len(page.newWindowRequested.slots) == 1
