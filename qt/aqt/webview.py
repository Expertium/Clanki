# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import dataclasses
import json
import logging
import os
import re
import sys
import time
import weakref
from collections.abc import Callable, Sequence
from enum import Enum
from types import MethodType
from typing import TYPE_CHECKING, Any, Type, cast

from google.protobuf.json_format import MessageToDict
from typing_extensions import TypedDict, Unpack

import anki
import anki.lang
from anki._legacy import deprecated
from anki.lang import is_rtl
from anki.utils import hmr_mode, is_lin, is_mac, is_win, to_json_bytes
from aqt import colors, gui_hooks
from aqt.branding import APP_NAME
from aqt.operations import OpChanges
from aqt.page_reveal import (
    HOLD_ATTRIBUTE,
    HOLD_CLASS,
    HOLD_CSS,
    READY_COMMAND,
    READY_JS,
    page_reveal,
)
from aqt.qt import *
from aqt.qt import sip
from aqt.theme import theme_manager
from aqt.utils import is_gesture_or_zoom_event, openLink, tr

logger = logging.getLogger(__name__)

serverbaseurl = re.compile(r"^.+:\/\/[^\/]+")

if TYPE_CHECKING:
    from aqt.mediasrv import PageContext

BridgeCommandHandler = Callable[[str], Any]


class AnkiWebViewKind(Enum):
    """Enum registry of all web views managed by Anki

    The value of each entry corresponds to the web view's title.

    When introducing a new web view, please add it to the registry below.
    """

    DEFAULT = "default"
    MAIN = "main webview"
    TOP_TOOLBAR = "top toolbar"
    BOTTOM_TOOLBAR = "bottom toolbar"
    DECK_OPTIONS = "deck options"
    EDITOR = "editor"
    LEGACY_DECK_STATS = "legacy deck stats"
    DECK_STATS = "deck stats"
    PREVIEWER = "previewer"
    CHANGE_NOTETYPE = "change notetype"
    CARD_LAYOUT = "card layout"
    BROWSER_CARD_INFO = "browser card info"
    IMPORT_CSV = "csv import"
    EMPTY_CARDS = "empty cards"
    FIND_DUPLICATES = "find duplicates"
    FIELDS = "fields"
    IMPORT_LOG = "import log"
    IMPORT_ANKI_PACKAGE = "anki package import"
    PREFERENCES = "preferences"


_POPUP_WINDOWS: set[Any] = set()


def _is_internal_url(url: QUrl) -> bool:
    from aqt import mw

    server = QUrl(mw.serverURL())
    if url.scheme() == server.scheme() and url.authority() == server.authority():
        return True
    # Vite server
    return (
        bool(hmr_mode)
        and url.scheme() == "http"
        and url.host() == "127.0.0.1"
        and url.port() == 5173
    )


def _is_internal_page_url(url: QUrl) -> bool:
    from aqt.mediasrv import get_sveltekit_route

    if not _is_internal_url(url):
        return False
    path = url.path()
    return (
        path.startswith("/_anki/pages/")
        or path == "/_anki/legacyPageData"
        or bool(get_sveltekit_route(path[1:]))
    )


class AuthInterceptor(QWebEngineUrlRequestInterceptor):
    _api_enabled = False

    def __init__(self, parent: QObject | None = None, api_enabled: bool = False):
        super().__init__(parent)
        self._api_enabled = api_enabled

    def interceptRequest(self, info):
        from aqt.mediasrv import _APIKEY

        if (
            self._api_enabled
            and _is_internal_url(info.requestUrl())
            and info.resourceType()
            == QWebEngineUrlRequestInfo.ResourceType.ResourceTypeXhr
            and info.requestMethod() == b"POST"
        ):
            info.setHttpHeader(b"Authorization", f"Bearer {_APIKEY}".encode("utf-8"))


def page_load_number(query: str) -> str | None:
    """The `load` number of a page URL's query (AnkiWebView._setHtml), which
    the page sends back with its domDone; None for a page without one."""
    load = re.search(r"(?:^|&)load=(\d+)(?:&|$)", query)
    return load.group(1) if load else None


def _create_bridge_script() -> QWebEngineScript:
    qwebchannel = ":/qtwebchannel/qwebchannel.js"
    jsfile = QFile(qwebchannel)
    if not jsfile.open(QIODevice.OpenModeFlag.ReadOnly):
        print(f"Error opening '{qwebchannel}': {jsfile.error()}", file=sys.stderr)
    jstext = bytes(cast(bytes, jsfile.readAll())).decode("utf-8")
    jsfile.close()

    script = QWebEngineScript()
    script.setSourceCode(
        jstext
        + """
        var pycmd, bridgeCommand;
        new QWebChannel(qt.webChannelTransport, function(channel) {
            bridgeCommand = pycmd = function (arg, cb) {
                var resultCB = function (res) {
                    // pass result back to user-provided callback
                    if (cb) {
                        cb(JSON.parse(res));
                    }
                }
            
                channel.objects.py.cmd(arg, resultCB);
                return false;
            }
            // the load this page came from, so that a late domDone of the
            // page before cannot count for the next one (AnkiWebView._setHtml)
            var clankiLoad = new URLSearchParams(window.location.search).get("load");
            pycmd(clankiLoad ? "domDone:" + clankiLoad : "domDone");
    """
        + READY_JS
        + """
        });
    """
    )
    script.setWorldId(QWebEngineScript.ScriptWorldId.MainWorld)
    script.setInjectionPoint(QWebEngineScript.InjectionPoint.DocumentReady)
    script.setRunsOnSubFrames(False)

    return script


_bridge_script = _create_bridge_script()

# One cached off-the-record profile per failure domain. Under
# --process-per-site, Chromium runs pages of one profile and site in a single
# renderer, so a card script that hangs or crashes a card-preview renderer
# does not take the toolbars or the main window with it.
_profile_cache: dict[str, QWebEngineProfile] = {}

# Views of these kinds may call the media server API.
_API_ACCESS_KINDS = (
    AnkiWebViewKind.DECK_OPTIONS,
    AnkiWebViewKind.EDITOR,
    AnkiWebViewKind.DECK_STATS,
    AnkiWebViewKind.CHANGE_NOTETYPE,
    AnkiWebViewKind.BROWSER_CARD_INFO,
    AnkiWebViewKind.IMPORT_ANKI_PACKAGE,
    AnkiWebViewKind.IMPORT_CSV,
    AnkiWebViewKind.IMPORT_LOG,
    AnkiWebViewKind.PREFERENCES,
)


def _profile_group(kind: AnkiWebViewKind) -> str:
    if kind in _API_ACCESS_KINDS:
        return "api"
    if kind is AnkiWebViewKind.MAIN:
        return "main"
    if kind in (AnkiWebViewKind.TOP_TOOLBAR, AnkiWebViewKind.BOTTOM_TOOLBAR):
        return "toolbars"
    if kind in (AnkiWebViewKind.PREVIEWER, AnkiWebViewKind.CARD_LAYOUT):
        return "card_previews"
    return "no_api"


