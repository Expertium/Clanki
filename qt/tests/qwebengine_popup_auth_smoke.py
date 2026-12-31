# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Manual QtWebEngine smoke test for target="_blank" popup isolation.

Run manually with tools/qwebengine-popup-auth-smoke. Opener and popup send an
internal XHR POST: API openers authenticate themselves, while link and data
popups use the non-API default profile without Authorization. A default-profile
opener shares its profile with the popup. Blank window.open targets return a
writable visible top-level window sharing the opener profile; only non-API
openers must have unauthenticated initial about:blank requests.
"""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable
from urllib.parse import parse_qs, quote, urlparse

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
os.environ.setdefault("QTWEBENGINE_DISABLE_SANDBOX", "1")
os.environ.setdefault("QTWEBENGINE_CHROMIUM_FLAGS", "--disable-gpu")

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [
    str(ROOT / "qt"),
    str(ROOT / "pylib"),
    str(ROOT / "out" / "pylib"),
    str(ROOT / "out" / "qt"),
]

from PyQt6 import sip
from PyQt6.QtCore import QEvent, QEventLoop, Qt, QTimer, QUrl
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QApplication

import aqt
from aqt.mediasrv import _APIKEY
from aqt.webview import AnkiWebView, AnkiWebViewKind, _profile_cache

TIMEOUT = 10.0
EDITOR = AnkiWebViewKind.EDITOR
MAIN = AnkiWebViewKind.MAIN
DEFAULT = AnkiWebViewKind.DEFAULT


@dataclass
class State:
    hits: list[dict[str, Any]] = field(default_factory=list)
    loaded: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def hit(self, source: str, headers: dict[str, str]) -> None:
        with self.lock:
            self.hits.append(
                {"source": source, "authorization": headers.get("Authorization")}
            )

    def mark_loaded(self) -> None:
        with self.lock:
            self.loaded = True

    def snapshot(self) -> tuple[list[dict[str, Any]], bool]:
        with self.lock:
            return list(self.hits), self.loaded


class Server(ThreadingHTTPServer):
    def __init__(self, state: State) -> None:
        super().__init__(("127.0.0.1", 0), Handler)
        self.state = state


class Handler(BaseHTTPRequestHandler):
    server: Server

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send(self, body: bytes, content_type: str = "application/json") -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _html(self, html: str) -> None:
        self._send(html.encode(), "text/html")

    @staticmethod
    def _host_page(href: str) -> str:
        return f"""<!doctype html><meta charset="utf-8">
<style>html,body{{margin:0;height:100%}}a{{display:block;width:100vw;height:100vh}}</style>
<a id="open" target="_blank" href="{href}">open popup</a>
<script>
const post = s => {{const x = new XMLHttpRequest(); x.open('POST', '/api-check?source=' + s); x.send('x');}};
post('opener');
document.getElementById('open').addEventListener('click', () => post('clicked'));
</script>"""

    @staticmethod
    def _xhr_page(source: str, label: str) -> str:
        return f"""<!doctype html><meta charset="utf-8">
<script>
const x = new XMLHttpRequest(); x.open('POST', '/api-check?source={source}');
x.onloadend = () => fetch('/_anki/pages/popup-loaded').catch(() => {{}}); x.send('x');
</script><p>{label}</p>"""

    @staticmethod
    def _blank_page() -> str:
        return """<!doctype html><meta charset="utf-8">
