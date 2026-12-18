# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""The automatic FSRS-7 prediction pass (spec ui.stats-fsrs-predictions-ready)."""

from __future__ import annotations

import inspect
import threading
import time
from types import SimpleNamespace

import pytest

import aqt.fsrs_predictions as predictions


class _Backend:
    def __init__(
        self,
        started: threading.Event,
        release: threading.Event,
        presets: list[int] | None = None,
    ) -> None:
        self.calls = 0
        self.presets_asked = 0
        self.refreshed: list[int] = []
        # when each preset's call started and ended, so a test can see that
        # the collection was free in between
        self.spans: list[tuple[float, float]] = []
        self._presets = presets if presets is not None else [1]
        self._started = started
        self._release = release
        self.due_for_optimize: list[int] = []
        self.optimized: list[int] = []
        self.optimize_changes = True
        # every backend call of a pass, in order
        self.order: list[str] = []

    def fsrs_presets_due_for_auto_optimize(self) -> list[int]:
        return list(self.due_for_optimize)

    def auto_optimize_fsrs_preset(self, deck_config_id: int) -> bool:
        self.order.append("optimize")
        self.optimized.append(deck_config_id)
        return self.optimize_changes

    def stale_fsrs_prediction_presets(self) -> list[int]:
        """The SHAPE the generated backend really returns: the ids, not a
        response message. The fake used to wrap them in an object with a
        `deck_config_ids` field, which the real backend has never had, so
        the pass read a field that did not exist, raised on its first line
        and wrote nothing for two days."""

        self.presets_asked += 1
        return list(self._presets)

    def refresh_fsrs_review_predictions(self, deck_config_id: int) -> int:
        began = time.monotonic()
        self.calls += 1
        self.order.append("refresh")
        self.refreshed.append(deck_config_id)
        self._started.set()
        self._release.wait(5)
        self.spans.append((began, time.monotonic()))
        return 7


def _mw(backend: _Backend, today: int = 3) -> SimpleNamespace:
    collection = SimpleNamespace(
        _backend=backend, sched=SimpleNamespace(today=today), db=object()
    )
    warnings: list[object] = []
    return SimpleNamespace(
        col=collection,
        pm=SimpleNamespace(profile={}),
        taskman=SimpleNamespace(run_on_main=warnings.append),
        reported_failures=warnings,
    )


def _quiet() -> tuple[threading.Event, threading.Event]:
    started = threading.Event()
    release = threading.Event()
    release.set()
    return started, release


def _wait_for_pass() -> None:
    while predictions.is_running():
        pass


def _wait_for_pass_sleeping() -> None:
    while predictions.is_running():
        time.sleep(0.01)


@pytest.fixture(autouse=True)
def _forget_the_failure_report() -> object:
    predictions.reset_failure_report()
    yield
    predictions.reset_failure_report()


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_pass_runs_by_itself_and_only_once_a_day() -> None:
    started, release = _quiet()
    backend = _Backend(started, release)
    mw = _mw(backend)

    predictions.ensure_ready(mw)
    started.wait(5)
    _wait_for_pass()

    assert backend.calls == 1
    assert mw.pm.profile[predictions.LAST_PASS_DAY_KEY] == 3

    # the same day, on its own, it only asks whether a preset is due for
    # optimization, and with none due it writes nothing
    predictions.ensure_ready(mw)
    _wait_for_pass()
    assert backend.calls == 1

    # a parameter change does not wait for tomorrow
    predictions.ensure_ready(mw, force=True)
    _wait_for_pass()
    assert backend.calls == 2

    # and the next day it runs on its own again
    mw.col.sched.today = 4
    predictions.ensure_ready(mw)
    _wait_for_pass()
    assert backend.calls == 3


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_a_graph_can_see_that_the_pass_is_running() -> None:
    started = threading.Event()
    release = threading.Event()
    backend = _Backend(started, release)
    mw = _mw(backend)

    assert not predictions.is_running()
    predictions.ensure_ready(mw)
    started.wait(5)
    # while it writes rows the graph says so, instead of calling FSRS-7
    # absent for want of reviews
    assert predictions.is_running()
    # and a second request does not start a second pass
    predictions.ensure_ready(mw, force=True)
    assert backend.calls == 1

    release.set()
    _wait_for_pass()
    assert not predictions.is_running()


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_pass_waits_for_the_rwkv_state_cache() -> None:
    started, release = _quiet()
    backend = _Backend(started, release)
    mw = _mw(backend)
    # the RWKV state cache holds the collection while it loads: the pass
    # must not queue in front of it
    mw._rwkv_state_cache_loading = True
    predictions.RWKV_RETRY_SECS = 0.05

    predictions.ensure_ready(mw)
    time.sleep(0.15)
    assert backend.presets_asked == 0
    assert backend.calls == 0
    assert not predictions.is_running()

    # once the load is done, the waiting pass starts by itself
    mw._rwkv_state_cache_loading = False
    assert started.wait(5)
    _wait_for_pass()
    assert backend.calls == 1