def _js_dialog(
    text: str, buttons: QMessageBox.StandardButton, icon: QMessageBox.Icon
) -> QMessageBox:
    from aqt import mw

    mb = QMessageBox(icon, APP_NAME, text, buttons, mw.app.activeWindow() or mw)
    mb.setTextFormat(Qt.TextFormat.PlainText)
    return mb


class AnkiWebPage(QWebEnginePage):
    def __init__(
        self,
        onBridgeCmd: BridgeCommandHandler,
        kind: AnkiWebViewKind = AnkiWebViewKind.DEFAULT,
        parent: QObject | None = None,
        profile: QWebEngineProfile | None = None,
        api_access: bool | None = None,
    ) -> None:
        if profile is None:
            profile = self._profileForPage(kind)
        self._inject_user_script(profile, _bridge_script)
        QWebEnginePage.__init__(self, profile, parent)
        self._onBridgeCmd = onBridgeCmd
        self._kind = kind
        # Page-level authentication keeps API access off popups that share an
        # opener's profile so Qt can hand them the new-window request. API access
        # follows the resolved profile so custom add-on profiles keep their own
        # interceptor and never receive our key by kind alone.
        api_enabled = (
            profile is _profile_cache.get("api") if api_access is None else api_access
        )
        self._auth_interceptor = AuthInterceptor(self, api_enabled=api_enabled)
        # Available since Qt 5.13, below our minimum supported Qt version.
        if api_enabled:
            self.setUrlRequestInterceptor(self._auth_interceptor)
        self._setupBridge()
        self.open_links_externally = True

    def _profileForPage(self, kind: AnkiWebViewKind) -> QWebEngineProfile:
        group = _profile_group(kind)
        profile = _profile_cache.get(group)
        if profile is None:
            profile = QWebEngineProfile()
            _profile_cache[group] = profile
        return profile

    def _setupBridge(self) -> None:
        # Add-on compatibility: For existing add-on callers that override the init
        # and invoke _setupBridge directly (e.g. in order to use a custom web profile),
        # we need to ensure that the bridge script is injected into the profile scripts,
        # if it has yet to be injected.
        profile = self.profile()
        assert profile is not None
        scripts = profile.scripts()
        assert scripts is not None

        if not scripts.contains(_bridge_script):
            print("add-on callers should not call _setupBridge directly")
            self._inject_user_script(profile, _bridge_script)

        class Bridge(QObject):
            def __init__(self, bridge_handler: Callable[[str], Any]) -> None:
                super().__init__()
                self.onCmd = bridge_handler

            @pyqtSlot(str, result=str)  # type: ignore
            def cmd(self, str: str) -> Any:
                return json.dumps(self.onCmd(str))

        self._bridge = Bridge(self._onCmd)

        self._channel = QWebChannel(self)
        self._channel.registerObject("py", self._bridge)
        self.setWebChannel(self._channel)

    def _inject_user_script(
        self, profile: QWebEngineProfile, script: QWebEngineScript
    ) -> None:
        scripts = profile.scripts()
        assert scripts is not None
        scripts.insert(script)

    def javaScriptConsoleMessage(
        self,
        level: QWebEnginePage.JavaScriptConsoleMessageLevel,
        msg: str | None,
        line: int,
        srcID: str | None,
    ) -> None:
        # not translated because console usually not visible,
        # and may only accept ascii text
        assert srcID is not None
        if srcID.startswith("data"):
            srcID = ""
        else:
            srcID = serverbaseurl.sub("", srcID[:80], 1)
        if level == QWebEnginePage.JavaScriptConsoleMessageLevel.InfoMessageLevel:
            level_str = "info"
        elif level == QWebEnginePage.JavaScriptConsoleMessageLevel.WarningMessageLevel:
            level_str = "warning"
        elif level == QWebEnginePage.JavaScriptConsoleMessageLevel.ErrorMessageLevel:
            level_str = "error"
        else:
            level_str = str(level)
        buf = "JS %(t)s %(f)s:%(a)d %(b)s" % dict(
            t=level_str, a=line, f=srcID, b=f"{msg}\n"
        )
        if "MathJax localStorage" in buf:
            # silence localStorage noise
            return
        elif "link preload" in buf:
            # silence 'link preload' warning on the first card
            return
        # ensure we don't try to write characters the terminal can't handle
        buf = buf.encode(sys.stdout.encoding, "backslashreplace").decode(
            sys.stdout.encoding
        )
        # output to stdout because it may raise error messages on the anki GUI
        # https://github.com/ankitects/anki/pull/560
        sys.stdout.write(buf)

    def acceptNavigationRequest(
        self, url: QUrl, navType: Any, isMainFrame: bool
    ) -> bool:
        if not self.open_links_externally:
            return super().acceptNavigationRequest(url, navType, isMainFrame)

        if _is_internal_page_url(url):
            return super().acceptNavigationRequest(url, navType, isMainFrame)

        if not isMainFrame:
            return True
        # data: links generated by setHtml()
        if url.scheme() == "data":
            return True
        # catch buggy <a href='#' onclick='func()'> links
        from aqt import mw

        if url.matches(
            QUrl(mw.serverURL()), cast(Any, QUrl.UrlFormattingOption.RemoveFragment)
        ):
            print("onclick handler needs to return false")
            return False
        # load all other links in browser
        from aqt.url_schemes import open_url_if_supported_scheme

        open_url_if_supported_scheme(url)
        return False

    def _onCmd(self, str: str) -> Any:
        return self._onBridgeCmd(str)

    def javaScriptAlert(self, frame: Any, text: str | None) -> None:
        if text is None:
            return

        dialog = _js_dialog(
            text,
            QMessageBox.StandardButton.Ok,
            QMessageBox.Icon.Information,
        )
        dialog.exec()

    def javaScriptConfirm(self, frame: Any, text: str | None) -> bool:
        if text is None:
            return False

        dialog = _js_dialog(
            text,
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.Icon.Question,
        )
        return dialog.exec() == QMessageBox.StandardButton.Yes


# Add-ons
##########################################################################


