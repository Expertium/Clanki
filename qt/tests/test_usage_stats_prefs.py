# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from aqt import usage_stats
from aqt.usage_stats_prefs import UsageStatsPreferences, format_snapshot


class _FakePM:
    def __init__(self, base: str) -> None:
        self.base = base
        self.enabled = False

    def usage_stats_enabled(self) -> bool:
        return self.enabled

    def set_usage_stats_enabled(self, enabled: bool) -> None:
        self.enabled = bool(enabled)


def _tab(qapp: Any, tmp_path: Any) -> tuple[UsageStatsPreferences, _FakePM]:
    pm = _FakePM(str(tmp_path))
    mw = SimpleNamespace(pm=pm)
    return UsageStatsPreferences(mw), pm  # type: ignore[arg-type]


def test_tab_starts_with_recording_off_and_toggles_preference(
    qapp: Any, tmp_path: Any
) -> None:
    tab, pm = _tab(qapp, tmp_path)

    assert not tab.enabled.isChecked()
    assert not pm.enabled

    tab.enabled.setChecked(True)
    assert pm.enabled

    tab.enabled.setChecked(False)
    assert not pm.enabled


def test_format_snapshot_lists_actions_by_frequency_and_latency_buckets(
    qapp: Any,
) -> None:
    snapshot = {
        "version": 1,
        "counts": {"deck.expand": 1, "review.grade_good": 2},
        "durations": {"review.answer": {"16-50ms": 3, "<16ms": 1}},
    }

    text = format_snapshot(snapshot)

    assert text.index("review.grade_good: 2") < text.index("deck.expand: 1")
    assert "review.answer:" in text
    assert "<16ms: 1" in text
    assert "16-50ms: 3" in text


def test_format_snapshot_empty_state(qapp: Any) -> None:
    text = format_snapshot({"version": 1, "counts": {}, "durations": {}})

    assert text


def test_reset_clears_local_store(qapp: Any, tmp_path: Any) -> None:
    pm = _FakePM(str(tmp_path))
    usage_stats.configure(pm)  # type: ignore[arg-type]
    pm.enabled = True
    usage_stats.record_event("review.show_answer")
    usage_stats.flush()
    assert (tmp_path / usage_stats.STATS_FILENAME).exists()

    usage_stats.reset()

    assert not (tmp_path / usage_stats.STATS_FILENAME).exists()
    assert usage_stats.snapshot()["counts"] == {}
    usage_stats.configure(None)
