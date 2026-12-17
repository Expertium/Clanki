# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Local-only usage counters and latency buckets.

The store never sends data anywhere. It records fixed action names and coarse
latency ranges in a JSON file in the local base folder, outside the collection
database and outside sync. Recording is disabled unless the user turns it on.
See spec/ui.md: ui.usage-stats.
"""

from __future__ import annotations

import atexit
import json
import logging
import os
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

ENABLED_META_KEY = "usage_stats_enabled"
STATS_FILENAME = "usage_stats.json"
STATS_VERSION = 1
MAX_NAME_LENGTH = 128

BUCKET_LIMITS_MS = (16.0, 50.0, 100.0, 250.0, 500.0, 1000.0, 2000.0, 5000.0)
BUCKET_LABELS = (
    "<16ms",
    "16-50ms",
    "50-100ms",
    "100-250ms",
    "250-500ms",
    "500-1000ms",
    "1-2s",
    "2-5s",
    ">5s",
)


def duration_bucket(elapsed_ms: float) -> str:
    """Map a duration in milliseconds to one of the fixed bucket labels."""
    elapsed_ms = max(elapsed_ms, 0)
    for limit, label in zip(BUCKET_LIMITS_MS, BUCKET_LABELS):
        if elapsed_ms < limit:
            return label
    return BUCKET_LABELS[-1]


def _valid_name(name: Any) -> bool:
    return isinstance(name, str) and 0 < len(name) <= MAX_NAME_LENGTH


def _valid_count(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


class UsageStatsStore:
    """Aggregate counters and latency buckets stored in one local JSON file."""

    def __init__(self, path: Path, *, flush_delay: float = 2.0) -> None:
        self.path = Path(path)
        self._flush_delay = flush_delay
        self._state_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._counts: dict[str, int] = {}
        self._durations: dict[str, dict[str, int]] = {}
        self._loaded = False
        self._dirty = False
        self._flush_timer: threading.Timer | None = None

    def _load_locked(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(raw, dict) or raw.get("version") != STATS_VERSION:
            return
        counts = raw.get("counts")
        if isinstance(counts, dict):
            for name, count in counts.items():
                if _valid_name(name) and _valid_count(count):
                    self._counts[name] = count
        durations = raw.get("durations")
        if isinstance(durations, dict):
            for name, buckets in durations.items():
                if not _valid_name(name) or not isinstance(buckets, dict):
                    continue
                valid_buckets = {
                    label: count
                    for label, count in buckets.items()
                    if label in BUCKET_LABELS and _valid_count(count)
                }
                if valid_buckets:
                    self._durations[name] = valid_buckets

    def record_event(self, name: str, count: int = 1) -> None:
        if not _valid_name(name) or not _valid_count(count):
            return
        with self._state_lock:
            self._load_locked()
            self._counts[name] = self._counts.get(name, 0) + count
            self._dirty = True
        self._schedule_flush()

    def record_duration(self, name: str, elapsed_ms: float) -> None:
        if not _valid_name(name):
            return
        label = duration_bucket(elapsed_ms)
        with self._state_lock:
            self._load_locked()
            buckets = self._durations.setdefault(name, {})
            buckets[label] = buckets.get(label, 0) + 1
            self._dirty = True
        self._schedule_flush()

    def snapshot(self) -> dict[str, Any]:
        with self._state_lock:
            self._load_locked()
            return {
                "version": STATS_VERSION,
                "counts": dict(self._counts),
                "durations": {
                    name: dict(buckets) for name, buckets in self._durations.items()
                },
            }

    def reset(self) -> bool:
        with self._state_lock:
            timer = self._flush_timer
            self._flush_timer = None
            self._counts.clear()
            self._durations.clear()
            self._loaded = True
            self._dirty = False
        if timer is not None:
            timer.cancel()
        with self._write_lock:
            try:
                self.path.unlink(missing_ok=True)
                return True
            except OSError:
                try:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    empty = json.dumps(self._empty_payload(), indent=2, sort_keys=True)
                    self.path.write_text(empty + "\n", encoding="utf-8")
                    return True
                except OSError:
                    logger.debug(
                        "could not delete or clear usage stats file", exc_info=True
                    )
                    return False

    @staticmethod
    def _empty_payload() -> dict[str, Any]:
        return {"version": STATS_VERSION, "counts": {}, "durations": {}}

    def flush(self) -> None:
        with self._write_lock:
            with self._state_lock:
                if not self._dirty:
                    return
                payload = {
                    "version": STATS_VERSION,
                    "counts": dict(self._counts),
                    "durations": {
                        name: dict(buckets) for name, buckets in self._durations.items()
                    },
                }
                self._dirty = False
            try:
                self.path.parent.mkdir(parents=True, exist_ok=True)
                data = json.dumps(payload, indent=2, sort_keys=True) + "\n"
                fd, temp_name = tempfile.mkstemp(
                    dir=str(self.path.parent),
                    prefix=f".{self.path.name}.",
                    suffix=".tmp",
                )
                try:
                    with os.fdopen(fd, "w", encoding="utf-8") as handle:
                        handle.write(data)
                    os.replace(temp_name, self.path)
                finally:
                    try:
                        os.unlink(temp_name)
                    except OSError:
                        pass
            except OSError:
                logger.debug("could not write usage stats file", exc_info=True)
                with self._state_lock:
                    self._dirty = True

    def _schedule_flush(self) -> None:
        if self._flush_delay <= 0:
            self.flush()
            return
        with self._state_lock:
            if self._flush_timer is not None:
                return
            timer = threading.Timer(self._flush_delay, self._on_flush_timer)
            timer.daemon = True
            self._flush_timer = timer
            timer.start()

    def _on_flush_timer(self) -> None:
        with self._state_lock:
            self._flush_timer = None
        self.flush()


_pm: Any = None
_store: UsageStatsStore | None = None
_atexit_registered = False


def configure(pm: Any | None) -> None:
    """Point recording at the current profile manager, or clear it."""
    global _pm, _store, _atexit_registered
    if _store is not None:
        _store.flush()
    if pm is None:
        _pm = None
        _store = None
        return
    _pm = pm
    _store = UsageStatsStore(Path(pm.base) / STATS_FILENAME)
    if not _atexit_registered:
        atexit.register(flush)
        _atexit_registered = True


def is_enabled() -> bool:
    pm = _pm
    if pm is None:
        return False
    try:
        return bool(pm.usage_stats_enabled())
    except Exception:
        return False


def _store_if_enabled() -> UsageStatsStore | None:
    if not is_enabled():
        return None
    return _store


def record_event(name: str) -> None:
    _record_event_if_enabled(name)


def record_duration(name: str, elapsed_ms: float) -> None:
    logger.debug("usage timing: %s elapsed_ms=%.1f", name, elapsed_ms)
    _record_duration_if_enabled(name, elapsed_ms)


def record_elapsed(name: str, started_at: float) -> None:
    record_duration(name, (time.monotonic() - started_at) * 1000.0)


def snapshot() -> dict[str, Any]:
    store = _store
    if store is None:
        return {"version": STATS_VERSION, "counts": {}, "durations": {}}
    try:
        return store.snapshot()
    except Exception:
        logger.debug("failed to read usage stats", exc_info=True)
        return {"version": STATS_VERSION, "counts": {}, "durations": {}}


def reset() -> bool:
    store = _store
    if store is None:
        return True
    try:
        return store.reset()
    except Exception:
        logger.debug("failed to reset usage stats", exc_info=True)
        return False


def flush() -> None:
    store = _store
    if store is None:
        return
    try:
        store.flush()
    except Exception:
        logger.debug("failed to flush usage stats", exc_info=True)


_startup_started_at: float | None = None
_startup_marks: list[tuple[str, float]] = []
_startup_finished = True


def finish_transition_timings(window: Any) -> None:
    review_started = getattr(window, "_usage_review_exit_started_at", None)
    if review_started is not None:
        window._usage_review_exit_started_at = None
        record_elapsed("review.exit_to_main", review_started)
    deck_started = getattr(window, "_usage_deck_open_started_at", None)
    if deck_started is not None:
        window._usage_deck_open_started_at = None
        record_elapsed("deck.open_to_overview", deck_started)


def begin_startup(started_at: float | None = None) -> None:
    global _startup_started_at, _startup_finished
    _startup_started_at = time.monotonic() if started_at is None else started_at
    _startup_marks.clear()
    _startup_finished = False


def startup_pending() -> bool:
    return _startup_started_at is not None and not _startup_finished


def mark_startup(phase: str) -> None:
    if not startup_pending():
        return
    _startup_marks.append((phase, time.monotonic()))


def finish_startup(final_phase: str = "deck_list_visible") -> None:
    global _startup_finished
    if not startup_pending():
        return
    assert _startup_started_at is not None
    started_at = _startup_started_at
    _startup_finished = True
    now = time.monotonic()
    marks = [*_startup_marks, (final_phase, now)]
    previous = started_at
    for phase, at in marks:
        elapsed_ms = max(0.0, (at - previous) * 1000.0)
        logger.debug("startup phase %s: %.1f ms", phase, elapsed_ms)
        _record_duration_if_enabled(f"startup.{phase}", elapsed_ms)
        previous = at
    total_ms = max(0.0, (now - started_at) * 1000.0)
    logger.debug("startup total: %.1f ms", total_ms)
    _record_event_if_enabled("app.start")
    _record_duration_if_enabled("startup.total", total_ms)


def _record_event_if_enabled(name: str) -> None:
    store = _store_if_enabled()
    if store is None:
        return
    try:
        store.record_event(name)
    except Exception:
        logger.debug("failed to record usage event", exc_info=True)


def _record_duration_if_enabled(name: str, elapsed_ms: float) -> None:
    store = _store_if_enabled()
    if store is None:
        return
    try:
        store.record_duration(name, elapsed_ms)
    except Exception:
        logger.debug("failed to record usage duration", exc_info=True)
