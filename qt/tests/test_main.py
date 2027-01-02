# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import gc
import logging
import sys
import threading
import time
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

import aqt.errors
import aqt.main
import aqt.rwkv_scheduler
import aqt.sync
from anki.collection import OpChanges
from aqt.main import AnkiQt


class CloseEvent:
    def __init__(self) -> None:
        self.ignored = False
        self.accepted = False

    def ignore(self) -> None:
        self.ignored = True

    def accept(self) -> None:
        self.accepted = True


class Progress:
    def __init__(self) -> None:
        self.scheduled: list[Callable[[], None]] = []
        self.started: list[dict[str, object]] = []
        self.finished = 0
        self.cancel_wanted = False

    def single_shot(
        self,
        ms: int,
        func: Callable[[], None],
        requires_collection: bool = True,
        *,
        even_with_progress: bool = False,
    ) -> None:
        # the real manager swallows a callback while a progress window is up,
        # so a loop that opened its own window must say so or never run again
        if self.started and self.finished == 0 and not even_with_progress:
            return
        self.scheduled.append(func)

    def start(self, **kwargs: object) -> None:
        self.started.append(kwargs)

    def finish(self) -> None:
        self.finished += 1

    def want_cancel(self) -> bool:
        return self.cancel_wanted


def setup_mw() -> tuple[AnkiQt, list[str], Progress]:
    mw = AnkiQt.__new__(AnkiQt)
    progress = Progress()
    calls: list[str] = []

    mw.state = "deckBrowser"
    mw.progress = progress
    mw._background_op_count = 0
    mw._unload_profile_and_exit_pending = False
    mw._collection_closing = False
    mw._close_wait_started = 0.0
    mw._close_wait_window_shown = False
    mw.unloadProfileAndExit = lambda: calls.append("unload")  # type: ignore[method-assign]

    return mw, calls, progress


def _operation_window(monkeypatch, calls: list[str]) -> AnkiQt:
    mw = AnkiQt.__new__(AnkiQt)
    mw.state = "deckBrowser"
    mw.deckBrowser = SimpleNamespace(
        op_executed=lambda _changes, _handler, _focused: calls.append("screen") or False
    )
    monkeypatch.setattr(aqt.main, "current_window", lambda: mw)
    return mw


def _sync_window(
    monkeypatch,
    calls: list[Any],
    *,
    log_start: bool = True,
    log_finish: bool = True,
    log_clear: bool = True,
    log_reset: bool = True,
) -> AnkiQt:
    mw = AnkiQt.__new__(AnkiQt)
    mw.col = SimpleNamespace(
        models=SimpleNamespace(
            _clear_cache=lambda: calls.append("clear models") if log_clear else None
        )
    )
    mw.reset = lambda: calls.append("reset") if log_reset else None  # type: ignore[method-assign]
    monkeypatch.setattr(
        aqt.main.gui_hooks,
        "sync_will_start",
        lambda: calls.append("sync start") if log_start else None,
    )
    monkeypatch.setattr(
        aqt.main.gui_hooks,
        "sync_did_finish",
        lambda: calls.append("sync finish") if log_finish else None,
    )
    return mw


def _sync_collection_stub(
    monkeypatch,
    changes: aqt.sync.RemoteCollectionChanges,
) -> None:
    def sync_collection(
        _mw: object,
        on_done: Callable[[], None],
        *,
        on_remote_collection_changes: Callable[
            [aqt.sync.RemoteCollectionChanges], None
        ],
    ) -> None:
        on_remote_collection_changes(changes)
        on_done()

    monkeypatch.setattr(aqt.main, "sync_collection", sync_collection)


def _close_wait_mw(
    monkeypatch,
) -> tuple[AnkiQt, list[str], Progress, list[float]]:
    mw, calls, progress = setup_mw()
    mw._background_op_count = 1
    clock = [1000.0]
    monkeypatch.setattr(aqt.main.time, "monotonic", lambda: clock[0])
    return mw, calls, progress, clock


def _pass_close_wait_grace(progress: Progress, clock: list[float]) -> None:
    clock[0] += AnkiQt.CLOSE_WAIT_GRACE_SECS + 0.1
    progress.scheduled.pop()()


def test_study_queue_mutation_invalidates_rwkv_before_screen_refresh(
    monkeypatch,
) -> None:
    calls: list[str] = []
    mw = _operation_window(monkeypatch, calls)
    mw.reviewer = object()
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "study_queues_did_change",
        lambda _owner, _initiator, op_changes: calls.append(
            "rwkv" if op_changes is changes else "wrong changes"
        ),
    )
    changes = OpChanges()
    changes.study_queues = True

    mw.on_operation_did_execute(changes, handler=object())

    assert calls == ["rwkv", "screen"]


def test_non_queue_preset_mutation_invalidates_rwkv_before_screen_refresh(
    monkeypatch,
) -> None:
    calls: list[str] = []
    mw = _operation_window(monkeypatch, calls)
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "fsrs_preset_resolution_did_change",
        lambda _owner: calls.append("rwkv preset"),
    )
    changes = OpChanges()
    changes.deck_config = True

    mw.on_operation_did_execute(changes, handler=object())

    assert calls == ["rwkv preset", "screen"]


def test_note_content_mutation_preserves_unchanged_rwkv_state_before_refresh(
    monkeypatch,
) -> None:
    calls: list[str] = []
    mw = _operation_window(monkeypatch, calls)
    initiator = object()
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "collection_content_did_change",
        lambda _owner, handler: calls.append(
            "rwkv content" if handler is initiator else "wrong initiator"
        ),
    )
    changes = OpChanges()
    changes.note = True
    changes.note_text = True

    mw.on_operation_did_execute(changes, handler=initiator)

    assert calls == ["rwkv content", "screen"]


