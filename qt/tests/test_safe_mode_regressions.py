# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import os
from types import SimpleNamespace
from typing import Any

import pytest

import aqt
import aqt.theme
from aqt.profiles import VideoDriver
from aqt.qt import QtMsgType


class _FakeProfileManager:
    def __init__(self, _base: str) -> None:
        self.profile = {}

    @staticmethod
    def get_created_base_folder(_base: str | None) -> str:
        return "base"

    def setupMeta(self) -> Any:
        return SimpleNamespace(firstTime=False, loadError=False)

    def video_driver(self) -> VideoDriver:
        return VideoDriver.OpenGL

    def uiScale(self) -> int:
        return 100

    def addon_logs(self) -> str:
        return "logs"

    def setDefaultLang(self, _lang: Any) -> None:
        pass


class _StopStartup(Exception):
    pass


def _patch_startup(
    monkeypatch: pytest.MonkeyPatch,
    events: list[Any],
    *,
    app_safe_mode: bool = False,
    second_instance: bool = True,
    stop_after_logging: bool = False,
) -> None:
    import anki.lang

    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    monkeypatch.setenv("QT_SCALE_FACTOR", "0")
    # Record the absence so teardown removes the variable _run sets.
    monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "")
    monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS")
    monkeypatch.setenv("WAYLAND_DISPLAY", "")
    monkeypatch.delenv("WAYLAND_DISPLAY")
    monkeypatch.setattr(aqt.sys, "setswitchinterval", lambda _value: None)
    monkeypatch.setattr(aqt, "is_portable", lambda: False)
    monkeypatch.setattr(aqt, "ProfileManager", _FakeProfileManager)
    monkeypatch.setattr(anki.lang, "get_def_lang", lambda _lang: (None, "en"))
    monkeypatch.setattr(anki.lang, "set_lang", lambda _lang: None)
    monkeypatch.setattr(
        aqt,
        "usage_stats",
        SimpleNamespace(configure=lambda _pm: None, mark_startup=lambda _name: None),
    )
    monkeypatch.setattr(
        aqt,
        "Collection",
        SimpleNamespace(initialize_backend_logging=lambda: None),
    )
    monkeypatch.setattr(
        aqt,
        "QCoreApplication",
        SimpleNamespace(
            setApplicationName=lambda _name: None,
            setAttribute=lambda *_args: None,
        ),
    )
    monkeypatch.setattr(
        aqt,
        "QGuiApplication",
        SimpleNamespace(setDesktopFileName=lambda _name: None),
    )

    def fake_setup_gl(_pm: Any, driver: VideoDriver) -> None:
        events.append(("setupGL", driver))

    monkeypatch.setattr(aqt, "setupGL", fake_setup_gl)

    class _FakeApp:
        def __init__(self, _argv: list[str]) -> None:
            events.append(
                (
                    "AnkiApp",
                    os.environ.get("QT_SCALE_FACTOR"),
                    os.environ.get("QT_QPA_PLATFORM"),
                    os.environ.get("QTWEBENGINE_CHROMIUM_FLAGS"),
                )
            )
            self.safeMode = app_safe_mode

        def secondInstance(self) -> bool:
            return second_instance

    monkeypatch.setattr(aqt, "AnkiApp", _FakeApp)

    if stop_after_logging:

        def no_more_startup(*_args: Any, **_kwargs: Any) -> None:
            raise _StopStartup()

        monkeypatch.setattr(aqt, "setup_logging", no_more_startup)


def test_safe_mode_selects_the_software_driver_before_app_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """--safemode must configure the software driver (and the scale factor)
    before AnkiApp/Qt is constructed, so the very first window uses it."""
    events: list[Any] = []
    _patch_startup(monkeypatch, events)

    aqt._run(["clanki", "--safemode"], exec=False)

    assert events == [
        ("setupGL", VideoDriver.Software),
        (
            "AnkiApp",
            "100",
            "offscreen",
            " ".join(aqt.LOW_MEMORY_WEBENGINE_FLAGS),
        ),
    ]


def test_webengine_flags_are_set_before_app_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The Chromium flags must be in the environment when AnkiApp (and
    QtWebEngine) starts: setting them afterwards leaves the app with three
    renderer processes and the GPU service."""
    events: list[Any] = []
    _patch_startup(monkeypatch, events)

    aqt._run(["clanki"], exec=False)

    app_events = [event for event in events if event[0] == "AnkiApp"]
    assert app_events == [
        (
            "AnkiApp",
            "100",
            "offscreen",
            " ".join(aqt.LOW_MEMORY_WEBENGINE_FLAGS),
        )
    ]


def test_webengine_flags_respect_an_explicit_user_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A preset QTWEBENGINE_CHROMIUM_FLAGS belongs to the user: the low-memory
    defaults must not be appended to it."""
    events: list[Any] = []
    _patch_startup(monkeypatch, events)
    monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "--remote-debugging-port=9222")

    aqt._run(["clanki"], exec=False)

    app_events = [event for event in events if event[0] == "AnkiApp"]
    assert app_events == [
        ("AnkiApp", "100", "offscreen", "--remote-debugging-port=9222")
    ]


