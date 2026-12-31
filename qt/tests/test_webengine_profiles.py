# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import dataclasses
from types import SimpleNamespace
from typing import Any, cast

import pytest
from PyQt6.QtCore import QUrl

import aqt
from aqt import webview
from aqt.webview import AnkiWebViewKind

_SERVER_URL = "http://127.0.0.1:40000"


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


@dataclasses.dataclass
class _RunResult:
    created: list[Any]
    opened_in: list[Any]
    opener_profile: Any
    default_profile: Any
    popup_page: Any


def _run_new_window_request(
    monkeypatch: pytest.MonkeyPatch,
    opener_kind: AnkiWebViewKind,
    url: str,
    *,
    open_links_externally: bool = True,
    same_profile_for_default: bool = False,
) -> _RunResult:
    created: list[Any] = []
    opened_in: list[Any] = []
    profile = object()
    default_profile = profile if same_profile_for_default else object()

    class _PopupPage:
        open_links_externally = True

    popup_page = _PopupPage()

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
            self.loaded: QUrl | None = None
            self.destroyed = _Signal()
            created.append(self)

        def page(self) -> Any:
            return popup_page

        def show(self) -> None:
            self.visible = True

        def load(self, url: QUrl) -> None:
            self.loaded = url

        def setAttribute(self, attribute: Any) -> None:
            self.attribute = attribute

        def setGeometry(self, geometry: Any) -> None:
            self.geometry = geometry

    class _OpenerPage:
        def __init__(self) -> None:
            self.open_links_externally = open_links_externally

        def profile(self) -> Any:
            return profile

        def _profileForPage(self, kind: AnkiWebViewKind) -> Any:
            assert kind is AnkiWebViewKind.DEFAULT
            return default_profile

    opener = webview.AnkiWebView.__new__(webview.AnkiWebView)
    opener._kind = opener_kind
    opener_page = _OpenerPage()

    def _page() -> _OpenerPage:
        return opener_page

    monkeypatch.setattr(opener, "page", _page, raising=False)
    monkeypatch.setattr(webview, "_POPUP_WINDOWS", set())
    monkeypatch.setattr(webview, "AnkiWebView", _FakeWebView)

    def _server_url() -> str:
        return _SERVER_URL

    monkeypatch.setattr(aqt, "mw", SimpleNamespace(serverURL=_server_url))
    monkeypatch.setattr(webview, "hmr_mode", False)
    request = _make_request(url, opened_in)
    opener._open_popup(request)
    return _RunResult(created, opened_in, profile, default_profile, popup_page)


@pytest.mark.parametrize(
    ("url", "opens_popup", "uses_opener_profile"),
    [
        ("", True, True),
        ("about:blank", True, True),
        ("data:text/html,<p>popup</p>", True, False),
        (_SERVER_URL + "/_anki/pages/popup", True, False),
        ("mailto:user@example.com", False, False),
        ("https://example.com/", False, False),
    ],
)
@pytest.mark.parametrize("opener_kind", [AnkiWebViewKind.EDITOR, AnkiWebViewKind.MAIN])
@pytest.mark.parametrize("open_links_externally", [True, False])
def test_new_window_request_isolates_popup_api_and_renderer(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    opens_popup: bool,
    uses_opener_profile: bool,
    opener_kind: AnkiWebViewKind,
    open_links_externally: bool,
) -> None:
    """URL and data popups navigate on their own and use the non-API default
    profile, a separate renderer from the opener. Blank popups share the
    opener's profile because Qt hands over their initial document with
    request.openIn(). Every popup has API access disabled on its page, and
    external URLs never open in a popup even when the opener embeds links."""
    from aqt import url_schemes

    opened: list[Any] = []

    def _record_opened(target: Any) -> None:
        opened.append(target)

    monkeypatch.setattr(
        url_schemes,
        "open_url_if_supported_scheme",
        _record_opened,
    )

    result = _run_new_window_request(
        monkeypatch,
        opener_kind,
        url,
        open_links_externally=open_links_externally,
    )
    target = QUrl(url)
    if opens_popup:
        assert len(result.created) == 1
        popup = result.created[0]
        assert popup.kind is AnkiWebViewKind.DEFAULT
        assert popup.api_access is False
        assert popup.visible is True
        assert popup in webview._POPUP_WINDOWS
        assert result.popup_page.open_links_externally is True
        if uses_opener_profile:
            assert popup.profile is result.opener_profile
            assert result.opened_in == [popup.page()]
            assert popup.loaded is None
        else:
            assert popup.profile is result.default_profile
            assert result.default_profile is not result.opener_profile
            assert result.opened_in == []
            assert popup.loaded == target
        assert opened == []
        popup.destroyed.emit()
        assert popup not in webview._POPUP_WINDOWS
    else:
        assert result.created == []
        assert result.opened_in == []
        assert opened == [target]


