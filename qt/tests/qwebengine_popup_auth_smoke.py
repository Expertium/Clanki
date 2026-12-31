# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Manual QtWebEngine smoke test for target="_blank" popup profile isolation.

This is intentionally not named test_*.py, as QtWebEngine tests are sensitive to
the host GUI environment. Run it manually with:

    tools/qwebengine-popup-auth-smoke

Two openers click a target="_blank" link and both the opener and the popup send
an internal XHR POST:

- An API-enabled editor webview (kind EDITOR): its XHR must carry the Anki API
  Authorization header, while the popup opens in the non-API default profile
  with no Authorization header and still loads its page.
- A main window webview (kind MAIN): the popup opens in the non-API default
  profile (not the main profile), loads its page, and neither request carries
  an Authorization header.

A third scenario disables external-link opening on a main webview and checks
that a target="_blank" link to a non-page URL opens in an embedded non-API
popup instead of the system browser.

Blank popup scenarios verify that window.open(blank_target, '_blank') returns a
writable, visible, top-level window. Requests from the initial about:blank
document inherit the opener's request context because that document is
same-origin with the opener; only a navigated popup page uses its own disabled
API interceptor. Non-API openers must never authenticate blank-popup requests.
"""

from __future__ import annotations

import argparse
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


@dataclass
class SmokeState:
    hits: list[dict[str, Any]] = field(default_factory=list)
    popup_loaded: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def record_hit(self, source: str, headers: dict[str, str]) -> None:
        with self.lock:
            self.hits.append(
                {
                    "source": source,
                    "authorization": headers.get("Authorization"),
                }
            )

    def record_popup_loaded(self) -> None:
        with self.lock:
            self.popup_loaded = True

    def snapshot_hits(self) -> list[dict[str, Any]]:
        with self.lock:
            return list(self.hits)

    def snapshot_popup_loaded(self) -> bool:
        with self.lock:
            return self.popup_loaded


class SmokeServer(ThreadingHTTPServer):
    def __init__(
        self, state: SmokeState, handler: type[BaseHTTPRequestHandler]
    ) -> None:
        super().__init__(("127.0.0.1", 0), handler)
        self.state = state


class SmokeRequestHandler(BaseHTTPRequestHandler):
    server: SmokeServer

    def log_message(self, format: str, *args: object) -> None:
        pass

    def _send_bytes(self, body: bytes, content_type: str) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        if path == "/_anki/pages/host":
            html = """<!doctype html>
<meta charset="utf-8">
<style>
html, body { margin: 0; height: 100%; }
a { display: block; width: 100vw; height: 100vh; }
</style>
<a id="open" target="_blank" href="/_anki/pages/popup">open popup</a>
<script>
const xhr = new XMLHttpRequest();
xhr.open('POST', '/api-check?source=opener');
xhr.send('x');
document.getElementById('open').addEventListener('click', () => {
  const clicked = new XMLHttpRequest();
  clicked.open('POST', '/api-check?source=clicked');
  clicked.send('x');
});
</script>
"""
            self._send_bytes(html.encode(), "text/html")
        elif path == "/_anki/pages/popup":
            html = """<!doctype html>
<meta charset="utf-8">
<script>
const xhr = new XMLHttpRequest();
xhr.open('POST', '/api-check?source=popup');
xhr.onloadend = () => fetch('/_anki/pages/popup-loaded').catch(() => {});
xhr.send('x');
</script>
<p>popup</p>
"""
            self._send_bytes(html.encode(), "text/html")
        elif path == "/_anki/pages/blank-host":
            html = """<!doctype html>
<meta charset="utf-8">
<script>
const ready = new XMLHttpRequest();
ready.open('POST', '/api-check?source=blank-host');
ready.send('x');
function openBlank() {
  const target = new URLSearchParams(location.search).get('target') ?? '';
  const w = window.open(target, '_blank');
  const origin = window.location.origin;
  let wrote = false;
  if (w) {
    w.document.write(
      '<script>const x = new XMLHttpRequest();' +
      'x.open("POST", "' + origin + '/api-check?source=blank-popup");' +
      'x.send("x");<\\/script><p>blank popup</p>'
    );
    w.document.close();
    wrote = true;
  }
  fetch('/api-check?source=blank-' + (wrote ? 'ok' : 'fail'), {
    method: 'POST',
    body: 'x',
  });
}
</script>
<button id="open" onclick="openBlank()" style="width:100vw;height:100vh;display:block">
  open blank popup