def test_startup_sync_can_defer_rwkv_refresh(
    monkeypatch,
) -> None:
    calls: list[object] = []
    mw = AnkiQt.__new__(AnkiQt)
    mw.can_auto_sync = lambda: True  # type: ignore[method-assign]

    def sync(
        after_sync: Callable[[], None],
        *,
        refresh_rwkv_state: bool = True,
        at_close: bool = False,
    ) -> None:
        calls.append(("sync", refresh_rwkv_state))
        after_sync()

    mw._sync_collection_and_media = sync  # type: ignore[method-assign]

    mw.maybe_auto_sync_on_open_close(
        lambda synced: calls.append(("done", synced)),
        refresh_rwkv_state=False,
    )

    assert calls == [
        ("sync", False),
        ("done", True),
    ]


def test_sync_can_finish_without_separate_rwkv_refresh(
    monkeypatch,
) -> None:
    calls: list[str] = []
    mw = _sync_window(monkeypatch, calls)
    _sync_collection_stub(
        monkeypatch, aqt.sync.RemoteCollectionChanges(collection_changed=True)
    )
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "refresh_rwkv_state_after_sync",
        lambda _mw, _on_done: calls.append("rwkv refresh"),
    )

    mw._sync_collection_and_media(
        lambda: calls.append("done"),
        refresh_rwkv_state=False,
    )

    assert calls == [
        "sync start",
        "clear models",
        "sync finish",
        "reset",
        "done",
    ]


def test_sync_skips_rwkv_refresh_without_remote_collection_changes(
    monkeypatch,
) -> None:
    calls: list[str] = []
    mw = _sync_window(monkeypatch, calls)
    _sync_collection_stub(monkeypatch, aqt.sync.RemoteCollectionChanges())
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "refresh_rwkv_state_after_sync",
        lambda _mw, _on_done: calls.append("rwkv refresh"),
    )

    mw._sync_collection_and_media(lambda: calls.append("done"))

    assert calls == [
        "sync start",
        "clear models",
        "sync finish",
        "reset",
        "done",
    ]


@pytest.mark.parametrize(
    "changes, kept",
    [
        (
            aqt.sync.RemoteCollectionChanges(
                normal_sync_finished=True,
                collection_modified_before=5,
                collection_modified_after=9,
            ),
            True,
        ),
        # an error, a cancel or a full sync cannot say that nothing changed
        (aqt.sync.RemoteCollectionChanges(), False),
        (
            aqt.sync.RemoteCollectionChanges(
                normal_sync_finished=True, non_review_collection_changed=True
            ),
            False,
        ),
    ],
)
def test_only_a_finished_sync_that_brought_nothing_keeps_the_rwkv_state(
    monkeypatch, changes: aqt.sync.RemoteCollectionChanges, kept: bool
) -> None:
    calls: list[str] = []
    mw = _sync_window(monkeypatch, calls, log_start=False)
    _sync_collection_stub(monkeypatch, changes)
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "keep_rwkv_state_through_next_reset",
        lambda _mw: calls.append("keep"),
    )
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "drop_unused_rwkv_state_keep",
        lambda _mw: calls.append("drop"),
    )
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "carry_rwkv_state_cache_marker_through_sync",
        lambda _mw, *, before, after: calls.append(f"carry {before} {after}"),
    )
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "refresh_rwkv_state_after_sync",
        lambda _mw, on_done, **_kwargs: on_done(),
    )

    mw._sync_collection_and_media(lambda: calls.append("done"))

    if kept:
        # the stored state cache's marker moves with the sync's own times
        assert calls == [
            "keep",
            "clear models",
            "sync finish",
            "reset",
            "drop",
            "carry 5 9",
            "done",
        ]
    else:
        assert calls == ["clear models", "sync finish", "reset", "done"]


def test_sync_resets_ui_before_refreshing_rwkv_for_remote_collection_changes(
    monkeypatch,
) -> None:
    calls: list[str] = []
    mw = _sync_window(monkeypatch, calls)
    _sync_collection_stub(
        monkeypatch,
        aqt.sync.RemoteCollectionChanges(
            collection_changed=True,
            review_ids=(123,),
        ),
    )

    def refresh(
        _mw: object,
        on_done: Callable[[], None],
        *,
        remote_review_ids: tuple[int, ...],
        keep_after_history_change: bool,
    ) -> None:
        calls.append(f"rwkv refresh {remote_review_ids}")
        on_done()

    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "refresh_rwkv_state_after_sync",
        refresh,
    )

    mw._sync_collection_and_media(lambda: calls.append("done"))

    assert calls == [
        "sync start",
        "clear models",
        "sync finish",
        "reset",
        "rwkv refresh (123,)",
        "done",
    ]