@pytest.mark.parametrize(
    "url",
    [
        _SERVER_URL + "/_anki/pages/popup",
        "data:text/html,<p>popup</p>",
    ],
)
def test_same_profile_url_popup_completes_the_request(
    monkeypatch: pytest.MonkeyPatch,
    url: str,
) -> None:
    from aqt import url_schemes

    opened: list[Any] = []

    def _record_opened(target: Any) -> None:
        opened.append(target)

    monkeypatch.setattr(url_schemes, "open_url_if_supported_scheme", _record_opened)
    result = _run_new_window_request(
        monkeypatch,
        AnkiWebViewKind.DEFAULT,
        url,
        same_profile_for_default=True,
    )
    assert len(result.created) == 1
    popup = result.created[0]
    assert popup.profile is result.opener_profile
    assert result.opened_in == [popup.page()]
    assert popup.loaded is None
    assert opened == []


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


def test_anki_web_page_api_access_is_keyed_by_profile_with_overrides(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class _FakeAuthInterceptor:
        def __init__(self, parent: Any = None, api_enabled: bool = False) -> None:
            self.parent = parent
            self._api_enabled = api_enabled

    installed: list[Any] = []

    def _skip_qt_init(self: Any, profile: Any, parent: Any) -> None:
        pass

    def _inject_noop(self: Any, profile: Any, script: Any) -> None:
        pass

    def _setup_bridge_noop(self: Any) -> None:
        pass

    def _record_interceptor(self: Any, interceptor: Any) -> None:
        installed.append(interceptor)

    def _no_bridge(_: str) -> None:
        pass

    monkeypatch.setattr(webview, "AuthInterceptor", _FakeAuthInterceptor)
    monkeypatch.setattr(webview, "QWebEngineProfile", _FakeProfile)
    monkeypatch.setattr(webview, "_profile_cache", {})
    monkeypatch.setattr(webview.QWebEnginePage, "__init__", _skip_qt_init)
    monkeypatch.setattr(webview.AnkiWebPage, "_inject_user_script", _inject_noop)
    monkeypatch.setattr(webview.AnkiWebPage, "_setupBridge", _setup_bridge_noop)
    monkeypatch.setattr(
        webview.AnkiWebPage, "setUrlRequestInterceptor", _record_interceptor
    )
    for kind in (
        AnkiWebViewKind.DEFAULT,
        AnkiWebViewKind.MAIN,
        AnkiWebViewKind.TOP_TOOLBAR,
        AnkiWebViewKind.BOTTOM_TOOLBAR,
        AnkiWebViewKind.PREVIEWER,
        AnkiWebViewKind.CARD_LAYOUT,
    ):
        assert kind not in webview._API_ACCESS_KINDS

    def _new_page(
        kind: AnkiWebViewKind,
        api_access: bool | None = None,
        profile: Any = None,
    ) -> webview.AnkiWebPage:
        before = len(installed)
        page = webview.AnkiWebPage(
            _no_bridge,
            kind=kind,
            profile=profile,
            api_access=api_access,
        )
        assert page._auth_interceptor.parent is page
        if page._auth_interceptor._api_enabled:
            assert installed[before:] == [page._auth_interceptor]
        else:
            assert installed[before:] == []
        return page

    for kind in AnkiWebViewKind:
        page = _new_page(kind)
        assert page._auth_interceptor._api_enabled is (
            kind in webview._API_ACCESS_KINDS
        )
    custom_profile = cast(Any, _FakeProfile())
    assert (
        _new_page(
            AnkiWebViewKind.EDITOR, profile=custom_profile
        )._auth_interceptor._api_enabled
        is False
    )
    assert (
        _new_page(
            AnkiWebViewKind.EDITOR, api_access=False
        )._auth_interceptor._api_enabled
        is False
    )
    assert (
        _new_page(
            AnkiWebViewKind.DEFAULT, api_access=True
        )._auth_interceptor._api_enabled
        is True
    )
