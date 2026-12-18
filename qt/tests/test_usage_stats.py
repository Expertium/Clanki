# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from aqt import usage_stats


class FakeProfileManager:
    def __init__(self, base: Path, *, enabled: bool = False) -> None:
        self.base = str(base)
        self.enabled = enabled

    def usage_stats_enabled(self) -> bool:
        return self.enabled


@pytest.fixture(autouse=True)
def cleanup_usage_stats() -> Iterator[None]:
    yield
    usage_stats.configure(None)


def stats_path(tmp_path: Path) -> Path:
    return tmp_path / usage_stats.STATS_FILENAME


def test_duration_bucket_boundaries() -> None:
    assert usage_stats.duration_bucket(-5) == "<16ms"
    assert usage_stats.duration_bucket(0) == "<16ms"
    assert usage_stats.duration_bucket(15.9) == "<16ms"
    assert usage_stats.duration_bucket(16) == "16-50ms"
    assert usage_stats.duration_bucket(49.9) == "16-50ms"
    assert usage_stats.duration_bucket(50) == "50-100ms"
    assert usage_stats.duration_bucket(5000) == ">5s"
    assert usage_stats.duration_bucket(999999) == ">5s"


def test_disabled_recording_writes_nothing(tmp_path: Path) -> None:
    usage_stats.configure(FakeProfileManager(tmp_path, enabled=False))

    usage_stats.record_event("review.grade_good")
    usage_stats.record_duration("review.answer", 25)
    usage_stats.flush()

    assert not stats_path(tmp_path).exists()


def test_enabled_recording_aggregates_counts_and_buckets(tmp_path: Path) -> None:
    usage_stats.configure(FakeProfileManager(tmp_path, enabled=True))

    usage_stats.record_event("review.grade_good")
    usage_stats.record_event("review.grade_good")
    usage_stats.record_event("review.show_answer")
    usage_stats.record_duration("review.answer", 20)
    usage_stats.record_duration("review.answer", 30)
    usage_stats.record_duration("review.answer", 1500)
    usage_stats.flush()

    data = json.loads(stats_path(tmp_path).read_text(encoding="utf-8"))
    assert data == {
        "version": 1,
        "counts": {"review.grade_good": 2, "review.show_answer": 1},
        "durations": {"review.answer": {"16-50ms": 2, "1-2s": 1}},
    }
    assert set(data) == {"version", "counts", "durations"}


def test_stats_load_from_existing_file(tmp_path: Path) -> None:
    usage_stats.configure(FakeProfileManager(tmp_path, enabled=True))
    usage_stats.record_event("deck.expand")
    usage_stats.flush()

    usage_stats.configure(FakeProfileManager(tmp_path, enabled=True))
    snapshot = usage_stats.snapshot()
    assert snapshot["counts"] == {"deck.expand": 1}
    assert snapshot["durations"] == {}


def test_reset_deletes_file_and_memory(tmp_path: Path) -> None:
    usage_stats.configure(FakeProfileManager(tmp_path, enabled=True))
    usage_stats.record_event("deck.collapse")
    usage_stats.record_duration("deck.collapse", 120)
    usage_stats.flush()
    assert stats_path(tmp_path).exists()

    usage_stats.reset()

    assert not stats_path(tmp_path).exists()
    assert usage_stats.snapshot()["counts"] == {}
    assert usage_stats.snapshot()["durations"] == {}


def test_corrupt_file_is_ignored(tmp_path: Path) -> None:
    stats_path(tmp_path).write_text("{not valid json", encoding="utf-8")
    usage_stats.configure(FakeProfileManager(tmp_path, enabled=True))

    assert usage_stats.snapshot()["counts"] == {}
    usage_stats.record_event("browser.search")
    usage_stats.flush()

    data = json.loads(stats_path(tmp_path).read_text(encoding="utf-8"))
    assert data["counts"] == {"browser.search": 1}