@pytest.mark.parametrize(
    "upload_kept, still_kept",
    [(True, True), (True, False), (False, False)],
)
def test_a_full_upload_that_kept_the_rwkv_state_skips_the_post_sync_refresh(
    monkeypatch, upload_kept: bool, still_kept: bool
) -> None:
    """Pins spec/sync.md#sync.full-upload-keeps-rwkv-state: after a full
    upload that kept the resident RWKV state through its reopen, the reset
    after the sync keeps it too, checked again, and no post-sync refresh (no
    window) runs. A full download, or an upload whose state can no longer be
    kept, refreshes as before."""
    calls: list[str] = []
    mw = _sync_window(
        monkeypatch, calls, log_start=False, log_finish=False, log_clear=False
    )
    # what a full sync reports
    _sync_collection_stub(
        monkeypatch,
        aqt.sync.RemoteCollectionChanges(
            collection_changed=True, non_review_collection_changed=True
        ),
    )

    def keep(_mw: object) -> bool:
        calls.append("keep")
        return still_kept

    monkeypatch.setattr(
        aqt.rwkv_scheduler, "rwkv_state_kept_through_reopen", lambda: upload_kept
    )
    monkeypatch.setattr(aqt.rwkv_scheduler, "keep_rwkv_state_through_reopen", keep)
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "drop_unused_rwkv_state_keep",
        lambda _mw: calls.append("drop"),
    )
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "forget_rwkv_state_cache_history_change",
        lambda _mw, *, reason: None,
    )

    def refresh(_mw: object, on_done: Callable[[], None], **_kwargs: object) -> None:
        calls.append("rwkv refresh")
        on_done()

    monkeypatch.setattr(aqt.rwkv_scheduler, "refresh_rwkv_state_after_sync", refresh)

    mw._sync_collection_and_media(lambda: calls.append("done"))

    if upload_kept and still_kept:
        assert calls == ["keep", "reset", "drop", "done"]
    elif upload_kept:
        assert calls == ["keep", "reset", "rwkv refresh", "done"]
    else:
        assert calls == ["reset", "rwkv refresh", "done"]