def test_shift_safe_mode_reconfigures_the_driver_after_app_creation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """When the app itself decides it is in safe mode (Shift), the graphics
    driver is reconfigured after the app exists; the message handler must be
    reinstalled for the new driver."""
    events: list[Any] = []
    _patch_startup(
        monkeypatch,
        events,
        app_safe_mode=True,
        second_instance=False,
        stop_after_logging=True,
    )

    with pytest.raises(_StopStartup):
        aqt._run(["clanki"], exec=False)

    assert events == [
        ("setupGL", VideoDriver.OpenGL),
        (
            "AnkiApp",
            "100",
            "offscreen",
            " ".join(aqt.LOW_MEMORY_WEBENGINE_FLAGS),
        ),
        ("setupGL", VideoDriver.Software),
    ]


def _patch_graphics_handler(
    monkeypatch: pytest.MonkeyPatch,
    pm: Any,
    handlers: list[Any],
    dialogs: list[Any],
) -> None:
    monkeypatch.setattr(aqt, "is_lin", False)
    monkeypatch.setattr(aqt, "is_win", False)
    monkeypatch.setattr(aqt, "is_mac", False)
    monkeypatch.setattr(
        aqt,
        "QQuickWindow",
        SimpleNamespace(setGraphicsApi=lambda _api: None),
    )
    monkeypatch.setattr(
        aqt,
        "atexit",
        SimpleNamespace(register=lambda *_args, **_kwargs: None),
    )
    monkeypatch.setattr(aqt, "_gl_atexit_registered", False)
    monkeypatch.setattr(aqt, "qInstallMessageHandler", handlers.append)
    monkeypatch.setattr(
        aqt.QMessageBox,
        "critical",
        lambda *args: dialogs.append(args) or aqt.QMessageBox.StandardButton.Ok,
    )


def _msg_context() -> Any:
    return SimpleNamespace(file="", line=0, function="")


def test_qt_611_rhi_failure_rotates_the_graphics_driver(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Qt 6.11 on Linux reports RHI failures with 'Failed to create RHI'; the
    handler must recognise it, warn, and switch to the next driver once."""
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    pm = SimpleNamespace(driver=VideoDriver.OpenGL, changes=[])

    def set_driver(driver: VideoDriver) -> None:
        pm.changes.append(driver)

    pm.set_video_driver = set_driver
    pm.video_driver = lambda: pm.driver
    handlers: list[Any] = []
    dialogs: list[Any] = []
    _patch_graphics_handler(monkeypatch, pm, handlers, dialogs)

    aqt.setupGL(pm, VideoDriver.OpenGL)
    handler = handlers[-1]
    handler(
        QtMsgType.QtCriticalMsg,
        _msg_context(),
        "Failed to create RHI for backend OpenGL: context creation failed",
    )

    assert pm.changes == [VideoDriver.OpenGL.next()]
    assert len(dialogs) == 1

    # a second error from the same setup must not rotate again
    handler(
        QtMsgType.QtCriticalMsg,
        _msg_context(),
        "Failed to create RHI for backend OpenGL: context creation failed",
    )
    assert pm.changes == [VideoDriver.OpenGL.next()]


def test_graphics_error_handler_skips_offscreen_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The RHI error handler does nothing under QT_QPA_PLATFORM=offscreen."""
    monkeypatch.setenv("QT_QPA_PLATFORM", "offscreen")
    pm = SimpleNamespace(driver=VideoDriver.OpenGL, changes=[])

    def set_driver(driver: VideoDriver) -> None:
        pm.changes.append(driver)

    pm.set_video_driver = set_driver
    pm.video_driver = lambda: pm.driver
    handlers: list[Any] = []
    dialogs: list[Any] = []
    _patch_graphics_handler(monkeypatch, pm, handlers, dialogs)

    aqt.setupGL(pm, VideoDriver.OpenGL)
    handlers[-1](
        QtMsgType.QtCriticalMsg,
        _msg_context(),
        "Failed to create RHI for backend OpenGL: context creation failed",
    )

    assert pm.changes == []
    assert dialogs == []


def test_reconfiguring_graphics_reinstalls_the_message_handler(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Calling setupGL again with Software must replace the handler, not keep
    the one that captured the old OpenGL driver."""
    monkeypatch.delenv("QT_QPA_PLATFORM", raising=False)
    pm = SimpleNamespace(driver=VideoDriver.OpenGL, changes=[])

    def set_driver(driver: VideoDriver) -> None:
        pm.changes.append(driver)

    pm.set_video_driver = set_driver
    pm.video_driver = lambda: pm.driver
    handlers: list[Any] = []
    dialogs: list[Any] = []
    _patch_graphics_handler(monkeypatch, pm, handlers, dialogs)

    aqt.setupGL(pm, VideoDriver.OpenGL)
    aqt.setupGL(pm, VideoDriver.Software)

    assert len(handlers) == 2
    # the active handler must rotate from Software, not from the stale driver
    handlers[-1](
        QtMsgType.QtCriticalMsg,
        _msg_context(),
        "Failed to create RHI for backend OpenGL: context creation failed",
    )
    assert pm.changes == [VideoDriver.Software.next()]


def test_theme_sets_the_disabled_window_text_palette_role(qapp: Any) -> None:
    """Disabled widgets use the theme's FG_DISABLED colour for WindowText."""
    from aqt import colors
    from aqt.qt import QPalette

    theme = aqt.theme.ThemeManager()
    original = qapp.palette()
    try:
        for night_mode in (False, True):
            theme.night_mode = night_mode
            theme._apply_palette(qapp)
            palette = qapp.palette()
            assert palette.color(
                QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText
            ) == theme.qcolor(colors.FG_DISABLED)
            assert palette.color(
                QPalette.ColorGroup.Active, QPalette.ColorRole.WindowText
            ) == theme.qcolor(colors.FG)
    finally:
        qapp.setPalette(original)
