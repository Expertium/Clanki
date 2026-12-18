# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from aqt import mediasrv, webview
from aqt.qt import QUrl


@pytest.fixture
def server_url(mocker, monkeypatch):
    url = "http://127.0.0.1:40000"
    mocker.patch("aqt.mw").serverURL.return_value = url
    monkeypatch.setattr(webview, "hmr_mode", False)
    return url


def test_internal_url_requires_exact_origin(server_url) -> None:
    assert webview._is_internal_url(QUrl(f"{server_url}/_anki/pages/study"))
    assert webview._is_internal_url(QUrl(f"{server_url}/"))

    # Other localhost ports and hosts are not the internal webserver.
    assert not webview._is_internal_url(QUrl("http://127.0.0.1:9999/_anki/pages/study"))
    assert not webview._is_internal_url(
        QUrl("http://localhost:40000/_anki/pages/study")
    )
    assert not webview._is_internal_url(
        QUrl("https://127.0.0.1:40000/_anki/pages/study")
    )
    assert not webview._is_internal_url(
        QUrl("http://127.0.0.1:40000@evil.example/_anki/pages/study")
    )
    assert not webview._is_internal_url(QUrl("https://example.com/_anki/pages/study"))


def test_internal_url_allows_vite_only_in_hmr_mode(server_url, monkeypatch) -> None:
    assert not webview._is_internal_url(QUrl("http://127.0.0.1:5173/_anki/pages/study"))

    monkeypatch.setattr(webview, "hmr_mode", True)
    assert webview._is_internal_url(QUrl("http://127.0.0.1:5173/_anki/pages/study"))
    assert not webview._is_internal_url(QUrl("http://127.0.0.1:5174/_anki/pages/study"))
    assert not webview._is_internal_url(QUrl("http://localhost:5173/_anki/pages/study"))


def _request_info(url: str, *, xhr: bool = True, method: bytes = b"POST"):
    info = MagicMock()
    info.requestUrl.return_value = QUrl(url)
    resource_type = webview.QWebEngineUrlRequestInfo.ResourceType
    info.resourceType.return_value = (
        resource_type.ResourceTypeXhr if xhr else resource_type.ResourceTypeScript
    )
    info.requestMethod.return_value = method
    return info


def test_auth_interceptor_does_not_leak_api_key_to_other_localhost_ports(
    server_url, monkeypatch
) -> None:
    monkeypatch.setattr(mediasrv, "_APIKEY", "secret-key")
    interceptor = SimpleNamespace(_api_enabled=True)

    internal = _request_info(f"{server_url}/_anki/pages/study")
    webview.AuthInterceptor.interceptRequest(interceptor, internal)
    internal.setHttpHeader.assert_called_once_with(
        b"Authorization", b"Bearer secret-key"
    )

    for url in (
        "http://127.0.0.1:9999/_anki/pages/study",
        "http://localhost:40000/_anki/pages/study",
        "https://example.com/_anki/pages/study",
    ):
        info = _request_info(url)
        webview.AuthInterceptor.interceptRequest(interceptor, info)
        info.setHttpHeader.assert_not_called()

    disabled = _request_info(f"{server_url}/_anki/pages/study")
    webview.AuthInterceptor.interceptRequest(
        SimpleNamespace(_api_enabled=False), disabled
    )
    disabled.setHttpHeader.assert_not_called()


def test_navigation_does_not_display_external_url_with_internal_path(
    server_url, mocker, monkeypatch
) -> None:
    page = MagicMock(spec=webview.AnkiWebPage)
    page.open_links_externally = True
    opened = []
    monkeypatch.setattr("aqt.url_schemes.open_url_if_supported_scheme", opened.append)
    nav_type = webview.QWebEnginePage.NavigationType.NavigationTypeLinkClicked

    for target in (
        "https://evil.example/_anki/pages/study",
        "http://127.0.0.1:9999/_anki/pages/study",
    ):
        url = QUrl(target)
        assert (
            webview.AnkiWebPage.acceptNavigationRequest(page, url, nav_type, True)
            is False
        )
        assert opened[-1] == url