<script>
const post = s => {const x = new XMLHttpRequest(); x.open('POST', '/api-check?source=' + s); x.send('x');};
post('blank-host');
function openBlank() {
  const target = new URLSearchParams(location.search).get('target') ?? '';
  const w = window.open(target, '_blank'), origin = window.location.origin;
  if (w) {
    w.document.write('<script>const x = new XMLHttpRequest(); x.open("POST", "' + origin + '/api-check?source=blank-popup"); x.send("x");<\\/script><p>blank popup</p>');
    w.document.close();
  }
  fetch('/api-check?source=blank-' + (w ? 'ok' : 'fail'), {method: 'POST', body: 'x'});
}
</script>
<button id="open" onclick="openBlank()" style="width:100vw;height:100vh;display:block">open blank popup</button>"""

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        if path == "/_anki/pages/host":
            self._html(self._host_page("/_anki/pages/popup"))
        elif path == "/_anki/pages/popup":
            self._html(self._xhr_page("popup", "popup"))
        elif path == "/_anki/pages/blank-host":
            self._html(self._blank_page())
        elif path == "/_anki/pages/popup-loaded":
            self.server.state.mark_loaded()
            self._send(b"{}")
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length:
            self.rfile.read(length)
        if parsed.path != "/api-check":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        source = parse_qs(parsed.query).get("source", [""])[0]
        self.server.state.hit(source, dict(self.headers))
        self._send(b"{}")


@dataclass(frozen=True)
class Scenario:
    name: str
    opener_kind: AnkiWebViewKind
    opener_profile_key: str
    expects_opener_auth: bool
    popup_kind: AnkiWebViewKind
    popup_profile_key: str
    host_path: str = "/_anki/pages/host"
    popup_source: str = "popup"
    shares_opener_profile: bool = False


SCENARIOS = (
    Scenario("API-enabled editor", EDITOR, "api", True, DEFAULT, "no_api"),
    Scenario("main window", MAIN, "main", False, DEFAULT, "no_api"),
    Scenario(
        "default profile",
        DEFAULT,
        "no_api",
        False,
        DEFAULT,
        "no_api",
        shares_opener_profile=True,
    ),
)


def _find_popup(app: QApplication, opener: AnkiWebView) -> AnkiWebView | None:
    for widget in app.allWidgets():
        if isinstance(widget, AnkiWebView) and widget is not opener:
            return widget
    return None


def _run_until(app: QApplication, done: Callable[[], bool]) -> None:
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(50)
    deadline = time.monotonic() + TIMEOUT

    def poll() -> None:
        if done() or time.monotonic() >= deadline:
            loop.quit()

    timer.timeout.connect(poll)
    timer.start()
    loop.exec()
    timer.stop()
    app.processEvents()


def _delete(app: QApplication, widget: AnkiWebView | None) -> None:
    if widget is not None and not sip.isdeleted(widget):
        widget.close()
        widget.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    app.processEvents()


def _load_and_click(
    app: QApplication,
    opener: AnkiWebView,
    url: str,
    state: State,
    ready_source: str,
) -> None:
    opener.show()
    opener.load(QUrl(url))
    _run_until(
        app, lambda: any(hit["source"] == ready_source for hit in state.snapshot()[0])
    )
    QTest.qWait(500)
    center = opener.rect().center()
    target = opener.childAt(center) or opener
    QTest.mouseClick(
        target, Qt.MouseButton.LeftButton, pos=target.mapFrom(opener, center)
    )


def _expect(errors: list[str], condition: bool, message: str) -> None:
    if not condition:
        errors.append(message)


def _report(
    label: str, errors: list[str], failures: list[str], hits: Any = None
) -> None:
    if not errors:
        return
    print(f"[{label}] failed:", file=sys.stderr)
    for error in errors:
        print(f"- {error}", file=sys.stderr)
    if hits is not None:
        print(f"Hits: {hits}", file=sys.stderr)
    failures.append(label)


def _check(
    scenario: Scenario,
    state: State,
    opener: AnkiWebView,
    popup: AnkiWebView | None,
    errors: list[str],
) -> None:
    hits, loaded = state.snapshot()
    auth = {hit["source"]: hit["authorization"] for hit in hits}
    expected_opener = f"Bearer {_APIKEY}" if scenario.expects_opener_auth else None
    _expect(errors, "clicked" in auth, "target=_blank link never received the click")
    _expect(errors, "opener" in auth, "opener page never sent its XHR POST")
    _expect(errors, auth.get("opener") == expected_opener, "opener auth mismatch")
    _expect(errors, scenario.popup_source in auth, "popup page never sent its XHR POST")
    _expect(errors, auth.get(scenario.popup_source) is None, "popup sent Authorization")
    _expect(errors, loaded, "popup page did not finish loading")
    if popup is None:
        errors.append("target=_blank link did not create a popup AnkiWebView")
        return
    _expect(errors, popup.kind is scenario.popup_kind, f"popup kind is {popup.kind}")
    _expect(errors, popup.isVisible(), "popup window is not visible")
    _expect(errors, popup.isWindow(), "popup is not a top-level window")
    opener_profile = opener.page().profile()
    popup_profile = popup.page().profile()
    opener_key = scenario.opener_profile_key
    popup_key = scenario.popup_profile_key
    _expect(errors, opener_profile is _profile_cache.get(opener_key), "opener profile")
    _expect(errors, popup_profile is _profile_cache.get(popup_key), "popup profile")
    _expect(
        errors,
        (popup_profile is opener_profile) is scenario.shares_opener_profile,
        "sharing",
    )
    _expect(errors, not popup.page()._auth_interceptor._api_enabled, "popup API")
    expects = scenario.expects_opener_auth
    opener_api = opener.page()._auth_interceptor._api_enabled
    _expect(errors, opener_api is scenario.expects_opener_auth, "opener API")


def _check_blank(
    app: QApplication,
    server: Server,
    base_url: str,
    blank_target: str,
    opener_kind: AnkiWebViewKind,
    expects_opener_auth: bool,
) -> list[str]:
    state = State()
    server.state = state
    opener = AnkiWebView(kind=opener_kind)
    opener.resize(800, 600)
    popup: AnkiWebView | None = None
    errors: list[str] = []
    expected = f"Bearer {_APIKEY}" if expects_opener_auth else None
    try:
        url = f"{base_url}/_anki/pages/blank-host?target={quote(blank_target)}"
        _load_and_click(app, opener, url, state, "blank-host")
        _run_until(
            app, lambda: any(hit["source"] == "blank-ok" for hit in state.snapshot()[0])
        )
        _run_until(
            app,
            lambda: any(hit["source"] == "blank-popup" for hit in state.snapshot()[0]),
        )
        auth = {hit["source"]: hit["authorization"] for hit in state.snapshot()[0]}
        _expect(errors, "blank-ok" in auth, "window.open returned no writable window")
        _expect(errors, auth.get("blank-host") == expected, "blank host auth")
        opener_api = opener.page()._auth_interceptor._api_enabled
        _expect(errors, opener_api is expects_opener_auth, "opener API mismatch")
        popup = _find_popup(app, opener)
        _expect(errors, "blank-popup" in auth, "blank popup script did not run")
        # Initial about:blank is same-origin with the opener and inherits its
        # request context: API openers' blank popups share the opener's access,
        # non-API openers' blank popups are unauthenticated. The popup page
        # itself has no API interceptor.
        _expect(errors, auth.get("blank-popup") == expected, "blank auth")
        if popup is None:
            errors.append("window.open did not create a popup")
            return errors
        popup_api = popup.page()._auth_interceptor._api_enabled
        _expect(errors, not popup_api, "blank popup has API")
        popup_text: list[Any] = []
        popup.page().runJavaScript(
            "document.body ? document.body.innerText : ''", popup_text.append
        )
        _run_until(app, lambda: bool(popup_text))
        text = str(popup_text[0]) if popup_text else ""
        _expect(errors, "blank popup" in text, "no blank content")
        _expect(errors, popup.kind is AnkiWebViewKind.DEFAULT, "blank kind")
        _expect(errors, popup.isVisible(), "blank popup not visible")
        _expect(errors, popup.isWindow(), "blank popup not top-level")
        same_profile = popup.page().profile() is opener.page().profile()
        _expect(errors, same_profile, "blank profile mismatch")
    finally:
        _delete(app, popup)
        _delete(app, opener)
    return errors


def main() -> None:
    state = State()
    server = Server(state)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base_url = f"http://127.0.0.1:{server.server_port}"
    app = QApplication.instance() or QApplication(["qwebengine-popup-auth-smoke"])
    # AuthInterceptor identifies internal requests through mw.serverURL().
    aqt.mw = SimpleNamespace(
        serverURL=lambda: base_url,
        col=object(),
        pm=SimpleNamespace(allowed_url_schemes=lambda: ["http", "https"]),
    )
    failures: list[str] = []
    for scenario in SCENARIOS:
        state = State()
        server.state = state
        opener = AnkiWebView(kind=scenario.opener_kind)
        opener.resize(800, 600)
        popup: AnkiWebView | None = None
        errors: list[str] = []
        try:
            url = f"{base_url}{scenario.host_path}"
            _load_and_click(app, opener, url, state, "opener")

            def pulled() -> bool:
                hits, loaded = state.snapshot()
                return loaded and any(
                    h["source"] == scenario.popup_source for h in hits
                )

            _run_until(app, pulled)
            popup = _find_popup(app, opener)
            _check(scenario, state, opener, popup, errors)
        finally:
            _delete(app, popup)
            _delete(app, opener)
        _report(scenario.name, errors, failures, state.snapshot()[0])
    for opener_kind, expects_auth in (
        (AnkiWebViewKind.EDITOR, True),
        (AnkiWebViewKind.MAIN, False),
    ):
        for blank_target in ("", "about:blank"):
            errors = _check_blank(
                app, server, base_url, blank_target, opener_kind, expects_auth
            )
            _report(f"{opener_kind.value} blank {blank_target!r}", errors, failures)
    server.shutdown()
    if failures:
        message = f"QtWebEngine popup auth smoke test failed: {', '.join(failures)}"
        print(message, file=sys.stderr)
        raise SystemExit(1)
    print("QtWebEngine popup auth smoke test passed.")


if __name__ == "__main__":
    main()
