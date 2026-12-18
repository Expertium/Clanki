# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import gc
import weakref

from aqt import webview
from aqt.qt import QObject


class _Hook:
    def __init__(self) -> None:
        self.handlers: list[object] = []

    def append(self, handler: object) -> None:
        self.handlers.append(handler)

    def remove(self, handler: object) -> None:
        self.handlers.remove(handler)


class _Target(QObject):
    def __init__(self) -> None:
        super().__init__()
        self.calls: list[int] = []

    def on_event(self, value: int) -> None:
        self.calls.append(value)


def test_weak_hook_handler_forwards_while_target_is_alive(qapp) -> None:
    target = _Target()
    hook = _Hook()
    handler = webview._weak_hook_handler(hook, target.on_event, "test webview")
    hook.append(handler)

    handler(7)
    handler(8)

    assert target.calls == [7, 8]


def test_weak_hook_handler_drops_target_and_removes_itself(qapp) -> None:
    target = _Target()
    hook = _Hook()
    target_ref = weakref.ref(target)
    handler = webview._weak_hook_handler(hook, target.on_event, "test webview")
    hook.append(handler)

    del target
    gc.collect()

    assert target_ref() is None
    assert handler in hook.handlers
    handler(9)
    qapp.processEvents()
    assert handler not in hook.handlers