def test_a_request_while_the_rwkv_state_cache_loads_reads_no_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """At start-up the main thread asks for the pass just as the RWKV state
    cache begins to load. The load holds the collection, so reading the day
    number there made the main thread wait for the load's first read (85-107
    ms at every start). The request only sets up the retry; the retry, off
    the calling thread, reads the day once the load is done."""
    started, release = _quiet()
    backend = _Backend(started, release)
    mw = _mw(backend)
    reads: list[str] = []

    class Sched:
        @property
        def today(self) -> int:
            reads.append(threading.current_thread().name)
            return 3

    mw.col.sched = Sched()
    mw._rwkv_state_cache_loading = True
    monkeypatch.setattr(predictions, "RWKV_RETRY_SECS", 0.05)

    predictions.ensure_ready(mw)
    # asked again while the retry waits: still nothing read
    predictions.ensure_ready(mw)
    assert reads == []
    # the retries that find the load still running read nothing either
    time.sleep(0.15)
    assert reads == []
    assert not predictions.is_running()

    mw._rwkv_state_cache_loading = False
    assert started.wait(5)
    _wait_for_pass()
    assert backend.calls == 1
    # the day was read for the pass, never by the thread that asked
    assert reads
    assert threading.current_thread().name not in reads
    assert mw.pm.profile[predictions.LAST_PASS_DAY_KEY] == 3


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_collection_is_free_between_presets() -> None:
    started, release = _quiet()
    backend = _Backend(started, release, presets=[11, 22, 33])
    mw = _mw(backend)

    predictions.ensure_ready(mw)
    started.wait(5)
    _wait_for_pass()

    # one call per stale preset, never one call for all of them
    assert backend.presets_asked == 1
    assert backend.refreshed == [11, 22, 33]
    # and each call ended before the next began, with a gap: the collection
    # is free in between, so the main thread can get in
    for (_, ended), (began, _) in zip(backend.spans, backend.spans[1:]):
        assert began >= ended
        assert began - ended >= predictions.MIN_REST_SECS / 2


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_pass_waits_for_a_pause_in_what_the_user_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, release = _quiet()
    backend = _Backend(started, release, presets=[11, 22])
    mw = _mw(backend)
    monkeypatch.setattr(predictions, "USER_IDLE_SECS", 0.3)
    # the user has just clicked
    mw.app = SimpleNamespace(last_input_at=time.monotonic())

    predictions.ensure_ready(mw)
    # not even the question of which presets are stale: that holds the
    # collection too
    time.sleep(0.15)
    assert backend.presets_asked == 0
    assert predictions.is_running()

    # after the pause it starts by itself
    assert started.wait(5)
    _wait_for_pass()
    assert backend.spans[0][0] - mw.app.last_input_at >= predictions.USER_IDLE_SECS
    assert backend.refreshed == [11, 22]
    assert mw.pm.profile[predictions.LAST_PASS_DAY_KEY] == 3


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_a_started_pass_never_waits_for_the_user_to_stop(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rule: once the pass has begun, no piece of it waits for a pause.

    It used to wait for USER_IDLE_SECS of quiet before every preset. A user
    who keeps working never gives it one, so the pass made no progress at
    all while he studied: measured on a 966,822-row collection, 0 of 11
    presets in five minutes of use, for a job of 25 seconds.
    """

    started = threading.Event()
    release = threading.Event()
    backend = _Backend(started, release, presets=[11, 22, 33])
    # the optimization half of the pass is under the same rule
    backend.due_for_optimize = [11, 22]
    mw = _mw(backend)
    # long enough that a pass which waited for a pause would never finish
    monkeypatch.setattr(predictions, "USER_IDLE_SECS", 30.0)
    mw.app = SimpleNamespace(last_input_at=time.monotonic() - 60.0)

    predictions.ensure_ready(mw)
    assert started.wait(5)

    # the user works throughout, so a countdown would restart forever
    stop = threading.Event()

    def working() -> None:
        while not stop.wait(0.01):
            mw.app.last_input_at = time.monotonic()

    worker = threading.Thread(target=working, daemon=True)
    worker.start()
    release.set()
    deadline = time.monotonic() + 10.0
    while predictions.is_running() and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    worker.join(1)
    still_running = predictions.is_running()
    # so that a pass which did wait does not run on into the next test
    mw.col = None
    _wait_for_pass_sleeping()

    assert not still_running
    assert backend.optimized == [11, 22]
    assert backend.refreshed == [11, 22, 33]
    assert mw.pm.profile[predictions.LAST_PASS_DAY_KEY] == 3


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_rest_between_presets_is_a_bounded_multiple_of_the_preset() -> None:
    """The rest is sized, not open-ended: a multiple of the preset just done
    while the user works, a moment while he is away, bounded either way."""

    working = SimpleNamespace(app=SimpleNamespace(last_input_at=time.monotonic()))
    away = SimpleNamespace(
        app=SimpleNamespace(
            last_input_at=time.monotonic() - predictions.USER_ACTIVE_SECS - 1.0
        )
    )
    nothing_tracked = SimpleNamespace()

    # while the user works: REST_RATIO times the preset just done
    assert predictions.rest_seconds(working, 0.5) == pytest.approx(
        0.5 * predictions.REST_RATIO
    )
    # never longer than MAX_REST_SECS, however long the preset was
    assert predictions.rest_seconds(working, 3600.0) == predictions.MAX_REST_SECS
    # and never shorter than MIN_REST_SECS, so a click waiting for the
    # collection takes it before the pass asks again
    assert predictions.rest_seconds(working, 0.0) == predictions.MIN_REST_SECS

    # while the user is away, or where nothing tracks him: a moment only
    assert predictions.rest_seconds(away, 10.0) == predictions.MIN_REST_SECS
    assert predictions.rest_seconds(nothing_tracked, 10.0) == predictions.MIN_REST_SECS


def test_the_pass_holds_the_collection_only_inside_its_backend_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """What the deck-options warm-up checks before it reads the collection
    on the main thread: a pass that only waits for a pause holds nothing."""
    started = threading.Event()
    release = threading.Event()
    backend = _Backend(started, release)
    mw = _mw(backend)
    monkeypatch.setattr(predictions, "USER_IDLE_SECS", 0.3)
    mw.app = SimpleNamespace(last_input_at=time.monotonic())

    predictions.ensure_ready(mw)
    time.sleep(0.1)
    assert predictions.is_running()
    assert not predictions.is_holding_collection()

    assert started.wait(5)
    assert predictions.is_holding_collection()
    release.set()
    _wait_for_pass()
    assert not predictions.is_holding_collection()


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_a_pass_waiting_for_a_pause_stops_when_the_collection_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """And it stops AT ONCE, not at the end of the countdown it is in.

    The wait used to sleep for the whole remaining countdown before looking
    at the collection again, so closing the profile left the pass alive for
    up to USER_IDLE_SECS.
    """

    started, release = _quiet()
    backend = _Backend(started, release)
    mw = _mw(backend)
    monkeypatch.setattr(predictions, "USER_IDLE_SECS", 30.0)
    mw.app = SimpleNamespace(last_input_at=time.monotonic())

    predictions.ensure_ready(mw)
    time.sleep(0.1)
    closed = time.monotonic()
    mw.col = None
    deadline = closed + 5.0
    while predictions.is_running() and time.monotonic() < deadline:
        time.sleep(0.01)
    assert not predictions.is_running()
    assert time.monotonic() - closed < predictions.USER_IDLE_SECS / 2

    # nothing was asked or written, no failure was reported, and the day
    # is not counted as done
    assert backend.presets_asked == 0
    assert backend.calls == 0
    assert not mw.reported_failures
    assert predictions.LAST_PASS_DAY_KEY not in mw.pm.profile


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_fake_backend_returns_what_the_real_backend_returns() -> None:
    """The fake's shape is checked against the generated backend's own.

    The pass read `.deck_config_ids` off the result for two days. Every test
    passed, because the fake had invented that field. A fake that is never
    compared with the real thing pins nothing.
    """

    from anki._backend_generated import RustBackendGenerated as RustBackend

    real = inspect.signature(RustBackend.stale_fsrs_prediction_presets)
    fake = inspect.signature(_Backend.stale_fsrs_prediction_presets)
    # a sequence of ids on both sides, never a message with a field on it
    assert "Sequence[int]" in str(real.return_annotation)
    assert "list[int]" in str(fake.return_annotation)
    assert list(real.parameters) == list(fake.parameters) == ["self"]

    real_refresh = inspect.signature(RustBackend.refresh_fsrs_review_predictions)
    fake_refresh = inspect.signature(_Backend.refresh_fsrs_review_predictions)
    assert real_refresh.return_annotation == "int"
    assert list(real_refresh.parameters) == list(fake_refresh.parameters)


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_a_pass_that_fails_says_so() -> None:
    class _BrokenBackend(_Backend):
        def stale_fsrs_prediction_presets(self) -> list[int]:
            self.presets_asked += 1
            raise RuntimeError("the backend said no")

    started, release = _quiet()
    backend = _BrokenBackend(started, release)
    mw = _mw(backend)

    predictions.ensure_ready(mw)
    _wait_for_pass()

    # it wrote nothing AND it said so: an empty series alone cannot be told
    # apart from a collection that needs no pass
    assert backend.calls == 0
    assert len(mw.reported_failures) == 1
    # the day is not recorded, so the pass tries again rather than counting
    # a failure as today's upkeep
    assert predictions.LAST_PASS_DAY_KEY not in mw.pm.profile

    # a second failure in the same session does not warn again
    mw.col.sched.today = 4
    predictions.ensure_ready(mw)
    _wait_for_pass()
    assert len(mw.reported_failures) == 1


class _ClosingBackend(_Backend):
    """Closes the collection part way through a preset, as a profile switch
    or a full sync does: the backend gives the collection back between the
    read, the fit and each batch, so the close gets in, and the call's next
    step finds no collection."""

    def __init__(self, close: object) -> None:
        started, release = _quiet()
        super().__init__(started, release, presets=[11, 22])
        self.close = close

    def refresh_fsrs_review_predictions(self, deck_config_id: int) -> int:
        from anki.errors import InvalidInput

        self.calls += 1
        self.refreshed.append(deck_config_id)
        self.close()  # type: ignore[operator]
        # what the backend raises for AnkiError::CollectionNotOpen
        raise InvalidInput("CollectionNotOpen", None, None, "")


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_a_pass_cut_short_by_a_profile_switch_stops_quietly() -> None:
    """Round 5 of the speed hunt saw the warning box twice on a profile
    switch: the close took the collection between two steps of a preset."""

    mw: SimpleNamespace

    def close() -> None:
        mw.col = None

    backend = _ClosingBackend(close)
    mw = _mw(backend)

    predictions.ensure_ready(mw)
    _wait_for_pass_sleeping()

    # no warning box, no second preset, and the day is not counted as
    # done, so the pass runs again when the profile next opens
    assert not mw.reported_failures
    assert backend.refreshed == [11]
    assert predictions.LAST_PASS_DAY_KEY not in mw.pm.profile


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_a_pass_cut_short_by_a_full_sync_stops_quietly() -> None:
    """A full sync closes the collection under the same Collection object,
    so mw.col does not change; the collection's own db says it is closed."""

    mw: SimpleNamespace

    def close() -> None:
        mw.col.db = None

    backend = _ClosingBackend(close)
    mw = _mw(backend)

    predictions.ensure_ready(mw)
    _wait_for_pass_sleeping()

    assert not mw.reported_failures
    assert predictions.LAST_PASS_DAY_KEY not in mw.pm.profile


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_next_profile_gets_its_pass_when_the_old_one_stops_late() -> None:
    """The new profile asks for its pass as it opens. When the old pass is
    still inside a backend call at that moment, that request finds a pass
    running and does nothing; the old pass then starts the new one as it
    stops, or the new profile would get no pass that session."""

    started, release = _quiet()
    new_backend = _Backend(started, release)
    new_mw = _mw(new_backend)
    mw: SimpleNamespace

    def switch() -> None:
        mw.col = new_mw.col
        # the new profile's own request, while the old pass still runs
        predictions.ensure_ready(mw)

    old_backend = _ClosingBackend(switch)
    mw = _mw(old_backend)

    predictions.ensure_ready(mw)
    assert started.wait(5)
    _wait_for_pass_sleeping()

    assert not mw.reported_failures
    assert new_backend.refreshed == [1]
    # the day recorded is the new collection's
    assert mw.pm.profile[predictions.LAST_PASS_DAY_KEY] == 3


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_a_failure_with_the_collection_still_open_still_says_so() -> None:
    """Only a closed collection makes a failure quiet."""

    backend = _ClosingBackend(lambda: None)
    mw = _mw(backend)

    predictions.ensure_ready(mw)
    _wait_for_pass_sleeping()

    assert len(mw.reported_failures) == 1


# Pins spec/deck-options.md#deck-options.fsrs-optimize-skips-bad-presets
def test_one_bad_preset_does_not_stop_the_others() -> None:
    class _OneBadPreset(_Backend):
        def auto_optimize_fsrs_preset(self, deck_config_id: int) -> bool:
            if deck_config_id == 2:
                self.order.append("optimize")
                raise RuntimeError("invalid search")
            return super().auto_optimize_fsrs_preset(deck_config_id)

        def refresh_fsrs_review_predictions(self, deck_config_id: int) -> int:
            if deck_config_id == 5:
                self.order.append("refresh")
                raise RuntimeError("invalid date")
            return super().refresh_fsrs_review_predictions(deck_config_id)

    started, release = _quiet()
    backend = _OneBadPreset(started, release, presets=[4, 5, 6])
    backend.due_for_optimize = [1, 2, 3]
    # no screen refresh, so the only call on the main thread is the warning
    backend.optimize_changes = False
    mw = _mw(backend)

    predictions.ensure_ready(mw)
    started.wait(5)
    _wait_for_pass()

    # every other preset is optimized and refreshed, after the bad one too
    assert backend.optimized == [1, 3]
    assert backend.refreshed == [4, 6]
    assert backend.order == ["optimize"] * 3 + ["refresh"] * 3
    # the failure is reported once, and the day stays open for a retry
    assert len(mw.reported_failures) == 1
    assert predictions.LAST_PASS_DAY_KEY not in mw.pm.profile


# Pins spec/deck-options.md#deck-options.fsrs-auto-optimize
def test_due_presets_are_optimized_before_the_predictions() -> None:
    started, release = _quiet()
    backend = _Backend(started, release, presets=[1, 2])
    backend.due_for_optimize = [2]
    mw = _mw(backend)

    predictions.ensure_ready(mw)
    started.wait(5)
    _wait_for_pass()

    # the predictions come after the optimization they depend on
    assert backend.optimized == [2]
    assert backend.refreshed == [1, 2]
    assert backend.order == ["optimize", "refresh", "refresh"]
    # new parameters moved the cards, so the screens are asked to show them
    # again on the main thread
    assert len(mw.reported_failures) == 1 and callable(mw.reported_failures[0])

    # nothing changed: the screens are left alone
    backend.optimize_changes = False
    mw.reported_failures.clear()
    predictions.ensure_ready(mw, force=True)
    _wait_for_pass()
    assert mw.reported_failures == []


# Pins spec/deck-options.md#deck-options.fsrs-auto-optimize: a preset that
# becomes due after today's pass (unusable FSRS-7 parameters, such as an
# outdated 35-value preview) is optimized at the next profile open, after the
# same pause, without a question and without waiting for tomorrow.
def test_a_preset_due_after_todays_pass_is_optimized_at_the_next_open(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, release = _quiet()
    backend = _Backend(started, release, presets=[1])
    mw = _mw(backend)
    predictions.ensure_ready(mw)
    started.wait(5)
    _wait_for_pass()
    assert backend.optimized == []
    assert mw.pm.profile[predictions.LAST_PASS_DAY_KEY] == 3

    # later the same day the backend reports a due preset; the pass still
    # waits for a pause before it asks
    backend.due_for_optimize = [5]
    waits: list[bool] = []

    def pause(mw_: object, col: object) -> bool:
        waits.append(True)
        return True

    monkeypatch.setattr(predictions, "_wait_for_a_pause", pause)
    predictions.ensure_ready(mw)
    _wait_for_pass()
    assert waits == [True]
    assert backend.optimized == [5]
    assert backend.order[-3:] == ["refresh", "optimize", "refresh"]


# Pins spec/deck-options.md#deck-options.fsrs-auto-optimize
def test_the_fake_auto_optimize_matches_the_real_backend() -> None:
    from anki._backend_generated import RustBackendGenerated as RustBackend

    real = inspect.signature(RustBackend.fsrs_presets_due_for_auto_optimize)
    assert "Sequence[int]" in str(real.return_annotation)
    optimize = inspect.signature(RustBackend.auto_optimize_fsrs_preset)
    fake = inspect.signature(_Backend.auto_optimize_fsrs_preset)
    assert optimize.return_annotation == "bool"
    assert list(optimize.parameters) == list(fake.parameters)


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready: a parameter change while a
# same-day pass waits for a pause (the pass of a later open that only asks
# whether a preset is due) still writes the predictions again at once; the
# waiting pass does not swallow the request.
def test_a_parameter_change_while_a_same_day_pass_waits_still_writes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    started, release = _quiet()
    backend = _Backend(started, release, presets=[1])
    mw = _mw(backend)
    predictions.ensure_ready(mw)
    started.wait(5)
    _wait_for_pass()
    assert backend.calls == 1

    # a later open the same day: the pass waits while the user works in
    # deck options
    monkeypatch.setattr(predictions, "USER_IDLE_SECS", 0.3)
    mw.app = SimpleNamespace(last_input_at=time.monotonic())
    predictions.ensure_ready(mw)
    assert predictions.is_running()
    # the deck-options save changed a preset's parameters
    predictions.ensure_ready(mw, force=True)

    deadline = time.monotonic() + 5
    while backend.calls < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    _wait_for_pass()
    assert backend.calls == 2


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_next_profile_gets_its_pass_when_the_old_one_was_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The old pass may still wait for a pause when the profile switches.
    The new profile's request then finds a pass running and does nothing;
    the old pass stops at once and starts the new one, as it does when it
    stops late inside a backend call."""
    monkeypatch.setattr(predictions, "USER_IDLE_SECS", 0.3)
    old_started, old_release = _quiet()
    old_backend = _Backend(old_started, old_release)
    mw = _mw(old_backend)
    mw.app = SimpleNamespace(last_input_at=time.monotonic())
    predictions.ensure_ready(mw)
    assert predictions.is_running()

    started, release = _quiet()
    new_backend = _Backend(started, release)
    mw.col = _mw(new_backend).col
    predictions.ensure_ready(mw)

    assert started.wait(5)
    _wait_for_pass_sleeping()
    assert old_backend.calls == 0
    assert new_backend.refreshed == [1]


# Pins spec/sync.md#sync.full-sync-stops-background-passes
def test_a_full_sync_stops_the_pass_and_asks_for_it_again() -> None:
    """A full sync keeps mw.col and puts another collection under it, so
    `mw.col is col` cannot see it. The pass stops before its next preset,
    says nothing and leaves the day open; once the sync has ended it is
    asked for again, and runs in the collection the sync brought."""
    from aqt import rwkv_scheduler

    mw: SimpleNamespace

    class _SyncedBackend(_Backend):
        def refresh_fsrs_review_predictions(self, deck_config_id: int) -> int:
            written = super().refresh_fsrs_review_predictions(deck_config_id)
            if len(self.refreshed) == 1:
                # the user downloads from AnkiWeb during the first preset
                rwkv_scheduler.begin_full_sync(mw)
            return written

    started, release = _quiet()
    backend = _SyncedBackend(started, release, presets=[11, 22])
    mw = _mw(backend)
    try:
        predictions.ensure_ready(mw)
        deadline = time.monotonic() + 5
        while predictions.is_running():
            assert time.monotonic() < deadline
            time.sleep(0.01)

        assert backend.refreshed == [11]
        assert not mw.reported_failures
        assert predictions.LAST_PASS_DAY_KEY not in mw.pm.profile

        # no pass starts while the full sync runs
        predictions.ensure_ready(mw)
        time.sleep(0.1)
        assert backend.refreshed == [11]
    finally:
        rwkv_scheduler.full_sync_reopened(mw)
        rwkv_scheduler.full_sync_finished(mw)
    deadline = time.monotonic() + 10
    while predictions.LAST_PASS_DAY_KEY not in mw.pm.profile:
        assert time.monotonic() < deadline, backend.refreshed
        time.sleep(0.01)
    # the pass after the sync did every preset (the fake says both are
    # still stale, so a request that came during the sync may add one more)
    assert backend.refreshed[:3] == [11, 11, 22]
    assert mw.pm.profile[predictions.LAST_PASS_DAY_KEY] == 3
    _wait_for_pass_sleeping()


# Pins spec/ui.md#ui.stats-fsrs-predictions-ready
def test_the_background_pass_never_clears_a_visible_progress_window() -> None:
    """The automatic pass is quiet: it must use the quiet refresh RPC, not the
    interactive compute_fsrs_review_retrievability_calibration RPC (which
    clears the visible progress window), and it must not touch mw.progress or
    any taskman progress helper."""
    started, release = _quiet()
    touched: list[str] = []

    class _InteractiveBackend(_Backend):
        def compute_fsrs_review_retrievability_calibration(
            self, *_args: object, **_kwargs: object
        ) -> None:
            touched.append("compute_fsrs_review_retrievability_calibration")
            raise AssertionError("background pass must stay on the quiet refresh RPC")

    class _NoProgress:
        def __getattr__(self, name: str) -> object:
            touched.append(f"progress.{name}")
            raise AssertionError(f"background pass touched mw.progress.{name}")

    class _NoProgressTaskman:
        def __init__(self, report: list[object]) -> None:
            self.run_on_main = report.append

        def __getattr__(self, name: str) -> object:
            touched.append(f"taskman.{name}")
            raise AssertionError(f"background pass touched mw.taskman.{name}")

    backend = _InteractiveBackend(started, release)
    mw = _mw(backend)
    mw.progress = _NoProgress()
    mw.taskman = _NoProgressTaskman(mw.reported_failures)

    predictions.ensure_ready(mw)
    started.wait(5)
    _wait_for_pass()

    assert touched == []
    assert not mw.reported_failures
    assert backend.refreshed == [1]
    assert mw.pm.profile[predictions.LAST_PASS_DAY_KEY] == 3