@dataclasses.dataclass
class WebContent:
    """Stores all dynamically modified content that a particular web view
    will be populated with.

    Attributes:
        body {str} -- HTML body
        head {str} -- HTML head
        css {List[str]} -- List of media server subpaths,
                           each pointing to a CSS file
        js {List[str]} -- List of media server subpaths,
                          each pointing to a JS file

    Important Notes:
        - When modifying the attributes specified above, please make sure your
        changes only perform the minimum required edits to make your add-on work.
        You should avoid overwriting or interfering with existing data as much
        as possible, instead opting to append your own changes, e.g.:

            def on_webview_will_set_content(web_content: WebContent, context) -> None:
                web_content.body += "<my_html>"
                web_content.head += "<my_head>"

        - The paths specified in `css` and `js` need to be accessible by Anki's
          media server. All list members without a specified subpath are assumed
          to be located under `/_anki`, which is the media server subpath used
          for all web assets shipped with Anki.

          Add-ons may expose their own web assets by utilizing
          aqt.addons.AddonManager.setWebExports(). Web exports registered
          in this manner may then be accessed under the `/_addons` subpath.

          E.g., to allow access to a `my-addon.js` and `my-addon.css` residing
          in a "web" subfolder in your add-on package, first register the
          corresponding web export:

          > from aqt import mw
          > mw.addonManager.setWebExports(__name__, r"web/.*(css|js)")

          Then append the subpaths to the corresponding web_content fields
          within a function subscribing to gui_hooks.webview_will_set_content:

              def on_webview_will_set_content(web_content: WebContent, context) -> None:
                  addon_package = mw.addonManager.addonFromModule(__name__)
                  web_content.css.append(
                      f"/_addons/{addon_package}/web/my-addon.css")
                  web_content.js.append(
                      f"/_addons/{addon_package}/web/my-addon.js")

          Note that '/' will also match the os specific path separator.
    """

    body: str = ""
    head: str = ""
    css: list[str] = dataclasses.field(default_factory=lambda: [])
    js: list[str] = dataclasses.field(default_factory=lambda: [])


# Main web view
##########################################################################


def _weak_hook_handler(
    hook: Any, method: Callable[..., Any], description: str
) -> Callable[..., Any]:
    """Wrap a webview's bound method for registration on a global hook.

    The hook only holds a weak reference to the webview, so a webview that is
    destroyed without a cleanup() call is not kept alive by the hook,
    and its handler removes itself the next time the hook fires.
    """
    ref = weakref.WeakMethod(cast(MethodType, method))

    def handler(*args: Any, **kwargs: Any) -> None:
        bound = ref()
        if bound is not None and not sip.isdeleted(
            cast(sip.simplewrapper, bound.__self__)
        ):
            bound(*args, **kwargs)
            return
        logger.warning("%s was destroyed without a cleanup() call", description)
        # hooks iterate over the live handler list, so defer the removal
        QTimer.singleShot(0, lambda: hook.remove(handler))

    return handler


class _SparePage:
    """Keeps one started web page ready in the background, so the next Add,
    Edit, Browser editor or Card Info view does not start a renderer
    process of its own.

    Starting a view's renderer is about half the time of its first page:
    measured offscreen on a copy of Andrew's collection, a new editor view
    took 210-373 ms to its page, and 106-187 ms when its renderer had been
    started before (Card Info: 230-494 ms and 129-236 ms). The spare page
    loads an empty page from the media server, so its renderer belongs to
    the same site as the real pages, which then reuse it.

    A view of one of KINDS adopts the spare page instead of making one, if
    the spare has finished loading; otherwise it makes its own, as before.
    The page is used by one view only and goes with it. A new spare is made
    REWARM_MS later. The first one is made WARM_DELAY_MS after the profile
    opens, never while start-up work or a window that holds the user runs,
    and it is released when the profile closes. It costs one renderer
    process (about 30-50 MB)."""

    # the kinds that use the API profile, whose pages the spare can serve
    KINDS = (AnkiWebViewKind.EDITOR, AnkiWebViewKind.BROWSER_CARD_INFO)
    WARM_DELAY_MS = 45_000
    WARM_RETRY_MS = 10_000
    REWARM_MS = 2_000

    def __init__(self) -> None:
        self._page: AnkiWebPage | None = None
        self._ready = False
        self._profile = 0

    def on_profile_did_open(self) -> None:
        self._profile += 1
        self._warm_later(self.WARM_DELAY_MS)

    def on_profile_will_close(self) -> None:
        # a pending warm-up belongs to this profile
        self._profile += 1
        page, self._page, self._ready = self._page, None, False
        if page is not None:
            self._forget(page)
            page.deleteLater()

    def _warm_later(self, delay_ms: int) -> None:
        from aqt import mw

        profile = self._profile
        mw.progress.single_shot(delay_ms, lambda: self._warm(profile), False)

    def _warm(self, profile: int) -> None:
        import aqt.fsrs_predictions
        from aqt import mw, rwkv_scheduler
        from aqt.mediasrv import PageContext

        if profile != self._profile or mw.col is None or self._page is not None:
            return
        if (
            rwkv_scheduler.rwkv_state_cache_loading(mw)
            or aqt.fsrs_predictions.is_holding_collection()
            or mw.state not in ("deckBrowser", "overview", "review")
            or mw.app.activeModalWidget() is not None
        ):
            self._warm_later(self.WARM_RETRY_MS)
            return
        page = AnkiWebPage(lambda _cmd: None, self.KINDS[0])
        page.setBackgroundColor(theme_manager.qcolor(colors.CANVAS))
        self._page, self._ready = page, False

        def loaded(ok: bool) -> None:
            if self._page is page:
                self._ready = ok

        qconnect(page.loadFinished, loaded)
        mw.mediaServer.set_page_html(id(page), "", PageContext.UNKNOWN)
        page.load(QUrl(f"{mw.serverURL()}_anki/legacyPageData?id={id(page)}"))

    def take(
        self, kind: AnkiWebViewKind, handler: BridgeCommandHandler, view: QObject
    ) -> AnkiWebPage | None:
        """The started page, now the view's, or None to make a new one."""
        if kind not in self.KINDS or not self._ready or self._page is None:
            return None
        page, self._page, self._ready = self._page, None, False
        page.setParent(view)
        page._onBridgeCmd = handler
        page._kind = kind
        history = page.history()
        if history is not None:
            history.clear()
        self._forget(page)
        self._warm_later(self.REWARM_MS)
        return page

    def _forget(self, page: AnkiWebPage) -> None:
        from aqt import mw

        mw.progress.single_shot(
            5000, lambda: mw.mediaServer.clear_page_html(id(page)), False
        )


_spare_page = _SparePage()


def setup_spare_web_page() -> None:
    gui_hooks.profile_did_open.append(_spare_page.on_profile_did_open)
    gui_hooks.profile_will_close.append(_spare_page.on_profile_will_close)


def only_builtin_handlers(hook: Any) -> bool:
    """True when every handler of a gui hook comes from Clanki itself (the
    aqt and anki packages), not from an add-on."""
    return all(
        getattr(handler, "__module__", "").startswith(("aqt.", "anki."))
        for handler in getattr(hook, "_hooks", [])
    )