</button>
"""
            self._send_bytes(html.encode(), "text/html")
        elif path == "/_anki/pages/embedded-host":
            html = """<!doctype html>
<meta charset="utf-8">
<style>
html, body { margin: 0; height: 100%; }
a { display: block; width: 100vw; height: 100vh; }
</style>
<a id="open" target="_blank" href="/external-page">open external popup</a>
<script>
const control = new XMLHttpRequest();
control.open('POST', '/api-check?source=opener');
control.send('x');
document.getElementById('open').addEventListener('click', () => {
  const clicked = new XMLHttpRequest();
  clicked.open('POST', '/api-check?source=clicked');
  clicked.send('x');
});
</script>
"""
            self._send_bytes(html.encode(), "text/html")
        elif path == "/external-page":
            html = """<!doctype html>
<meta charset="utf-8">
<script>
const xhr = new XMLHttpRequest();
xhr.open('POST', '/api-check?source=embedded-popup');
xhr.onloadend = () => fetch('/_anki/pages/popup-loaded').catch(() => {});
xhr.send('x');
</script>
<p>embedded popup</p>
"""
            self._send_bytes(html.encode(), "text/html")
        elif path == "/_anki/pages/popup-loaded":
            self.server.state.record_popup_loaded()
            self._send_bytes(b"{}", "application/json")
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length:
            self.rfile.read(length)
        if parsed.path == "/api-check":
            source = parse_qs(parsed.query).get("source", [""])[0]
            self.server.state.record_hit(source, dict(self.headers))
            self._send_bytes(b"{}", "application/json")
        else:
            self.send_error(HTTPStatus.NOT_FOUND)


@dataclass(frozen=True)
class Scenario:
    name: str
    opener_kind: AnkiWebViewKind
    opener_profile_key: str
    expects_opener_auth: bool
    popup_kind: AnkiWebViewKind
    popup_profile_key: str
    host_path: str = "/_anki/pages/host"
    open_links_externally: bool = True
    popup_source: str = "popup"


SCENARIOS = (
    Scenario(
        name="API-enabled editor",
        opener_kind=AnkiWebViewKind.EDITOR,
        opener_profile_key="api",
        expects_opener_auth=True,
        popup_kind=AnkiWebViewKind.DEFAULT,
        popup_profile_key="no_api",
    ),
    Scenario(
        name="main window",
        opener_kind=AnkiWebViewKind.MAIN,
        opener_profile_key="main",
        expects_opener_auth=False,
        popup_kind=AnkiWebViewKind.DEFAULT,
        popup_profile_key="no_api",
    ),
    Scenario(
        name="embedded external link",
        opener_kind=AnkiWebViewKind.MAIN,
        opener_profile_key="main",
        expects_opener_auth=False,
        popup_kind=AnkiWebViewKind.DEFAULT,
        popup_profile_key="no_api",
        host_path="/_anki/pages/embedded-host",
        open_links_externally=False,
        popup_source="embedded-popup",
    ),
)


def _find_popup(app: QApplication, opener: AnkiWebView) -> AnkiWebView | None:
    for widget in app.allWidgets():
        if isinstance(widget, AnkiWebView) and widget is not opener:
            return widget
    return None


def _run_until(
    app: QApplication, timeout_secs: float, done: Callable[[], bool]
) -> None:
    loop = QEventLoop()
    timer = QTimer()
    timer.setInterval(50)
    deadline = time.monotonic() + timeout_secs

    def poll() -> None:
        if done() or time.monotonic() >= deadline:
            loop.quit()

    timer.timeout.connect(poll)
    timer.start()
    loop.exec()
    timer.stop()
    app.processEvents()


def _delete_widget(app: QApplication, widget: AnkiWebView | None) -> None:
    if widget is not None and not sip.isdeleted(widget):
        widget.close()
        widget.deleteLater()
    app.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    app.processEvents()


def _check(
    scenario: Scenario,
    state: SmokeState,
    opener: AnkiWebView,
    popup: AnkiWebView | None,
    errors: list[str],
) -> None:
    hits = state.snapshot_hits()
    opener_hits = [hit for hit in hits if hit["source"] == "opener"]
    popup_hits = [hit for hit in hits if hit["source"] == scenario.popup_source]

    if not any(hit["source"] == "clicked" for hit in hits):
        errors.append("target=_blank link never received the click")
    if not opener_hits:
        errors.append("opener page never sent its XHR POST")
    elif scenario.expects_opener_auth:
        if opener_hits[0]["authorization"] != f"Bearer {_APIKEY}":
            errors.append(
                "control: API-enabled editor page did not send the API"
                f" Authorization header (got {opener_hits[0]['authorization']!r})"
            )
    elif opener_hits[0]["authorization"] is not None:
        errors.append(
            "non-API opener page sent an Authorization header:"
            f" {opener_hits[0]['authorization']!r}"
        )

    if not popup_hits:
        errors.append("popup page never sent its XHR POST")
    elif popup_hits[0]["authorization"] is not None:
        errors.append(
            "popup page sent an Authorization header on an internal XHR POST:"
            f" {popup_hits[0]['authorization']!r}"
        )
    if not state.snapshot_popup_loaded():
        errors.append("popup page did not finish loading")

    if popup is None:
        errors.append("target=_blank link did not create a popup AnkiWebView")
    else:
        if popup.kind is not scenario.popup_kind:
            errors.append(f"popup kind is {popup.kind}, expected {scenario.popup_kind}")
        if not popup.isVisible():
            errors.append("popup window is not visible")
        if not popup.isWindow():
            errors.append("popup is not a top-level window")
        opener_profile = opener.page().profile()
        popup_profile = popup.page().profile()
        if opener_profile is not _profile_cache.get(scenario.opener_profile_key):
            errors.append(
                f"{scenario.name} opener did not use the"
                f" {scenario.opener_profile_key} profile"
            )
        if popup_profile is not _profile_cache.get(scenario.popup_profile_key):
            errors.append(f"popup did not use the {scenario.popup_profile_key} profile")
        if popup_profile is opener_profile:
            errors.append("popup shared the opener's profile")
        if popup.page()._auth_interceptor._api_enabled:
            errors.append("popup page has API access enabled")
        if (
            scenario.expects_opener_auth
            and not opener.page()._auth_interceptor._api_enabled
        ):
            errors.append("control: API-enabled opener page has API access disabled")


def _check_blank_popup(
    app: QApplication,
    server: SmokeServer,
    base_url: str,
    timeout_secs: float,
    blank_target: str,
    opener_kind: AnkiWebViewKind,
    expects_opener_auth: bool,
) -> list[str]:
    """window.open(blank_target, '_blank') must return a writable, visible
    window."""
    label = f"{opener_kind.value} window.open({blank_target!r}, '_blank')"
    expected_auth = f"Bearer {_APIKEY}" if expects_opener_auth else None
    state = SmokeState()
    server.state = state
    opener = AnkiWebView(kind=opener_kind)
    opener.resize(800, 600)
    popup: AnkiWebView | None = None
    errors: list[str] = []
    try:
        opener.show()
        opener.load(
            QUrl(f"{base_url}/_anki/pages/blank-host?target={quote(blank_target)}")
        )
        _run_until(
            app,
            timeout_secs,
            lambda: any(hit["source"] == "blank-host" for hit in state.snapshot_hits()),
        )
        QTest.qWait(500)
        center = opener.rect().center()
        target = opener.childAt(center) or opener
        QTest.mouseClick(
            target,
            Qt.MouseButton.LeftButton,
            pos=target.mapFrom(opener, center),
        )
        _run_until(
            app,
            timeout_secs,
            lambda: any(hit["source"] == "blank-ok" for hit in state.snapshot_hits()),
        )
        _run_until(
            app,
            timeout_secs,
            lambda: any(
                hit["source"] == "blank-popup" for hit in state.snapshot_hits()
            ),
        )
        if not any(hit["source"] == "blank-ok" for hit in state.snapshot_hits()):
            errors.append(f"{label} returned no writable window")
        host_hits = [
            hit for hit in state.snapshot_hits() if hit["source"] == "blank-host"
        ]
        if not host_hits:
            errors.append("blank-host opener page never sent its XHR POST")
        elif host_hits[0]["authorization"] != expected_auth:
            errors.append(
                "control: blank-host opener Authorization header is"
                f" {host_hits[0]['authorization']!r}, expected {expected_auth!r}"
            )
        if opener.page()._auth_interceptor._api_enabled is not expects_opener_auth:
            errors.append(
                "opener page API access is"
                f" {opener.page()._auth_interceptor._api_enabled},"
                f" expected {expects_opener_auth}"
            )
        popup = _find_popup(app, opener)
        popup_hits = [
            hit for hit in state.snapshot_hits() if hit["source"] == "blank-popup"
        ]
        if not popup_hits:
            errors.append("script written into the blank popup did not run")
        elif popup_hits[0]["authorization"] != expected_auth:
            # The initial about:blank document is same-origin with the opener
            # and inherits its request context, so it uses the opener's
            # interceptor (API on for EDITOR, off for MAIN). This grants no
            # access beyond the opener page that wrote the document.
            errors.append(
                "blank-popup initial-document Authorization header is"
                f" {popup_hits[0]['authorization']!r}, expected {expected_auth!r}"
            )
        if popup is None:
            errors.append(f"{label} did not create a popup")
        else:
            if popup.page()._auth_interceptor._api_enabled:
                errors.append("blank popup page has API access enabled")
            popup_text: list[Any] = []
            popup.page().runJavaScript(
                "document.body ? document.body.innerText : ''", popup_text.append
            )
            _run_until(app, timeout_secs, lambda: bool(popup_text))
            if not popup_text or "blank popup" not in str(popup_text[0]):
                errors.append("blank popup did not receive written content")
            if popup.kind is not AnkiWebViewKind.DEFAULT:
                errors.append(f"blank popup kind is {popup.kind}, expected DEFAULT")
            if not popup.isVisible():
                errors.append("blank popup window is not visible")
            if not popup.isWindow():
                errors.append("blank popup is not a top-level window")
            if popup.page().profile() is not opener.page().profile():
                errors.append("blank popup did not share the opener's profile")
    finally:
        _delete_widget(app, popup)
        _delete_widget(app, opener)
    return errors


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--timeout", type=float, default=10.0)
    args = parser.parse_args()

    state = SmokeState()
    server = SmokeServer(state, SmokeRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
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
        scenario_state = SmokeState()
        server.state = scenario_state
        opener = AnkiWebView(kind=scenario.opener_kind)
        opener.resize(800, 600)
        popup: AnkiWebView | None = None
        errors: list[str] = []
        try:
            opener.show()
            opener.set_open_links_externally(scenario.open_links_externally)
            opener.load(QUrl(f"{base_url}{scenario.host_path}"))
            _run_until(
                app,
                args.timeout,
                lambda: any(
                    hit["source"] == "opener" for hit in scenario_state.snapshot_hits()
                ),
            )
            QTest.qWait(500)
            center = opener.rect().center()
            target = opener.childAt(center) or opener
            QTest.mouseClick(
                target,
                Qt.MouseButton.LeftButton,
                pos=target.mapFrom(opener, center),
            )
            _run_until(
                app,
                args.timeout,
                lambda: (
                    scenario_state.snapshot_popup_loaded()
                    and any(
                        hit["source"] == scenario.popup_source
                        for hit in scenario_state.snapshot_hits()
                    )
                ),
            )
            popup = _find_popup(app, opener)
            _check(scenario, scenario_state, opener, popup, errors)
        finally:
            _delete_widget(app, popup)
            _delete_widget(app, opener)

        if errors:
            print(f"[{scenario.name}] failed:", file=sys.stderr)
            for error in errors:
                print(f"- {error}", file=sys.stderr)
            print(f"Hits: {scenario_state.snapshot_hits()}", file=sys.stderr)
            failures.append(scenario.name)

    for opener_kind, expects_opener_auth in (
        (AnkiWebViewKind.EDITOR, True),
        (AnkiWebViewKind.MAIN, False),
    ):
        for blank_target in ("", "about:blank"):
            blank_errors = _check_blank_popup(
                app,
                server,
                base_url,
                args.timeout,
                blank_target,
                opener_kind,
                expects_opener_auth,
            )
            if blank_errors:
                print(
                    f"[{opener_kind.value} blank window.open {blank_target!r}] failed:",
                    file=sys.stderr,
                )
                for error in blank_errors:
                    print(f"- {error}", file=sys.stderr)
                failures.append(
                    f"{opener_kind.value} blank window.open {blank_target!r}"
                )

    server.shutdown()

    if failures:
        print(
            f"QtWebEngine popup auth smoke test failed: {', '.join(failures)}",
            file=sys.stderr,
        )
        raise SystemExit(1)
    print("QtWebEngine popup auth smoke test passed.")


if __name__ == "__main__":
    main()
