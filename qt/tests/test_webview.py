# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from typing import Iterator, cast
from unittest.mock import MagicMock

import pytest
from pytest_mock import MockerFixture

from anki.collection import OpChanges
from aqt.qt import QMessageBox, Qt, QWidget
from aqt.webview import AnkiWebPage, AnkiWebView, _js_dialog


def test_operation_from_own_window_is_not_forwarded_to_webview() -> None:
    webview = MagicMock()
    webview.parentWidget.return_value = object()
    own_window = object()
    webview.window.return_value = own_window

    AnkiWebView.on_operation_did_execute(webview, OpChanges(), own_window)

    webview.eval.assert_not_called()


def test_operation_from_other_window_is_forwarded_to_webview() -> None:
    webview = MagicMock()
    webview.parentWidget.return_value = object()
    webview.window.return_value = object()
    changes = OpChanges()
    changes.note_text = True

    AnkiWebView.on_operation_did_execute(webview, changes, object())

    webview.eval.assert_called_once()


@pytest.fixture
def page() -> AnkiWebPage:
    page = cast(AnkiWebPage, MagicMock(spec=AnkiWebPage))
    return page


@pytest.fixture
def mw(mocker: MockerFixture, qapp) -> Iterator[MagicMock]:
    mw = mocker.patch("aqt.mw")
    window = QWidget()
    mw.app.activeWindow.return_value = window
    yield mw
    window.deleteLater()


def test_js_dialog_shows_markup_as_literal_text(mw) -> None:
    dialog = _js_dialog(
        "<b>foobar</b>", QMessageBox.StandardButton.Ok, QMessageBox.Icon.Information
    )
    assert dialog.textFormat() == Qt.TextFormat.PlainText


def test_alert_and_confirm_use_js_dialog(
    mocker: MockerFixture, mw, page: AnkiWebPage
) -> None:
    mocker.patch.object(QMessageBox, "exec")
    js_dialog = mocker.patch("aqt.webview._js_dialog")
    AnkiWebPage.javaScriptAlert(page, None, "foobar")
    js_dialog.assert_called_once()
    js_dialog.reset_mock()
    AnkiWebPage.javaScriptConfirm(page, None, "foobar")
    js_dialog.assert_called_once()