# marks what a page drawn into the open one keeps and swaps (webview.ts)
_FRAME_SCRIPT_ATTRIBUTE = "data-clanki-frame"
_SCREEN_CSS_ATTRIBUTE = "data-clanki-screen-css"
PAGE_READY_COMMAND = "clankiPageReady:"
PAGE_FAILED_COMMAND = "clankiPageFailed:"


@dataclasses.dataclass
class _OpenPage:
    """A page from stdHtml(shares_frame=True) that is open in the web view:
    what a later page must share with it to be drawn into it."""

    # the head and the document's attributes, all but the screen's own
    # style sheets and scripts
    frame: str
    # the screen's style sheets, in order
    css: tuple[str, ...]
    # every script of the frame the page has run
    scripts: frozenset[str]


@dataclasses.dataclass
class _StagedPage:
    """A page being drawn into the open one."""

    token: str
    html: str
    context: PageContext
    open_page: _OpenPage
    # the page a fresh load of `html` gives, if the swap fails
    loaded_page: _OpenPage


class AnkiWebView(QWebEngineView):
    allow_drops = False
    _kind: AnkiWebViewKind
    # the page stdHtml(shares_frame=True) drew last, while it is open
    _open_page: _OpenPage | None = None
    _staged_page: _StagedPage | None = None

    def __init__(
        self,
        parent: QWidget | None = None,
        title: str = "",  # used by add-ons; in Anki code use kind instead to set title
        kind: AnkiWebViewKind = AnkiWebViewKind.DEFAULT,
        profile: QWebEngineProfile | None = None,
        api_access: bool | None = None,
    ) -> None:
        QWebEngineView.__init__(self, parent=parent)
        self._kind = kind
        self.set_title(kind.value)
        page = None
        if profile is None and api_access is None:
            page = _spare_page.take(kind, self._onBridgeCmd, self)
        if page is None:
            page = AnkiWebPage(
                self._onBridgeCmd, kind, self, profile=profile, api_access=api_access
            )
        self.setPage(page)
        self._setup_popup_handler()
        # reduce flicker
        self.page().setBackgroundColor(theme_manager.qcolor(colors.CANVAS))

        # in new code, use .set_bridge_command() instead of setting this directly
        self.onBridgeCmd: Callable[[str], Any] = self.defaultOnBridgeCmd

        self._domDone = True
        self._pendingActions: list[tuple[str, Sequence[Any]]] = []
        # every page _setHtml() loads gets its own number; the page sends it
        # back with its domDone (see _onBridgeCmd)
        self._load_serial = 0
        self._content_serial = 0
        self._expected_load: str | None = None
        self.requiresCol = True
        self._disable_zoom = False
        self._uses_dynamic_styling = False

        self.resetHandlers()
        self._filterSet = False

        description = f"{type(self).__name__} ({kind.value})"
        self._hook_subscriptions: list[tuple[Any, Callable[..., Any]]] = []
        for hook, method in (
            (gui_hooks.theme_did_change, self.on_theme_did_change),
            (gui_hooks.body_classes_need_update, self.on_body_classes_need_update),
            (gui_hooks.operation_did_execute, self.on_operation_did_execute),
        ):
            handler = _weak_hook_handler(hook, method, description)
            hook.append(handler)
            self._hook_subscriptions.append((hook, handler))
        qconnect(self.loadFinished, self._on_load_finished)

    def _on_load_finished(self) -> None:
        self.eval(
            """
        document.addEventListener("keydown", function(evt) {
            if (evt.key === "Escape") {
                pycmd("close");
            }
        });
        """
        )
        if self._uses_dynamic_styling:
            self.add_dynamic_styling_and_props_then_show()

    def page(self) -> AnkiWebPage:
        return cast(AnkiWebPage, super().page())

    @property
    def kind(self) -> AnkiWebViewKind:
        """Used by add-ons to identify the webview kind"""
        return self._kind

    def set_title(self, title: str) -> None:
        self.title = title  # type: ignore[assignment]

    def disable_zoom(self) -> None:
        self._disable_zoom = True

    def _setup_popup_handler(self) -> None:
        # Every view goes through newWindowRequested so navigation policy runs
        # before a popup window is created or shown.
        qconnect(self.page().newWindowRequested, self._open_popup)

    def createWindow(
        self, windowType: QWebEnginePage.WebWindowType
    ) -> QWebEngineView | None:
        # Return None so Qt emits newWindowRequested with the requested URL.
        return None

    def _open_popup(self, request: QWebEngineNewWindowRequest) -> None:
        url = request.requestedUrl()
        page = self.page()
        is_blank = url.isEmpty() or (
            url.scheme() == "about" and url.path() in ("", "blank")
        )
        is_data = url.scheme() == "data"
        # External URLs never open in a bridge-enabled popup, even when the
        # opener embeds links itself (set_open_links_externally(False)).
        if not (_is_internal_page_url(url) or is_data or is_blank):
            if _is_internal_url(url):
                from aqt import mw

                if url.matches(
                    QUrl(mw.serverURL()),
                    cast(Any, QUrl.UrlFormattingOption.RemoveFragment),
                ):
                    return
            from aqt.url_schemes import open_url_if_supported_scheme

            open_url_if_supported_scheme(url)
            return
        # Blank popups need the opener's profile because Qt hands their
        # initial document over with request.openIn(). That document is
        # same-origin with the opener and inherits its request context,
        # including API authorization when the opener has it. URL and data
        # popups navigate on their own, so they use the non-API default
        # profile and renderer, which a crash cannot share with the opener.
        # The popup page is created with api_access=False so it never enables
        # API authorization of its own in either case.
        popup_profile = (
            page.profile()
            if is_blank
            else page._profileForPage(AnkiWebViewKind.DEFAULT)
        )
        uses_opener_context = popup_profile is page.profile()
        popup = AnkiWebView(
            kind=AnkiWebViewKind.DEFAULT,
            profile=popup_profile,
            api_access=False,
        )
        _POPUP_WINDOWS.add(popup)
        qconnect(popup.destroyed, lambda: _POPUP_WINDOWS.discard(popup))
        popup.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        geometry = request.requestedGeometry()
        if geometry is not None and not geometry.isEmpty():
            popup.setGeometry(geometry)
        popup.show()
        # Same-profile requests must complete through Qt so the popup remains
        # the opener's JavaScript window target; cross-profile popups cannot.
        if uses_opener_context:
            request.openIn(popup.page())
        else:
            popup.load(url)

    def eventFilter(self, obj: QObject | None, evt: QEvent | None) -> bool:
        if evt is None:
            return False
        if self._disable_zoom and is_gesture_or_zoom_event(evt):
            return True

        if (
            isinstance(evt, QMouseEvent)
            and evt.type() == QEvent.Type.MouseButtonRelease
        ):
            from aqt import mw

            if evt.button() == Qt.MouseButton.MiddleButton and is_lin:
                if mw.pm.middle_click_paste_enabled():
                    self.onMiddleClickPaste()
                return True

        return False

    def set_open_links_externally(self, enable: bool) -> None:
        self.page().open_links_externally = enable

    def onEsc(self) -> None:
        w = self.parent()
        while w:
            if isinstance(w, QDialog) or isinstance(w, QMainWindow):
                from aqt import mw

                # esc in a child window closes the window
                if w != mw:
                    w.close()
                else:
                    # in the main window, removes focus from type in area
                    parent = self.parent()
                    assert isinstance(parent, QWidget)
                    parent.setFocus()
                break
            w = w.parent()

    def onCopy(self) -> None:
        self.triggerPageAction(QWebEnginePage.WebAction.Copy)

    def onCut(self) -> None:
        self.triggerPageAction(QWebEnginePage.WebAction.Cut)

    def onPaste(self) -> None:
        self.triggerPageAction(QWebEnginePage.WebAction.Paste)

    def onMiddleClickPaste(self) -> None:
        self.triggerPageAction(QWebEnginePage.WebAction.Paste)

    def onSelectAll(self) -> None:
        self.triggerPageAction(QWebEnginePage.WebAction.SelectAll)

    def contextMenuEvent(self, evt: QContextMenuEvent | None) -> None:
        m = QMenu(self)
        self._maybe_add_copy_action(m)
        gui_hooks.webview_will_show_context_menu(self, m)
        if m.actions():
            m.popup(QCursor.pos())

    def _maybe_add_copy_action(self, menu: QMenu) -> None:
        if self.hasSelection():
            a = menu.addAction(tr.actions_copy())
            assert a is not None
            qconnect(a.triggered, self.onCopy)

    def dropEvent(self, evt: QDropEvent | None) -> None:
        if self.allow_drops:
            super().dropEvent(evt)

    def setHtml(  #  type: ignore[override]
        self, html: str, context: PageContext | None = None
    ) -> None:
        from aqt.mediasrv import PageContext

        # discard any previous pending actions
        self._pendingActions = []
        self._domDone = True
        if context is None:
            context = PageContext.UNKNOWN
        self._queueAction("setHtml", html, context)
        self.set_open_links_externally(True)
        self.allow_drops = False
        self.show()

    def _setHtml(self, html: str, context: PageContext) -> None:
        """Send page data to media server, then surf to it.

        This function used to be implemented by QWebEngine's
        .setHtml() call. It is no longer used, as it has a
        maximum size limit, and due to security changes, it
        will stop working in the future."""
        from aqt import mw

        oldFocus = mw.app.focusWidget()
        self._domDone = False

        webview_id = id(self)
        mw.mediaServer.set_page_html(webview_id, html, context)
        self._load_serial += 1
        self.load_url(
            QUrl(
                f"{mw.serverURL()}_anki/legacyPageData?id={webview_id}"
                f"&load={self._load_serial}"
            )
        )

        # work around webengine stealing focus on setHtml()
        # fixme: check which if any qt versions this is still required on
        if oldFocus:
            oldFocus.setFocus()

    @property
    def content_serial(self) -> int:
        """Changes each time the web view is asked to show other content: a
        page load of any kind, or a page drawn into the open page
        (`stdHtml(into_open_page=True)`, which keeps the load number). A
        screen that drew a page and saw this number stay the same knows the
        page on screen, or the page that is loading, is still its own."""
        return self._content_serial

    def load_url(self, url: QUrl) -> None:
        self._content_serial += 1
        self._open_page = None
        self._staged_page = None
        page_reveal().load_started(self)
        # allow queuing actions when loading url directly
        self._domDone = False
        # a page without a load number (a page of its own URL) sends a plain
        # domDone, as every page did before
        self._expected_load = page_load_number(url.query())
        self.allow_drops = False
        super().load(url)

    def app_zoom_factor(self) -> float:
        # overridden scale factor?
        webscale = os.environ.get("ANKI_WEBSCALE")
        if webscale:
            return float(webscale)

        if qtmajor > 5 or is_mac:
            return 1
        screen = QApplication.desktop().screen()  # type: ignore
        if screen is None:
            return 1

        dpi = screen.logicalDpiX()
        factor = dpi / 96.0
        if is_lin:
            factor = max(1, factor)
            return factor
        return 1

    def setPlaybackRequiresGesture(self, value: bool) -> None:
        settings = self.settings()
        assert settings is not None
        settings.setAttribute(
            QWebEngineSettings.WebAttribute.PlaybackRequiresUserGesture, value
        )

    def standard_css(self) -> str:
        color_hl = theme_manager.var(colors.BORDER_FOCUS)
        font_size = self.font().pointSizeF() * self.logicalDpiX() / 72
        if is_win:
            # T: include a font for your language on Windows, eg: "Segoe UI", "MS Mincho"
            family = tr.qt_misc_segoe_ui()
            button_style = f"""
button {{ font-family: {family}; }}
            """
            font = f"font-family:{family};"
        elif is_mac:
            family = "Helvetica"
            font = f'font-family:"{family}";'
            button_style = """
button {
    --canvas: #fff;
    -webkit-appearance: none;
    background: var(--canvas);
    border-radius: var(--border-radius);
    padding: 3px 12px;
    border: 1px solid var(--border);
    box-shadow: 0px 1px 3px var(--border-subtle);
    font-family: Helvetica
}
.night-mode button { --canvas: #606060; --fg: #eee; }
"""
        else:
            family = self.font().family()
            font = f'font-family:"{family}", sans-serif;'
            button_style = """
/* Buttons */
button{{ 
    font-family: "{family}", sans-serif;
}}
/* Input field focus outline */
textarea:focus, input:focus, input[type]:focus, .uneditable-input:focus,
div[contenteditable="true"]:focus {{   
    outline: 0 none;
    border-color: {color_hl};
}}""".format(
                family=family,
                color_hl=color_hl,
            )

        system_font_size_css = f"font-size: {font_size}px; --bs-body-font-size: {font_size}px; --font-size: {font_size}px;"
        zoom = self.app_zoom_factor()

        return f"""
body {{ zoom: {zoom}; background-color: var(--canvas); }}
html {{ {font} }}
:root.system-font-size, :root.night-mode.system-font-size {{ {system_font_size_css} }}
{button_style}
:root {{ --canvas: {colors.CANVAS["light"]} }}
:root[class*=night-mode] {{ --canvas: {colors.CANVAS["dark"]} }}
"""

    def stdHtml(
        self,
        body: str,
        css: list[str] | None = None,
        js: list[str] | None = None,
        head: str = "",
        context: Any | None = None,
        default_css: bool = True,
        held: bool = False,
        shares_frame: bool = False,
        into_open_page: bool = False,
    ) -> None:
        """`held`: the page stays hidden until it is ready and every other
        held page is ready too; then they all appear in the same frame (spec
        ui.screen-one-frame, aqt.page_reveal).

        `shares_frame` (held pages only): a later page of the same frame
        (head and document attributes, apart from the screen's own style
        sheets and scripts) may be drawn into this one. `into_open_page`
        (implies `shares_frame`): if the page open in the web view shares
        this page's frame, the new body is drawn into it instead of loading
        a new page (webview.ts); it looks the same as a freshly loaded page.
        The deck list shares its frame; a deck's overview and its bottom bar
        are drawn into the open page. Neither when an add-on handles
        webview_will_set_content: its content goes into a freshly loaded
        page, as always."""
        css = (["css/webview.css"] if default_css else []) + (
            [] if css is None else css
        )
        web_content = WebContent(
            body=body,
            head=head,
            js=["js/webview.js"] + (["js/vendor/jquery.min.js"] if js is None else js),
            css=css,
        )

        gui_hooks.webview_will_set_content(web_content, context)

        csstxt = ""
        if "css/webview.css" in css:
            # we want our dynamic styling to override the defaults in
            # css/webview.css, but come before user-provided stylesheets so that
            # they can override us if necessary
            web_content.css.remove("css/webview.css")
            csstxt = self.bundledCSS("css/webview.css")
            csstxt += f"<style>{self.standard_css()}</style>"

        shares_frame = (
            (shares_frame or into_open_page)
            and held
            and only_builtin_handlers(gui_hooks.webview_will_set_content)
        )
        into_open_page = into_open_page and shares_frame
        frame_css = csstxt
        screen_css = [self.bundledCSS(fname) for fname in web_content.css]
        scripts = [self.bundledScript(fname) for fname in web_content.js]
        if shares_frame:
            # what a page drawn into this one swaps and keeps (webview.ts)
            screen_css = [
                tag.replace("<link ", f"<link {_SCREEN_CSS_ATTRIBUTE} ", 1)
                for tag in screen_css
            ]
            scripts = [
                tag.replace("<script ", f"<script {_FRAME_SCRIPT_ATTRIBUTE} ", 1)
                for tag in scripts
            ]
        csstxt += "\n".join(screen_css)
        jstxt = "\n".join(scripts)

        from aqt import mw

        head = mw.baseHTML() + csstxt + web_content.head
        body_class = theme_manager.body_class()

        if theme_manager.night_mode:
            doc_class = "night-mode"
            bs_theme = "dark"
        else:
            doc_class = ""
            bs_theme = "light"
        hold_attribute = ""
        token = ""
        frame = "\n".join(
            (
                doc_class,
                bs_theme,
                f"{self.title}",  # as in the page's <title>
                mw.baseHTML(),
                frame_css,
                web_content.head,
                body_class,
            )
        )
        if held:
            doc_class = f"{doc_class} {HOLD_CLASS}".strip()
            token = page_reveal().hold(self)
            hold_attribute = f' {HOLD_ATTRIBUTE}="{token}"'
            head = HOLD_CSS + head

        if is_rtl(anki.lang.current_lang):
            lang_dir = "rtl"
        else:
            lang_dir = "ltr"

        html = f"""
<!doctype html>
<html class="{doc_class}" dir="{lang_dir}" data-bs-theme="{bs_theme}"{hold_attribute}>
<head>
    <title>{self.title}</title>
{head}
</head>

<body class="{body_class}">
{jstxt}
{web_content.body}</body>
</html>"""
        # print(html)
        import aqt.browser.previewer
        import aqt.clayout
        import aqt.deckoptions
        import aqt.editor
        import aqt.reviewer
        from aqt.mediasrv import PageContext

        if isinstance(context, aqt.editor.Editor):
            page_context = PageContext.EDITOR
        elif isinstance(context, aqt.reviewer.Reviewer):
            page_context = PageContext.REVIEWER
        elif isinstance(context, aqt.browser.previewer.Previewer):
            page_context = PageContext.PREVIEWER
        elif isinstance(context, aqt.clayout.CardLayout):
            page_context = PageContext.CARD_LAYOUT
        elif isinstance(context, aqt.deckoptions.DeckOptionsDialog):
            page_context = PageContext.DECK_OPTIONS
        else:
            page_context = PageContext.UNKNOWN
        if not shares_frame:
            self.setHtml(html, page_context)
            return
        frame += f"\n{lang_dir}"
        css_urls = tuple(self.webBundlePath(fname) for fname in web_content.css)
        js_urls = [self.webBundlePath(fname) for fname in web_content.js]
        loaded = _OpenPage(frame, css_urls, frozenset(js_urls))
        if into_open_page and self._stage_into_open_page(
            token, web_content.body, loaded, js_urls, html, page_context
        ):
            return
        self.setHtml(html, page_context)
        self._open_page = loaded

    def drawing_into_open_page(self) -> bool:
        """A page is being drawn into the open page, not yet shown."""
        return self._staged_page is not None

    def _stage_into_open_page(
        self,
        token: str,
        body: str,
        loaded: _OpenPage,
        js_urls: list[str],
        html: str,
        context: PageContext,
    ) -> bool:
        """Start drawing `body` into the open page, to be shown with the other
        held pages (aqt.page_reveal). False where it cannot be: another
        frame, screen style sheets that are neither the same nor all
        replaced, or a page that is still loading or being drawn."""
        open_page = self._open_page
        if (
            open_page is None
            or open_page.frame != loaded.frame
            or not self._domDone
            or self._pendingActions
            or self._staged_page is not None
            or not page_reveal().is_held(self)
        ):
            return False
        # the same screen style sheets, or all of them new: either way they
        # end up in the order of a freshly loaded page
        if open_page.css != loaded.css and set(open_page.css) & set(loaded.css):
            return False
        from aqt import mw

        self._content_serial += 1
        new_scripts = [url for url in js_urls if url not in open_page.scripts]
        self._staged_page = _StagedPage(
            token,
            html,
            context,
            _OpenPage(loaded.frame, loaded.css, open_page.scripts | loaded.scripts),
            loaded,
        )
        page_reveal().draw_into_open_page(self)
        # as setHtml(): earlier actions are dropped, later ones wait for the
        # new page
        self._pendingActions = []
        self._domDone = False
        self.set_open_links_externally(True)
        self.allow_drops = False
        self.show()
        # a reload shows the new page
        mw.mediaServer.set_page_html(id(self), html, context)
        args = ", ".join(
            json.dumps(value) for value in (token, body, list(loaded.css), new_scripts)
        )
        page = self.page()
        assert page is not None
        page.runJavaScript(
            f"typeof clankiStagePage === 'function' && (clankiStagePage({args}), true)",
            lambda started: None if started else self._load_instead(token),
        )
        return True

    def _load_instead(self, token: str) -> None:
        """The staged page `token` cannot be drawn into the open page: load it
        as a new page instead, still held."""
        staged = self._staged_page
        if staged is None or staged.token != token or sip.isdeleted(self):
            return
        self._staged_page = None
        page_reveal().load_instead(self, token)
        # actions queued meanwhile run once the new page is loaded
        self._setHtml(staged.html, staged.context)
        self._open_page = staged.loaded_page

    def _on_page_staged(self, message: str) -> None:
        token = message.partition(":")[0]
        staged = self._staged_page
        if staged is not None and staged.token == token:
            page_reveal().page_ready(self, message)

    def show_staged_page(
        self, token: str, then: Callable[[], None] | None = None
    ) -> None:
        """Show the staged page `token` (aqt.page_reveal) and run the actions
        queued for it; the ones that need no answer in the same task, so that
        no frame shows the page without them. `then` runs when it is shown
        (or given up)."""
        staged = self._staged_page
        if staged is None or staged.token != token or sip.isdeleted(self):
            if then:
                then()
            return
        scripts = []
        while self._pendingActions:
            name, args = self._pendingActions[0]
            if name != "eval" or args[1] is not None:
                break
            scripts.append(args[0])
            self._pendingActions.pop(0)

        def shown(ok: bool) -> None:
            try:
                after_show(ok)
            finally:
                if then:
                    then()

        def after_show(ok: bool) -> None:
            if sip.isdeleted(self) or self._staged_page is not staged:
                return
            self._staged_page = None
            if not ok:
                # the page lost what was staged (it was reloaded): load the
                # new page, with the actions it has not run
                self._pendingActions[:0] = [("eval", (js, None)) for js in scripts]
                reloaded = page_reveal().hold(self)
                self._setHtml(
                    staged.html.replace(
                        f'{HOLD_ATTRIBUTE}="{token}"',
                        f'{HOLD_ATTRIBUTE}="{reloaded}"',
                        1,
                    ),
                    staged.context,
                )
                self._open_page = staged.loaded_page
                return
            self._open_page = staged.open_page
            self._domDone = True
            self._maybeRunActions()
            self.update()

        page = self.page()
        assert page is not None
        page.runJavaScript(
            f"clankiShowPage({json.dumps(token)})"
            f" && (clankiRunAll({json.dumps(scripts)}), true)",
            shown,
        )

    @classmethod
    def webBundlePath(cls, path: str) -> str:
        from aqt import mw

        if path.startswith("/"):
            subpath = ""
        else:
            subpath = "/_anki/"

        return f"http://127.0.0.1:{mw.mediaServer.getPort()}{subpath}{path}"

    def bundledScript(self, fname: str) -> str:
        return f'<script src="{self.webBundlePath(fname)}"></script>'

    def bundledCSS(self, fname: str) -> str:
        return '<link rel="stylesheet" type="text/css" href="%s">' % self.webBundlePath(
            fname
        )

    def eval(self, js: str) -> None:
        self.evalWithCallback(js, None)

    def evalWithCallback(self, js: str, cb: Callable | None) -> None:
        self._queueAction("eval", js, cb)

    def _evalWithCallback(self, js: str, cb: Callable[[Any], Any] | None) -> None:
        page = self.page()
        assert page is not None

        def handler(val: Any) -> None:
            if self._shouldIgnoreWebEvent():
                print("ignored late js callback", cb)
                return
            if cb:
                cb(val)

            # Without the following, stale frames showing previous or corrupt content get occasionally displayed. (see #3668 for more details)
            self.update()

        page.runJavaScript(js, handler)

    def _queueAction(self, name: str, *args: Any) -> None:
        self._pendingActions.append((name, args))
        self._maybeRunActions()

    def _maybeRunActions(self) -> None:
        if sip.isdeleted(self):
            return
        while self._pendingActions and self._domDone:
            name, args = self._pendingActions.pop(0)

            if name == "eval":
                self._evalWithCallback(*args)
            elif name == "setHtml":
                self._setHtml(*args)
            else:
                raise Exception(f"unknown action: {name}")

    def _openLinksExternally(self, url: str) -> None:
        openLink(url)

    def _shouldIgnoreWebEvent(self) -> bool:
        # async web events may be received after the profile has been closed
        # or the underlying webview has been deleted
        from aqt import mw

        if sip.isdeleted(self):
            return True
        if not mw.col and self.requiresCol:
            return True
        return False

    def _onBridgeCmd(self, cmd: str) -> Any:
        if self._shouldIgnoreWebEvent():
            print("ignored late bridge cmd", cmd)
            return

        if not self._filterSet:
            focus_proxy = self.focusProxy()
            assert focus_proxy is not None
            focus_proxy.installEventFilter(self)
            self._filterSet = True

        if cmd == "domDone" or cmd.startswith("domDone:"):
            load = cmd.partition(":")[2] or None
            if load != self._expected_load:
                # the page before the one loading now (spec
                # ui.late-dom-done-ignored): running the new page's queued
                # actions now would run them on the old page, and the new
                # page's own domDone would find none left, so a review
                # screen stayed blank ("_showQuestion is not defined")
                logger.debug(
                    "ignored a domDone of an earlier page: load=%s expected=%s",
                    load,
                    self._expected_load,
                )
                return
            self._domDone = True
            self._maybeRunActions()
        elif cmd == "close":
            self.onEsc()
        elif cmd.startswith(PAGE_READY_COMMAND):
            self._on_page_staged(cmd.removeprefix(PAGE_READY_COMMAND))
        elif cmd.startswith(PAGE_FAILED_COMMAND):
            self._load_instead(cmd.removeprefix(PAGE_FAILED_COMMAND))
        elif cmd.startswith(READY_COMMAND):
            # after domDone and so after the actions it ran: a held page is
            # shown after them (a scroll to the old position, for one)
            page_reveal().page_ready(self, cmd.removeprefix(READY_COMMAND))

        else:
            handled, result = gui_hooks.webview_did_receive_js_message(
                (False, None), cmd, self._bridge_context
            )
            if handled:
                return result
            else:
                return self.onBridgeCmd(cmd)

    def defaultOnBridgeCmd(self, cmd: str) -> None:
        print("unhandled bridge cmd:", cmd)

    # legacy
    def resetHandlers(self) -> None:
        self.onBridgeCmd = self.defaultOnBridgeCmd
        self._bridge_context = None

    def adjustHeightToFit(self) -> None:
        # a held page takes its height when it is shown, in the same frame
        # as its content (spec ui.screen-one-frame)
        if page_reveal().fit_height_when_shown(self):
            return
        self.evalWithCallback("document.documentElement.offsetHeight", self._onHeight)

    def _onHeight(self, qvar: int | None) -> None:
        from aqt import mw

        if qvar is None:
            mw.progress.single_shot(1000, mw.reset)
            return

        self.setFixedHeight(int(qvar))

    def set_bridge_command(self, func: Callable[[str], Any], context: Any) -> None:
        """Set a handler for pycmd() messages received from Javascript.

        Context is the object calling this routine, eg an instance of
        aqt.reviewer.Reviewer or aqt.deckbrowser.DeckBrowser."""
        self.onBridgeCmd = func
        self._bridge_context = context

    def hide_while_preserving_layout(self) -> None:
        "Hide but keep existing size."
        sp = self.sizePolicy()
        sp.setRetainSizeWhenHidden(True)
        self.setSizePolicy(sp)
        self.hide()

    def add_dynamic_styling_and_props_then_show(self) -> None:
        "Add dynamic styling, title, set platform-specific body classes and reveal."
        css = self.standard_css()
        body_classes = theme_manager.body_class().split(" ")

        def after_injection(arg: Any) -> None:
            gui_hooks.webview_did_inject_style_into_page(self)
            self.show()

        if theme_manager.night_mode:
            night_mode = 'document.documentElement.classList.add("night-mode");'
        else:
            night_mode = ""
        self.evalWithCallback(
            f"""
(function(){{
    document.title = `{self.title}`;
    const style = document.createElement('style');
    style.innerHTML = `{css}`;
    document.head.appendChild(style);
    document.body.classList.add({", ".join([f'"{c}"' for c in body_classes])});
    {night_mode}
}})();
""",
            after_injection,
        )

    def load_ts_page(self, name: str) -> None:
        from aqt import mw

        self.set_open_links_externally(True)
        if theme_manager.night_mode:
            extra = "#night"
        else:
            extra = ""
        self.load_url(QUrl(f"{mw.serverURL()}_anki/pages/{name}.html{extra}"))
        self._uses_dynamic_styling = True

    def load_sveltekit_page(self, path: str, cache_bust: bool = False) -> None:
        from aqt import mw

        self.set_open_links_externally(True)

        extra = ""
        if cache_bust:
            extra += "?cb=" + str(time.time())
        if theme_manager.night_mode:
            extra += "#night"

        if hmr_mode:
            server = "http://127.0.0.1:5173/"
        else:
            server = mw.serverURL()

        self.load_url(QUrl(f"{server}{path}{extra}"))
        self._uses_dynamic_styling = True

    def force_load_hack(self) -> None:
        """Force process to initialize.
        Must be done on Windows prior to changing current working directory."""
        self.requiresCol = False
        self._domReady = False
        self.page().setContent(cast(QByteArray, bytes("", "ascii")))

    def cleanup(self) -> None:
        try:
            from aqt import mw
        except ImportError:
            # this will fail when __del__ is called during app shutdown
            return

        while self._hook_subscriptions:
            hook, handler = self._hook_subscriptions.pop()
            hook.remove(handler)
        # defer page cleanup so that in-flight requests have a chance to complete first
        # https://forums.ankiweb.net/t/error-when-exiting-browsing-when-the-software-is-installed-in-the-path-c-program-files-anki/38363
        mw.progress.single_shot(5000, lambda: mw.mediaServer.clear_page_html(id(self)))
        self.page().deleteLater()

    def on_theme_did_change(self) -> None:
        # avoid flashes if page reloaded
        self.page().setBackgroundColor(theme_manager.qcolor(colors.CANVAS))
        # update night-mode class, and legacy nightMode/night-mode body classes
        self.eval(
            f"""
(function() {{
    const doc = document.documentElement;
    const body = document.body.classList;
    if ({1 if theme_manager.night_mode else 0}) {{
        doc.dataset.bsTheme = "dark";
        doc.classList.add("night-mode");
        body.add("night_mode");
        body.add("nightMode");
        {"body.add('macos-dark-mode');" if theme_manager.macos_dark_mode() else ""}
    }} else {{
        doc.dataset.bsTheme = "light";
        doc.classList.remove("night-mode");
        body.remove("night_mode");
        body.remove("nightMode");
        body.remove("macos-dark-mode");
    }}
}})();
"""
        )

    def on_body_classes_need_update(self) -> None:
        from aqt import mw

        self.eval(
            f"""document.body.classList.toggle("fancy", {json.dumps(not mw.pm.minimalist_mode())}); """
        )
        self.eval(
            f"""document.body.classList.toggle("reduce-motion", {json.dumps(mw.pm.reduce_motion())}); """
        )

    def on_operation_did_execute(
        self, changes: OpChanges, handler: object | None
    ) -> None:
        # HTTP-backed operations use the active top-level window as their
        # initiator, while CollectionOp callers may use the immediate parent.
        if handler is self.parentWidget() or handler is self.window():
            return

        changes_json = to_json_bytes(MessageToDict(changes)).decode()
        self.eval(
            f"if(globalThis.anki && globalThis.anki.onOperationDidExecute) globalThis.anki.onOperationDidExecute({changes_json})"
        )

    @deprecated(info="use theme_manager.qcolor() instead")
    def get_window_bg_color(self, night_mode: bool | None = None) -> QColor:
        return theme_manager.qcolor(colors.CANVAS)


