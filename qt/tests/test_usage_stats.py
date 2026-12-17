# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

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