def test_invalid_values_in_file_are_filtered(tmp_path: Path) -> None:
    stats_path(tmp_path).write_text(
        json.dumps(
            {
                "version": 1,
                "counts": {
                    "valid": 2,
                    "zero": 0,
                    "bool": True,
                    "bad": "3",
                    "": 1,
                    "x" * 200: 1,
                },
                "durations": {
                    "valid": {"<16ms": 3, "not-a-bucket": 4, "bad": -1},
                    "empty": {},
                    "bad-name": {"<16ms": True},
                },
            }
        ),
        encoding="utf-8",
    )
    usage_stats.configure(FakeProfileManager(tmp_path, enabled=True))

    snapshot = usage_stats.snapshot()
    assert snapshot["counts"] == {"valid": 2}
    assert snapshot["durations"] == {"valid": {"<16ms": 3}}


def test_reset_overwrites_file_when_delete_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "usage_stats.json"
    store = usage_stats.UsageStatsStore(path, flush_delay=0)
    store.record_event("review.grade_good")
    store.flush()

    def fail_unlink(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError("locked")

    monkeypatch.setattr(Path, "unlink", fail_unlink)
    assert store.reset() is True
    assert json.loads(path.read_text(encoding="utf-8")) == {
        "version": 1,
        "counts": {},
        "durations": {},
    }
    assert store.snapshot()["counts"] == {}


def test_startup_timing_records_phases_once(tmp_path: Path) -> None:
    usage_stats.configure(FakeProfileManager(tmp_path, enabled=True))
    usage_stats.begin_startup()
    usage_stats.mark_startup("imports")
    usage_stats.mark_startup("webviews")
    usage_stats.finish_startup("deck_list_visible")
    usage_stats.finish_startup("ignored")

    snapshot = usage_stats.snapshot()
    assert snapshot["counts"] == {"app.start": 1}
    assert sum(snapshot["durations"]["startup.total"].values()) == 1
    for phase in ("imports", "webviews", "deck_list_visible"):
        assert f"startup.{phase}" in snapshot["durations"]


@pytest.fixture
def usage_spy(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    events: list[str] = []
    durations: list[tuple[str, float]] = []
    elapsed: list[tuple[str, float]] = []
    monkeypatch.setattr(usage_stats, "record_event", events.append)
    monkeypatch.setattr(
        usage_stats,
        "record_duration",
        lambda name, ms: durations.append((name, ms)),
    )
    monkeypatch.setattr(
        usage_stats,
        "record_elapsed",
        lambda action, started: elapsed.append((action, started)),
    )
    return SimpleNamespace(events=events, durations=durations, elapsed=elapsed)


def _fake_reviewer(type_correct: str | None) -> Any:
    from aqt.reviewer import Reviewer

    reviewer = Reviewer.__new__(Reviewer)
    reviewer.state = "question"
    reviewer.card = SimpleNamespace(id=123)
    reviewer._question_rendered = True
    reviewer._question_update_id = 1
    reviewer.typeCorrect = type_correct
    reviewer.web = SimpleNamespace(evalWithCallback=lambda script, callback: None)
    return reviewer


def test_typed_answer_recorded_for_click_and_enter(usage_spy: SimpleNamespace) -> None:
    reviewer = _fake_reviewer("answer")
    reviewer._linkHandler("ans")
    assert usage_spy.events == ["review.type_answer"]

    reviewer.onEnterKey()
    assert usage_spy.events == ["review.type_answer", "review.type_answer"]


def test_untyped_show_answer_does_not_record_type_answer(
    usage_spy: SimpleNamespace,
) -> None:
    reviewer = _fake_reviewer(None)
    reviewer._linkHandler("ans")
    reviewer.onEnterKey()
    assert usage_spy.events == []


def test_cancelled_close_does_not_record_app_close(
    usage_spy: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from aqt.main import AnkiQt

    class FakeProgress:
        def __init__(self) -> None:
            self.started = False
            self.finished = False

        def start(self, **kwargs: object) -> None:
            self.started = True

        def want_cancel(self) -> bool:
            return True

        def finish(self) -> None:
            self.finished = True

    # Make the deferred close look slow enough to show its waiting window.
    clock = iter([100.0, 102.0])
    monkeypatch.setattr("aqt.main.time.monotonic", lambda: next(clock))

    progress = FakeProgress()
    fake = SimpleNamespace(
        _background_op_count=1,
        _close_wait_started=0.0,
        _close_wait_window_shown=False,
        _unload_profile_and_exit_pending=False,
        CLOSE_WAIT_GRACE_SECS=AnkiQt.CLOSE_WAIT_GRACE_SECS,
        progress=progress,
    )
    fake._unloadProfileAndExitWhenIdleOnce = lambda: (
        AnkiQt._unloadProfileAndExitWhenIdleOnce(fake)
    )
    fake._show_close_wait_window_if_slow = lambda: (
        AnkiQt._show_close_wait_window_if_slow(fake)
    )
    fake._finish_close_wait_window = lambda: AnkiQt._finish_close_wait_window(fake)
    fake._abandon_close_and_stay_open = lambda: AnkiQt._abandon_close_and_stay_open(
        fake
    )

    AnkiQt._unloadProfileAndExitWhenIdle(fake)

    assert progress.started
    assert progress.finished
    assert fake._unload_profile_and_exit_pending is False
    assert "app.close" not in usage_spy.events


def test_non_search_model_refresh_does_not_record_browser_search(
    usage_spy: SimpleNamespace,
) -> None:
    from aqt.browser.table.model import DataModel

    class FakeState:
        sort_column = "noteCrt"
        sort_backwards = False

        def toggle_state(self) -> FakeState:
            return self

        def find_items(self, search: str, order: object, reverse: bool) -> list[int]:
            return [1, 2]

        def is_notes_mode(self) -> bool:
            return False

    model = SimpleNamespace(
        _state=FakeState(),
        columns={"noteCrt": object()},
        begin_reset=lambda: None,
        end_reset=lambda: None,
    )
    model._search_inner = lambda context, **kwargs: DataModel._search_inner(
        model, context, **kwargs
    )
    context = SimpleNamespace(search="", order=True, reverse=False, ids=None)

    DataModel.toggle_state(model, context)
    assert usage_spy.events == []
    assert usage_spy.durations == []

    DataModel.search(model, context)
    assert usage_spy.events == ["browser.search"]
    assert [name for name, _ in usage_spy.durations] == ["browser.search"]


def test_failed_and_successful_undo_recording(
    usage_spy: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    import aqt.rwkv_scheduler
    from aqt.operations import collection as collection_ops

    captured: list[Any] = []

    class FakeOp:
        def __init__(self, parent: object, op: Any) -> None:
            captured.append(op)

        def success(self, callback: object) -> FakeOp:
            return self

        def failure(self, callback: object) -> FakeOp:
            return self

        def run_in_background(self) -> None:
            pass

    monkeypatch.setattr(collection_ops, "CollectionOp", FakeOp)
    monkeypatch.setattr(aqt.rwkv_scheduler, "record_collection_undo", lambda out: [])
    collection_ops.undo(parent=SimpleNamespace())
    perform_undo = captured[0]

    class BrokenCol:
        def undo(self) -> None:
            raise RuntimeError("nothing to undo")

    with pytest.raises(RuntimeError):
        perform_undo(BrokenCol())
    assert usage_spy.events == []

    out = object()

    class GoodCol:
        def undo(self) -> object:
            return out

    assert perform_undo(GoodCol()) is out
    assert usage_spy.events == ["undo"]


def test_rapid_deck_toggles_pair_their_own_timing(
    usage_spy: SimpleNamespace,
) -> None:
    from aqt.deckbrowser import DeckBrowser

    browser = SimpleNamespace(_usage_deck_toggle=None)
    first = (10.0, "deck.collapse")
    second = (10.05, "deck.expand")

    # A second toggle happens before the first redraw callback finishes.
    browser._usage_deck_toggle = second
    DeckBrowser._finish_deck_toggle_timing(browser, first)
    assert usage_spy.elapsed == [("deck.collapse", 10.0)]
    assert browser._usage_deck_toggle is second

    DeckBrowser._finish_deck_toggle_timing(browser, second)
    assert usage_spy.elapsed == [
        ("deck.collapse", 10.0),
        ("deck.expand", 10.05),
    ]
    assert browser._usage_deck_toggle is None

    DeckBrowser._finish_deck_toggle_timing(browser)
    assert len(usage_spy.elapsed) == 2