@pytest.mark.parametrize("at_close", [False, True])
def test_the_rwkv_refresh_keeps_a_marked_stored_state_except_at_close(
    monkeypatch, at_close: bool
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: the
    RWKV refresh after a sync that brought changes may keep a stored state
    saved before a delete or a move. The refresh of the sync at close, after
    which the state goes, builds and saves an exact state instead."""
    calls: list[object] = []
    mw = _sync_window(
        monkeypatch,
        calls,
        log_start=False,
        log_finish=False,
        log_clear=False,
        log_reset=False,
    )
    mw.can_auto_sync = lambda: True  # type: ignore[method-assign]
    _sync_collection_stub(
        monkeypatch,
        aqt.sync.RemoteCollectionChanges(
            collection_changed=True, normal_sync_finished=True
        ),
    )

    def refresh(
        _mw: object,
        on_done: Callable[[], None],
        *,
        remote_review_ids: object = (),
        keep_after_history_change: bool = True,
    ) -> None:
        calls.append(("refresh keeps", keep_after_history_change))
        on_done()

    monkeypatch.setattr(
        aqt.rwkv_scheduler, "rwkv_state_kept_through_reopen", lambda: False
    )
    monkeypatch.setattr(aqt.rwkv_scheduler, "refresh_rwkv_state_after_sync", refresh)

    mw.maybe_auto_sync_on_open_close(
        lambda synced: calls.append(("done", synced)), at_close=at_close
    )

    assert calls == [("refresh keeps", not at_close), ("done", True)]


def test_the_sync_at_close_says_it_is_at_close() -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: the
    profile close runs its sync as the sync at close."""
    calls: list[object] = []
    mw = AnkiQt.__new__(AnkiQt)
    mw.setEnabled = lambda _enabled: None  # type: ignore[method-assign]
    mw.closeAllWindows = lambda then: then()  # type: ignore[method-assign]
    mw.maybe_auto_sync_on_open_close = (  # type: ignore[method-assign]
        lambda _after_sync, **kwargs: calls.append(kwargs)
    )

    mw.unloadCollection(lambda: None)

    assert calls == [{"at_close": True}]


def test_only_a_full_download_takes_the_rwkv_mark_off(
    monkeypatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a sync
    that brought changes leaves the RWKV history-change mark on the stored
    cache, also the sync at profile open, which leaves the RWKV refresh to
    the start-up restore. The reopen after a full upload leaves it too; the
    reopen after any other full sync (a download) takes it off."""
    calls: list[str] = []
    mw = _sync_window(
        monkeypatch,
        calls,
        log_start=False,
        log_finish=False,
        log_clear=False,
        log_reset=False,
    )
    mw.col = SimpleNamespace(
        models=SimpleNamespace(_clear_cache=lambda: None),
        reopen=lambda after_full_sync: calls.append(f"reopen {after_full_sync}"),
    )
    monkeypatch.setattr(
        aqt.main.gui_hooks, "collection_did_temporarily_close", lambda _col: None
    )
    _sync_collection_stub(
        monkeypatch, aqt.sync.RemoteCollectionChanges(collection_changed=True)
    )
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "forget_rwkv_state_cache_history_change",
        lambda _mw, *, reason: calls.append(f"mark off: {reason}"),
    )

    mw._sync_collection_and_media(
        lambda: calls.append("done"), refresh_rwkv_state=False
    )
    mw.reopen(after_full_sync=True, full_upload=True)
    mw.reopen(after_full_sync=True)
    mw.reopen()

    assert calls == [
        "done",
        "reopen True",
        "reopen True",
        "mark off: full sync",
        "reopen False",
    ]


def test_profile_load_marks_rwkv_startup_before_loading_collection(
    monkeypatch,
) -> None:
    calls: list[str] = []
    mw = AnkiQt.__new__(AnkiQt)
    mw.loadCollection = lambda: calls.append("load collection") or False  # type: ignore[method-assign]
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "begin_rwkv_state_cache_startup",
        lambda _mw: calls.append("begin rwkv"),
    )
    monkeypatch.setattr(
        aqt.rwkv_scheduler,
        "finish_rwkv_state_cache_startup",
        lambda _mw: calls.append("finish rwkv"),
    )

    mw.loadProfile()

    assert calls == [
        "begin rwkv",
        "load collection",
        "finish rwkv",
    ]


def test_profile_unload_cancels_rwkv_counts_before_closing_collection(
    monkeypatch,
) -> None:
    calls: list[str] = []
    mw = AnkiQt.__new__(AnkiQt)
    mw.deckBrowser = SimpleNamespace(
        cancel_rwkv_count_refresh=lambda: calls.append("cancel rwkv counts")
    )
    mw.unloadCollection = lambda _callback: calls.append(  # type: ignore[method-assign]
        "unload collection"
    )
    monkeypatch.setattr(
        aqt.main.gui_hooks,
        "profile_will_close",
        lambda: calls.append("profile will close"),
    )

    mw.unloadProfile(lambda: calls.append("done"))

    assert calls == [
        "cancel rwkv counts",
        "profile will close",
        "unload collection",
    ]


def test_close_event_unloads_profile_when_no_background_op() -> None:
    mw, calls, progress = setup_mw()
    event = CloseEvent()

    mw.closeEvent(event)  # type: ignore[arg-type]

    assert event.ignored
    assert calls == ["unload"]
    assert not progress.scheduled


def test_close_event_waits_for_background_op_before_unloading_profile() -> None:
    mw, calls, progress = setup_mw()
    mw._background_op_count = 1
    event = CloseEvent()

    mw.closeEvent(event)  # type: ignore[arg-type]
    mw.closeEvent(event)  # type: ignore[arg-type]

    assert event.ignored
    assert calls == []
    assert len(progress.scheduled) == 1

    mw._background_op_count = 0
    progress.scheduled.pop()()

    assert calls == ["unload"]


def test_cleanup_and_exit_closes_profile_manager(monkeypatch) -> None:
    mw = AnkiQt.__new__(AnkiQt)
    progress = Progress()
    calls: list[str] = []

    mw.errorHandler = SimpleNamespace(unload=lambda: calls.append("unload_errors"))
    mw.mediaServer = SimpleNamespace(shutdown=lambda: calls.append("shutdown_media"))
    mw.backend = SimpleNamespace(
        await_backup_completion=lambda: calls.append("await_backup_completion")
    )
    mw.pm = SimpleNamespace(close=lambda: calls.append("close_pm"))
    mw.toolbarWeb = SimpleNamespace(cleanup=lambda: calls.append("cleanup_toolbar"))
    mw.web = SimpleNamespace(cleanup=lambda: calls.append("cleanup_web"))
    mw.bottomWeb = SimpleNamespace(cleanup=lambda: calls.append("cleanup_bottom"))
    mw.app = SimpleNamespace(
        _unset_windows_shutdown_block_reason=lambda: calls.append(
            "unset_shutdown_block"
        ),
        exit=lambda code: calls.append(f"exit:{code}"),
    )
    mw.progress = progress
    mw.deleteLater = lambda: calls.append("delete_later")  # type: ignore[method-assign]
    monkeypatch.setattr(aqt.main.gc, "collect", lambda: calls.append("gc"))

    mw.cleanupAndExit()

    assert calls == [
        "unload_errors",
        "shutdown_media",
        "await_backup_completion",
        "close_pm",
        "cleanup_toolbar",
        "cleanup_web",
        "cleanup_bottom",
        "delete_later",
        "unset_shutdown_block",
    ]
    assert len(progress.scheduled) == 1

    progress.scheduled.pop()()

    assert calls[-2:] == ["gc", "exit:0"]


def test_error_handler_unload_keeps_excepthook_and_detaches_logging_stream(
    monkeypatch,
) -> None:
    old_stderr = sys.stderr
    previous_excepthook = sys.excepthook

    def excepthook(etype: object, value: object, tb: object) -> None:
        pass

    logger = logging.getLogger("test_error_handler_unload")
    logger.handlers.clear()

    handler = SimpleNamespace(_oldstderr=old_stderr)
    stream_handler = logging.StreamHandler(stream=handler)
    logger.addHandler(stream_handler)

    monkeypatch.setattr(sys, "stderr", handler)
    monkeypatch.setattr(sys, "excepthook", excepthook)

    try:
        aqt.errors.ErrorHandler.unload(handler)

        assert sys.stderr is old_stderr
        assert sys.excepthook is excepthook
        assert stream_handler.stream is old_stderr
    finally:
        logger.handlers.clear()
        sys.excepthook = previous_excepthook


@pytest.mark.parametrize(
    ("state", "busy", "backs_up"),
    [
        ("deckBrowser", False, True),
        ("overview", False, True),
        ("review", False, False),
        ("deckBrowser", True, False),
    ],
)
def test_periodic_backup_waits_for_reviews_and_other_collection_work(
    state: str, busy: bool, backs_up: bool
) -> None:
    mw = AnkiQt.__new__(AnkiQt)
    calls: list[bool] = []
    mw.state = state  # type: ignore[assignment]
    mw.taskman = SimpleNamespace(collection_busy=lambda: busy)  # type: ignore[assignment]

    def create_backup_with_progress(user_initiated: bool) -> None:
        calls.append(user_initiated)

    mw._create_backup_with_progress = create_backup_with_progress  # type: ignore[method-assign]

    AnkiQt.on_periodic_backup_timer(mw)

    assert calls == ([False] if backs_up else [])


def test_collection_busy_counts_queued_and_running_collection_tasks() -> None:
    from aqt.taskman import TaskManager

    mw = SimpleNamespace()
    mw.weakref = lambda: mw
    taskman = TaskManager(mw)  # type: ignore[arg-type]
    release = threading.Event()

    other = taskman.run_in_background(release.wait, uses_collection=False)
    assert not taskman.collection_busy()
    running = taskman.run_in_background(release.wait)
    queued = taskman.run_in_background(lambda: None)
    assert taskman.collection_busy()

    release.set()
    for future in (other, running, queued):
        future.result(timeout=10)
    # the count drops in the future's done callback, just after its result
    deadline = time.monotonic() + 10
    while taskman.collection_busy() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not taskman.collection_busy()

    taskman.collection_use_started()
    assert taskman.collection_busy()
    taskman.collection_use_finished()
    assert not taskman.collection_busy()


def test_start_up_objects_are_frozen_but_later_cycles_are_still_collected() -> None:
    """The window's manual collections must not walk what start-up created."""
    mw = AnkiQt.__new__(AnkiQt)
    frozen_before = gc.get_freeze_count()
    try:
        mw.freeze_startup_objects()
        assert gc.get_freeze_count() > frozen_before
        held: dict = {}
        cycle = [held]
        held["cycle"] = cycle
        del held, cycle
        assert gc.collect() >= 2
    finally:
        gc.unfreeze()


def test_start_up_garbage_is_not_frozen_with_the_rest() -> None:
    """Start-up runs with automatic collection off, so it leaves cycles
    behind; freezing them would keep them for the rest of the session."""
    import weakref

    class Node:
        def __init__(self) -> None:
            self.other: Node | None = None

    node = Node()
    node.other = node
    watcher = weakref.ref(node)
    del node
    mw = AnkiQt.__new__(AnkiQt)
    frozen_before = gc.get_freeze_count()
    try:
        mw.freeze_startup_objects()
        assert gc.get_freeze_count() > frozen_before
        assert watcher() is None
    finally:
        gc.unfreeze()


# Pins spec/ui.md#ui.background-change-dim: a screen dimmed by a background
# change returns to full opacity when the window gets focus again.
def test_focus_undims_the_deck_list_and_the_overview() -> None:
    for state in ("deckBrowser", "overview"):
        mw = AnkiQt.__new__(AnkiQt)
        mw.state = state
        refreshed: list[str] = []
        faded: list[str] = []
        screen = SimpleNamespace(
            refresh_if_needed=lambda state=state: refreshed.append(state)
        )
        mw.deckBrowser = screen
        mw.overview = screen
        mw.fade_in_webview = lambda: faded.append("in")  # type: ignore[method-assign]

        window = SimpleNamespace(window=lambda: mw)
        AnkiQt.on_focus_did_change(mw, window, None)  # type: ignore[arg-type]

        assert refreshed == [state]
        assert faded == ["in"]


# Pins spec/ui.md#ui.close-says-what-it-waits-for


def test_a_close_with_nothing_running_opens_no_window() -> None:
    """The usual close is instant, so it still shows nothing
    (spec ui.no-waiting-windows)."""
    mw, calls, progress = setup_mw()

    mw.closeEvent(CloseEvent())  # type: ignore[arg-type]

    assert calls == ["unload"]
    assert progress.started == []


def test_a_close_that_waits_says_what_it_waits_for(monkeypatch) -> None:
    mw, calls, progress, clock = _close_wait_mw(monkeypatch)

    mw.closeEvent(CloseEvent())  # type: ignore[arg-type]
    # inside the grace period: still silent
    assert progress.started == []

    _pass_close_wait_grace(progress, clock)

    assert len(progress.started) == 1
    started = progress.started[0]
    assert "Clanki" in str(started["title"])
    assert "background work" in str(started["label"]).lower()
    # the wait can be stopped, and the window says so
    assert started["cancel_label"]
    assert calls == []

    # the window is opened once, not on every retry
    clock[0] += 5
    progress.scheduled.pop()()
    assert len(progress.started) == 1


def test_the_close_wait_window_closes_when_the_work_finishes(monkeypatch) -> None:
    mw, calls, progress, clock = _close_wait_mw(monkeypatch)

    mw.closeEvent(CloseEvent())  # type: ignore[arg-type]
    _pass_close_wait_grace(progress, clock)
    assert len(progress.started) == 1

    mw._background_op_count = 0
    progress.scheduled.pop()()

    assert progress.finished == 1
    assert calls == ["unload"]


def test_cancelling_the_close_wait_keeps_the_app_open(monkeypatch) -> None:
    """Cancel abandons the close. Closing regardless is what the wait exists
    to prevent (docs/collection-shutdown.MD)."""
    mw, calls, progress, clock = _close_wait_mw(monkeypatch)

    mw.closeEvent(CloseEvent())  # type: ignore[arg-type]
    _pass_close_wait_grace(progress, clock)

    progress.cancel_wanted = True
    progress.scheduled.pop()()

    assert progress.finished == 1
    assert calls == []
    assert progress.scheduled == []
    # the app stays open, and closing again starts a new wait
    assert not mw._unload_profile_and_exit_pending

    progress.cancel_wanted = False
    mw.closeEvent(CloseEvent())  # type: ignore[arg-type]
    assert len(progress.scheduled) == 1


def test_the_close_wait_keeps_polling_while_its_own_window_is_open(
    monkeypatch,
) -> None:
    """The window this loop opens must not stop the loop.

    ProgressManager.single_shot swallows a callback while a progress window
    is up. The close-wait loop opens that window itself, so without
    even_with_progress it would wait for itself and never close
    (spec ui.close-says-what-it-waits-for).
    """
    mw, calls, progress, clock = _close_wait_mw(monkeypatch)
    asked: list[bool] = []
    real_single_shot = progress.single_shot

    def recording_single_shot(
        ms: int,
        func: Callable[[], None],
        requires_collection: bool = True,
        *,
        even_with_progress: bool = False,
    ) -> None:
        asked.append(even_with_progress)
        real_single_shot(
            ms, func, requires_collection, even_with_progress=even_with_progress
        )

    progress.single_shot = recording_single_shot  # type: ignore[method-assign]

    mw.closeEvent(CloseEvent())  # type: ignore[arg-type]
    _pass_close_wait_grace(progress, clock)
    assert len(progress.started) == 1

    # the retry after the window opened asked to run anyway, and was scheduled
    assert asked[-1] is True
    assert len(progress.scheduled) == 1

    mw._background_op_count = 0
    progress.scheduled.pop()()
    assert calls == ["unload"]


# Pins spec/ui.md#ui.close-off-main-thread


class _ClosingCollection:
    """Records what the close does with the collection, and on which thread."""

    def __init__(
        self,
        quick_check: str = "ok",
        page_count: int = 1000,
        freelist_count: int = 0,
        page_size: int = 4096,
    ) -> None:
        self.calls: list[str] = []
        self.threads: set[str] = set()
        self._quick_check = quick_check
        self._page_count = page_count
        self._freelist_count = freelist_count
        self._page_size = page_size
        self.db = SimpleNamespace(scalar=self._scalar, execute=self._execute)
        self._backend = SimpleNamespace(
            await_backup_completion=lambda: self._call("await backup")
        )

    def _call(self, name: str) -> None:
        self.calls.append(name)
        self.threads.add(threading.current_thread().name)

    def _scalar(self, sql: str) -> object:
        self._call(sql)
        values: dict[str, object] = {
            "pragma page_count": self._page_count,
            "pragma freelist_count": self._freelist_count,
            "pragma page_size": self._page_size,
        }
        return values.get(sql, self._quick_check)

    def _execute(self, sql: str) -> None:
        self._call(f"execute {sql}")

    def optimize(self) -> None:
        self._call("optimize")

    def create_backup(self, **kwargs: object) -> None:
        self._call("backup")

    def close(self, downgrade: bool) -> None:
        self._call("close")


class _Taskman:
    def __init__(self) -> None:
        self.tasks: list[tuple[Callable[[], object], Callable]] = []

    def run_in_background(self, task: Callable[[], object], on_done: Callable) -> None:
        self.tasks.append((task, on_done))

    def run(self) -> None:
        """Run the queued task on another thread, then its on_done here."""
        from concurrent.futures import ThreadPoolExecutor

        task, on_done = self.tasks.pop()
        with ThreadPoolExecutor(thread_name_prefix="close") as pool:
            future = pool.submit(task)
            future.result()
        on_done(future)


def _closing_mw(
    col: _ClosingCollection, optimize_due: bool = False
) -> tuple[AnkiQt, Progress, _Taskman, list[str]]:
    mw, _calls, progress = setup_mw()
    taskman = _Taskman()
    done: list[str] = []
    mw.col = col  # type: ignore[assignment]
    mw.taskman = taskman  # type: ignore[assignment]
    mw.restoring_backup = False
    last = 0 if optimize_due else aqt.main.int_time()
    mw.pm = SimpleNamespace(  # type: ignore[assignment]
        backupFolder=lambda: "backups",
        profile={"lastOptimize": last},
        save=lambda: done.append("pm saved"),
    )
    return mw, progress, taskman, done


def test_the_collection_closes_on_a_background_thread(monkeypatch) -> None:
    monkeypatch.setattr(aqt.main, "dev_mode", False)
    col = _ClosingCollection()
    mw, progress, taskman, done = _closing_mw(col)

    mw._unloadCollection(lambda: done.append("unloaded"))

    # nothing has touched the collection yet, and the main thread can no
    # longer reach it
    assert col.calls == []
    assert mw.col is None
    assert done == []
    # a second close request while it closes is ignored
    event = CloseEvent()
    mw.closeEvent(event)  # type: ignore[arg-type]
    assert event.ignored and mw._unload_profile_and_exit_pending is False

    taskman.run()

    # only the collection is checked, not the attached cache (B-027)
    assert col.calls == ["pragma main.quick_check", "backup", "close", "await backup"]
    assert threading.current_thread().name not in col.threads
    assert done == ["unloaded"]
    assert mw._collection_closing is False
    # a close within the grace time shows no window
    assert progress.started == []


def test_a_slow_close_says_it_is_backing_up(monkeypatch) -> None:
    monkeypatch.setattr(aqt.main, "dev_mode", False)
    col = _ClosingCollection()
    mw, progress, taskman, done = _closing_mw(col)

    mw._unloadCollection(lambda: done.append("unloaded"))
    # the grace time passes before the close ends
    progress.scheduled.pop()()

    from aqt.utils import tr

    labels = [started["label"] for started in progress.started]
    assert labels == [tr.qt_misc_backing_up()]
    taskman.run()
    assert progress.finished == 1
    assert done == ["unloaded"]


def test_a_due_optimize_runs_with_the_close(monkeypatch) -> None:
    monkeypatch.setattr(aqt.main, "dev_mode", False)
    col = _ClosingCollection(page_count=10000, freelist_count=3000)
    mw, progress, taskman, done = _closing_mw(col, optimize_due=True)

    mw._unloadCollection(lambda: done.append("unloaded"))
    taskman.run()

    assert "optimize" in col.calls
    assert col.calls.index("optimize") < col.calls.index("pragma main.quick_check")
    assert mw.pm.profile["lastOptimize"] > 0
    assert done == ["pm saved", "unloaded"]


def test_a_due_optimize_skips_vacuum_when_few_pages_are_free(monkeypatch) -> None:
    monkeypatch.setattr(aqt.main, "dev_mode", False)
    col = _ClosingCollection()
    mw, progress, taskman, done = _closing_mw(col, optimize_due=True)

    mw._unloadCollection(lambda: done.append("unloaded"))
    taskman.run()

    assert "optimize" not in col.calls
    assert "execute analyze" in col.calls
    assert mw.pm.profile["lastOptimize"] > 0
    assert done == ["pm saved", "unloaded"]


def test_a_due_optimize_skips_vacuum_when_free_pages_are_below_8_mib(
    monkeypatch,
) -> None:
    monkeypatch.setattr(aqt.main, "dev_mode", False)
    # 50% of the file is free, but only 2 MiB
    col = _ClosingCollection(page_count=1000, freelist_count=500)
    mw, progress, taskman, done = _closing_mw(col, optimize_due=True)

    mw._unloadCollection(lambda: done.append("unloaded"))
    taskman.run()

    assert "optimize" not in col.calls
    assert "execute analyze" in col.calls
    assert mw.pm.profile["lastOptimize"] > 0
    assert done == ["pm saved", "unloaded"]


def test_a_due_optimize_skips_vacuum_when_free_pages_are_below_10_percent(
    monkeypatch,
) -> None:
    monkeypatch.setattr(aqt.main, "dev_mode", False)
    # 16 MiB of free pages, but only 4% of the file
    col = _ClosingCollection(page_count=100000, freelist_count=4096)
    mw, progress, taskman, done = _closing_mw(col, optimize_due=True)

    mw._unloadCollection(lambda: done.append("unloaded"))
    taskman.run()

    assert "optimize" not in col.calls
    assert "execute analyze" in col.calls
    assert mw.pm.profile["lastOptimize"] > 0
    assert done == ["pm saved", "unloaded"]


def test_a_corrupt_collection_is_not_backed_up_and_says_so(monkeypatch) -> None:
    monkeypatch.setattr(aqt.main, "dev_mode", False)
    warnings: list[str] = []
    monkeypatch.setattr(aqt.main, "showWarning", warnings.append)
    col = _ClosingCollection(quick_check="*** in database main ***")
    mw, progress, taskman, done = _closing_mw(col)

    mw._unloadCollection(lambda: done.append("unloaded"))
    taskman.run()

    assert "backup" not in col.calls
    assert "close" in col.calls
    assert len(warnings) == 1
    assert done == ["unloaded"]


# Pins spec/ui.md#ui.close-stops-rwkv-work
def test_the_close_stops_the_rwkv_passes_before_the_collection_closes(
    monkeypatch,
) -> None:
    monkeypatch.setattr(aqt.main, "dev_mode", False)
    col = _ClosingCollection(page_count=10000, freelist_count=3000)
    mw, progress, taskman, done = _closing_mw(col, optimize_due=True)
    stopped: list[object] = []

    def stop(closing: object) -> bool:
        stopped.append(closing)
        col.calls.append("stop RWKV passes")
        return True

    monkeypatch.setattr(aqt.rwkv_scheduler, "stop_background_work_for_close", stop)

    mw._unloadCollection(lambda: done.append("unloaded"))
    taskman.run()

    assert stopped == [col]
    # first, off the main thread, before the optimize, the check and the close
    assert col.calls[0] == "stop RWKV passes"
    assert col.calls.index("stop RWKV passes") < col.calls.index("optimize")
    assert col.calls.index("optimize") < col.calls.index("pragma main.quick_check")
    assert "close" in col.calls
    assert done == ["pm saved", "unloaded"]


# Pins spec/ui.md#ui.close-stops-rwkv-work (the deck list read after close)
def test_no_collection_query_starts_once_the_collection_is_gone(monkeypatch) -> None:
    from concurrent.futures import Future

    from aqt.operations import QueryOp

    submitted: list[Callable[[], object]] = []
    shown: list[str] = []
    mw = SimpleNamespace(
        col=None,
        taskman=SimpleNamespace(
            run_in_background=lambda op, on_done, uses_collection: submitted.append(
                lambda: on_done(_run(op))
            )
        ),
        _increase_background_ops=lambda: shown.append("started"),
        _decrease_background_ops=lambda: shown.append("finished"),
    )
    monkeypatch.setattr(aqt, "mw", mw, raising=False)
    monkeypatch.setattr(
        aqt.operations, "show_exception", lambda **kwargs: shown.append("error box")
    )

    def _run(op: Callable[[], object]) -> Future:
        future: Future = Future()
        try:
            future.set_result(op())
        except Exception as error:
            future.set_exception(error)
        return future

    def read(col: object) -> str:
        return col.sched  # type: ignore[attr-defined]

    def query() -> QueryOp:
        return QueryOp(
            parent=None,  # type: ignore[arg-type]
            op=read,
            success=lambda result: shown.append("success"),
        )

    # a query asked for after the close began does not start
    query().run_in_background()
    assert submitted == [] and shown == []

    # a query queued before the close ends quietly: no call, no error box
    mw.col = SimpleNamespace(sched="scheduler")
    query().run_in_background()
    mw.col = None
    submitted.pop()()
    assert shown == ["started", "finished"]

    # a query that does not use the collection still runs
    op = query().without_collection()
    op._op = lambda col: "network"
    op.run_in_background()
    submitted.pop()()
    assert shown[-2:] == ["finished", "success"]


def _rollover_mw(
    monkeypatch, state: str, cutoff: int
) -> tuple[AnkiQt, list[str], list[int]]:
    """A main window at the day-rollover check: `calls` records the
    reviewer refreshes and the day_did_change calls, `timers` the delay of
    each next check in ms."""
    calls: list[str] = []
    timers: list[int] = []
    mw = AnkiQt.__new__(AnkiQt)
    mw.state = state
    mw.col = SimpleNamespace(sched=SimpleNamespace(day_cutoff=cutoff))  # type: ignore[assignment]

    def refresh_if_needed() -> None:
        calls.append(f"reviewer refresh {mw.reviewer._refresh_needed.name}")

    mw.reviewer = SimpleNamespace(  # type: ignore[assignment]
        _refresh_needed=None, refresh_if_needed=refresh_if_needed
    )
    mw.progress = SimpleNamespace(  # type: ignore[assignment]
        timer=lambda ms, func, repeat, parent: timers.append(ms)
    )
    monkeypatch.setattr(aqt.main, "int_time", lambda: 1_000)
    monkeypatch.setattr(
        aqt.main.gui_hooks, "day_did_change", lambda: calls.append("day_did_change")
    )
    mw._last_day_cutoff = cutoff
    return mw, calls, timers


# Pins spec/ui.md#ui.day-rollover
def test_the_day_rollover_fires_day_did_change_in_the_reviewer(monkeypatch) -> None:
    """The check updated the remembered cutoff while reviewing, and then
    compared the updated value to decide on the hook, so the hook never
    fired while the reviewer was open."""

    mw, calls, timers = _rollover_mw(monkeypatch, "review", cutoff=900)
    mw.col.sched.day_cutoff = 900 + 86_400

    mw._check_day_rollover()

    assert calls == ["reviewer refresh QUEUES", "day_did_change"]
    # and the next check waits for the next cutoff
    assert timers == [(900 + 86_400 - 1_000) * 1000]


# Pins spec/ui.md#ui.day-rollover
def test_the_day_rollover_fires_day_did_change_once_outside_the_reviewer(
    monkeypatch,
) -> None:
    mw, calls, timers = _rollover_mw(monkeypatch, "deckBrowser", cutoff=900)
    mw.col.sched.day_cutoff = 900 + 86_400

    mw._check_day_rollover()
    # a check that comes again on the same day (a timer that fires early)
    # is no second rollover
    mw._check_day_rollover()

    assert calls == ["day_did_change"]
    assert len(timers) == 2


# Pins spec/ui.md#ui.day-rollover
def test_no_rollover_changes_nothing(monkeypatch) -> None:
    mw, calls, timers = _rollover_mw(monkeypatch, "review", cutoff=5_000)

    mw._check_day_rollover()

    assert calls == []
    assert timers == [4_000_000]


def test_the_sync_after_an_algorithm_change_does_not_ask_for_a_full_sync(
    monkeypatch,
) -> None:
    """Pins spec/sync.md#sync.algorithm-change-syncs: the sync button's own
    sync, told not to ask for a full sync."""
    seen: list[dict[str, object]] = []
    mw = AnkiQt.__new__(AnkiQt)
    monkeypatch.setattr(aqt.main.gui_hooks, "sync_will_start", lambda: None)

    def sync_collection(_mw: object, **kwargs: object) -> None:
        seen.append(kwargs)

    monkeypatch.setattr(aqt.main, "sync_collection", sync_collection)
    mw._sync_collection_and_media(lambda: None, ask_for_full_sync=False)
    mw._sync_collection_and_media(lambda: None)

    assert seen[0]["ask_for_full_sync"] is False
    assert "ask_for_full_sync" not in seen[1]


# Pins spec/ui.md#ui.close-off-main-thread
def test_closing_the_profile_waits_for_a_running_collection_task(monkeypatch) -> None:
    """A background task already using the collection must finish before
    the close starts, rather than the close racing it and failing with
    CollectionNotOpen (spec ui.close-off-main-thread)."""
    from aqt.taskman import TaskManager

    monkeypatch.setattr(aqt.main, "dev_mode", False)
    col = _ClosingCollection()
    mw, _progress, _taskman, _done = _closing_mw(col)
    mw.weakref = lambda: mw  # type: ignore[method-assign]
    taskman = TaskManager(mw)
    mw.taskman = taskman  # type: ignore[assignment]

    started = threading.Event()
    release = threading.Event()

    def collection_task() -> None:
        started.set()
        assert release.wait(timeout=10)
        # the task reaches the end while the collection is still usable
        col.calls.append("task finished")

    taskman.run_in_background(collection_task)
    assert started.wait(timeout=10)

    mw._unloadCollection(lambda: None)

    # the running task still owns the collection: close has not begun
    assert col.calls == []
    release.set()
    deadline = time.monotonic() + 10
    while "await backup" not in col.calls and time.monotonic() < deadline:
        time.sleep(0.01)

    assert col.calls == [
        "task finished",
        "pragma main.quick_check",
        "backup",
        "close",
        "await backup",
    ]