# Pre-configured classes for use in Qt Designer
##########################################################################


class _AnkiWebViewKwargs(TypedDict, total=False):
    parent: QWidget | None
    title: str
    kind: AnkiWebViewKind


def _create_ankiwebview_subclass(
    name: str,
    /,
    **fixed_kwargs: Unpack[_AnkiWebViewKwargs],
) -> Type[AnkiWebView]:
    def __init__(self, *args: Any, **kwargs: _AnkiWebViewKwargs) -> None:
        # user‑supplied kwargs override fixed kwargs
        merged = cast(_AnkiWebViewKwargs, {**fixed_kwargs, **kwargs})
        AnkiWebView.__init__(self, *args, **merged)

    __init__.__qualname__ = f"{name}.__init__"
    if fixed_kwargs:
        __init__.__doc__ = (
            f"Auto‑generated wrapper that pre‑sets "
            f"{', '.join(f'{k}={v!r}' for k, v in fixed_kwargs.items())}."
        )

    cls: Type[AnkiWebView] = type(name, (AnkiWebView,), {"__init__": __init__})

    return cls


# These subclasses are used in Qt Designer UI files to allow for configuring
# web views at initialization time (custom widgets can otherwise only be
# initialized with the default constructor)
StatsWebView = _create_ankiwebview_subclass(
    "StatsWebView", kind=AnkiWebViewKind.DECK_STATS
)
LegacyStatsWebView = _create_ankiwebview_subclass(
    "LegacyStatsWebView", kind=AnkiWebViewKind.LEGACY_DECK_STATS
)
EmptyCardsWebView = _create_ankiwebview_subclass(
    "EmptyCardsWebView", kind=AnkiWebViewKind.EMPTY_CARDS
)
FindDupesWebView = _create_ankiwebview_subclass(
    "FindDupesWebView", kind=AnkiWebViewKind.FIND_DUPLICATES
)
