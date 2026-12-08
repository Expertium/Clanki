# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import sqlite3
import struct
import threading
import time
from array import array
from collections.abc import Callable, Iterator, Mapping, Sequence
from collections.abc import Set as AbstractSet
from concurrent.futures import Future
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest

from anki import cards_pb2, collection_pb2, deck_config_pb2, scheduler_pb2
from anki.decks import DeckId, FilteredDeckConfig
from anki.scheduler.v3 import SchedulingState, SchedulingStates
from aqt import rwkv_scheduler
from aqt.rwkv_scheduler import (
    RwkvBackendCacheSnapshot,
    RwkvCurveSources,
    RwkvIntervalOverride,
    RwkvRecallPoint,
    RwkvReviewCandidate,
    RwkvReviewerPrediction,
    RwkvReviewerStateSnapshot,
    RwkvReviewIdentity,
    RwkvReviewInput,
    RwkvReviewPrediction,
    RwkvReviewPredictionRequest,
    RwkvReviewState,
    RwkvReviewTransition,
    RwkvStatefulReviewerBackend,
    RwkvWarmUpProgress,
    apply_review_interval_overrides,
    configure_reviewer_backend_from_environment,
    current_reviewer_diagnostics,
    current_reviewer_retrievability,
    interval_from_recall_curve,
    prepare_filtered_deck_retrievability_scores,
    prepare_reviewer_queue_order,
    prepare_stats_retrievability_scores,
    prewarm_reviewer_queue_score_cache,
    record_collection_redo,
    record_collection_undo,
    record_reviewer_answer,
    rwkv_card_info_after_review_rows,
    rwkv_card_info_rows,
    rwkv_curve_scheduling_states,
    rwkv_review_enabled,
    rwkv_review_identity,
    rwkv_review_input,
    set_reviewer_backend,
    unrounded_interval_from_recall_curve,
    update_reviewer_scheduling_states,
)
from aqt.rwkv_srs_benchmark import (
    _rust_warmup_chunk_size,
    _workload_snapshot_for_review_inputs,
)


@pytest.fixture(autouse=True)
def reset_rwkv_reviewer_backend() -> Iterator[None]:
    previous = set_reviewer_backend(None)
    previous_backend_assignment_generation = (
        rwkv_scheduler._reviewer_backend_assignment_generation
    )
    previous_warmup_states = dict(rwkv_scheduler._reviewer_backend_warmup_states)
    previous_warmup_generations = dict(
        rwkv_scheduler._reviewer_backend_warmup_generations
    )
    previous_pending_generations = dict(
        rwkv_scheduler._reviewer_backend_warmup_pending_generations
    )
    previous_cold_fallback_generations = dict(
        rwkv_scheduler._reviewer_backend_cold_fallback_generations
    )
    previous_preset_cache = dict(rwkv_scheduler._resolved_preset_id_cache)
    previous_queue_score_maps = dict(rwkv_scheduler._rwkv_review_queue_score_maps)
    previous_queue_target_maps = dict(rwkv_scheduler._rwkv_review_queue_target_maps)
    previous_queue_score_generations = dict(
        rwkv_scheduler._rwkv_review_queue_score_generations
    )
    previous_queue_score_config_keys = dict(
        rwkv_scheduler._rwkv_review_queue_score_config_keys
    )
    previous_queue_collection_key = rwkv_scheduler._rwkv_review_queue_collection_key
    previous_review_input_generation = rwkv_scheduler._rwkv_review_input_generation
    previous_study_queue_generation = rwkv_scheduler._rwkv_study_queue_generation
    previous_input_batch_cache = (
        rwkv_scheduler._rwkv_review_input_batch_module_cache.copy()
    )
    previous_stats_prepare = dict(rwkv_scheduler._rwkv_stats_prepare_in_flight)
    previous_score_prewarm = set(rwkv_scheduler._rwkv_score_prewarm_in_flight)
    previous_startup_build_started = rwkv_scheduler._rwkv_startup_build_started
    previous_model_cache_signature = rwkv_scheduler._rwkv_model_cache_signature
    previous_model_cache_value = rwkv_scheduler._rwkv_model_cache_value
    rwkv_scheduler._reviewer_backend_warmup_states.clear()
    rwkv_scheduler._reviewer_backend_resident_ignored_review_ids.clear()
    rwkv_scheduler._reviewer_backend_resident_replay_days.clear()
    rwkv_scheduler._reviewer_backend_assignment_generation = 0
    rwkv_scheduler._reviewer_backend_warmup_generations.clear()
    rwkv_scheduler._reviewer_backend_warmup_pending_generations.clear()
    rwkv_scheduler._reviewer_backend_cold_fallback_generations.clear()
    rwkv_scheduler._resolved_preset_id_cache.clear()
    rwkv_scheduler._rwkv_review_queue_score_maps.clear()
    rwkv_scheduler._rwkv_review_queue_target_maps.clear()
    rwkv_scheduler._rwkv_review_queue_score_generations.clear()
    rwkv_scheduler._rwkv_review_queue_score_config_keys.clear()
    rwkv_scheduler._rwkv_review_queue_collection_key = None
    rwkv_scheduler._rwkv_review_input_generation = 0
    rwkv_scheduler._rwkv_study_queue_generation = 0
    rwkv_scheduler._rwkv_review_input_batch_module_cache.clear()
    rwkv_scheduler._rwkv_stats_prepare_in_flight.clear()
    rwkv_scheduler._rwkv_score_prewarm_in_flight.clear()
    rwkv_scheduler._rwkv_startup_build_started = False
    rwkv_scheduler._rwkv_model_cache_signature = None
    rwkv_scheduler._rwkv_model_cache_value = None
    rwkv_scheduler._reset_rwkv_exact_rebuild()
    try:
        yield
    finally:
        rwkv_scheduler._reset_rwkv_exact_rebuild()
        rwkv_scheduler._rwkv_model_cache_signature = previous_model_cache_signature
        rwkv_scheduler._rwkv_model_cache_value = previous_model_cache_value
        set_reviewer_backend(previous)
        rwkv_scheduler._reviewer_backend_assignment_generation = (
            previous_backend_assignment_generation
        )
        rwkv_scheduler._reviewer_backend_warmup_states.clear()
        rwkv_scheduler._reviewer_backend_warmup_states.update(previous_warmup_states)
        rwkv_scheduler._reviewer_backend_resident_ignored_review_ids.clear()
        rwkv_scheduler._reviewer_backend_resident_replay_days.clear()
        rwkv_scheduler._reviewer_backend_warmup_generations.clear()
        rwkv_scheduler._reviewer_backend_warmup_generations.update(
            previous_warmup_generations
        )
        rwkv_scheduler._reviewer_backend_warmup_pending_generations.clear()
        rwkv_scheduler._reviewer_backend_warmup_pending_generations.update(
            previous_pending_generations
        )
        rwkv_scheduler._reviewer_backend_cold_fallback_generations.clear()
        rwkv_scheduler._reviewer_backend_cold_fallback_generations.update(
            previous_cold_fallback_generations
        )
        rwkv_scheduler._resolved_preset_id_cache.clear()
        rwkv_scheduler._resolved_preset_id_cache.update(previous_preset_cache)
        rwkv_scheduler._rwkv_review_queue_score_maps.clear()
        rwkv_scheduler._rwkv_review_queue_score_maps.update(previous_queue_score_maps)
        rwkv_scheduler._rwkv_review_queue_target_maps.clear()
        rwkv_scheduler._rwkv_review_queue_target_maps.update(previous_queue_target_maps)
        rwkv_scheduler._rwkv_review_queue_score_generations.clear()
        rwkv_scheduler._rwkv_review_queue_score_generations.update(
            previous_queue_score_generations
        )
        rwkv_scheduler._rwkv_review_queue_score_config_keys.clear()
        rwkv_scheduler._rwkv_review_queue_score_config_keys.update(
            previous_queue_score_config_keys
        )
        rwkv_scheduler._rwkv_review_queue_collection_key = previous_queue_collection_key
        rwkv_scheduler._rwkv_review_input_generation = previous_review_input_generation
        rwkv_scheduler._rwkv_study_queue_generation = previous_study_queue_generation
        rwkv_scheduler._rwkv_review_input_batch_module_cache.clear()
        rwkv_scheduler._rwkv_review_input_batch_module_cache.update(
            previous_input_batch_cache
        )
        rwkv_scheduler._rwkv_stats_prepare_in_flight.clear()
        rwkv_scheduler._rwkv_stats_prepare_in_flight.update(previous_stats_prepare)
        rwkv_scheduler._rwkv_score_prewarm_in_flight.clear()
        rwkv_scheduler._rwkv_score_prewarm_in_flight.update(previous_score_prewarm)
        rwkv_scheduler._rwkv_startup_build_started = previous_startup_build_started


_REAL_RUN_EXACT_REBUILDS = rwkv_scheduler._run_exact_rwkv_rebuilds


@pytest.fixture(autouse=True)
def no_exact_rebuild_thread(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """The exact rebuild runs on a thread of its own; a test that asks for it
    records the request instead, and a test of the rebuild calls it.

    The request returns once the recording thread has recorded it: the
    thread may not have run yet when Thread.start() returns, and a check
    made then failed on a busy machine."""
    started: list[object] = []
    monkeypatch.setattr(rwkv_scheduler, "_run_exact_rwkv_rebuilds", started.append)
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_exact_rebuild_thread", None)
    request = rwkv_scheduler.request_exact_rwkv_rebuild

    def request_and_wait(
        mw: object, *, forced: bool = False, history_moved: bool = True
    ) -> None:
        request(mw, forced=forced, history_moved=history_moved)
        thread = rwkv_scheduler._rwkv_exact_rebuild_thread
        if (
            rwkv_scheduler._run_exact_rwkv_rebuilds == started.append
            and thread is not None
            and thread is not threading.current_thread()
        ):
            thread.join(timeout=5)

    monkeypatch.setattr(rwkv_scheduler, "request_exact_rwkv_rebuild", request_and_wait)
    return started


def test_rwkv_queue_refresh_due_uses_nested_refresh_interval() -> None:
    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "reviewOrder": 7,
                "other": {
                    "jschoreels.rwkv": {
                        "rwkv_review_enabled": False,
                        "rwkv_review_instant_order_enabled": True,
                        "rwkv_review_refresh_interval": 3,
                    }
                },
            }

    reviewer = SimpleNamespace(
        mw=SimpleNamespace(col=SimpleNamespace(decks=Decks())),
        card=SimpleNamespace(id=1, did=100),
        _answeredIds=[1, 2],
    )

    assert not rwkv_scheduler.reviewer_queue_order_refresh_due(reviewer)

    reviewer._answeredIds.append(3)

    assert rwkv_scheduler.reviewer_queue_order_refresh_due(reviewer)


# Pins spec/deck-options.md#deck-options.rwkv-fixed-settings
def test_rwkv_first_review_elapsed_from_card_creation_is_always_on() -> None:
    for config in (
        {},
        {"rwkvReviewFirstReviewElapsedFromCardCreation": False},
        {
            "other": {
                "jschoreels.rwkv": {
                    "rwkv_review_first_review_elapsed_from_card_creation": False,
                }
            }
        },
    ):
        assert rwkv_scheduler._rwkv_review_first_review_elapsed_from_card_creation(
            config
        )


def test_rwkv_min_intervening_reviews_defaults_to_five_and_allows_zero() -> None:
    assert rwkv_scheduler._rwkv_review_min_intervening_reviews({}) == 5
    assert (
        rwkv_scheduler._rwkv_review_min_intervening_reviews(
            {"rwkvReviewMinInterveningReviews": 0}
        )
        == 0
    )


def test_rwkv_review_batch_size_accepts_8192_and_rejects_larger_values() -> None:
    assert rwkv_scheduler._rwkv_review_batch_size({"rwkvReviewBatchSize": 8192}) == 8192
    assert rwkv_scheduler._rwkv_review_batch_size({"rwkvReviewBatchSize": 8193}) == 512


def test_rwkv_queue_caches_are_scoped_to_collection() -> None:
    first = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    second = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())

    first_input_key = rwkv_scheduler._rwkv_review_input_batch_cache_key(
        reviewer=first,
        deck_id=100,
        batch_size_override=512,
        include_new_cards=False,
    )
    second_input_key = rwkv_scheduler._rwkv_review_input_batch_cache_key(
        reviewer=second,
        deck_id=100,
        batch_size_override=512,
        include_new_cards=False,
    )

    assert first_input_key is not None
    assert second_input_key is not None
    assert first_input_key != second_input_key

    rwkv_scheduler._set_rwkv_review_queue_scores(first, 100, [(1, 0.25)])
    assert rwkv_scheduler._rwkv_review_queue_score_map_for_deck(first, 100) == {
        1: pytest.approx(0.25)
    }
    assert rwkv_scheduler._rwkv_review_queue_score_map_for_deck(second, 100) is None


def test_study_queue_change_invalidates_cached_and_async_rwkv_work() -> None:
    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.deck_count_clears = 0

        def clear_rwkv_deck_count_scores(self) -> None:
            self.deck_count_clears += 1

    rpc = Rpc()
    reviewer = _rwkv_reviewer(
        rpc=rpc,
        rwkv_review_instant_order_enabled=True,
    )
    reviewer.mw.reviewer = SimpleNamespace()
    reviewer.mw.col.decks.get_current_id = lambda: 100
    reviewer.mw.col.decks.deck_and_child_ids = lambda deck_id: [deck_id]
    reviewer.mw.col.db = SimpleNamespace()
    resident_backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(resident_backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )
    context = rwkv_scheduler._rwkv_review_queue_context(reviewer, 100)
    cache_key = rwkv_scheduler._rwkv_review_input_batch_cache_key(
        reviewer=reviewer,
        deck_id=100,
        batch_size_override=512,
        include_new_cards=False,
    )
    assert context is not None
    assert cache_key is not None

    input_build = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={},
        loaded_rows=0,
        parsed_cards=0,
        cards_with_state=0,
        disabled_config_cards=0,
        eligible_cards=0,
        deck_configs=0,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    result = rwkv_scheduler.RwkvReviewQueueOrderAsyncResult(
        context=context,
        deck_id=100,
        reason="review queue",
        state_generation=0,
        scores=((1, 0.25),),
        input_build=input_build,
        cache_hits=0,
        runtime_requests=1,
        warmup_elapsed_ms=0.0,
        build_elapsed_ms=0.0,
        score_elapsed_ms=0.0,
    )
    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.25}
    rwkv_scheduler._rwkv_review_queue_target_maps[100] = {1: 0.90}
    rwkv_scheduler._rwkv_review_input_batch_module_cache[cache_key] = input_build
    rwkv_scheduler._rwkv_score_prewarm_in_flight.add((1, 2, 3, 4, (100,)))

    rwkv_scheduler.study_queues_did_change(
        reviewer.mw,
        initiator=object(),
        changes=collection_pb2.OpChanges(config=True, study_queues=True),
    )

    assert rwkv_scheduler._rwkv_study_queue_generation == 1
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {}
    assert rwkv_scheduler._rwkv_review_queue_target_maps == {}
    assert rwkv_scheduler._rwkv_review_input_batch_module_cache == {}
    assert rwkv_scheduler._rwkv_score_prewarm_in_flight == set()
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1
    assert rpc.calls[-1] == {"deck_id": 100, "scores": []}
    assert rpc.deck_count_clears == 1
    assert not rwkv_scheduler.install_reviewer_queue_order_async_result(
        reviewer,
        result,
    )


def test_current_deck_change_preserves_resident_rwkv_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.deck_count_clears = 0

        def clear_rwkv_deck_count_scores(self) -> None:
            self.deck_count_clears += 1

    rpc = Rpc()
    reviewer = _rwkv_reviewer(
        rpc=rpc,
        rwkv_review_instant_order_enabled=True,
    )
    reviewer.mw.reviewer = SimpleNamespace()
    reviewer.mw.deckBrowser = deck_browser = object()
    reviewer.mw.col.decks.get_current_id = lambda: 100
    reviewer.mw.col.db = SimpleNamespace()
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.25}
    refreshed_markers: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_rwkv_state_cache_collection_mod",
        lambda _reviewer, identity: refreshed_markers.append(identity),
    )

    changes = collection_pb2.OpChanges(config=True, study_queues=True)
    rwkv_scheduler.study_queues_did_change(
        reviewer.mw,
        initiator=deck_browser,
        changes=changes,
    )

    assert rwkv_scheduler._rwkv_study_queue_generation == 1
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] == (
        resident_identity
    )
    assert rwkv_scheduler._reviewer_backend_warmup_generations.get(warmup_key, 0) == 0
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {}
    assert rpc.calls[-1] == {"deck_id": 100, "scores": []}
    assert rpc.deck_count_clears == 1
    assert refreshed_markers == [resident_identity]


def test_study_queue_change_invalidates_resolved_preset_ids() -> None:
    class Rpc(_RwkvQueueScoreRpc):
        preset_id = "1000"

        def get_fsrs_preset_ids_for_cards(self, cids: list[int]) -> SimpleNamespace:
            self.preset_id_calls.append(list(cids))
            return SimpleNamespace(
                items=[
                    SimpleNamespace(card_id=card_id, preset_id=self.preset_id)
                    for card_id in cids
                ]
            )

    rpc = Rpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)
    reviewer.mw.reviewer = SimpleNamespace()

    assert rwkv_scheduler._resolved_fsrs_preset_ids(reviewer, [1]) == {1: "1000"}
    rpc.preset_id = "2000"
    rwkv_scheduler.study_queues_did_change(reviewer.mw, initiator=object())

    assert rwkv_scheduler._resolved_fsrs_preset_ids(reviewer, [1]) == {1: "2000"}
    assert rpc.preset_id_calls == [[1], [1]]


def test_preset_resolution_change_invalidates_resident_rwkv_state() -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity

    rwkv_scheduler.fsrs_preset_resolution_did_change(reviewer.mw)

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1


@pytest.mark.parametrize(
    "nested_editor",
    [False, True],
    ids=["legacy-editor", "new-editor-window"],
)
def test_editor_change_keeps_resident_state_for_undo_restored_card(
    nested_editor: bool,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.get_config = lambda _key: {
        "rules": [{"search": "Front:foo", "preset_id": "1000"}]
    }

    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            if "from cards" in sql:
                assert args == (10,)
                return [1]
            assert "from revlog" in sql
            assert args == ()
            return [1]

    reviewer.mw.col.db = DB()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    cache_key = rwkv_scheduler._preset_id_cache_key(reviewer)
    rwkv_scheduler._resolved_preset_id_cache[cache_key] = {1: "1000"}
    rwkv_scheduler._invalidate_reviewer_transient_scores_after_undo(reviewer, [1])
    assert rwkv_scheduler._resolved_preset_id_cache[cache_key] == {}

    identity = rwkv_review_identity(
        reviewer,
        _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
    )
    assert identity is not None
    assert identity.preset_id == 1000
    assert rwkv_scheduler._resolved_preset_id_cache[cache_key] == {1: "1000"}

    editor = SimpleNamespace(nid=10, card=SimpleNamespace(id=1))
    initiator = SimpleNamespace(editor=editor) if nested_editor else editor
    rwkv_scheduler.collection_content_did_change(reviewer.mw, initiator)

    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] == (
        resident_identity
    )
    assert rwkv_scheduler._reviewer_backend_warmup_generations.get(warmup_key, 0) == 0
    assert rwkv_scheduler._resolved_preset_id_cache[cache_key] == {1: "1000"}
    assert rwkv_scheduler._rwkv_review_input_generation == 1


def test_collection_content_change_invalidates_state_when_preset_changes() -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(resolved_preset_id="2000")
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.get_config = lambda _key: {
        "rules": [{"search": "Front:foo", "preset_id": "2000"}]
    }

    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            if "from cards" in sql:
                assert args == (10,)
                return [1]
            assert "from revlog" in sql
            assert args == ()
            return [1]

    reviewer.mw.col.db = DB()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )
    cache_key = rwkv_scheduler._preset_id_cache_key(reviewer)
    rwkv_scheduler._resolved_preset_id_cache[cache_key] = {1: "1000"}

    rwkv_scheduler.collection_content_did_change(
        reviewer.mw,
        SimpleNamespace(nid=10, card=SimpleNamespace(id=1)),
    )

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1
    assert rwkv_scheduler._rwkv_review_input_generation == 1


def test_reviewer_answer_does_not_invalidate_rwkv_queue_caches() -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.reviewer = reviewer
    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.25}

    rwkv_scheduler.study_queues_did_change(reviewer.mw, initiator=reviewer)

    assert rwkv_scheduler._rwkv_study_queue_generation == 0
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {100: {1: 0.25}}
    assert rpc.calls == []


def test_grade_now_reconciles_filtered_answer_and_preserves_resident_state() -> None:
    previous_review_id = (41 * 86_400 + 100) * 1000
    grade_now_review_id = (42 * 86_400 + 100) * 1000
    previous_rows = [
        # The last column is the query's `is_learning_start`.
        (previous_review_id, 1, 10, 100, 3, 500, 1, 4, 2500, 1),
    ]
    grade_now_rows = [
        (grade_now_review_id, 1, 10, 100, 3, 0, 3, 10, 2500),
    ]

    class DB:
        def scalar(self, sql: str, *args: object) -> int:
            assert sql == "select max(id) from revlog"
            assert args == ()
            return previous_review_id

        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert "r.cid in (1)" in sql
            if args:
                assert args == (previous_review_id,)
                assert "where r.id > ?" in sql
                return grade_now_rows
            assert "where r.ease between 1 and 4" in sql
            return previous_rows

    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = DB()
    reviewer.mw.col.decks.get_current_id = lambda: 100
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=0, deck_id=999)
    card.odid = 100
    card.current_deck_id = lambda: card.odid or card.did
    reviewer.mw.col.get_card = lambda card_id: card

    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(
            last_review_id=previous_review_id,
            review_count=1,
        )
    )
    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.25}

    reconciliation = rwkv_scheduler.prepare_grade_now_reconciliation(reviewer, [1])

    assert reconciliation is not None
    assert rwkv_scheduler.record_grade_now_answers(reconciliation) is True
    assert len(runtime.answered_inputs) == 1
    review_input = runtime.answered_inputs[0]
    assert review_input.identity.deck_id == 100
    assert review_input.card_type == int(RwkvReviewState.FILTERED)
    assert review_input.current_elapsed_days == 1
    assert review_input.current_elapsed_seconds == 86_400
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None

    rwkv_scheduler.study_queues_did_change(
        reviewer.mw,
        initiator=None,
        changes=collection_pb2.OpChanges(card=True, study_queues=True),
    )

    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {}
    assert rwkv_scheduler._rwkv_study_queue_generation == 1
    assert not getattr(
        reviewer,
        rwkv_scheduler._RWKV_GRADE_NOW_RECONCILED_QUEUE_CHANGE_PENDING_ATTR,
    )


def test_grade_now_falls_back_when_learning_replaces_retained_history() -> None:
    previous_review_id = (41 * 86_400 + 100) * 1000
    grade_now_review_id = (42 * 86_400 + 100) * 1000

    class DB:
        def scalar(self, sql: str, *args: object) -> int:
            assert sql == "select max(id) from revlog"
            assert args == ()
            return previous_review_id

        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            if args:
                return [(grade_now_review_id, 1, 10, 100, 3, 0, 0, -60, 2500)]
            return [(previous_review_id, 1, 10, 100, 3, 500, 1, 4, 2500, 1)]

    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = DB()
    reviewer.mw.col.get_card = lambda card_id: _rwkv_card(
        card_id=card_id,
        note_id=10,
        duration_millis=0,
    )
    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(
            last_review_id=previous_review_id,
            review_count=1,
        )
    )

    reconciliation = rwkv_scheduler.prepare_grade_now_reconciliation(reviewer, [1])

    assert reconciliation is not None
    assert rwkv_scheduler.record_grade_now_answers(reconciliation) is False
    assert runtime.answered_inputs == []
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert not getattr(
        reviewer,
        rwkv_scheduler._RWKV_GRADE_NOW_RECONCILED_QUEUE_CHANGE_PENDING_ATTR,
        False,
    )


@pytest.mark.parametrize("changed_deck", [False, True])
def test_collection_mutation_reconciliation_checks_historical_routing(
    monkeypatch: pytest.MonkeyPatch,
    changed_deck: bool,
) -> None:
    current_deck = 100

    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            assert "select distinct cid" in sql
            assert args == ()
            return [1]

        def all(self, sql: str, *args: object) -> list[tuple[int, int, int]]:
            assert "select id, nid" in sql
            assert args == ()
            return [(1, 10, current_deck)]

        def scalar(self, sql: str, *args: object) -> int:
            assert sql == "select mod from col"
            assert args == ()
            return 123

    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = DB()
    reviewer._rwkv_resolved_preset_id = "preset"
    monkeypatch.setattr(
        rwkv_scheduler,
        "_resolved_fsrs_preset_ids",
        lambda _reviewer, card_ids: {card_id: "preset" for card_id in card_ids},
    )
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )

    reconciliation = rwkv_scheduler.prepare_collection_mutation_reconciliation(
        reviewer,
        [1],
    )
    assert reconciliation is not None
    if changed_deck:
        current_deck = 200

    reconciled = rwkv_scheduler.record_collection_mutation_reconciliation(
        reconciliation
    )

    assert reconciled is not changed_deck
    if changed_deck:
        assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    else:
        rwkv_scheduler.study_queues_did_change(
            reviewer.mw,
            initiator=None,
            changes=collection_pb2.OpChanges(card=True, study_queues=True),
        )
        assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states


def test_collection_mutation_wrapper_preserves_metadata_only_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = SimpleNamespace(
        scalar=lambda sql: 123 if sql == "select mod from col" else None
    )
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )
    monkeypatch.setattr("aqt.mw", reviewer.mw)

    changes = rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col,
        lambda: collection_pb2.OpChanges(config=True, study_queues=True),
    )
    rwkv_scheduler.study_queues_did_change(
        reviewer.mw,
        initiator=None,
        changes=changes,
    )

    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._rwkv_study_queue_generation == 1


def test_new_card_mutation_does_not_wait_for_background_prediction() -> None:
    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            assert "select distinct cid" in sql
            assert args == ()
            return []

        def scalar(self, sql: str, *args: object) -> int:
            assert sql == "select mod from col"
            assert args == ()
            return 123

    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = DB()
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )

    reconciliation = rwkv_scheduler.prepare_collection_mutation_reconciliation(
        reviewer,
    )
    assert reconciliation is not None

    result: Future[bool] = Future()
    completed = threading.Event()

    def reconcile() -> None:
        try:
            result.set_result(
                rwkv_scheduler.record_collection_mutation_reconciliation(reconciliation)
            )
        except BaseException as exc:
            result.set_exception(exc)
        finally:
            completed.set()

    rwkv_scheduler._reviewer_backend_execution_lock.acquire()
    worker = threading.Thread(target=reconcile)
    try:
        worker.start()
        completed_while_prediction_busy = completed.wait(timeout=1)
    finally:
        rwkv_scheduler._reviewer_backend_execution_lock.release()
        worker.join(timeout=5)

    assert completed_while_prediction_busy
    assert not worker.is_alive()
    assert result.result(timeout=5) is True


def test_collection_mutation_wrapper_preserves_non_queue_config_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = SimpleNamespace(
        scalar=lambda sql: 123 if sql == "select mod from col" else None
    )
    reviewer.mw.col.get_config = lambda _key: None
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    refreshed_markers: list[object] = []
    monkeypatch.setattr("aqt.mw", reviewer.mw)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_rwkv_state_cache_collection_mod",
        lambda _reviewer, identity: refreshed_markers.append(identity),
    )

    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col,
        lambda: collection_pb2.OpChanges(config=True),
    )
    rwkv_scheduler.fsrs_preset_resolution_did_change(reviewer.mw)

    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._rwkv_review_input_generation == 1
    assert refreshed_markers == [resident_identity]


def test_collection_content_change_refreshes_preserved_cache_marker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.get_config = lambda _key: None
    reviewer.mw.col.db = SimpleNamespace()
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    refreshed_markers: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_rwkv_state_cache_collection_mod",
        lambda _reviewer, identity: refreshed_markers.append(identity),
    )

    rwkv_scheduler.collection_content_did_change(reviewer.mw, initiator=object())

    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert refreshed_markers == [resident_identity]


def test_reconciled_collection_mutation_survives_undo_and_redo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            assert "select distinct cid" in sql
            assert args == ()
            return [1]

        def all(self, sql: str, *args: object) -> list[tuple[int, int, int]]:
            assert "select id, nid" in sql
            assert args == ()
            return [(1, 10, 100)]

        def scalar(self, sql: str, *args: object) -> int:
            assert sql == "select mod from col"
            assert args == ()
            return 123

    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = DB()
    reviewer.mw.col.get_config = lambda _key: None
    counter = _UndoCounter(reviewer)
    counter.set(4)
    monkeypatch.setattr("aqt.mw", reviewer.mw)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_resolved_fsrs_preset_ids",
        lambda _reviewer, card_ids: {card_id: "preset" for card_id in card_ids},
    )
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )

    changes = collection_pb2.OpChanges(card=True, study_queues=True)
    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col,
        lambda: changes,
        card_ids=[1],
    )
    assert rwkv_scheduler._rwkv_collection_mutation_undo_entries == []

    def mutate() -> collection_pb2.OpChanges:
        counter.set(5)
        return changes

    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col,
        mutate,
        card_ids=[1],
    )
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)

    assert record_collection_undo(_undo_result(counter=5, next_counter=6)) == []
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states

    assert record_collection_redo(_undo_result(counter=6, next_counter=7)) == []
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations.get(warmup_key, 0) == 0


def test_live_learning_restart_requires_canonical_recovery() -> None:
    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert "r.cid in (1)" in sql
            assert args == ()
            return [
                (1_000, 1, 10, 100, 3, 100, 1, 4, 2500),
                (2_000, 1, 10, 100, 3, 100, 0, 1, 2500),
            ]

    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = DB()
    reviewer.mw.col.get_config = lambda _key: {}
    review_input = replace(
        _rwkv_review_input(card_id=1, note_id=10),
        is_query=False,
        ease=3,
        card_type=int(RwkvReviewState.LEARN_START),
    )
    setattr(
        reviewer,
        rwkv_scheduler._REVIEWER_PENDING_ANSWER_STATE_ATTR,
        rwkv_scheduler._RwkvPendingAnswerState(
            1,
            3,
            int(RwkvReviewState.LEARN_START),
            int(RwkvReviewState.LEARN_START),
            2_000,
            review_input,
        ),
    )

    assert (
        rwkv_scheduler._rwkv_live_answer_canonical_recovery_reason(
            reviewer,
            _rwkv_card(card_id=1, note_id=10, duration_millis=0),
            3,
        )
        == "review answer replaced retained learning history"
    )


def _rows_with_the_cache_ignored_review_dropped(
    sql: str, ignored_review_id: int, rows: list[tuple[object, ...]]
) -> list[tuple[object, ...]]:
    """What the replay query gives with the cache's ignored review dropped
    before the start row is found; `rows` hold both histories, marked by
    their last value (1 kept, 2 with the ignored review, 3 without it)."""
    dropped = f"and r.id not in ({ignored_review_id})" in sql
    return [
        row[:-1] for row in rows if row[-1] == 1 or row[-1] == (3 if dropped else 2)
    ]


# Pins spec sched.rwkv-replay-start-row: a live answer checks the card's
# rows as the resident state holds them, with the ignored reviews the state
# was built without dropped before the start row is found. Here the ignored review sits
# between two Learning runs, so the new Learning answer is no start: the
# card starts at the earlier run, and the resident state cannot simply
# append the answer as a learning start.
def test_live_learning_answer_checks_the_rows_without_the_cache_ignored_reviews(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ignored_review_id = 1_000
    # the cache file is not the source: a failed save can leave it behind
    # the resident state
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_rwkv_state_cache_metadata",
        lambda _reviewer: {"ignoredReviewIds": []},
    )
    sqls: list[str] = []

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            sqls.append(sql)
            assert "r.cid in (1)" in sql
            return _rows_with_the_cache_ignored_review_dropped(
                sql,
                ignored_review_id,
                [
                    (500, 1, 10, 100, 3, 100, 0, 1, 2500, 1, 3),
                    (2_000, 1, 10, 100, 3, 100, 0, 1, 2500, 0, 3),
                    (2_000, 1, 10, 100, 3, 100, 0, 1, 2500, 1, 2),
                ],
            )

    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = DB()
    reviewer.mw.col.get_config = lambda _key: {}
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    # the resident state, built without the ignored review, takes answers
    # with its identity unknown
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = None
    rwkv_scheduler._reviewer_backend_resident_ignored_review_ids[warmup_key] = (
        ignored_review_id,
    )
    review_input = replace(
        _rwkv_review_input(card_id=1, note_id=10),
        is_query=False,
        ease=3,
        card_type=int(RwkvReviewState.LEARN_START),
    )
    setattr(
        reviewer,
        rwkv_scheduler._REVIEWER_PENDING_ANSWER_STATE_ATTR,
        rwkv_scheduler._RwkvPendingAnswerState(
            1,
            3,
            int(RwkvReviewState.LEARN_START),
            int(RwkvReviewState.LEARN_START),
            2_000,
            review_input,
        ),
    )

    assert (
        rwkv_scheduler._rwkv_live_answer_canonical_recovery_reason(
            reviewer,
            _rwkv_card(card_id=1, note_id=10, duration_millis=0),
            3,
        )
        == "review answer replaced retained learning history"
    )
    assert len(sqls) == 1


# Pins spec sched.rwkv-replay-start-row: Grade Now continues the resident
# state from the card's rows as that state holds them. The state's
# ignored review sat between two Learning runs; without it the Grade Now
# Learning answer follows a Learning row, so it is no learning start and
# the answer is appended, as the cache's own history would replay it.
def test_grade_now_continues_the_card_history_without_the_cache_ignored_reviews(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    learning_review_id = (40 * 86_400 + 100) * 1000
    ignored_review_id = (41 * 86_400 + 100) * 1000
    grade_now_review_id = (42 * 86_400 + 100) * 1000
    # the cache file is not the source: a failed save can leave it behind
    # the resident state
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_rwkv_state_cache_metadata",
        lambda _reviewer: {"ignoredReviewIds": []},
    )

    class DB:
        def scalar(self, sql: str, *args: object) -> int:
            assert sql == "select max(id) from revlog"
            return ignored_review_id

        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            if args:
                return [(grade_now_review_id, 1, 10, 100, 3, 0, 0, -60, 2500)]
            return _rows_with_the_cache_ignored_review_dropped(
                sql,
                ignored_review_id,
                [
                    (learning_review_id, 1, 10, 100, 3, 500, 0, 0, 2500, 1, 1),
                    (ignored_review_id, 1, 10, 100, 3, 500, 1, 4, 2500, 0, 2),
                ],
            )

    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = DB()
    reviewer.mw.col.get_card = lambda card_id: _rwkv_card(
        card_id=card_id,
        note_id=10,
        duration_millis=0,
    )
    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._publish_reviewer_backend_state(
        warmup_key,
        replace(
            _rwkv_resident_identity(
                last_review_id=ignored_review_id,
                review_count=1,
            ),
            ignored_review_ids=(ignored_review_id,),
        ),
        expected_generation=0,
    )

    reconciliation = rwkv_scheduler.prepare_grade_now_reconciliation(reviewer, [1])

    assert reconciliation is not None
    assert reconciliation.histories_by_card_id[1].last_review_id == (learning_review_id)
    assert rwkv_scheduler.record_grade_now_answers(reconciliation) is True
    assert len(runtime.answered_inputs) == 1
    assert runtime.answered_inputs[0].card_type != int(RwkvReviewState.LEARN_START)
    # elapsed from the card's last review the cache replayed
    assert runtime.answered_inputs[0].current_elapsed_days == 2


def test_live_answer_rechecks_dynamic_preset_routing() -> None:
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.get_config = lambda _key: {"rules": [{}]}
    reviewer.mw.col.get_card = lambda _card_id: _rwkv_card(
        card_id=1,
        note_id=10,
        duration_millis=0,
    )
    reviewer.mw.col.fsrs_preset_for_card = lambda _card_id: SimpleNamespace(
        id="new-preset"
    )
    review_input = replace(
        _rwkv_review_input(card_id=1, note_id=10),
        identity=RwkvReviewIdentity(
            card_id=1,
            note_id=10,
            deck_id=100,
            preset_id=_expected_preset_hash("old-preset"),
        ),
        is_query=False,
        ease=3,
    )
    setattr(
        reviewer,
        rwkv_scheduler._REVIEWER_PENDING_ANSWER_STATE_ATTR,
        rwkv_scheduler._RwkvPendingAnswerState(
            1,
            3,
            int(RwkvReviewState.REVIEW),
            int(RwkvReviewState.REVIEW),
            2_000,
            review_input,
        ),
    )

    assert (
        rwkv_scheduler._rwkv_live_answer_canonical_recovery_reason(
            reviewer,
            _rwkv_card(card_id=1, note_id=10, duration_millis=0),
            3,
        )
        == "review answer changed RWKV identity routing"
    )


def test_grade_now_batch_can_be_undone_and_redone_incrementally() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviewer = _rwkv_reviewer()
    counter = _UndoCounter(reviewer)
    counter.set(7)
    inputs = [
        replace(
            _rwkv_review_input(card_id=1, note_id=10),
            is_query=False,
            ease=3,
        ),
        replace(
            _rwkv_review_input(card_id=2, note_id=20),
            is_query=False,
            ease=4,
        ),
    ]
    query_card = _rwkv_card(card_id=3, note_id=30, duration_millis=0)

    before = backend.predict_review(reviewer=reviewer, card=query_card)
    backend.review_inputs_answered(reviewer, inputs)
    after = backend.predict_review(reviewer=reviewer, card=query_card)
    undone = backend.answer_undone(7, 8)
    after_undo = backend.predict_review(reviewer=reviewer, card=query_card)
    redone = backend.answer_redone(8, 9)
    after_redo = backend.predict_review(reviewer=reviewer, card=query_card)

    assert before is not None
    assert after is not None
    assert after_undo is not None
    assert after_redo is not None
    assert after.retrievability == pytest.approx(0.65)
    assert undone == [1, 2]
    assert after_undo.retrievability == before.retrievability
    assert redone == [1, 2]
    assert after_redo.retrievability == after.retrievability


def test_grade_now_excluded_batch_preserves_undo_and_redo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous_review_id = 1_000
    excluded_review_id = 2_000
    # The last column is the query's `is_learning_start`.
    previous_row = (previous_review_id, 1, 10, 100, 3, 500, 1, 4, 2500, 1)
    excluded_row = (excluded_review_id, 1, 10, 100, 3, 0, 3, 4, 0)

    class DB:
        def scalar(self, sql: str, *args: object) -> int:
            assert args == ()
            if sql == "select max(id) from revlog":
                return previous_review_id
            assert sql == "select mod from col"
            return 123

        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            if "select id, nid" in sql:
                assert args == ()
                return [(1, 10, 100)]
            if "r.id > ?" in sql:
                assert args == (previous_review_id,)
                return [excluded_row]
            assert "from revlog r" in sql
            assert args == ()
            return [previous_row]

        def list(self, sql: str, *args: object) -> list[int]:
            assert "select distinct cid" in sql
            assert args == ()
            return [1]

    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = DB()
    reviewer.mw.col.get_config = lambda _key: None
    reviewer.mw.col.get_card = lambda _card_id: _rwkv_card(
        card_id=1,
        note_id=10,
        duration_millis=0,
        deck_id=100,
    )
    counter = _UndoCounter(reviewer)
    counter.set(6)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_resolved_fsrs_preset_ids",
        lambda _reviewer, card_ids: {card_id: "preset" for card_id in card_ids},
    )
    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(last_review_id=previous_review_id, review_count=1)
    )

    reconciliation = rwkv_scheduler.prepare_grade_now_reconciliation(reviewer, [1])
    assert reconciliation is not None
    counter.set(7)
    assert rwkv_scheduler.record_grade_now_answers(reconciliation)
    assert runtime.answered_inputs == []

    changes = collection_pb2.OpChanges(card=True, study_queues=True)
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert record_collection_undo(_undo_result(counter=7, next_counter=8)) == []
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states

    assert record_collection_redo(_undo_result(counter=8, next_counter=9)) == []
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states


def test_a_sync_that_brought_nothing_keeps_the_resident_state_through_its_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The reset after a sync that brought nothing keeps RWKV-Curve's state;
    a change made between the keep and the reset, or a later reset, does
    not."""
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.reviewer = reviewer
    mod = [123]
    reviewer.mw.col.db = SimpleNamespace(scalar=lambda _sql: mod[0])
    refreshed: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_ready_rwkv_state_cache_collection_mod",
        refreshed.append,
    )
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.25}
    everything = collection_pb2.OpChanges(
        card=True, note=True, deck=True, deck_config=True, study_queues=True
    )

    rwkv_scheduler.keep_rwkv_state_through_next_reset(reviewer.mw)
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, everything)
    rwkv_scheduler.drop_unused_rwkv_state_keep(reviewer.mw)

    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] == (
        resident_identity
    )
    # the queue scores go, as after any queue change; the stored state's
    # collection marker follows the sync's new modification time
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {}
    assert len(refreshed) == 1

    # the keep served one reset only
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, everything)
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states

    # a keep the reset never used does not stand for a later change
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    rwkv_scheduler.keep_rwkv_state_through_next_reset(reviewer.mw)
    rwkv_scheduler.drop_unused_rwkv_state_keep(reviewer.mw)
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, everything)
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states

    # a change between the keep and the reset throws the state away
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    rwkv_scheduler.keep_rwkv_state_through_next_reset(reviewer.mw)
    mod[0] = 124
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, everything)
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states


@pytest.mark.parametrize(
    "case",
    [
        "exact",
        "took answers",
        "replay key changed",
        "answers, replay key changed",
        "waits for the exact rebuild",
        "waits for the exact rebuild, replay key changed",
        "no state",
    ],
)
def test_a_full_upload_keeps_the_resident_state_through_its_reopen(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
    case: str,
) -> None:
    """Pins spec/sync.md#sync.full-upload-keeps-rwkv-state: a full upload
    changes nothing the RWKV replay reads, so the reset after its reopen
    keeps a ready resident state whose replay semantics still match, also
    one whose identity live answers left unknown, and one that waits for the
    exact rebuild after a delete or a move: that rebuild is asked for again
    after the reopen. A state whose semantics key changed goes, and the
    post-sync refresh builds it as before."""
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = SimpleNamespace(scalar=lambda _sql: 123)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_ready_rwkv_state_cache_collection_mod",
        lambda _r: None,
    )
    resident_identity = _rwkv_resident_identity()
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda _reviewer, **_kwargs: (
            "another-replay"
            if "replay key changed" in case
            else resident_identity.replay_key
        ),
    )
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_state_kept_through_reopen", False)
    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend_resident_replay_keys", {})
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    if case != "no state":
        assert rwkv_scheduler._publish_reviewer_backend_state(
            warmup_key, resident_identity, expected_generation=0
        )
    if "answers" in case or "exact rebuild" in case:
        rwkv_scheduler._mark_reviewer_backend_identity_unknown(
            reviewer, reason="review answered"
        )
    if "exact rebuild" in case:
        monkeypatch.setattr(
            rwkv_scheduler, "_rwkv_exact_rebuild_divergent_cards", {7: None}
        )
    everything = collection_pb2.OpChanges(
        card=True, note=True, deck=True, deck_config=True, study_queues=True
    )

    kept = rwkv_scheduler.keep_rwkv_state_through_reopen(reviewer.mw)
    rwkv_scheduler.full_sync_reopened(reviewer.mw)
    # the reset that follows the reopen
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, everything)
    rwkv_scheduler.drop_unused_rwkv_state_keep(reviewer.mw)

    assert kept is (case in ("exact", "took answers", "waits for the exact rebuild"))
    assert rwkv_scheduler.rwkv_state_kept_through_reopen() is kept
    assert (warmup_key in rwkv_scheduler._reviewer_backend_warmup_states) is kept
    # the kept state waits for its exact rebuild again; nothing else asks
    assert no_exact_rebuild_thread == (
        [reviewer.mw] if case == "waits for the exact rebuild" else []
    )
    assert rwkv_scheduler.rwkv_exact_rebuild_pending() is (
        case == "waits for the exact rebuild"
    )
    assert rwkv_scheduler._rwkv_exact_rebuild_resumes_after_reopen is False

    # the keep served that reset only
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, everything)
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states


def test_a_reopen_forgets_the_undo_frames_of_the_last_open() -> None:
    """Pins spec/sync.md#sync.full-upload-keeps-rwkv-state: the reopen after
    a full sync or a .colpkg export starts the undo counts again, so an undo
    in the new open whose count is an old answer's does not roll that
    answer back out of the resident state."""
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    counter = _UndoCounter(reviewer)
    card_a = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card_b = _rwkv_card(card_id=2, note_id=20, duration_millis=5678)
    card_c = _rwkv_card(card_id=3, note_id=30, duration_millis=6789)
    counter.set(1)
    record_reviewer_answer(reviewer, card_a, ease=3)
    counter.set(2)
    record_reviewer_answer(reviewer, card_b, ease=4)
    assert update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_c)
    assert current_reviewer_retrievability(reviewer, card_c) == pytest.approx(0.65)

    rwkv_scheduler.full_sync_reopened(reviewer.mw)
    # the new open's first undoable change (a flag, say) has count 1
    counter.set(1)

    assert record_collection_undo(_undo_result(counter=1, next_counter=2)) == []
    assert record_collection_undo(_undo_result(counter=2, next_counter=3)) == []
    assert runtime.runtime_review_count == 2
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_c)
    assert current_reviewer_retrievability(reviewer, card_c) == pytest.approx(0.65)


@pytest.mark.parametrize("kept", [True, False])
def test_the_end_of_a_full_sync_that_kept_the_state_starts_the_maintenance(
    monkeypatch: pytest.MonkeyPatch, kept: bool
) -> None:
    """Pins spec/sync.md#sync.full-upload-keeps-rwkv-state: without a
    post-sync refresh, the maintenance it starts when it ends (the re-read of
    a history with skipped synced reviews) starts when the full sync ends."""
    from aqt import fsrs_predictions

    started: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler, "start_rwkv_maintenance_if_needed", started.append
    )
    monkeypatch.setattr(fsrs_predictions, "ensure_ready", lambda _mw: None)
    monkeypatch.setattr(rwkv_scheduler, "_full_sync_operation", None)
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_state_kept_through_reopen", kept)
    mw = SimpleNamespace()

    rwkv_scheduler.full_sync_finished(mw)

    assert started == ([mw] if kept else [])
    assert rwkv_scheduler.rwkv_state_kept_through_reopen() is False


@pytest.mark.parametrize("kept", [True, False])
def test_a_colpkg_export_keeps_the_state_or_restores_it_without_a_window(
    monkeypatch: pytest.MonkeyPatch, kept: bool
) -> None:
    """Pins spec/sync.md#sync.full-upload-keeps-rwkv-state: after the .colpkg
    export reopened the collection, the resident state stays when it may;
    otherwise it is restored or built in the background, as at start-up.
    Then the passes may run again."""
    calls: list[str] = []
    monkeypatch.setattr(
        rwkv_scheduler, "full_sync_reopened", lambda _mw: calls.append("reopened")
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_resident_state_survives_reopen", lambda _reviewer: kept
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "keep_rwkv_state_through_next_reset",
        lambda _mw: calls.append("keep"),
    )
    monkeypatch.setattr(
        rwkv_scheduler, "drop_unused_rwkv_state_keep", lambda _mw: calls.append("drop")
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_invalidate_reviewer_backend_state",
        lambda _reviewer, *, reason: calls.append("invalidate"),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_config_state",
        lambda _reviewer: SimpleNamespace(review_enabled=True),
    )
    monkeypatch.setattr(rwkv_scheduler, "rwkv_model_available", lambda: True)
    monkeypatch.setattr(
        rwkv_scheduler,
        "load_rwkv_state_cache_with_progress",
        lambda _mw, *, build_if_unavailable: calls.append(
            f"quiet restore, build={build_if_unavailable}"
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "full_sync_finished",
        lambda _mw: calls.append(
            f"passes may run, kept={rwkv_scheduler.rwkv_state_kept_through_reopen()}"
        ),
    )
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_state_kept_through_reopen", False)

    rwkv_scheduler.collection_package_exported(SimpleNamespace())

    if kept:
        assert calls == ["keep", "reopened", "drop", "passes may run, kept=True"]
    else:
        assert calls == [
            "reopened",
            "invalidate",
            "quiet restore, build=True",
            "passes may run, kept=False",
        ]


@pytest.mark.parametrize("answered", [False, True])
@pytest.mark.parametrize("replay_key_changed", [False, True])
def test_the_refresh_after_an_fsrs_optimization_keeps_the_resident_state(
    monkeypatch: pytest.MonkeyPatch, replay_key_changed: bool, answered: bool
) -> None:
    """An FSRS-7 optimization that changed parameters refreshes every screen
    with cards, presets and study queues marked as changed. It wrote nothing
    the RWKV replay reads, so RWKV-Curve's state stays, unless the replay
    semantics key (the preset settings the replay does read) no longer
    matches the state's. An answer before the optimization leaves the state's
    identity unknown, not its key, so the state stays then too."""
    import aqt.fsrs_predictions as fsrs_predictions
    from aqt import gui_hooks

    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = SimpleNamespace(scalar=lambda _sql: 123)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_ready_rwkv_state_cache_collection_mod",
        lambda _r: None,
    )
    resident_identity = _rwkv_resident_identity()
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda _reviewer, **_kwargs: (
            "another-replay" if replay_key_changed else resident_identity.replay_key
        ),
    )
    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend_resident_replay_keys", {})
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._publish_reviewer_backend_state(
        warmup_key, resident_identity, expected_generation=0
    )
    if answered:
        rwkv_scheduler._mark_reviewer_backend_identity_unknown(
            reviewer, reason="review answered"
        )
    # the main window's handler of the hook
    monkeypatch.setattr(
        gui_hooks,
        "operation_did_execute",
        lambda changes, handler: rwkv_scheduler.study_queues_did_change(
            reviewer.mw, handler, changes
        ),
    )
    monkeypatch.setattr(gui_hooks, "state_did_reset", lambda: None)

    fsrs_predictions._refresh_screens(reviewer.mw, reviewer.mw.col)

    kept = warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert kept is not replay_key_changed
    # no keep is left behind for a later change
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    rwkv_scheduler.study_queues_did_change(
        reviewer.mw, None, collection_pb2.OpChanges(card=True, study_queues=True)
    )
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states


def test_reviewer_undo_skips_its_queue_invalidation_once() -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = SimpleNamespace()
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.25}

    rwkv_scheduler.queue_reviewer_undo_card_ids(reviewer, [1])
    rwkv_scheduler.study_queues_did_change(reviewer.mw, initiator=None)

    assert rwkv_scheduler._rwkv_study_queue_generation == 0
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] == (
        resident_identity
    )
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {100: {1: 0.25}}
    assert rpc.calls == []

    rwkv_scheduler.study_queues_did_change(reviewer.mw, initiator=None)

    assert rwkv_scheduler._rwkv_study_queue_generation == 1
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {}
    assert rpc.calls[-1]["scores"] == []


def test_reviewer_redo_skips_generic_invalidation_and_updates_session() -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = SimpleNamespace()
    reviewer._answeredIds = [1]
    setattr(reviewer, rwkv_scheduler._RWKV_REVIEW_UNDO_CARD_IDS_ATTR, [3, 2])
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.25}

    rwkv_scheduler.apply_reviewer_redo_card_ids(reviewer, [2])
    rwkv_scheduler.study_queues_did_change(reviewer.mw, initiator=None)

    assert reviewer._answeredIds == [1, 2]
    assert rwkv_scheduler.pop_reviewer_undo_card_id(reviewer) == 3
    assert not rwkv_scheduler.reviewer_has_undo_card_ids(reviewer)
    assert rwkv_scheduler._rwkv_study_queue_generation == 0
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] == (
        resident_identity
    )
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {100: {1: 0.25}}
    assert rpc.card_info_calls[-1] == {"card_id": 2, "retrievability": None}


# Pins spec/scheduling.md#sched.redo-moves-on-from-the-redone-card.
def test_redo_of_the_undo_restored_card_on_screen_lets_it_leave() -> None:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = SimpleNamespace()
    reviewer.card = SimpleNamespace(id=2)
    reviewer._rwkv_undo_restored_card_active = True

    rwkv_scheduler.apply_reviewer_redo_card_ids(reviewer, [2])

    assert reviewer._rwkv_undo_restored_card_active is False


# Pins spec/scheduling.md#sched.redo-moves-on-from-the-redone-card.
def test_redo_of_another_card_keeps_the_undo_restored_card_on_screen() -> None:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    reviewer.mw.col.db = SimpleNamespace()
    reviewer.card = SimpleNamespace(id=5)
    reviewer._rwkv_undo_restored_card_active = True

    rwkv_scheduler.apply_reviewer_redo_card_ids(reviewer, [2])

    assert reviewer._rwkv_undo_restored_card_active is True


def test_async_reviewer_queue_result_rejects_changed_queue_context() -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(
        rpc=rpc,
        rwkv_review_instant_order_enabled=True,
    )
    reviewer.mw.col.decks.get_current_id = lambda: 100
    reviewer.mw.col.decks.deck_and_child_ids = lambda deck_id: [deck_id]
    context = rwkv_scheduler._rwkv_review_queue_context(reviewer, 100)
    assert context is not None
    result = rwkv_scheduler.RwkvReviewQueueOrderAsyncResult(
        context=context,
        deck_id=100,
        reason="review queue",
        state_generation=0,
        scores=((1, 0.25),),
        input_build=rwkv_scheduler.RwkvReviewInputBatchBuild(
            inputs_by_batch_size={},
            loaded_rows=0,
            parsed_cards=0,
            cards_with_state=0,
            disabled_config_cards=0,
            eligible_cards=0,
            deck_configs=0,
            preset_elapsed_ms=0.0,
            load_elapsed_ms=0.0,
            candidate_elapsed_ms=0.0,
        ),
        cache_hits=0,
        runtime_requests=1,
        warmup_elapsed_ms=0.0,
        build_elapsed_ms=0.0,
        score_elapsed_ms=0.0,
    )

    reviewer.mw.col.sched._timing_today = lambda: SimpleNamespace(
        now=43 * 86_400 + 100,
        days_elapsed=43,
        next_day_at=44 * 86_400,
    )

    assert not rwkv_scheduler.install_reviewer_queue_order_async_result(
        reviewer,
        result,
    )
    assert rpc.calls == []


def test_waiting_temporary_operation_does_not_hide_resident_state() -> None:
    backend = SimpleNamespace()
    set_reviewer_backend(cast(Any, backend))
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = object()
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[key] = identity

    release = threading.Event()
    holder = _start_multi_batch_execution_lock_holder(release)
    entered = threading.Event()
    completed = threading.Event()

    def run_temporary_operation() -> None:
        with rwkv_scheduler._temporary_reviewer_backend_operation(
            reviewer,
            cast(Any, backend),
            cache_snapshot=lambda: "snapshot",
            restore_cache_snapshot=lambda _snapshot: None,
        ) as temporary:
            assert temporary is not None
            entered.set()
        completed.set()

    worker = threading.Thread(target=run_temporary_operation)
    worker.start()
    try:
        assert not entered.wait(timeout=0.1)
        assert rwkv_scheduler._reviewer_backend_warmup_states[key] == identity
        assert key not in rwkv_scheduler._reviewer_backend_warmup_pending_generations
    finally:
        release.set()
        holder.join(timeout=5)
        worker.join(timeout=5)

    assert completed.is_set()
    assert rwkv_scheduler._reviewer_backend_warmup_states[key] == identity
    assert key not in rwkv_scheduler._reviewer_backend_warmup_pending_generations


def test_rwkv_memorised_day_prefers_packed_runtime() -> None:
    import struct

    previous = replace(
        _rwkv_review_input(card_id=1, note_id=101),
        is_query=False,
        ease=3,
        duration_millis=1_000,
        day_offset=10,
    )

    class Runtime:
        def predict_memorised_retrievability_from_warm_up(
            self,
            inputs: Sequence[RwkvReviewInput],
            *,
            day: int,
        ) -> bytes:
            assert list(inputs) == [previous]
            assert day == 12
            return struct.pack("<f", 0.75)

        def predict_retrievability_many_from_warm_up(
            self,
            _inputs: object,
        ) -> list[float]:
            raise AssertionError("tuple resident path should not be used")

    predictions = rwkv_scheduler._predict_rwkv_memorised_day(
        Runtime(),
        [previous],
        day=12,
    )

    assert list(predictions) == pytest.approx([0.75])


def test_rwkv_memorised_identity_uses_only_resident_state_identity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = SimpleNamespace()
    warmup_key = (1, 2)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_reviewer_backend_warmup_key",
        lambda _reviewer: warmup_key,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_rwkv_state_cache_metadata",
        lambda _reviewer: pytest.fail(
            "Memorised must not infer resident identity from disk"
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda _reviewer, **_kwargs: pytest.fail(
            "resident identity must not recompute replay semantics"
        ),
    )
    assert rwkv_scheduler._rwkv_ready_state_cache_history_identity(reviewer) is None

    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity

    assert (
        rwkv_scheduler._rwkv_ready_state_cache_history_identity(reviewer)
        is resident_identity
    )


def test_rwkv_memorised_unknown_resident_identity_is_not_reused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = SimpleNamespace()
    warmup_key = (1, 2)
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = None
    monkeypatch.setattr(
        rwkv_scheduler,
        "_reviewer_backend_warmup_key",
        lambda _reviewer: warmup_key,
    )

    assert rwkv_scheduler._rwkv_ready_state_cache_history_identity(reviewer) is None
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None


def test_cache_restore_does_not_publish_after_collection_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None

    def restore(
        _reviewer: object,
        **_kwargs: object,
    ) -> rwkv_scheduler.RwkvResidentStateIdentity:
        rwkv_scheduler.fsrs_preset_resolution_did_change(reviewer.mw)
        return _rwkv_resident_identity()

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_pending_generations


def test_unavailable_cache_restore_is_not_retried_for_same_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    restore_calls = 0

    def restore(_reviewer: object, **_kwargs: object) -> None:
        nonlocal restore_calls
        restore_calls += 1

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert restore_calls == 1

    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._reviewer_backend_cold_fallback_generations[warmup_key] == 0

    rwkv_scheduler._invalidate_reviewer_backend_state(
        reviewer,
        reason="unrelated collection mutation",
    )

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert restore_calls == 2


def test_failed_cache_restore_is_not_retried_for_same_generation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    restore_calls = 0

    def restore(_reviewer: object, **_kwargs: object) -> None:
        nonlocal restore_calls
        restore_calls += 1
        raise RuntimeError("cache read failed")

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert restore_calls == 1

    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._reviewer_backend_cold_fallback_generations[warmup_key] == 0


def test_cold_answer_does_not_retry_unavailable_cache_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.col.db = SimpleNamespace()
    restore_calls = 0

    def restore(_reviewer: object, **_kwargs: object) -> None:
        nonlocal restore_calls
        restore_calls += 1

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    record_reviewer_answer(
        reviewer,
        _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
        ease=3,
    )
    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert restore_calls == 1

    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1
    assert rwkv_scheduler._reviewer_backend_cold_fallback_generations[warmup_key] == 1


def test_deleted_reviewer_card_defers_cache_restore_for_current_generation() -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()

    rwkv_scheduler.defer_reviewer_backend_cache_restore(
        reviewer,
        reason="reviewer card deleted",
    )

    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._reviewer_backend_cold_fallback_generations[warmup_key] == 0
    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False


def test_cache_publish_and_invalidation_are_atomic(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None

    publish_write_started = threading.Event()
    allow_publish_write = threading.Event()

    class BlockingWarmupStates(
        dict[
            tuple[int, int],
            rwkv_scheduler.RwkvResidentStateIdentity | None,
        ]
    ):
        def __setitem__(
            self,
            key: tuple[int, int],
            value: rwkv_scheduler.RwkvResidentStateIdentity | None,
        ) -> None:
            publish_write_started.set()
            assert allow_publish_write.wait(timeout=5)
            super().__setitem__(key, value)

    states = BlockingWarmupStates()
    monkeypatch.setattr(
        rwkv_scheduler,
        "_reviewer_backend_warmup_states",
        states,
    )
    publish_result: Future[bool] = Future()
    invalidation_result: Future[None] = Future()

    def publish() -> None:
        try:
            publish_result.set_result(
                rwkv_scheduler._publish_reviewer_backend_state(
                    warmup_key,
                    _rwkv_resident_identity(),
                    expected_generation=0,
                )
            )
        except BaseException as exc:
            publish_result.set_exception(exc)

    def invalidate() -> None:
        try:
            rwkv_scheduler._invalidate_reviewer_backend_state(
                reviewer,
                reason="concurrent mutation",
            )
            invalidation_result.set_result(None)
        except BaseException as exc:
            invalidation_result.set_exception(exc)

    publish_thread = threading.Thread(target=publish)
    invalidate_thread = threading.Thread(target=invalidate)
    publish_thread.start()
    assert publish_write_started.wait(timeout=5)
    invalidate_thread.start()
    try:
        assert not invalidation_result.done()
    finally:
        allow_publish_write.set()
    publish_thread.join(timeout=5)
    invalidate_thread.join(timeout=5)

    assert not publish_thread.is_alive()
    assert not invalidate_thread.is_alive()
    assert publish_result.result(timeout=5) is True
    assert invalidation_result.result(timeout=5) is None
    assert warmup_key not in states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1


def test_concurrent_cold_cache_prepare_starts_one_restore(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    restore_started = threading.Event()
    release_restore = threading.Event()
    start = threading.Barrier(3)
    restore_calls = 0
    restore_calls_lock = threading.Lock()

    def restore(
        _reviewer: object,
        **_kwargs: object,
    ) -> rwkv_scheduler.RwkvResidentStateIdentity:
        nonlocal restore_calls
        with restore_calls_lock:
            restore_calls += 1
        restore_started.set()
        assert release_restore.wait(timeout=5)
        return _rwkv_resident_identity()

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )
    results = [Future[bool](), Future[bool]()]

    def prepare(result: Future[bool]) -> None:
        try:
            start.wait(timeout=5)
            result.set_result(
                rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer)
            )
        except BaseException as exc:
            result.set_exception(exc)

    threads = [threading.Thread(target=prepare, args=(result,)) for result in results]
    for thread in threads:
        thread.start()
    start.wait(timeout=5)
    assert restore_started.wait(timeout=5)
    release_restore.set()
    for thread in threads:
        thread.join(timeout=5)

    assert all(not thread.is_alive() for thread in threads)
    assert restore_calls == 1
    assert any(result.result(timeout=5) for result in results)


def test_cache_prepare_clears_pending_before_releasing_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    identity = _rwkv_resident_identity()
    pending_cleared = threading.Event()
    release_finish = threading.Event()
    original_finish = rwkv_scheduler._finish_reviewer_backend_warmup

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        lambda *_args, **_kwargs: identity,
    )

    def finish(warmup_key: tuple[int, int], generation: int) -> None:
        original_finish(warmup_key, generation)
        pending_cleared.set()
        assert release_finish.wait(timeout=5)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_finish_reviewer_backend_warmup",
        finish,
    )

    prepare_result: Future[bool] = Future()

    def prepare() -> None:
        prepare_result.set_result(
            rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer)
        )

    prepare_thread = threading.Thread(target=prepare)
    prepare_thread.start()
    assert pending_cleared.wait(timeout=5)
    assert rwkv_scheduler._reviewer_backend_warmup_states[key] == identity
    assert key not in rwkv_scheduler._reviewer_backend_warmup_pending_generations

    answer_completed = threading.Event()

    def answer() -> None:
        record_reviewer_answer(
            reviewer,
            _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
            ease=3,
        )
        answer_completed.set()

    answer_thread = threading.Thread(target=answer)
    answer_thread.start()
    try:
        assert not answer_completed.wait(timeout=0.1)
        assert rwkv_scheduler._reviewer_backend_warmup_states[key] == identity
    finally:
        release_finish.set()
        prepare_thread.join(timeout=5)
        answer_thread.join(timeout=5)

    assert prepare_result.result(timeout=5) is True
    assert answer_completed.is_set()
    assert runtime.reviewed == [(1, 3)]


def test_force_rebuild_invalidates_an_in_flight_warmup() -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    identity = _rwkv_resident_identity()
    with rwkv_scheduler._reviewer_backend_state_lock:
        rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = identity
        rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] = 4
        rwkv_scheduler._reviewer_backend_warmup_pending_generations[warmup_key] = 4

    assert (
        rwkv_scheduler._warm_up_reviewer_backend(
            reviewer,
            force_rebuild=True,
        )
        is False
    )

    with rwkv_scheduler._reviewer_backend_state_lock:
        assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
        assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 5
        assert (
            rwkv_scheduler._reviewer_backend_warmup_pending_generations[warmup_key] == 4
        )
    assert (
        rwkv_scheduler._publish_reviewer_backend_state(
            warmup_key,
            identity,
            expected_generation=4,
        )
        is False
    )


def test_published_state_is_not_ready_until_execution_pending_finishes() -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    identity = _rwkv_resident_identity()
    with rwkv_scheduler._reviewer_backend_state_lock:
        rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = identity
        rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] = 3
        rwkv_scheduler._reviewer_backend_warmup_pending_generations[warmup_key] = 3

    assert rwkv_scheduler._reviewer_backend_warmed_up(reviewer) is False
    assert rwkv_scheduler._rwkv_ready_state_cache_history_identity(reviewer) is None

    rwkv_scheduler._finish_reviewer_backend_warmup(warmup_key, 3)

    assert rwkv_scheduler._reviewer_backend_warmed_up(reviewer) is True
    assert rwkv_scheduler._rwkv_ready_state_cache_history_identity(reviewer) is identity


def test_profile_open_reset_preserves_in_flight_warmup_tombstone() -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._rwkv_startup_build_started = True
    with rwkv_scheduler._reviewer_backend_state_lock:
        rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] = 7
        rwkv_scheduler._reviewer_backend_warmup_pending_generations[warmup_key] = 7

    rwkv_scheduler._invalidate_reviewer_backend_runtime_state_for_profile_open()

    with rwkv_scheduler._reviewer_backend_state_lock:
        assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 8
        assert (
            warmup_key
            not in rwkv_scheduler._reviewer_backend_warmup_pending_generations
        )
        rwkv_scheduler._reviewer_backend_warmup_pending_generations[warmup_key] = 8
    rwkv_scheduler._finish_reviewer_backend_warmup(warmup_key, 7)
    with rwkv_scheduler._reviewer_backend_state_lock:
        assert (
            rwkv_scheduler._reviewer_backend_warmup_pending_generations[warmup_key] == 8
        )
    assert rwkv_scheduler._rwkv_startup_build_started is False


def test_cache_prepare_uses_the_backend_captured_at_begin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    original_backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    replacement_backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(original_backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    captured_backends: list[object] = []

    def restore(
        _reviewer: object,
        *,
        backend: object,
        **_kwargs: object,
    ) -> rwkv_scheduler.RwkvResidentStateIdentity:
        captured_backends.append(backend)
        set_reviewer_backend(replacement_backend)
        return _rwkv_resident_identity()

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert captured_backends == [original_backend]
    assert rwkv_scheduler._reviewer_backend is replacement_backend
    assert rwkv_scheduler._reviewer_backend_warmup_states == {}


def test_profile_warmups_serialize_backend_runtime_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    old_reviewer = _rwkv_reviewer()
    new_reviewer = _rwkv_reviewer()
    old_reviewer.mw.col.db = SimpleNamespace()
    new_reviewer.mw.col.db = SimpleNamespace()
    old_restore_started = threading.Event()
    release_old_restore = threading.Event()
    new_prepare_started = threading.Event()
    restore_order: list[str] = []
    runtime_profile: list[str] = []

    def restore(
        reviewer: object,
        *,
        backend: object,
        **_kwargs: object,
    ) -> rwkv_scheduler.RwkvResidentStateIdentity:
        assert backend is rwkv_scheduler._reviewer_backend
        profile = "old" if reviewer is old_reviewer else "new"
        if profile == "old":
            old_restore_started.set()
            assert release_old_restore.wait(timeout=5)
        restore_order.append(profile)
        runtime_profile[:] = [profile]
        return _rwkv_resident_identity()

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )
    old_result: Future[bool] = Future()
    new_result: Future[bool] = Future()

    def prepare(reviewer: object, result: Future[bool]) -> None:
        try:
            if reviewer is new_reviewer:
                new_prepare_started.set()
            result.set_result(
                rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer)
            )
        except BaseException as exc:
            result.set_exception(exc)

    old_thread = threading.Thread(
        target=prepare,
        args=(old_reviewer, old_result),
    )
    new_thread = threading.Thread(
        target=prepare,
        args=(new_reviewer, new_result),
    )
    old_thread.start()
    assert old_restore_started.wait(timeout=5)
    rwkv_scheduler._invalidate_reviewer_backend_runtime_state_for_profile_open()
    new_thread.start()
    restore_order_before_release: list[str] = []
    try:
        assert new_prepare_started.wait(timeout=5)
        assert not new_result.done()
        restore_order_before_release = list(restore_order)
    finally:
        release_old_restore.set()
    old_thread.join(timeout=5)
    new_thread.join(timeout=5)

    assert restore_order_before_release == []
    assert not old_thread.is_alive()
    assert not new_thread.is_alive()
    assert old_result.result(timeout=5) is False
    assert new_result.result(timeout=5) is True
    assert restore_order == ["old", "new"]
    assert runtime_profile == ["new"]


def test_queued_cache_prepare_claims_generation_after_profile_reset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    prepare_started = threading.Event()
    restore_calls: list[object] = []

    def restore(*args: object, **kwargs: object) -> object:
        restore_calls.append((args, kwargs))
        return _rwkv_resident_identity()

    monkeypatch.setattr(rwkv_scheduler, "_restore_reviewer_backend_cache", restore)
    result: Future[bool] = Future()

    def prepare() -> None:
        try:
            prepare_started.set()
            result.set_result(
                rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer)
            )
        except BaseException as exc:
            result.set_exception(exc)

    rwkv_scheduler._reviewer_backend_execution_lock.acquire()
    thread = threading.Thread(target=prepare)
    queued = False
    try:
        thread.start()
        queued = prepare_started.wait(timeout=5)
        assert not result.done()
        assert not rwkv_scheduler._reviewer_backend_warmup_pending(reviewer)
        rwkv_scheduler._invalidate_reviewer_backend_runtime_state_for_profile_open()
    finally:
        rwkv_scheduler._reviewer_backend_execution_lock.release()
    thread.join(timeout=5)

    assert queued
    assert not thread.is_alive()
    assert result.result(timeout=5) is True
    assert len(restore_calls) == 1


def test_rust_rwkv_warm_up_in_place_skips_snapshot_serialization() -> None:
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    class Process:
        calls: list[tuple[list[tuple[object, ...]], bool]] = []

        def warm_up_reviews(
            self,
            rows: list[tuple[object, ...]],
            record_predictions: bool,
        ) -> list[object]:
            self.calls.append((rows, record_predictions))
            return []

    runtime = object.__new__(_RustRwkvRuntime)
    runtime._process = Process()
    runtime._process_lock = threading.RLock()

    runtime.warm_up_reviews_in_place([_rwkv_review_input(card_id=1, note_id=101)])

    assert len(runtime._process.calls) == 1
    assert runtime._process.calls[0][1] is False


def test_rwkv_queue_refresh_on_exit_uses_nested_config() -> None:
    class Decks:
        def get_current_id(self) -> int:
            return 100

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "reviewOrder": 7,
                "other": {
                    "jschoreels.rwkv": {
                        "rwkv_review_enabled": False,
                        "rwkv_review_instant_order_enabled": True,
                        "rwkv_review_refresh_on_exit": True,
                    }
                },
            }

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(decks=Decks())))

    assert rwkv_scheduler.reviewer_queue_order_refresh_on_exit_enabled(reviewer)
    assert rwkv_scheduler.reviewer_queue_order_exit_refresh_needed(reviewer)


def test_rwkv_queue_exit_refresh_skips_current_queue_scores() -> None:
    class Decks:
        def get_current_id(self) -> int:
            return 100

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "reviewOrder": 7,
                "other": {
                    "jschoreels.rwkv": {
                        "rwkv_review_enabled": False,
                        "rwkv_review_instant_order_enabled": True,
                        "rwkv_review_refresh_on_exit": True,
                    }
                },
            }

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(decks=Decks())))
    previous_backend = set_reviewer_backend(SimpleNamespace(state_generation=lambda: 7))
    try:
        rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.9}
        rwkv_scheduler._rwkv_review_queue_score_generations[100] = 7

        assert not rwkv_scheduler.reviewer_queue_order_exit_refresh_needed(reviewer)
    finally:
        set_reviewer_backend(previous_backend)


def test_rwkv_queue_refresh_due_uses_direct_refresh_interval() -> None:
    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "reviewOrder": 7,
                "rwkvReviewEnabled": False,
                "rwkvReviewInstantOrderEnabled": True,
                "rwkvReviewRefreshInterval": 2,
            }

    reviewer = SimpleNamespace(
        mw=SimpleNamespace(col=SimpleNamespace(decks=Decks())),
        card=SimpleNamespace(id=1, did=100),
        _answeredIds=[1],
    )

    assert not rwkv_scheduler.reviewer_queue_order_refresh_due(reviewer)

    reviewer._answeredIds.append(2)

    assert rwkv_scheduler.reviewer_queue_order_refresh_due(reviewer)


def test_rwkv_queue_refresh_on_exit_uses_direct_config() -> None:
    class Decks:
        def get_current_id(self) -> int:
            return 100

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "reviewOrder": 7,
                "rwkvReviewEnabled": False,
                "rwkvReviewInstantOrderEnabled": True,
                "rwkvReviewRefreshOnExit": True,
            }

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(decks=Decks())))

    assert rwkv_scheduler.reviewer_queue_order_refresh_on_exit_enabled(reviewer)


def test_interval_from_recall_curve_interpolates_target() -> None:
    interval = interval_from_recall_curve(
        [
            RwkvRecallPoint(elapsed_days=6, retrievability=0.80),
            RwkvRecallPoint(elapsed_days=0, retrievability=0.95),
            RwkvRecallPoint(elapsed_days=2, retrievability=0.90),
        ],
        target_retention=0.86,
        max_interval_days=36500,
    )

    assert interval == 4


def test_interval_from_recall_curve_returns_max_when_target_not_reached() -> None:
    interval = interval_from_recall_curve(
        [
            RwkvRecallPoint(elapsed_days=0, retrievability=0.98),
            RwkvRecallPoint(elapsed_days=7, retrievability=0.93),
        ],
        target_retention=0.90,
        max_interval_days=365,
    )

    assert interval == 365


def test_interval_from_recall_curve_clamps_to_review_day_bounds() -> None:
    immediate_interval = interval_from_recall_curve(
        [RwkvRecallPoint(elapsed_days=0, retrievability=0.80)],
        target_retention=0.90,
        max_interval_days=36500,
    )
    max_interval = interval_from_recall_curve(
        [
            RwkvRecallPoint(elapsed_days=1, retrievability=0.95),
            RwkvRecallPoint(elapsed_days=100, retrievability=0.50),
        ],
        target_retention=0.90,
        max_interval_days=5,
    )

    assert immediate_interval == 1
    assert max_interval == 5


def test_interval_from_recall_curve_returns_none_for_nonmonotonic_curve() -> None:
    interval = interval_from_recall_curve(
        [
            RwkvRecallPoint(elapsed_days=0, retrievability=0.95),
            RwkvRecallPoint(elapsed_days=2, retrievability=0.90),
            RwkvRecallPoint(elapsed_days=5, retrievability=0.92),
        ],
        target_retention=0.91,
        max_interval_days=36500,
    )

    assert interval is None


@pytest.mark.parametrize(
    "points",
    [
        [RwkvRecallPoint(elapsed_days=math.inf, retrievability=0.90)],
        [RwkvRecallPoint(elapsed_days=-1, retrievability=0.90)],
        [RwkvRecallPoint(elapsed_days=1, retrievability=1.01)],
        [
            RwkvRecallPoint(elapsed_days=1, retrievability=0.90),
            RwkvRecallPoint(elapsed_days=1, retrievability=0.80),
        ],
    ],
)
def test_interval_from_recall_curve_rejects_invalid_points(
    points: list[RwkvRecallPoint],
) -> None:
    with pytest.raises(ValueError):
        interval_from_recall_curve(
            points,
            target_retention=0.90,
            max_interval_days=36500,
        )


@pytest.mark.parametrize("target_retention", [math.nan, -0.01, 1.01])
def test_interval_from_recall_curve_rejects_invalid_target(
    target_retention: float,
) -> None:
    with pytest.raises(ValueError):
        interval_from_recall_curve(
            [RwkvRecallPoint(elapsed_days=1, retrievability=0.90)],
            target_retention=target_retention,
            max_interval_days=36500,
        )


def test_apply_review_interval_overrides_changes_only_answer_review_states() -> None:
    states = SchedulingStates()
    states.current.CopyFrom(_normal_review_state(interval=9, fuzz_delta=7))
    states.again.CopyFrom(_normal_review_state(interval=1, fuzz_delta=1))
    states.hard.CopyFrom(_normal_review_state(interval=2, fuzz_delta=2))
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    states.easy.CopyFrom(_normal_review_state(interval=4, fuzz_delta=4))

    updated = apply_review_interval_overrides(
        states,
        RwkvIntervalOverride(again=10, hard=20, good=30, easy=40),
        RwkvIntervalOverride(again=11, hard=22, good=33, easy=44),
    )

    assert updated.current.normal.review.scheduled_days == 9
    assert updated.current.normal.review.fuzz_delta_days == 7
    assert updated.again.normal.review.scheduled_days == 10
    assert updated.hard.normal.review.scheduled_days == 20
    assert updated.good.normal.review.scheduled_days == 30
    assert updated.easy.normal.review.scheduled_days == 40
    assert updated.again.normal.review.fuzz_delta_days == 0
    assert updated.hard.normal.review.fuzz_delta_days == 0
    assert updated.good.normal.review.fuzz_delta_days == 0
    assert updated.easy.normal.review.fuzz_delta_days == 0
    assert updated.again.normal.review.memory_state.stability == pytest.approx(11)
    assert updated.hard.normal.review.memory_state.stability == pytest.approx(22)
    assert updated.good.normal.review.memory_state.stability == pytest.approx(33)
    assert updated.easy.normal.review.memory_state.stability == pytest.approx(44)
    assert not updated.good.normal.review.memory_state.HasField("stability_internal")
    assert updated.good.normal.review.memory_state.difficulty == pytest.approx(5.0)

    assert states.again.normal.review.scheduled_days == 1
    assert states.hard.normal.review.scheduled_days == 2
    assert states.good.normal.review.scheduled_days == 3
    assert states.easy.normal.review.scheduled_days == 4


def test_apply_review_interval_overrides_skips_non_review_states() -> None:
    states = SchedulingStates()
    states.again.CopyFrom(_learning_state())
    states.hard.CopyFrom(_relearning_state())
    states.good.CopyFrom(_filtered_preview_state())
    states.easy.CopyFrom(_normal_review_state(interval=4, fuzz_delta=4))

    updated = apply_review_interval_overrides(
        states,
        RwkvIntervalOverride(again=10, hard=20, good=30, easy=40),
        RwkvIntervalOverride(again=11, hard=22, good=33, easy=44),
    )

    assert updated.again.normal.learning.scheduled_secs == 60
    assert updated.hard.normal.relearning.review.scheduled_days == 20
    assert updated.hard.normal.relearning.review.fuzz_delta_days == 0
    assert (
        updated.hard.normal.relearning.review.memory_state.stability
        == pytest.approx(22)
    )
    assert updated.hard.normal.relearning.learning.scheduled_secs == 120
    assert updated.good.filtered.preview.scheduled_secs == 180
    assert updated.easy.normal.review.scheduled_days == 40
    assert updated.easy.normal.review.fuzz_delta_days == 0
    assert updated.easy.normal.review.memory_state.stability == pytest.approx(44)


def test_apply_review_interval_overrides_rejects_invalid_interval() -> None:
    with pytest.raises(ValueError):
        apply_review_interval_overrides(
            SchedulingStates(),
            RwkvIntervalOverride(good=0),
        )


def test_apply_review_interval_overrides_records_fuzz_deltas() -> None:
    states = SchedulingStates()
    states.hard.CopyFrom(_relearning_state())
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    states.easy.CopyFrom(_normal_review_state(interval=4, fuzz_delta=4))

    updated = apply_review_interval_overrides(
        states,
        RwkvIntervalOverride(hard=20, good=32, easy=41),
        fuzz_deltas=RwkvIntervalOverride(hard=-1, good=2),
    )

    assert updated.hard.normal.relearning.review.scheduled_days == 20
    assert updated.hard.normal.relearning.review.fuzz_delta_days == -1
    assert updated.good.normal.review.scheduled_days == 32
    assert updated.good.normal.review.fuzz_delta_days == 2
    # a rating without a delta is recorded as unfuzzed
    assert updated.easy.normal.review.scheduled_days == 41
    assert updated.easy.normal.review.fuzz_delta_days == 0


def _states_backend(
    requests: list[scheduler_pb2.SchedulingStatesWithIntervalsRequest],
    rebuilt: SchedulingStates,
) -> SimpleNamespace:
    def scheduling_states_with_intervals(
        request: scheduler_pb2.SchedulingStatesWithIntervalsRequest,
    ) -> SchedulingStates:
        requests.append(request)
        return rebuilt

    return SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=SimpleNamespace(
                    scheduling_states_with_intervals=scheduling_states_with_intervals
                )
            )
        )
    )


def test_rwkv_curve_states_come_from_the_backend_with_unrounded_intervals() -> None:
    """Pins spec/scheduling.md#sched.sub-day-intervals and #sched.rwkv-curve-fuzz."""

    requests: list[scheduler_pb2.SchedulingStatesWithIntervalsRequest] = []
    rebuilt = SchedulingStates()
    rebuilt.again.CopyFrom(_relearning_state())
    rebuilt.hard.CopyFrom(_normal_review_state(interval=2, fuzz_delta=0))
    rebuilt.good.CopyFrom(_normal_review_state(interval=9, fuzz_delta=-1))
    rebuilt.easy.CopyFrom(_normal_review_state(interval=20, fuzz_delta=2))
    reviewer = _states_backend(requests, rebuilt)
    card = _rwkv_card(card_id=7, note_id=70, duration_millis=100)
    original = SchedulingStates()
    original.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))

    updated = rwkv_curve_scheduling_states(
        reviewer,
        card,
        original,
        RwkvIntervalOverride(again=0.2, hard=1.5, good=9.4, easy=18.0),
        RwkvIntervalOverride(again=1, hard=2, good=10, easy=19),
    )

    assert len(requests) == 1
    assert requests[0].card_id == 7
    assert (
        requests[0].again,
        requests[0].hard,
        requests[0].good,
        requests[0].easy,
    ) == pytest.approx((0.2, 1.5, 9.4, 18.0))
    # the S90s go along, for the young-leech check (spec sched.rwkv-curve-fuzz)
    assert (
        requests[0].again_s90,
        requests[0].hard_s90,
        requests[0].good_s90,
        requests[0].easy_s90,
    ) == pytest.approx((1, 2, 10, 19))
    # the backend's states are used, with each button's S90 as its stability
    assert updated.again.normal.relearning.learning.scheduled_secs == 120
    assert updated.good.normal.review.scheduled_days == 9
    assert updated.good.normal.review.fuzz_delta_days == -1
    assert updated.good.normal.review.memory_state.stability == pytest.approx(10)
    assert updated.easy.normal.review.memory_state.stability == pytest.approx(19)
    # the input states are left alone
    assert original.good.normal.review.scheduled_days == 3


def test_rwkv_curve_states_keep_the_custom_data() -> None:
    """Pins spec/scheduling.md#sched.rwkv-curve-keeps-custom-data."""

    rebuilt = SchedulingStates()
    rebuilt.current.CopyFrom(_normal_review_state(interval=3, fuzz_delta=0))
    rebuilt.again.CopyFrom(_relearning_state())
    rebuilt.hard.CopyFrom(_normal_review_state(interval=2, fuzz_delta=0))
    rebuilt.good.CopyFrom(_normal_review_state(interval=9, fuzz_delta=-1))
    rebuilt.easy.CopyFrom(_normal_review_state(interval=20, fuzz_delta=2))
    reviewer = _states_backend([], rebuilt)
    card = _rwkv_card(card_id=7, note_id=70, duration_millis=100)
    original = SchedulingStates()
    original.current.CopyFrom(_normal_review_state(interval=3, fuzz_delta=0))
    original.current.custom_data = '{"c":1}'
    original.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    original.good.custom_data = '{"c":2}'
    original.easy.CopyFrom(_normal_review_state(interval=6, fuzz_delta=0))

    updated = rwkv_curve_scheduling_states(
        reviewer,
        card,
        original,
        RwkvIntervalOverride(again=0.2, hard=1.5, good=9.4, easy=18.0),
        RwkvIntervalOverride(again=1, hard=2, good=10, easy=19),
    )

    # the reviewer's check of the current state finds it unchanged
    assert updated.current == original.current
    assert updated.good.custom_data == '{"c":2}'
    # a state without custom data stays without it
    assert not updated.easy.HasField("custom_data")
    assert not updated.again.HasField("custom_data")
    # the intervals are still RWKV-Curve's
    assert updated.good.normal.review.scheduled_days == 9


def test_rwkv_curve_states_only_send_supplied_ratings() -> None:
    requests: list[scheduler_pb2.SchedulingStatesWithIntervalsRequest] = []
    reviewer = _states_backend(requests, SchedulingStates())
    card = _rwkv_card(card_id=7, note_id=70, duration_millis=100)

    rwkv_curve_scheduling_states(
        reviewer,
        card,
        SchedulingStates(),
        RwkvIntervalOverride(good=10.5),
        RwkvIntervalOverride(hard=4, good=12.5),
    )

    assert not requests[0].HasField("hard")
    assert requests[0].good == pytest.approx(10.5)
    # an S90 goes only with its button's interval
    assert not requests[0].HasField("hard_s90")
    assert requests[0].good_s90 == pytest.approx(12.5)


def test_rwkv_curve_states_without_backend_use_whole_days() -> None:
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=None))
    card = _rwkv_card(card_id=7, note_id=70, duration_millis=100)
    states = SchedulingStates()
    states.hard.CopyFrom(_normal_review_state(interval=6, fuzz_delta=6))
    states.good.CopyFrom(_normal_review_state(interval=12, fuzz_delta=12))

    updated = rwkv_curve_scheduling_states(
        reviewer, card, states, RwkvIntervalOverride(hard=0.3, good=20.2)
    )

    assert updated.hard.normal.review.scheduled_days == 1
    assert updated.good.normal.review.scheduled_days == 21


def test_rwkv_curve_states_reject_invalid_intervals() -> None:
    requests: list[scheduler_pb2.SchedulingStatesWithIntervalsRequest] = []
    reviewer = _states_backend(requests, SchedulingStates())
    card = _rwkv_card(card_id=7, note_id=70, duration_millis=100)
    for bad in (0.0, -1.0, float("nan"), float("inf")):
        with pytest.raises(ValueError):
            rwkv_curve_scheduling_states(
                reviewer, card, SchedulingStates(), RwkvIntervalOverride(good=bad)
            )
    assert requests == []


def test_unrounded_interval_from_recall_curve_keeps_sub_day_crossings() -> None:
    points = [
        RwkvRecallPoint(elapsed_days=1 / 24, retrievability=0.97),
        RwkvRecallPoint(elapsed_days=6 / 24, retrievability=0.85),
        RwkvRecallPoint(elapsed_days=1.0, retrievability=0.6),
    ]

    unrounded = unrounded_interval_from_recall_curve(
        points, 0.9, max_interval_days=36500
    )

    assert unrounded is not None and 1 / 24 < unrounded < 6 / 24
    # the whole-day variant rounds the same crossing up
    assert interval_from_recall_curve(points, 0.9, max_interval_days=36500) == 1


def _resident_interval_access(
    monkeypatch: pytest.MonkeyPatch,
    backend: object,
) -> None:
    """Route the fast reschedule path at `backend`, bypassing the global state."""

    from contextlib import contextmanager

    @contextmanager
    def access(*, expected_state_token: object = None) -> Iterator[object]:
        yield backend

    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend", backend)
    monkeypatch.setattr(
        rwkv_scheduler, "_try_reviewer_backend_prediction_access", access
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_reviewer_backend_state_generation", lambda b=None: 0
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_reviewer_backend_prediction_access_is_current",
        lambda backend, **kwargs: True,
    )


def test_reschedule_predictions_prefer_resident_current_intervals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins the fast reschedule path: query-only, resident-state predictions."""

    calls: list[list[RwkvReviewInput]] = []

    def predict_current_intervals_inputs_from_warm_up(
        review_inputs: list[RwkvReviewInput],
    ) -> list[RwkvReviewPrediction | None]:
        calls.append(list(review_inputs))
        return [
            RwkvReviewPrediction(
                retrievability=0.5, current_interval=7, current_s90=12
            ),
            None,
        ]

    backend = SimpleNamespace(
        supports_resident_current_intervals=True,
        predict_current_intervals_inputs_from_warm_up=(
            predict_current_intervals_inputs_from_warm_up
        ),
    )
    _resident_interval_access(monkeypatch, backend)
    first = _rwkv_review_input(card_id=1, note_id=10)
    second = _rwkv_review_input(card_id=2, note_id=20)

    predictions = rwkv_scheduler._rwkv_review_current_interval_predictions_for_inputs(
        [(1, first), (2, second)]
    )

    assert calls == [[first, second]]
    assert predictions == [
        RwkvReviewPrediction(retrievability=0.5, current_interval=7, current_s90=12),
        None,
    ]


def test_reschedule_predictions_report_unsupported_resident_intervals(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    review_input = _rwkv_review_input(card_id=1, note_id=10)

    # backend without the capability: never enters the prediction context
    _resident_interval_access(monkeypatch, SimpleNamespace())
    assert isinstance(
        rwkv_scheduler._rwkv_review_current_interval_predictions_for_inputs(
            [(1, review_input)]
        ),
        rwkv_scheduler._ResidentIntervalsUnavailable,
    )

    # backend that claims support but whose runtime declines at call time
    _resident_interval_access(
        monkeypatch,
        SimpleNamespace(
            supports_resident_current_intervals=True,
            predict_current_intervals_inputs_from_warm_up=lambda inputs: None,
        ),
    )
    assert isinstance(
        rwkv_scheduler._rwkv_review_current_interval_predictions_for_inputs(
            [(1, review_input)]
        ),
        rwkv_scheduler._ResidentIntervalsUnavailable,
    )


def test_backend_resident_current_intervals_require_runtime_support() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    review_input = _rwkv_review_input(card_id=1, note_id=10)

    # no runtime support -> None, so the caller falls back to the full path
    assert not backend.supports_resident_current_intervals
    assert backend.predict_current_intervals_inputs_from_warm_up([review_input]) is None

    def predict_current_intervals_many_from_warm_up(
        review_inputs: list[RwkvReviewInput],
    ) -> list[tuple[float, int, float, float]]:
        assert review_inputs == [review_input, review_input, review_input]
        return [(0.5, 7, 12.0, 6.2), (0.4, 0, 0.0, 0.0), (0.0, 0, 0.0, 0.0)]

    runtime.predict_current_intervals_many_from_warm_up = (  # type: ignore[attr-defined]
        predict_current_intervals_many_from_warm_up
    )
    assert backend.supports_resident_current_intervals
    # the first value is the stored curve's recall (spec
    # sched.rwkv-curve-reschedule), never RWKV-Instant's; 0 means no curve
    assert backend.predict_current_intervals_inputs_from_warm_up(
        [review_input, review_input, review_input]
    ) == [
        RwkvReviewPrediction(
            curve_retrievability=0.5,
            current_interval=7,
            current_interval_unrounded=6.2,
            current_s90=12,
        ),
        RwkvReviewPrediction(curve_retrievability=0.4),
        RwkvReviewPrediction(),
    ]
    assert backend.predict_current_intervals_inputs_from_warm_up([]) == []


def test_rust_runtime_current_intervals_map_zero_to_none() -> None:
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    rows: list[tuple[object, ...]] = []

    def predict_current_intervals_many_from_warm_up(
        batch: list[tuple[object, ...]],
    ) -> list[tuple[float, int, float, float]]:
        rows.extend(batch)
        return [(0.5, 7, 12.0, 6.2), (0.0, 0, 0.0, 0.0)]

    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = SimpleNamespace(
        predict_current_intervals_many_from_warm_up=(
            predict_current_intervals_many_from_warm_up
        )
    )
    inputs = [
        _rwkv_review_input(card_id=1, note_id=10),
        _rwkv_review_input(card_id=2, note_id=20),
    ]

    outputs = runtime.predict_current_intervals_many_from_warm_up(inputs)

    assert len(rows) == 2 and rows[0][0] == 1 and rows[1][0] == 2
    assert outputs == [(0.5, 7, 12, 6.2), (None, None, None, None)]


def test_reviewer_rwkv_curve_intervals_go_through_review_fuzz() -> None:
    """Pins spec/scheduling.md#sched.rwkv-curve-fuzz end to end in the reviewer."""

    class Backend:
        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(
                retrievability=0.62,
                interval_overrides=RwkvIntervalOverride(
                    again=1,
                    hard=4,
                    good=9,
                    easy=18,
                ),
            )

    requests: list[scheduler_pb2.SchedulingStatesWithIntervalsRequest] = []

    def scheduling_states_with_intervals(
        request: scheduler_pb2.SchedulingStatesWithIntervalsRequest,
    ) -> SchedulingStates:
        requests.append(request)
        rebuilt = SchedulingStates()
        rebuilt.again.CopyFrom(_normal_review_state(interval=1, fuzz_delta=0))
        rebuilt.hard.CopyFrom(_normal_review_state(interval=5, fuzz_delta=1))
        rebuilt.good.CopyFrom(_normal_review_state(interval=8, fuzz_delta=-1))
        rebuilt.easy.CopyFrom(_normal_review_state(interval=20, fuzz_delta=2))
        return rebuilt

    set_reviewer_backend(Backend())
    reviewer = _rwkv_reviewer()
    reviewer.mw.col._backend = SimpleNamespace(
        scheduling_states_with_intervals=scheduling_states_with_intervals
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.again.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    states.hard.CopyFrom(_normal_review_state(interval=6, fuzz_delta=6))
    states.good.CopyFrom(_normal_review_state(interval=12, fuzz_delta=12))
    states.easy.CopyFrom(_normal_review_state(interval=24, fuzz_delta=24))

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    # the RWKV-Curve targets were sent to the backend for this card...
    assert len(requests) == 1
    assert requests[0].card_id == 1
    assert (
        requests[0].again,
        requests[0].hard,
        requests[0].good,
        requests[0].easy,
    ) == (
        1,
        4,
        9,
        18,
    )
    # ...and the backend's states, fuzz deltas included, are what the reviewer uses
    assert updated.again.normal.review.scheduled_days == 1
    assert updated.again.normal.review.fuzz_delta_days == 0
    assert updated.hard.normal.review.scheduled_days == 5
    assert updated.hard.normal.review.fuzz_delta_days == 1
    assert updated.good.normal.review.scheduled_days == 8
    assert updated.good.normal.review.fuzz_delta_days == -1
    assert updated.easy.normal.review.scheduled_days == 20
    assert updated.easy.normal.review.fuzz_delta_days == 2


def test_reviewer_rwkv_prediction_uses_reviews_of_other_cards() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    card_a = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card_b = _rwkv_card(card_id=2, note_id=20, duration_millis=5678)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))

    before = update_reviewer_scheduling_states(states, reviewer, card_b)
    record_reviewer_answer(reviewer, card_a, ease=3)
    after = update_reviewer_scheduling_states(states, reviewer, card_b)

    assert before.good.normal.review.scheduled_days == 5
    assert after.good.normal.review.scheduled_days == 6
    assert current_reviewer_retrievability(reviewer, card_b) == pytest.approx(0.55)
    diagnostics = current_reviewer_diagnostics(
        reviewer,
        card_b,
        fallback_source="FSRS",
    )
    assert diagnostics is not None
    assert diagnostics.retrievability == pytest.approx(0.55)
    assert diagnostics.retrievability_source == "RWKV"
    assert (
        rwkv_card_info_rows(
            reviewer=reviewer,
            card=card_b,
            fallback_source="FSRS",
        )
        == []
    )
    assert runtime.reviewed == [(1, 3)]
    assert runtime.queries == [
        (2, None, None),
        (2, 1, ("deck", 100, 1)),
    ]
    assert runtime.query_inputs[0].is_query is True
    assert runtime.query_inputs[0].ease is None
    assert runtime.query_inputs[0].duration_millis is None
    assert runtime.query_inputs[0].identity.preset_id == 1000
    assert runtime.query_inputs[0].day_offset == 42
    assert runtime.query_inputs[0].current_normal_state_kind == "review"
    assert runtime.query_inputs[0].current_elapsed_days is None
    assert runtime.answered_inputs[0].is_query is False
    assert runtime.answered_inputs[0].ease == 3
    assert runtime.answered_inputs[0].duration_millis == 1234
    assert runtime.answered_inputs[0].reps == 5
    assert runtime.answered_inputs[0].lapses == 1
    assert states.good.normal.review.scheduled_days == 3


def test_reviewer_rwkv_prediction_overrides_all_grade_intervals_and_s90() -> None:
    class Backend:
        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(
                retrievability=0.62,
                interval_overrides=RwkvIntervalOverride(
                    again=1,
                    hard=4,
                    good=9,
                    easy=18,
                ),
                s90_overrides=RwkvIntervalOverride(
                    again=2,
                    hard=5,
                    good=10,
                    easy=20,
                ),
            )

    set_reviewer_backend(Backend())
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.again.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    states.hard.CopyFrom(_normal_review_state(interval=6, fuzz_delta=6))
    states.good.CopyFrom(_normal_review_state(interval=12, fuzz_delta=12))
    states.easy.CopyFrom(_normal_review_state(interval=24, fuzz_delta=24))
    states.again.normal.review.memory_state.stability = 30
    states.hard.normal.review.memory_state.stability = 60
    states.good.normal.review.memory_state.stability = 120
    states.easy.normal.review.memory_state.stability = 240

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    assert updated is not states
    assert updated.again.normal.review.scheduled_days == 1
    assert updated.hard.normal.review.scheduled_days == 4
    assert updated.good.normal.review.scheduled_days == 9
    assert updated.easy.normal.review.scheduled_days == 18
    assert updated.again.normal.review.memory_state.stability == pytest.approx(2)
    assert updated.hard.normal.review.memory_state.stability == pytest.approx(5)
    assert updated.good.normal.review.memory_state.stability == pytest.approx(10)
    assert updated.easy.normal.review.memory_state.stability == pytest.approx(20)
    assert states.again.normal.review.scheduled_days == 3
    assert states.hard.normal.review.scheduled_days == 6
    assert states.good.normal.review.scheduled_days == 12
    assert states.easy.normal.review.scheduled_days == 24
    diagnostics = current_reviewer_diagnostics(
        reviewer,
        card,
        fallback_source="FSRS",
    )
    assert diagnostics is not None
    assert diagnostics.retrievability == pytest.approx(0.62)
    assert diagnostics.retrievability_source == "RWKV"


def test_live_scheduling_skips_prediction_while_backend_execution_is_busy() -> None:
    class Backend:
        def __init__(self) -> None:
            self.calls = 0

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            self.calls += 1
            return RwkvReviewPrediction(
                interval_overrides=RwkvIntervalOverride(good=30),
            )

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    lock_acquired = threading.Event()
    release_lock = threading.Event()

    def hold_execution_lock() -> None:
        with rwkv_scheduler._reviewer_backend_execution_lock:
            lock_acquired.set()
            assert release_lock.wait(timeout=5)

    thread = threading.Thread(target=hold_execution_lock)
    thread.start()
    try:
        assert lock_acquired.wait(timeout=5)
        updated = update_reviewer_scheduling_states(states, reviewer, card)
    finally:
        release_lock.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert updated is states
    assert backend.calls == 0
    assert states.good.normal.review.scheduled_days == 3


def test_live_scheduling_discards_prediction_after_backend_replacement() -> None:
    class Replacement:
        pass

    replacement = Replacement()

    class Backend:
        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            set_reviewer_backend(cast(Any, replacement))
            return RwkvReviewPrediction(
                interval_overrides=RwkvIntervalOverride(good=30),
            )

    set_reviewer_backend(cast(Any, Backend()))
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    assert updated is states
    assert states.good.normal.review.scheduled_days == 3
    assert rwkv_scheduler._reviewer_backend is replacement


@pytest.mark.parametrize(
    "enforce_grade_order",
    [True, False],
)
def test_reviewer_rwkv_grade_order_setting_is_passed_to_the_curve_computation(
    enforce_grade_order: bool,
) -> None:
    class Backend:
        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(
                retrievability=0.62,
                interval_overrides=RwkvIntervalOverride(
                    again=17,
                    hard=245,
                    good=2,
                    easy=1_035,
                ),
                s90_overrides=RwkvIntervalOverride(
                    again=14,
                    hard=60,
                    good=3,
                    easy=90,
                ),
            )

    set_reviewer_backend(Backend())
    reviewer = _rwkv_reviewer(
        rwkv_review_enforce_grade_order=enforce_grade_order,
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    identity = rwkv_review_identity(reviewer, card)
    assert identity is not None
    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=identity,
        ease=None,
    )
    states = SchedulingStates()
    for rating in ("again", "hard", "good", "easy"):
        getattr(states, rating).CopyFrom(_normal_review_state(interval=1, fuzz_delta=0))

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    assert review_input.enforce_grade_order is enforce_grade_order
    assert tuple(
        getattr(updated, rating).normal.review.scheduled_days
        for rating in ("again", "hard", "good", "easy")
    ) == (17, 245, 2, 1_035)
    assert tuple(
        round(getattr(updated, rating).normal.review.memory_state.stability)
        for rating in ("again", "hard", "good", "easy")
    ) == (14, 60, 3, 90)


def test_rwkv_review_input_uses_preset_desired_retention_for_all_grade_targets() -> (
    None
):
    reviewer = _rwkv_reviewer(preset_desired_retention=0.86)
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=100, preset_id=1000),
        ease=None,
    )

    assert review_input.target_retentions == pytest.approx((0.86, 0.86, 0.86, 0.86))


def test_rwkv_review_input_falls_back_to_deck_desired_retention() -> None:
    reviewer = _rwkv_reviewer(
        resolved_preset_id=None,
        deck_desired_retention=0.82,
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=100, preset_id=1000),
        ease=None,
    )

    assert review_input.target_retentions == pytest.approx((0.82, 0.82, 0.82, 0.82))


def test_rwkv_review_input_encodes_filtered_state_like_training_data() -> None:
    reviewer = _rwkv_reviewer()
    reviewer._v3.states.current.Clear()
    reviewer._v3.states.current.filtered.preview.scheduled_secs = 60
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=100, preset_id=1000),
        ease=3,
    )

    assert review_input.current_state_kind == "filtered"
    assert review_input.card_type == int(rwkv_scheduler.RwkvReviewState.FILTERED)


@pytest.mark.parametrize(
    ("review_kind", "expected_state"),
    [(0, 1), (1, 2), (2, 3), (3, 4), (4, 5), (5, 6)],
)
def test_historical_review_kind_maps_to_training_dataset_state(
    review_kind: int,
    expected_state: int,
) -> None:
    assert rwkv_scheduler._historical_review_state(review_kind) == expected_state


RATED_LEARNING = (3, 0, 2500)
RATED_REVIEW = (3, 1, 2500)
RATED_RELEARNING = (1, 2, 2500)
FORGET = (0, 4, 0)


def _replay_db(revlog: Sequence[tuple[int, int, tuple[int, int, int]]]) -> object:
    """An in-memory collection holding `(review id, card id, kind)` rows.

    The tests below run the replay's real SQL against it, so they pin the one
    implementation of `sched.rwkv-replay-start-row` rather than a Python copy
    of the rule.
    """
    connection = sqlite3.connect(":memory:")
    connection.execute(
        "create table cards (id integer primary key, nid integer, did integer, "
        "odid integer)"
    )
    connection.execute(
        "create table revlog (id integer primary key, cid integer, ease integer, "
        "ivl integer, factor integer, time integer, type integer)"
    )
    for card_id in sorted({card_id for _, card_id, _ in revlog}):
        connection.execute(
            "insert into cards (id, nid, did, odid) values (?, ?, 100, 0)",
            (card_id, card_id * 10),
        )
    for review_id, card_id, (ease, kind, factor) in revlog:
        connection.execute(
            "insert into revlog (id, cid, ease, ivl, factor, time, type) "
            "values (?, ?, ?, 5, ?, 100, ?)",
            (review_id, card_id, ease, factor, kind),
        )

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            return cast(
                list[tuple[object, ...]], connection.execute(sql, args).fetchall()
            )

    return SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=DB())))


def _replay_start_rows(
    reviewer: object,
    *,
    card_ids: Sequence[int] | None = None,
) -> list[tuple[int, int]]:
    """`(review id, state code)` of every replayed row, in replay order."""
    rows = rwkv_scheduler._historical_rwkv_review_rows(reviewer, card_ids=card_ids)
    return [
        (cast(int, row[0]), state)
        for row, state in rwkv_scheduler._retained_historical_review_rows(rows)
    ]


def test_historical_learning_start_resets_and_review_only_history_is_retained() -> None:
    reviewer = _replay_db(
        [
            (1_000, 1, RATED_LEARNING),
            (2_000, 1, RATED_REVIEW),
            (3_000, 1, RATED_LEARNING),
            (4_000, 1, RATED_LEARNING),
            (5_000, 1, RATED_REVIEW),
            (6_000, 2, RATED_REVIEW),
        ]
    )

    assert _replay_start_rows(reviewer) == [
        (3_000, 0),
        (4_000, int(RwkvReviewState.LEARNING)),
        (5_000, int(RwkvReviewState.REVIEW)),
        # Card 2 has no Learning row, so its first rated row is the start row
        # and carries the learn-start state, not REVIEW.
        (6_000, 0),
    ]


def test_historical_fallback_start_row_gets_the_learn_start_state() -> None:
    """A card with no Learning row still gets the learn-start state.

    `sched.rwkv-replay-start-row`: the start row always carries the learn-start
    code, whatever its own kind, so the model sees the same first row it saw in
    training.
    """
    reviewer = _replay_db(
        [
            (1_000, 1, RATED_REVIEW),
            (2_000, 1, RATED_RELEARNING),
            (3_000, 1, RATED_REVIEW),
        ]
    )

    assert _replay_start_rows(reviewer) == [
        (1_000, 0),
        (2_000, int(RwkvReviewState.RELEARNING)),
        (3_000, int(RwkvReviewState.REVIEW)),
    ]


def test_historical_replay_drops_the_rows_before_a_fallback_card_forget() -> None:
    """The Forget cut reaches the Python replay, not only the backend query."""
    reviewer = _replay_db(
        [
            (1_000, 1, RATED_REVIEW),
            (2_000, 1, FORGET),
            (3_000, 1, RATED_REVIEW),
            (4_000, 1, RATED_RELEARNING),
        ]
    )

    assert _replay_start_rows(reviewer) == [
        (3_000, 0),
        (4_000, int(RwkvReviewState.RELEARNING)),
    ]


def test_historical_replay_keeps_a_learning_start_over_a_later_forget() -> None:
    """Rule 1 wins, here as in the backend query."""
    reviewer = _replay_db(
        [
            (1_000, 1, RATED_LEARNING),
            (2_000, 1, RATED_REVIEW),
            (3_000, 1, FORGET),
            (4_000, 1, RATED_REVIEW),
        ]
    )

    assert _replay_start_rows(reviewer) == [
        (1_000, 0),
        (2_000, int(RwkvReviewState.REVIEW)),
        (4_000, int(RwkvReviewState.REVIEW)),
    ]


def test_grade_now_and_the_replay_agree_on_a_forgotten_fallback_card() -> None:
    """The acceptance test for one start rule with one implementation.

    A card with no Learning row and a Forget in the middle must give Grade Now
    and the reviewer's replay the same start row and the same state. Both read
    their rows from `_historical_rwkv_review_rows`, which carries the rule in
    its SQL; Grade Now differs only in filtering to the graded card.
    """
    reviewer = _replay_db(
        [
            (1_000, 1, RATED_REVIEW),
            (2_000, 1, RATED_REVIEW),
            (3_000, 1, FORGET),
            (4_000, 1, RATED_REVIEW),
            (5_000, 1, RATED_RELEARNING),
            (6_000, 2, RATED_LEARNING),
        ]
    )

    replay = [entry for entry in _replay_start_rows(reviewer) if entry[0] < 6_000]
    grade_now = _replay_start_rows(reviewer, card_ids=[1])

    assert replay == grade_now
    assert grade_now == [
        (4_000, 0),
        (5_000, int(RwkvReviewState.RELEARNING)),
    ]

    # The Grade Now history helper reads the same rows and keeps the same start.
    histories = rwkv_scheduler._rwkv_grade_now_card_histories(
        rwkv_scheduler._historical_rwkv_review_rows(reviewer, card_ids=[1])
    )
    assert histories[1].review_count == 2


@pytest.mark.parametrize(
    ("previous_kind", "previous_ease", "expected_state"),
    [
        (1, 1, RwkvReviewState.RELEARNING),
        (1, 3, RwkvReviewState.FILTERED),
        (2, 1, RwkvReviewState.RELEARNING),
        (2, 2, RwkvReviewState.RELEARNING),
        (2, 3, RwkvReviewState.FILTERED),
        (2, 4, RwkvReviewState.FILTERED),
        (0, 3, RwkvReviewState.FILTERED),
        (3, 3, RwkvReviewState.REVIEW),
    ],
)
def test_live_same_day_review_uses_scheduler_valid_synthetic_state(
    previous_kind: int,
    previous_ease: int,
    expected_state: RwkvReviewState,
) -> None:
    reviewer = _rwkv_reviewer()
    previous_id = (42 * 86_400 + 50) * 1000
    reviewer.mw.col.db = SimpleNamespace(
        first=lambda sql, card_id: (previous_id, previous_ease, previous_kind)
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    review_state = rwkv_scheduler._rwkv_review_state_for_live_context(
        reviewer,
        card,
        base_review_state=int(RwkvReviewState.REVIEW),
        answered_at_millis=(42 * 86_400 + 100) * 1000,
    )

    assert review_state == int(expected_state)


def test_live_interday_rwkv_answer_remains_review() -> None:
    reviewer = _rwkv_reviewer()
    previous_id = (41 * 86_400 + 50) * 1000
    reviewer.mw.col.db = SimpleNamespace(first=lambda sql, card_id: (previous_id, 1, 1))
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    review_state = rwkv_scheduler._rwkv_review_state_for_live_context(
        reviewer,
        card,
        base_review_state=int(RwkvReviewState.REVIEW),
        answered_at_millis=(42 * 86_400 + 100) * 1000,
    )

    assert review_state == int(RwkvReviewState.REVIEW)


def test_live_review_after_explicit_filtered_answer_respects_scheduler_state() -> None:
    reviewer = _rwkv_reviewer()
    previous_id = (42 * 86_400 + 50) * 1000
    reviewer.mw.col.db = SimpleNamespace(first=lambda sql, card_id: (previous_id, 3, 3))
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    review_state = rwkv_scheduler._rwkv_review_state_for_live_context(
        reviewer,
        card,
        base_review_state=int(RwkvReviewState.REVIEW),
        answered_at_millis=(42 * 86_400 + 100) * 1000,
    )

    assert review_state == int(RwkvReviewState.REVIEW)


def test_rwkv_review_input_uses_exact_elapsed_for_review_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 42 * 86_400 + 100
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: float(now))
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(
        card_id=1,
        note_id=10,
        duration_millis=1234,
        last_review_time=now - 30,
    )

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=100, preset_id=1000),
        ease=None,
    )

    assert review_input.current_elapsed_days == 0
    assert review_input.current_elapsed_seconds == 30


def test_rwkv_review_input_uses_exact_elapsed_for_filtered_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 42 * 86_400 + 100
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: float(now))
    reviewer = _rwkv_reviewer()
    reviewer._v3.states.current.Clear()
    reviewer._v3.states.current.filtered.rescheduling.original_state.review.elapsed_days = 7
    card = _rwkv_card(
        card_id=1,
        note_id=10,
        duration_millis=1234,
        last_review_time=now - 30,
    )

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(
            card_id=1,
            note_id=10,
            deck_id=100,
            preset_id=1000,
        ),
        ease=None,
    )

    assert review_input.card_type == 4
    assert review_input.current_state_kind == "filtered"
    assert review_input.current_normal_state_kind is None
    assert review_input.current_elapsed_days == 0
    assert review_input.current_elapsed_seconds == 30


# Pins spec/scheduling.md#sched.rwkv-exact-elapsed: a learning card's elapsed
# time is the time since its last review, not since the step came due.
def test_rwkv_review_input_uses_exact_elapsed_for_learning_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 42 * 86_400 + 100
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: float(now))
    reviewer = _rwkv_reviewer()
    reviewer._v3.states.current.Clear()
    # the state counts from the card's due time: 30 seconds, not 90
    reviewer._v3.states.current.normal.learning.elapsed_secs = 30
    card = _rwkv_card(
        card_id=1,
        note_id=10,
        duration_millis=1234,
        last_review_time=now - 90,
    )
    card.type = 1
    card.queue = 1

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=100, preset_id=1000),
        ease=None,
    )

    assert review_input.card_type == int(RwkvReviewState.LEARNING)
    assert review_input.current_elapsed_days == 0
    assert review_input.current_elapsed_seconds == 90


def test_rwkv_review_input_keeps_state_elapsed_for_learning_without_history(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 42 * 86_400 + 100
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: float(now))
    reviewer = _rwkv_reviewer()
    reviewer._v3.states.current.Clear()
    reviewer._v3.states.current.normal.learning.elapsed_secs = 300

    class DB:
        def first(self, sql: str, card_id: int) -> None:
            return None

    reviewer.mw.col.db = DB()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card.type = 1
    card.queue = 1

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=100, preset_id=1000),
        ease=None,
    )

    assert review_input.current_elapsed_days is None
    assert review_input.current_elapsed_seconds == 300


def test_rwkv_review_input_falls_back_to_latest_eligible_review_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = 42 * 86_400 + 100
    previous_review_time = 41 * 86_400 + 100
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: float(now))
    reviewer = _rwkv_reviewer()

    class DB:
        def first(self, sql: str, card_id: int) -> tuple[int, int, int]:
            assert "from revlog" in sql
            assert card_id == 1
            return previous_review_time * 1000, 3, 1

    reviewer.mw.col.db = DB()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(
            card_id=1,
            note_id=10,
            deck_id=100,
            preset_id=1000,
        ),
        ease=None,
    )

    assert review_input.card_type == 2
    assert review_input.current_elapsed_days == 1
    assert review_input.current_elapsed_seconds == 86_400


def test_rwkv_review_input_uses_card_creation_elapsed_for_new_cards() -> None:
    reviewer = _rwkv_reviewer(rwkv_review_first_review_elapsed_from_card_creation=True)
    reviewer._v3.states.current.normal.new.SetInParent()
    card = _rwkv_card(
        card_id=(42 * 86_400 + 100 - 90_000) * 1000,
        note_id=10,
        duration_millis=1234,
    )
    card.type = 0
    card.queue = 0

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(
            card_id=card.id,
            note_id=10,
            deck_id=100,
            preset_id=1000,
        ),
        ease=None,
    )

    assert review_input.current_normal_state_kind == "new"
    assert review_input.current_elapsed_days == 1
    assert review_input.current_elapsed_seconds == 90_000


def test_rwkv_first_learning_answer_does_not_store_card_creation_elapsed() -> None:
    query = replace(
        _rwkv_review_input(card_id=1, note_id=10),
        is_query=True,
        ease=None,
        duration_millis=None,
        card_type=int(RwkvReviewState.LEARN_START),
        current_elapsed_days=3,
        current_elapsed_seconds=3 * 86_400,
    )
    answer = replace(query, is_query=False, ease=3, duration_millis=1234)

    state_update = rwkv_scheduler._rwkv_state_update_input(answer)

    assert query.current_elapsed_days == 3
    assert query.current_elapsed_seconds == 3 * 86_400
    assert state_update.current_elapsed_days == -1
    assert state_update.current_elapsed_seconds == -1


def test_rwkv_later_learning_answer_preserves_elapsed_time() -> None:
    answer = replace(
        _rwkv_review_input(card_id=1, note_id=10),
        is_query=False,
        ease=3,
        duration_millis=1234,
        card_type=int(RwkvReviewState.LEARNING),
        current_elapsed_days=0,
        current_elapsed_seconds=600,
    )

    assert rwkv_scheduler._rwkv_state_update_input(answer) is answer


# Pins spec/deck-options.md#deck-options.rwkv-fixed-settings
def test_rwkv_review_input_uses_card_creation_even_if_stored_off() -> None:
    reviewer = _rwkv_reviewer(rwkv_review_first_review_elapsed_from_card_creation=False)
    reviewer._v3.states.current.normal.new.SetInParent()
    card = _rwkv_card(
        card_id=(42 * 86_400 + 100 - 90_000) * 1000,
        note_id=10,
        duration_millis=1234,
    )
    card.type = 0
    card.queue = 0

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(
            card_id=card.id,
            note_id=10,
            deck_id=100,
            preset_id=1000,
        ),
        ease=None,
    )

    assert review_input.current_normal_state_kind == "new"
    # the time since the card was created, although the preset stores off
    assert review_input.current_elapsed_days == 1
    assert review_input.current_elapsed_seconds == 90_000


def test_rwkv_stats_graph_review_input_uses_exact_elapsed_seconds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: 10_000.0)
    card = rwkv_scheduler.RwkvStatsGraphCard(
        id=1,
        nid=10,
        did=100,
        odid=0,
        type=2,
        queue=2,
        due=50,
        odue=0,
        ivl=4,
        factor=2500,
        reps=5,
        lapses=1,
        last_review_time=9_970,
    )

    review_input = rwkv_scheduler._rwkv_review_input_for_stats_graph_card(
        card=card,
        deck_config={"id": 1000, "rwkvReviewEnabled": True},
        timing=SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400),
    )

    assert review_input is not None
    assert review_input.current_elapsed_seconds == 30


def test_record_reviewer_answer_does_not_write_card_s90_separately() -> None:
    class Backend:
        def __init__(self) -> None:
            self.answers: list[tuple[int, int]] = []

        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            self.answers.append((card.id, ease))

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    rwkv_scheduler._reviewer_backend_warmup_states[
        (id(backend), id(reviewer.mw.col))
    ] = None
    reviewer.mw.col.update_card = lambda card, skip_undo_entry=False: pytest.fail(
        "unexpected card update"
    )
    reviewer.mw.col.db = SimpleNamespace(
        execute=lambda *args, **kwargs: pytest.fail("unexpected DB execute"),
        executemany=lambda *args, **kwargs: pytest.fail("unexpected DB executemany"),
        scalar=lambda *args, **kwargs: pytest.fail("unexpected DB scalar"),
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card.load = lambda: pytest.fail("unexpected card reload")
    reviewer._rwkv_review_prediction = RwkvReviewerPrediction(
        card_id=1,
        retrievability=0.62,
        review_enabled=True,
        interval_override_used=True,
        s90_overrides=RwkvIntervalOverride(
            again=2,
            hard=5,
            good=10,
            easy=20,
        ),
    )

    record_reviewer_answer(reviewer, card, ease=4)

    assert backend.answers == [(1, 4)]


def test_set_answer_rwkv_metadata_sets_retrievability_and_selected_s90() -> None:
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    answer = SimpleNamespace()
    reviewer._rwkv_review_prediction = RwkvReviewerPrediction(
        card_id=1,
        retrievability=0.62,
        review_enabled=True,
        interval_override_used=True,
        s90_overrides=RwkvIntervalOverride(
            again=2,
            hard=5,
            good=10,
            easy=20,
        ),
    )

    rwkv_scheduler.set_answer_rwkv_metadata(answer, reviewer, card, ease=4)

    assert answer.rwkv_s90 == pytest.approx(20)
    assert answer.rwkv_retrievability == pytest.approx(0.62)
    assert answer.rwkv_review_kind == 1


def _curve_prediction(card_id: int = 1) -> RwkvReviewerPrediction:
    return RwkvReviewerPrediction(
        card_id=card_id,
        retrievability=0.62,
        review_enabled=True,
        interval_override_used=True,
        s90_overrides=RwkvIntervalOverride(again=2, hard=5, good=10, easy=20),
    )


# Pins spec/scheduling.md#sched.rwkv-curve-buttons-wait: a prediction serves
# one answer; a later showing of the card cannot reuse its S90.
def test_set_answer_rwkv_metadata_clears_the_prediction() -> None:
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    reviewer._rwkv_review_prediction = _curve_prediction()

    rwkv_scheduler.set_answer_rwkv_metadata(SimpleNamespace(), reviewer, card, ease=4)
    again = SimpleNamespace()
    rwkv_scheduler.set_answer_rwkv_metadata(again, reviewer, card, ease=4)

    assert reviewer._rwkv_review_prediction is None
    assert not hasattr(again, "rwkv_s90")
    assert rwkv_scheduler.answer_intervals_pending(reviewer, card)


# Pins spec/scheduling.md#sched.rwkv-curve-buttons-wait
def test_answer_intervals_pending_until_rwkv_curve_gives_the_intervals() -> None:
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    assert rwkv_scheduler.answer_intervals_pending(reviewer, card)
    reviewer._rwkv_review_prediction = _curve_prediction(card_id=2)
    assert rwkv_scheduler.answer_intervals_pending(reviewer, card)
    reviewer._rwkv_review_prediction = replace(
        _curve_prediction(), interval_override_used=False
    )
    assert rwkv_scheduler.answer_intervals_pending(reviewer, card)
    reviewer._rwkv_review_prediction = _curve_prediction()
    assert not rwkv_scheduler.answer_intervals_pending(reviewer, card)

    # a preview in a filtered deck without rescheduling has no intervals
    reviewer._rwkv_review_prediction = None
    reviewer._v3.states.current.Clear()
    reviewer._v3.states.current.filtered.preview.scheduled_secs = 60
    assert not rwkv_scheduler.answer_intervals_pending(reviewer, card)

    # FSRS-7 and RWKV-Instant presets never wait
    for fsrs_or_instant in (
        _rwkv_reviewer(rwkv_review_enabled=False),
        _rwkv_reviewer(
            rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
        ),
    ):
        assert not rwkv_scheduler.answer_intervals_pending(fsrs_or_instant, card)


def test_answer_intervals_unavailable_only_when_rwkv_curve_answered() -> None:
    """Pins spec/scheduling.md#sched.rwkv-curve-buttons-wait: a prediction with
    no interval for a button is permanent, so the reviewer says so at once."""
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    # no prediction yet: the wait can still end
    assert not rwkv_scheduler.answer_intervals_unavailable(reviewer, card)
    # a prediction of another card says nothing about this one
    reviewer._rwkv_review_prediction = _curve_prediction(card_id=2)
    assert not rwkv_scheduler.answer_intervals_unavailable(reviewer, card)
    # RWKV-Curve answered and gave no interval for a button
    reviewer._rwkv_review_prediction = replace(
        _curve_prediction(), interval_override_used=False
    )
    assert rwkv_scheduler.answer_intervals_unavailable(reviewer, card)
    # the intervals arrived
    reviewer._rwkv_review_prediction = _curve_prediction()
    assert not rwkv_scheduler.answer_intervals_unavailable(reviewer, card)

    # FSRS-7 and RWKV-Instant presets never wait, so they never report this
    for fsrs_or_instant in (
        _rwkv_reviewer(rwkv_review_enabled=False),
        _rwkv_reviewer(
            rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
        ),
    ):
        fsrs_or_instant._rwkv_review_prediction = replace(
            _curve_prediction(), interval_override_used=False
        )
        assert not rwkv_scheduler.answer_intervals_unavailable(fsrs_or_instant, card)


def test_the_answer_button_wait_can_restore_the_resident_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-curve-buttons-wait: the waiting
    buttons restore RWKV-Curve's state; only asking again never ends the
    wait, because the other review-time restore runs after an answer."""
    reviewer = _rwkv_reviewer()
    prepared: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_review",
        lambda target: prepared.append(target) or True,
    )

    assert rwkv_scheduler.prepare_reviewer_backend_for_answer_buttons(reviewer)

    assert prepared == [reviewer]


# Pins spec/scheduling.md#sched.rwkv-curve-buttons-wait: a failed prediction
# leaves no stored prediction, so the buttons wait instead of showing FSRS's.
def test_failed_rwkv_prediction_leaves_the_buttons_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    reviewer._rwkv_review_prediction = _curve_prediction()
    states = SchedulingStates()
    states.CopyFrom(reviewer._v3.states)
    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend", None)

    returned = rwkv_scheduler.update_reviewer_scheduling_states(states, reviewer, card)

    assert returned is states
    assert reviewer._rwkv_review_prediction is None
    assert rwkv_scheduler.answer_intervals_pending(reviewer, card)


def test_error_building_rwkv_curve_states_leaves_the_buttons_waiting() -> None:
    """Pins spec/scheduling.md#sched.rwkv-curve-buttons-wait: when building the
    answer states from RWKV-Curve's intervals fails, no prediction is kept, so
    the buttons wait and no answer stores RWKV's S90 with FSRS-7's states."""

    class Backend:
        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(
                retrievability=0.62,
                interval_overrides=RwkvIntervalOverride(
                    again=1, hard=4, good=9, easy=18
                ),
                s90_overrides=RwkvIntervalOverride(again=2, hard=5, good=10, easy=19),
            )

    def failing_build(
        request: scheduler_pb2.SchedulingStatesWithIntervalsRequest,
    ) -> SchedulingStates:
        raise RuntimeError("backend error while building the states")

    set_reviewer_backend(Backend())
    reviewer = _rwkv_reviewer()
    reviewer.mw.col._backend = SimpleNamespace(
        scheduling_states_with_intervals=failing_build
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.CopyFrom(reviewer._v3.states)

    returned = rwkv_scheduler.update_reviewer_scheduling_states(states, reviewer, card)

    assert returned is states
    assert rwkv_scheduler.answer_intervals_pending(reviewer, card)
    answer = SimpleNamespace(answered_at_millis=0)
    rwkv_scheduler.set_answer_rwkv_metadata(answer, reviewer, card, ease=3)
    assert not hasattr(answer, "rwkv_s90")


def test_set_answer_rwkv_metadata_persists_same_day_relearning_kind() -> None:
    reviewer = _rwkv_reviewer()
    previous_id = (42 * 86_400 + 50) * 1000
    reviewer.mw.col.db = SimpleNamespace(first=lambda sql, card_id: (previous_id, 1, 1))
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    answer = SimpleNamespace(answered_at_millis=(42 * 86_400 + 100) * 1000)

    rwkv_scheduler.set_answer_rwkv_metadata(answer, reviewer, card, ease=3)

    assert answer.rwkv_review_kind == 2
    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=100, preset_id=1000),
        ease=3,
    )
    assert review_input.card_type == int(RwkvReviewState.RELEARNING)
    assert review_input.card_queue == int(rwkv_scheduler.QUEUE_TYPE_DAY_LEARN_RELEARN)
    assert review_input.current_normal_state_kind == "relearning"


def test_failed_answer_retry_replaces_pending_rwkv_input() -> None:
    reviewer = _rwkv_reviewer()
    previous_id = (40 * 86_400 + 100) * 1000
    reviewer.mw.col.db = SimpleNamespace(first=lambda sql, card_id: (previous_id, 3, 0))
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1_234)

    rwkv_scheduler.set_answer_rwkv_metadata(
        SimpleNamespace(answered_at_millis=(42 * 86_400 + 50) * 1000),
        reviewer,
        card,
        ease=3,
    )

    # Simulate an answer operation failure followed by a retry after card changes.
    card.did = 200
    card.due = 75
    rwkv_scheduler.set_answer_rwkv_metadata(
        SimpleNamespace(answered_at_millis=(42 * 86_400 + 100) * 1000),
        reviewer,
        card,
        ease=3,
    )

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=200),
        ease=3,
    )
    assert review_input.identity.deck_id == 200
    assert review_input.card_due == 75


def test_ineligible_answer_retry_clears_pending_rwkv_input() -> None:
    reviewer = _rwkv_reviewer()
    previous_id = (40 * 86_400 + 100) * 1000
    reviewer.mw.col.db = SimpleNamespace(first=lambda sql, card_id: (previous_id, 3, 0))
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1_234)

    rwkv_scheduler.set_answer_rwkv_metadata(
        SimpleNamespace(answered_at_millis=(42 * 86_400 + 50) * 1000),
        reviewer,
        card,
        ease=3,
    )

    card.did = 200
    card.due = 75
    reviewer.mw.col.decks.config_dict_for_deck_id = lambda deck_id: {
        "id": deck_id * 10,
        "rwkvReviewEnabled": deck_id == 100,
    }
    rwkv_scheduler.set_answer_rwkv_metadata(
        SimpleNamespace(answered_at_millis=(42 * 86_400 + 100) * 1000),
        reviewer,
        card,
        ease=3,
    )

    review_input = rwkv_review_input(
        reviewer=reviewer,
        card=card,
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=200),
        ease=3,
    )
    assert review_input.identity.deck_id == 200
    assert review_input.card_due == 75


def test_live_answer_after_card_reload_matches_historical_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    previous_review_id = (40 * 86_400 + 100) * 1000 + 123
    answered_at_millis = (42 * 86_400 + 100) * 1000 + 987
    raw_duration_millis = 9_000
    persisted_duration_millis = 5_000
    monkeypatch.setattr(
        rwkv_scheduler.time,
        "time",
        lambda: answered_at_millis / 1000,
    )
    rows: list[tuple[object, ...]] = [
        (
            previous_review_id,
            1,
            10,
            100,
            3,
            1_234,
            0,
            4,
            2_500,
            # The query's `is_learning_start`.
            1,
        ),
    ]

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert "from revlog r" in sql
            assert args == ()
            return list(rows)

        def first(self, sql: str, card_id: int) -> tuple[int, int, int]:
            assert "from revlog" in sql
            assert card_id == 1
            row = rows[-1]
            return int(row[0]), int(row[4]), int(row[6])

    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = DB()
    rwkv_scheduler._reviewer_backend_warmup_states[
        (id(backend), id(reviewer.mw.col))
    ] = None
    card = _rwkv_card(
        card_id=1,
        note_id=10,
        duration_millis=raw_duration_millis,
        last_review_time=previous_review_id // 1000,
    )
    card.time_limit = lambda: persisted_duration_millis
    answer = SimpleNamespace(
        answered_at_millis=answered_at_millis,
        milliseconds_taken=raw_duration_millis,
    )

    rwkv_scheduler.set_answer_rwkv_metadata(answer, reviewer, card, ease=3)

    assert runtime.answered_inputs == []
    rows.append(
        (
            answered_at_millis,
            1,
            10,
            100,
            3,
            persisted_duration_millis,
            1,
            5,
            2_400,
            # Not the start row: the card already has one.
            0,
        )
    )
    # Simulate Card.load() after the answer operation has persisted the new row.
    card.last_review_time = answered_at_millis // 1000
    card.time_taken = lambda capped=True: raw_duration_millis + 2_000
    card.ivl = 5
    card.factor = 2_400
    card.reps = 6

    record_reviewer_answer(reviewer, card, ease=3)

    live = runtime.answered_inputs[-1]
    rebuilt = rwkv_scheduler._historical_rwkv_review_inputs(reviewer).reviews[-1]
    assert (
        live.identity,
        live.ease,
        live.duration_millis,
        live.card_type,
        live.day_offset,
        live.current_elapsed_days,
        live.current_elapsed_seconds,
    ) == (
        rebuilt.identity,
        rebuilt.ease,
        rebuilt.duration_millis,
        rebuilt.card_type,
        rebuilt.day_offset,
        rebuilt.current_elapsed_days,
        rebuilt.current_elapsed_seconds,
    )
    assert live.duration_millis == persisted_duration_millis
    assert (live.current_elapsed_days, live.current_elapsed_seconds) == (2, 172_800)


def test_live_synthetic_filtered_state_chains_within_reviewer_session() -> None:
    reviewer = _rwkv_reviewer()
    first_id = (42 * 86_400 + 50) * 1000
    second_id = (42 * 86_400 + 100) * 1000
    latest = [(first_id, 3, 1)]
    reviewer.mw.col.db = SimpleNamespace(first=lambda sql, card_id: latest[0])
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    first_answer = SimpleNamespace(answered_at_millis=second_id)

    rwkv_scheduler.set_answer_rwkv_metadata(first_answer, reviewer, card, ease=3)
    record_reviewer_answer(reviewer, card, ease=3)

    assert first_answer.rwkv_review_kind == 3
    latest[0] = (second_id, 3, 3)
    next_answer = SimpleNamespace(answered_at_millis=second_id + 1_000)
    rwkv_scheduler.set_answer_rwkv_metadata(next_answer, reviewer, card, ease=3)
    assert next_answer.rwkv_review_kind == 3


def test_stateful_reviewer_backend_batches_runtime_predictions() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.batch_requests: list[RwkvReviewPredictionRequest] = []

        def predict_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction]:
            self.batch_requests.extend(requests)
            return [
                RwkvReviewPrediction(
                    retrievability=0.10 * request.review_input.identity.card_id,
                    interval_overrides=RwkvIntervalOverride(
                        again=7 + request.review_input.identity.card_id,
                        hard=8 + request.review_input.identity.card_id,
                        good=10 + request.review_input.identity.card_id,
                        easy=14 + request.review_input.identity.card_id,
                    ),
                )
                for request in requests
            ]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviewer = _rwkv_reviewer()
    card_a = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card_b = _rwkv_card(card_id=2, note_id=20, duration_millis=5678)
    card_c = _rwkv_card(card_id=3, note_id=30, duration_millis=6789)
    backend.review_answered(reviewer=reviewer, card=card_a, ease=3)

    predictions = backend.predict_reviews(
        [
            RwkvReviewCandidate(reviewer=reviewer, card=card_b),
            RwkvReviewCandidate(reviewer=reviewer, card=card_c),
        ]
    )

    assert [prediction.retrievability for prediction in predictions if prediction] == [
        pytest.approx(0.20),
        pytest.approx(0.30),
    ]
    first, second = [prediction for prediction in predictions if prediction]
    assert first.interval_overrides == RwkvIntervalOverride(
        again=9,
        hard=10,
        good=12,
        easy=16,
    )
    assert second.interval_overrides == RwkvIntervalOverride(
        again=10,
        hard=11,
        good=13,
        easy=17,
    )
    assert runtime.queries == []
    assert [
        (
            request.review_input.identity.card_id,
            request.review_input.is_query,
            request.global_state,
            request.deck_state,
        )
        for request in runtime.batch_requests
    ] == [
        (2, True, 1, ("deck", 100, 1)),
        (3, True, 1, ("deck", 100, 1)),
    ]


def test_stateful_reviewer_backend_caches_batch_query_predictions() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.batch_card_ids: list[list[int]] = []

        def predict_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction]:
            self.batch_card_ids.append(
                [request.review_input.identity.card_id for request in requests]
            )
            return [
                RwkvReviewPrediction(
                    retrievability=0.10 * request.review_input.identity.card_id,
                    interval_overrides=RwkvIntervalOverride(
                        good=10 + request.review_input.identity.card_id
                    ),
                )
                for request in requests
            ]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviewer = _rwkv_reviewer()
    candidates = [
        RwkvReviewCandidate(
            reviewer=reviewer,
            card=_rwkv_card(card_id=2, note_id=20, duration_millis=5678),
        ),
        RwkvReviewCandidate(
            reviewer=reviewer,
            card=_rwkv_card(card_id=3, note_id=30, duration_millis=6789),
        ),
    ]

    first = backend.predict_reviews(candidates)
    second = backend.predict_reviews(candidates)

    assert [prediction.retrievability for prediction in first if prediction] == [
        pytest.approx(0.20),
        pytest.approx(0.30),
    ]
    assert [prediction.retrievability for prediction in second if prediction] == [
        pytest.approx(0.20),
        pytest.approx(0.30),
    ]
    assert runtime.batch_card_ids == [[2, 3]]


def test_rwkv_review_scores_batches_only_prediction_cache_misses() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.batch_card_ids: list[list[int]] = []

        def predict_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction]:
            self.batch_card_ids.append(
                [request.review_input.identity.card_id for request in requests]
            )
            return [
                RwkvReviewPrediction(
                    retrievability=0.10 * request.review_input.identity.card_id,
                )
                for request in requests
            ]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    card_a = _rwkv_card(card_id=2, note_id=20, duration_millis=2345)
    card_b = _rwkv_card(card_id=3, note_id=30, duration_millis=3456)
    card_c = _rwkv_card(card_id=4, note_id=40, duration_millis=4567)

    backend.predict_reviews(
        [
            RwkvReviewCandidate(reviewer=reviewer, card=card_a),
            RwkvReviewCandidate(reviewer=reviewer, card=card_c),
        ]
    )
    runtime.batch_card_ids.clear()

    scores = rwkv_scheduler._rwkv_review_scores_for_candidates(
        [
            RwkvReviewCandidate(reviewer=reviewer, card=card_a),
            RwkvReviewCandidate(reviewer=reviewer, card=card_b),
            RwkvReviewCandidate(reviewer=reviewer, card=card_c),
        ],
        batch_size=1,
    )

    assert scores == [
        (2, pytest.approx(0.20)),
        (3, pytest.approx(0.30)),
        (4, pytest.approx(0.40)),
    ]
    assert runtime.batch_card_ids == [[3]]


def test_rwkv_review_scores_use_retrievability_only_batch_path() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.retrievability_card_ids: list[list[int]] = []

        def predict_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction]:
            raise AssertionError("score-only batches should not use full predictions")

        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.retrievability_card_ids.append(
                [request.review_input.identity.card_id for request in requests]
            )
            return [
                0.10 * request.review_input.identity.card_id for request in requests
            ]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()

    scores = rwkv_scheduler._rwkv_review_scores_for_candidates(
        [
            RwkvReviewCandidate(
                reviewer=reviewer,
                card=_rwkv_card(card_id=2, note_id=20, duration_millis=2345),
            ),
            RwkvReviewCandidate(
                reviewer=reviewer,
                card=_rwkv_card(card_id=3, note_id=30, duration_millis=3456),
            ),
        ],
        batch_size=512,
    )

    assert scores == [
        (2, pytest.approx(0.20)),
        (3, pytest.approx(0.30)),
    ]
    assert runtime.retrievability_card_ids == [[2, 3]]


def test_rwkv_review_input_scores_use_resident_state_and_cache() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.resident_card_ids: list[list[int]] = []

        def predict_retrievability_many_from_warm_up(
            self,
            review_inputs: list[RwkvReviewInput],
        ) -> list[float]:
            card_ids = [review_input.identity.card_id for review_input in review_inputs]
            self.resident_card_ids.append(card_ids)
            return [0.10 * card_id for card_id in card_ids]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    inputs = [
        (2, _rwkv_review_input(card_id=2, note_id=20)),
        (3, _rwkv_review_input(card_id=3, note_id=30)),
    ]

    first = rwkv_scheduler._rwkv_review_scores_for_inputs(inputs, batch_size=1)
    second = rwkv_scheduler._rwkv_review_scores_for_inputs(inputs, batch_size=1)

    assert first == [(2, pytest.approx(0.20)), (3, pytest.approx(0.30))]
    assert second == first
    assert runtime.resident_card_ids == [[2, 3]]


def test_rwkv_current_retrievability_requests_use_resident_state() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.resident_card_ids: list[list[int]] = []
            self.serialized_card_ids: list[list[int]] = []

        def predict_retrievability_many_from_warm_up(
            self,
            review_inputs: list[RwkvReviewInput],
        ) -> list[float]:
            card_ids = [review_input.identity.card_id for review_input in review_inputs]
            self.resident_card_ids.append(card_ids)
            return [0.10 * card_id for card_id in card_ids]

        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            card_ids = [request.review_input.identity.card_id for request in requests]
            self.serialized_card_ids.append(card_ids)
            return [0.20 * card_id for card_id in card_ids]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    review_input = _rwkv_review_input(card_id=2, note_id=20)
    request = backend._prediction_request(review_input.identity, review_input)

    current = backend.predict_retrievability_requests([request])
    snapshot = backend.predict_retrievability_requests(
        [replace(request, card_state=b"older-state")]
    )

    assert [prediction.retrievability for prediction in current] == [
        pytest.approx(0.20)
    ]
    assert [prediction.retrievability for prediction in snapshot] == [
        pytest.approx(0.40)
    ]
    assert runtime.resident_card_ids == [[2]]
    assert runtime.serialized_card_ids == [[2]]


def test_rwkv_review_scores_upscale_default_retrievability_batch_size() -> None:
    assert rwkv_scheduler._rwkv_retrievability_batch_size(512) == 2048
    assert rwkv_scheduler._rwkv_retrievability_batch_size(8192) == 8192

    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.retrievability_card_ids: list[list[int]] = []

        def predict_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction]:
            raise AssertionError("score-only batches should not use full predictions")

        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.retrievability_card_ids.append(
                [request.review_input.identity.card_id for request in requests]
            )
            return [0.50 for _ in requests]

    def candidates(count: int) -> list[RwkvReviewCandidate]:
        reviewer = _rwkv_reviewer()
        return [
            RwkvReviewCandidate(
                reviewer=reviewer,
                card=_rwkv_card(
                    card_id=card_id,
                    note_id=card_id * 10,
                    duration_millis=1000 + card_id,
                ),
            )
            for card_id in range(1, count + 1)
        ]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)

    scores = rwkv_scheduler._rwkv_review_scores_for_candidates(
        candidates(600),
        batch_size=512,
    )

    assert len(scores) == 600
    assert runtime.retrievability_card_ids == [list(range(1, 601))]

    runtime.retrievability_card_ids.clear()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    scores = rwkv_scheduler._rwkv_review_scores_for_candidates(
        candidates(130),
        batch_size=64,
    )

    assert len(scores) == 130
    assert runtime.retrievability_card_ids == [
        list(range(1, 65)),
        list(range(65, 129)),
        [129, 130],
    ]


def test_rwkv_retrievability_batches_do_not_populate_prediction_cache() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.retrievability_card_ids: list[list[int]] = []

        def predict_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction]:
            raise AssertionError("score-only batches should not use full predictions")

        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            card_ids = [request.review_input.identity.card_id for request in requests]
            self.retrievability_card_ids.append(card_ids)
            return [0.10 * card_id for card_id in card_ids]

    reviewer = _rwkv_reviewer()
    candidates = [
        RwkvReviewCandidate(
            reviewer=reviewer,
            card=_rwkv_card(card_id=2, note_id=20, duration_millis=2345),
        ),
        RwkvReviewCandidate(
            reviewer=reviewer,
            card=_rwkv_card(card_id=3, note_id=30, duration_millis=3456),
        ),
    ]
    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)

    first = rwkv_scheduler._rwkv_review_scores_for_candidates(
        candidates,
        batch_size=512,
    )
    second = rwkv_scheduler._rwkv_review_scores_for_candidates(
        candidates,
        batch_size=512,
    )

    assert first == [(2, pytest.approx(0.20)), (3, pytest.approx(0.30))]
    assert second == first
    assert runtime.retrievability_card_ids == [[2, 3], [2, 3]]


def test_rwkv_retrievability_batch_cache_does_not_hide_full_intervals() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.full_card_ids: list[list[int]] = []
            self.retrievability_card_ids: list[list[int]] = []

        def predict_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction]:
            card_ids = [request.review_input.identity.card_id for request in requests]
            self.full_card_ids.append(card_ids)
            return [
                RwkvReviewPrediction(
                    retrievability=0.10 * card_id,
                    interval_overrides=RwkvIntervalOverride(
                        again=1,
                        hard=2,
                        good=10 + card_id,
                        easy=20 + card_id,
                    ),
                )
                for card_id in card_ids
            ]

        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            card_ids = [request.review_input.identity.card_id for request in requests]
            self.retrievability_card_ids.append(card_ids)
            return [0.10 * card_id for card_id in card_ids]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    candidate = RwkvReviewCandidate(
        reviewer=reviewer,
        card=_rwkv_card(card_id=2, note_id=20, duration_millis=2345),
    )

    scores = rwkv_scheduler._rwkv_review_scores_for_candidates(
        [candidate],
        batch_size=512,
    )
    prediction = backend.predict_reviews([candidate])[0]

    assert scores == [(2, pytest.approx(0.20))]
    assert prediction is not None
    assert prediction.interval_overrides.good == 12
    assert runtime.retrievability_card_ids == [[2]]
    assert runtime.full_card_ids == [[2]]


def test_stateful_reviewer_backend_clears_prediction_cache_after_answer() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviewer = _rwkv_reviewer()
    reviewed_card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    queried_card = _rwkv_card(card_id=2, note_id=20, duration_millis=5678)

    before = backend.predict_review(reviewer=reviewer, card=queried_card)
    cached_before = backend.predict_review(reviewer=reviewer, card=queried_card)
    backend.review_answered(reviewer=reviewer, card=reviewed_card, ease=3)
    after = backend.predict_review(reviewer=reviewer, card=queried_card)

    assert before is not None
    assert cached_before is not None
    assert after is not None
    assert before.retrievability == pytest.approx(0.45)
    assert cached_before.retrievability == pytest.approx(0.45)
    assert after.retrievability == pytest.approx(0.55)
    assert runtime.queries == [
        (2, None, None),
        (2, 1, ("deck", 100, 1)),
    ]


def test_stateful_reviewer_backend_reuses_curve_prediction_after_undo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.full_prediction_batches: list[list[int]] = []

        def predict_many(
            self,
            requests: Sequence[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction | None]:
            self.full_prediction_batches.append(
                [request.review_input.identity.card_id for request in requests]
            )
            return [
                self.review(
                    review_input=request.review_input,
                    card_state=request.card_state,
                    note_state=request.note_state,
                    deck_state=request.deck_state,
                    preset_state=request.preset_state,
                    global_state=request.global_state,
                ).prediction
                for request in requests
            ]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    counter = _UndoCounter(reviewer)
    card = _rwkv_card(
        card_id=1,
        note_id=10,
        duration_millis=1234,
        last_review_time=900,
    )
    now = 1_000
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: now)

    first_states = SchedulingStates()
    first_states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    first = update_reviewer_scheduling_states(first_states, reviewer, card)

    counter.set(1)
    record_reviewer_answer(reviewer, card, ease=3)
    assert record_collection_undo(_undo_result(counter=1, next_counter=2)) == [1]
    now = 1_010

    restored_states = SchedulingStates()
    restored_states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    restored = update_reviewer_scheduling_states(restored_states, reviewer, card)

    assert first.good.normal.review.scheduled_days == 5
    assert restored.good.normal.review.scheduled_days == 5
    assert current_reviewer_retrievability(reviewer, card) == pytest.approx(0.45)
    assert runtime.full_prediction_batches == [[1]]


def test_reviewer_rwkv_warmup_replays_historical_reviews_once_before_prediction() -> (
    None
):
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(
        historical_review_rows=[
            (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
            (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
        ],
    )
    card_b = _rwkv_card(card_id=2, note_id=20, duration_millis=5678)

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_b)
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_b)

    assert runtime.reviewed == [(1, 2), (1, 3)]
    assert runtime.queries == [(2, 2, ("deck", 100, 2))]
    assert current_reviewer_retrievability(reviewer, card_b) == pytest.approx(0.65)
    assert runtime.answered_inputs[0].day_offset == 40
    assert runtime.answered_inputs[0].current_elapsed_seconds == -1
    assert runtime.answered_inputs[1].current_elapsed_seconds == 90_000
    assert runtime.answered_inputs[1].current_elapsed_days == 1
    assert runtime.answered_inputs[1].card_type == 3
    assert runtime.answered_inputs[1].duration_millis == 2345


def test_historical_rwkv_inputs_can_use_card_creation_for_first_review_elapsed() -> (
    None
):
    first_review = (40 * 86_400 + 100) * 1000
    card_id = first_review - 3 * 86_400 * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    reviewer = _rwkv_reviewer(
        historical_review_rows=[
            (first_review, card_id, 10, 100, 2, 1234, 0, 3, 2500),
            (second_review, card_id, 10, 100, 3, 2345, 2, 5, 2400),
        ],
    )

    missing = rwkv_scheduler._historical_rwkv_review_inputs(reviewer)
    card_creation = rwkv_scheduler._historical_rwkv_review_inputs(
        reviewer,
        first_review_elapsed_source=rwkv_scheduler.RwkvFirstReviewElapsedSource.CARD_CREATION,
    )
    deck_config = rwkv_scheduler._historical_rwkv_review_inputs(
        _rwkv_reviewer(
            rwkv_review_first_review_elapsed_from_card_creation=True,
            historical_review_rows=[
                (first_review, card_id, 10, 100, 2, 1234, 0, 3, 2500),
                (second_review, card_id, 10, 100, 3, 2345, 2, 5, 2400),
            ],
        )
    )

    # the fixture stores the setting off; it is ignored (spec
    # deck-options.rwkv-fixed-settings)
    assert missing.reviews[0].current_elapsed_seconds == 3 * 86_400
    assert missing.reviews[0].current_elapsed_days == 3
    assert card_creation.reviews[0].current_elapsed_seconds == 3 * 86_400
    assert card_creation.reviews[0].current_elapsed_days == 3
    assert card_creation.reviews[1].current_elapsed_seconds == 90_000
    assert card_creation.reviews[1].current_elapsed_days == 1
    assert deck_config.reviews[0].current_elapsed_seconds == 3 * 86_400
    assert deck_config.reviews[0].current_elapsed_days == 3


def test_historical_rwkv_inputs_do_not_use_creation_for_a_fallback_start() -> None:
    """A fallback start row gets the learn-start state but not the creation age.

    `sched.rwkv-replay-start-row`: a card with no Learning row starts at its
    first rated row, and that row carries the learn-start state so the model
    sees the first row it saw in training. The row is only the first row we
    hold, though, not the card's known first review, so the creation-age
    elapsed option must not reach it: the card's creation age would invent an
    interval that never happened.
    """
    first_review = (40 * 86_400 + 100) * 1000
    card_id = first_review - 3 * 86_400 * 1000
    reviewer = _rwkv_reviewer(
        rwkv_review_first_review_elapsed_from_card_creation=True,
    )
    # The last column is the query's own `is_learning_start`: this single
    # Review row is the card's fallback start row.
    rows = [(first_review, card_id, 10, 100, 3, 1234, 1, 3, 2500, 1)]
    reviewer.mw.col.db = SimpleNamespace(all=lambda _sql, *_args: rows)

    history = rwkv_scheduler._historical_rwkv_review_inputs(reviewer)

    assert history.reviews[0].card_type == int(RwkvReviewState.LEARN_START)
    assert history.reviews[0].current_elapsed_days == -1
    assert history.reviews[0].current_elapsed_seconds == -1


def test_historical_rwkv_inputs_use_scheduler_days_for_elapsed_days() -> None:
    first_review = (40 * 86_400 + 86_300) * 1000
    second_review = (41 * 86_400 + 100) * 1000
    reviewer = _rwkv_reviewer(
        historical_review_rows=[
            (first_review, 1, 10, 100, 3, 1234, 1, 3, 2500),
            (second_review, 1, 10, 100, 3, 2345, 1, 5, 2500),
        ],
    )

    history = rwkv_scheduler._historical_rwkv_review_inputs(reviewer)

    assert history.reviews[1].current_elapsed_seconds == 200
    assert history.reviews[1].current_elapsed_days == 1


def test_compare_rwkv_first_review_elapsed_metrics_reports_logloss_change() -> None:
    class ElapsedRuntime:
        def review(
            self,
            *,
            review_input: RwkvReviewInput,
            card_state: object | None,
            note_state: object | None,
            deck_state: object | None,
            preset_state: object | None,
            global_state: object | None,
        ) -> RwkvReviewTransition:
            del card_state, note_state, deck_state, preset_state, global_state
            if review_input.ease is None:
                return RwkvReviewTransition(
                    prediction=RwkvReviewPrediction(
                        retrievability=(
                            0.8 if review_input.current_elapsed_seconds == -1 else 0.2
                        ),
                    ),
                )

            return RwkvReviewTransition()

    first_review = (40 * 86_400 + 100) * 1000
    card_id = first_review - 3 * 86_400 * 1000
    set_reviewer_backend(RwkvStatefulReviewerBackend(ElapsedRuntime()))
    reviewer = _rwkv_reviewer(
        historical_review_rows=[
            (first_review, card_id, 10, 100, 1, 1234, 0, 3, 2500),
        ],
    )

    comparison = rwkv_scheduler.compare_rwkv_first_review_elapsed_metrics(
        reviewer.mw,
    )

    assert comparison["available"] is True
    missing = comparison["missing"]
    card_creation = comparison["cardCreation"]
    assert isinstance(missing, dict)
    assert isinstance(card_creation, dict)
    assert missing["count"] == 1
    assert card_creation["count"] == 1
    assert missing["logLoss"] > card_creation["logLoss"]


def test_stateful_warmup_uses_creation_elapsed_only_for_initial_query() -> None:
    calls: list[RwkvReviewInput] = []

    class Runtime:
        def review(
            self,
            *,
            review_input: RwkvReviewInput,
            card_state: object | None,
            note_state: object | None,
            deck_state: object | None,
            preset_state: object | None,
            global_state: object | None,
        ) -> RwkvReviewTransition:
            del card_state, note_state, deck_state, preset_state, global_state
            calls.append(review_input)
            return RwkvReviewTransition(
                prediction=RwkvReviewPrediction(retrievability=0.5)
            )

    first_learning = replace(
        _rwkv_review_input(card_id=1, note_id=10),
        is_query=False,
        ease=3,
        duration_millis=1234,
        card_type=int(RwkvReviewState.LEARN_START),
        current_elapsed_days=3,
        current_elapsed_seconds=3 * 86_400,
    )
    backend = RwkvStatefulReviewerBackend(Runtime())

    backend.warm_up(
        [first_learning],
        review_ids=[123],
        prediction_recorder=lambda _review_id, _retrievability: None,
    )

    assert len(calls) == 2
    query, answer = calls
    assert query.is_query is True
    assert query.current_elapsed_days == 3
    assert query.current_elapsed_seconds == 3 * 86_400
    assert answer.is_query is False
    assert answer.current_elapsed_days == -1
    assert answer.current_elapsed_seconds == -1


# Pins spec/deck-options.md#deck-options.rwkv-fixed-settings
def test_reviewer_rwkv_warmup_ignores_stored_dynamic_preset_replay() -> None:
    first_review = (39 * 86_400 + 100) * 1000
    second_review = (40 * 86_400 + 100) * 1000
    third_review = (41 * 86_400 + 100) * 1000
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(
        rwkv_review_dynamic_preset_replay=True,
        resolved_preset_id="addon:test:current",
        historical_review_rows=[
            (first_review, 1, 10, 100, 2, 1234, 1, 20, 2500),
            (second_review, 1, 10, 100, 3, 2345, 1, 30, 2400),
            (third_review, 1, 10, 100, 4, 3456, 1, 40, 2300),
        ],
    )
    reviewer.mw.col.get_config = lambda key: {
        "simulator_rules": [
            {
                "preset_id": "addon:test:young",
                "max_interval_days": 20.0,
            },
            {
                "preset_id": "addon:test:mature",
                "min_interval_days": 21.0,
            },
        ],
    }

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    # the add-on's rules are not replayed per review: every review keeps the
    # card's current preset
    assert [item.identity.preset_id for item in runtime.answered_inputs] == [
        _expected_preset_hash("addon:test:current"),
    ] * 3


def test_reviewer_rwkv_warmup_pins_resolved_preset_without_dynamic_replay() -> None:
    first_review = (39 * 86_400 + 100) * 1000
    second_review = (40 * 86_400 + 100) * 1000
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(
        resolved_preset_id=None,
        historical_review_rows=[
            (first_review, 1, 10, 100, 2, 1234, 1, 20, 2500),
            (second_review, 1, 10, 100, 3, 2345, 1, 30, 2400),
        ],
    )
    resolved_card_ids: list[int] = []

    def resolve_preset(card_id: int) -> SimpleNamespace:
        resolved_card_ids.append(card_id)
        return SimpleNamespace(id="addon:test:current")

    reviewer.mw.col.fsrs_preset_for_card = resolve_preset
    reviewer.mw.col.get_config = lambda key: {
        "simulator_rules": [
            {
                "preset_id": "addon:test:young",
                "max_interval_days": 20.0,
            },
            {
                "preset_id": "addon:test:mature",
                "min_interval_days": 21.0,
            },
        ],
    }

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    assert [item.identity.preset_id for item in runtime.answered_inputs] == [
        _expected_preset_hash("addon:test:current"),
        _expected_preset_hash("addon:test:current"),
    ]
    assert resolved_card_ids == [1]


def test_reviewer_rwkv_prediction_skips_until_background_warmup_finishes() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(historical_review_rows=[])
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    assert updated.good.normal.review.scheduled_days == 3
    assert runtime.reviewed == []
    assert runtime.queries == []
    assert current_reviewer_retrievability(reviewer, card) is None


def test_reviewer_prediction_does_not_restore_cache_during_card_render(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(historical_review_rows=[])
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))
    restore_calls = 0

    def restore(_reviewer: object, **_kwargs: object) -> None:
        nonlocal restore_calls
        restore_calls += 1

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    assert updated.good.normal.review.scheduled_days == 3
    assert restore_calls == 0
    assert not rwkv_scheduler._reviewer_backend_warmup_pending(reviewer)


def test_reviewer_rwkv_answer_update_skips_until_background_warmup_finishes() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(historical_review_rows=[], rpc=rpc)
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    record_reviewer_answer(reviewer, card, ease=3)

    assert runtime.reviewed == []
    assert rpc.card_info_calls == [{"card_id": 1, "retrievability": None}]

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    record_reviewer_answer(reviewer, card, ease=3)

    assert runtime.reviewed == [(1, 3)]
    assert rpc.card_info_calls == [
        {"card_id": 1, "retrievability": None},
        {"card_id": 1, "retrievability": None},
    ]


def test_waiting_reviewer_answer_preserves_state_until_backend_is_available() -> None:
    class Backend:
        def __init__(self) -> None:
            self.answers: list[tuple[int, int]] = []

        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            self.answers.append((getattr(card, "id"), ease))

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.col.db = object()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    set_reviewer_backend(cast(Any, backend))
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[key] = identity
    rwkv_scheduler._set_rwkv_card_info_score(reviewer, 1, 0.45)

    release = threading.Event()
    holder = _start_multi_batch_execution_lock_holder(release)
    completed = threading.Event()

    def record_answer() -> None:
        record_reviewer_answer(
            reviewer,
            card,
            ease=3,
        )
        completed.set()

    worker = threading.Thread(target=record_answer)
    worker.start()
    try:
        assert not completed.wait(timeout=0.1)
        assert rwkv_scheduler._reviewer_backend_warmup_states[key] == identity
    finally:
        release.set()
        holder.join(timeout=5)
        worker.join(timeout=5)

    assert completed.is_set()
    assert backend.answers == [(1, 3)]
    assert rwkv_scheduler._reviewer_backend_warmup_states[key] is None
    assert rwkv_scheduler._reviewer_backend_warmup_generations[key] == 1
    assert rpc.card_info_calls[-1] == {"card_id": 1, "retrievability": None}
    assert 1 not in rpc.active_scores


def test_waiting_reviewer_answer_preserves_replacement_backend_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Backend:
        def __init__(self) -> None:
            self.answers: list[tuple[int, int]] = []

        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            self.answers.append((getattr(card, "id"), ease))

    original_backend = Backend()
    replacement_backend = Backend()
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = object()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    set_reviewer_backend(cast(Any, original_backend))
    pending_check_started = threading.Event()
    release_pending_check = threading.Event()
    original_pending = rwkv_scheduler._reviewer_backend_warmup_pending
    first_check = True

    def pending(current_reviewer: object) -> bool:
        nonlocal first_check
        if first_check:
            first_check = False
            pending_check_started.set()
            assert release_pending_check.wait(timeout=5)
        return original_pending(current_reviewer)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_reviewer_backend_warmup_pending",
        pending,
    )
    completed = threading.Event()

    def record_answer() -> None:
        record_reviewer_answer(reviewer, card, ease=3)
        completed.set()

    worker = threading.Thread(target=record_answer)
    worker.start()
    try:
        assert pending_check_started.wait(timeout=5)
        set_reviewer_backend(cast(Any, replacement_backend))
        replacement_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
        assert replacement_key is not None
        identity = _rwkv_resident_identity()
        with rwkv_scheduler._reviewer_backend_state_lock:
            rwkv_scheduler._reviewer_backend_warmup_states[replacement_key] = identity
    finally:
        release_pending_check.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert completed.is_set()
    assert original_backend.answers == []
    assert replacement_backend.answers == []
    assert rwkv_scheduler._reviewer_backend_warmup_states[replacement_key] == identity


@pytest.mark.parametrize("fail_after_replacement", [False, True])
def test_reviewer_answer_callback_preserves_replacement_backend_state(
    fail_after_replacement: bool,
) -> None:
    class ReplacementBackend:
        pass

    replacement_backend = ReplacementBackend()
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = object()
    identity = _rwkv_resident_identity()

    class ReplacingBackend:
        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            set_reviewer_backend(cast(Any, replacement_backend))
            replacement_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
            assert replacement_key is not None
            with rwkv_scheduler._reviewer_backend_state_lock:
                rwkv_scheduler._reviewer_backend_warmup_states[replacement_key] = (
                    identity
                )
            if fail_after_replacement:
                raise RuntimeError("simulated stale backend failure")

    set_reviewer_backend(cast(Any, ReplacingBackend()))

    record_reviewer_answer(
        reviewer,
        _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
        ease=3,
    )

    replacement_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert replacement_key is not None
    assert rwkv_scheduler._reviewer_backend is replacement_backend
    assert rwkv_scheduler._reviewer_backend_warmup_states[replacement_key] == identity
    assert (
        rwkv_scheduler._reviewer_backend_warmup_generations.get(
            replacement_key,
            0,
        )
        == 0
    )


def test_reviewer_answer_invalidates_in_flight_warmup_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None

    def restore(
        _reviewer: object,
        **_kwargs: object,
    ) -> rwkv_scheduler.RwkvResidentStateIdentity:
        record_reviewer_answer(
            reviewer,
            _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
            ease=3,
        )
        return _rwkv_resident_identity()

    monkeypatch.setattr(
        rwkv_scheduler,
        "_restore_reviewer_backend_cache",
        restore,
    )

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert runtime.reviewed == []
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1
    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_pending_generations


def test_reviewer_answer_failure_invalidates_resident_state() -> None:
    class Backend(RwkvStatefulReviewerBackend):
        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            raise RuntimeError("simulated review update failure")

    backend = Backend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )

    record_reviewer_answer(
        reviewer,
        _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
        ease=3,
    )

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1


def test_reviewer_answer_keeps_runtime_warm_but_clears_its_identity() -> None:
    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity

    record_reviewer_answer(
        reviewer,
        _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
        ease=3,
    )

    assert runtime.reviewed == [(1, 3)]
    assert rwkv_scheduler._reviewer_backend_warmed_up(reviewer)
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1


def test_reviewer_rwkv_answer_does_not_store_cache_after_answer(
    tmp_path,
) -> None:
    review_id = (42 * 86_400 + 1000) * 1000
    rows = [(review_id, 1, 10, 100, 3, 1234, 1, 5, 2500)]
    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[key] = None
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))

    update_reviewer_scheduling_states(states, reviewer, card)
    record_reviewer_answer(reviewer, card, ease=3)

    assert runtime.reviewed == [(1, 3)]
    assert reviewer.mw.col.rwkv_retrievability_rows == []


def test_reviewer_rwkv_warmup_reports_review_progress() -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    progress: list[RwkvWarmUpProgress] = []

    backend.warm_up(
        [
            _rwkv_review_input(card_id=1, note_id=10),
            _rwkv_review_input(card_id=2, note_id=20),
        ],
        progress=progress.append,
    )

    assert progress == [
        RwkvWarmUpProgress(processed_reviews=0, total_reviews=2),
        RwkvWarmUpProgress(processed_reviews=1, total_reviews=2),
        RwkvWarmUpProgress(processed_reviews=2, total_reviews=2),
    ]


def test_rust_rwkv_warmup_chunk_size_fills_state_only_wavefront() -> None:
    assert _rust_warmup_chunk_size(0) == 1
    assert _rust_warmup_chunk_size(2) == 2
    assert _rust_warmup_chunk_size(4000) == 4000
    assert _rust_warmup_chunk_size(50000) == 16_384
    assert _rust_warmup_chunk_size(200000) == 16_384


def test_rust_rwkv_calibration_chunk_size_preserves_progress_chunks() -> None:
    assert _rust_warmup_chunk_size(0, record_predictions=True) == 1
    assert _rust_warmup_chunk_size(2, record_predictions=True) == 1
    assert _rust_warmup_chunk_size(4000, record_predictions=True) == 40
    assert _rust_warmup_chunk_size(50000, record_predictions=True) == 16_384


# Pins spec/ui.md#ui.plain-progress-text
def test_reviewer_rwkv_warmup_progress_label_says_how_far_and_time_left() -> None:
    from aqt.utils import tr

    step = tr.qt_misc_review_history_reading()
    label = rwkv_scheduler._rwkv_replay_progress_label(
        step,
        RwkvWarmUpProgress(processed_reviews=2, total_reviews=4),
        elapsed_seconds=6,
    )

    assert label == tr.qt_misc_review_history_progress(
        step=step, done="2", total="4", remaining="6s"
    )
    assert "elapsed" not in label and "cache" not in label.lower()
    # before the first review is done no time is known
    assert rwkv_scheduler._rwkv_replay_progress_label(
        step,
        RwkvWarmUpProgress(processed_reviews=0, total_reviews=4),
        elapsed_seconds=1,
    ) == tr.qt_misc_review_history_progress_start(step=step, done="0", total="4")


def test_reviewer_rwkv_warmup_progress_label_formats_long_times() -> None:
    from aqt.utils import tr

    step = tr.qt_misc_review_history_reading()
    label = rwkv_scheduler._rwkv_replay_progress_label(
        step,
        RwkvWarmUpProgress(processed_reviews=1, total_reviews=2),
        elapsed_seconds=3661,
    )

    assert label == tr.qt_misc_review_history_progress(
        step=step, done="1", total="2", remaining="1h 01m 01s"
    )


def test_rwkv_state_cache_keeps_only_eight_day_recovery_checkpoint() -> None:
    review_ids = [(day * 86_400 + 100) * 1000 for day in (0, 8, 12, 14, 15, 16)]

    assert rwkv_scheduler._rwkv_recovery_checkpoint_review_counts(review_ids) == [2]


def test_historical_rwkv_inputs_prepare_checkpoint_without_rehashing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    review_ids = [(day * 86_400 + 100) * 1000 for day in (0, 8, 16)]
    reviewer = _rwkv_reviewer(
        historical_review_rows=[
            (review_id, 1, 10, 100, 3, 1234, 1, 3, 2500) for review_id in review_ids
        ],
    )
    hash_review = rwkv_scheduler._rwkv_history_hash_after_review
    hashed_review_ids: list[int] = []

    def count_hashes(
        previous_hash: str,
        review_id: int,
        review: RwkvReviewInput,
    ) -> str:
        hashed_review_ids.append(review_id)
        return hash_review(previous_hash, review_id, review)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_history_hash_after_review",
        count_hashes,
    )
    history = rwkv_scheduler._historical_rwkv_review_inputs(
        reviewer,
        prepare_recovery_checkpoint=True,
    )
    checkpoint = history.prepared_checkpoint_histories[2]
    cursor = rwkv_scheduler._RwkvCheckpointHistoryCursor(history)

    assert cursor.advance(2) == checkpoint
    final = cursor.advance(3)
    # the backend's builder hashed the history, and the checkpoint with it:
    # no review is hashed again in Python
    assert hashed_review_ids == []
    expected_hash = rwkv_scheduler._RWKV_STATE_CACHE_EMPTY_HISTORY_HASH
    for review_id, review in zip(review_ids[:2], history.reviews[:2], strict=True):
        expected_hash = hash_review(expected_hash, review_id, review)
    assert checkpoint.history_hash == expected_hash
    assert checkpoint.last_review_id == review_ids[1]
    assert checkpoint.review_count == 2
    assert final.last_review_id == history.last_review_id
    assert final.review_count == history.review_count
    assert final.history_hash == history.history_hash


def test_rwkv_checkpoint_prefixes_are_built_in_one_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = _rwkv_checkpoint_test_history(5)
    hash_review = rwkv_scheduler._rwkv_history_hash_after_review
    hashed_review_ids: list[int] = []

    def count_hashes(
        previous_hash: str,
        review_id: int,
        review: RwkvReviewInput,
    ) -> str:
        hashed_review_ids.append(review_id)
        return hash_review(previous_hash, review_id, review)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_history_hash_after_review",
        count_hashes,
    )

    prefixes = rwkv_scheduler._rwkv_history_prefixes(history, [2, 4, 2])

    assert hashed_review_ids == history.review_ids[:4]
    assert list(prefixes) == [2, 4]
    _assert_rwkv_checkpoint_history_matches(
        prefixes[2],
        _rwkv_checkpoint_test_history(2),
    )
    _assert_rwkv_checkpoint_history_matches(
        prefixes[4],
        _rwkv_checkpoint_test_history(4),
    )


def test_rwkv_checkpoint_suffix_prefixes_are_built_in_one_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = _rwkv_checkpoint_test_history(5)
    base = rwkv_scheduler._rwkv_history_prefix(history, 2)
    suffix = rwkv_scheduler._rwkv_validated_history_suffix(history, base)
    hash_review = rwkv_scheduler._rwkv_history_hash_after_review
    hashed_review_ids: list[int] = []

    def count_hashes(
        previous_hash: str,
        review_id: int,
        review: RwkvReviewInput,
    ) -> str:
        hashed_review_ids.append(review_id)
        return hash_review(previous_hash, review_id, review)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_history_hash_after_review",
        count_hashes,
    )

    prefixes = rwkv_scheduler._rwkv_history_with_suffix_prefixes(
        base,
        suffix,
        [1, 3],
    )

    assert hashed_review_ids == history.review_ids[2:]
    _assert_rwkv_checkpoint_history_matches(
        prefixes[1],
        _rwkv_checkpoint_test_history(3),
    )
    _assert_rwkv_checkpoint_history_matches(prefixes[3], history)


def test_rwkv_checkpoint_writer_builds_histories_on_demand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = _rwkv_checkpoint_test_history(5)
    hash_review = rwkv_scheduler._rwkv_history_hash_after_review
    hashed_review_ids: list[int] = []
    written_histories: list[RwkvHistoricalReviewInputs] = []
    history_map_ids: list[tuple[int, int, int]] = []

    def count_hashes(
        previous_hash: str,
        review_id: int,
        review: RwkvReviewInput,
    ) -> str:
        hashed_review_ids.append(review_id)
        return hash_review(previous_hash, review_id, review)

    def write_checkpoint(
        reviewer: object,
        context: object,
        checkpoint_history: RwkvHistoricalReviewInputs,
        snapshot: RwkvBackendCacheSnapshot,
    ) -> rwkv_scheduler._RwkvStateCacheCheckpointEntry:
        history_map_ids.append(
            (
                id(checkpoint_history.previous_review_id_by_card),
                id(checkpoint_history.previous_interval_days_by_card),
                id(checkpoint_history.review_count_by_card),
            )
        )
        written_histories.append(
            replace(
                checkpoint_history,
                previous_review_id_by_card=dict(
                    checkpoint_history.previous_review_id_by_card
                ),
                previous_interval_days_by_card=dict(
                    checkpoint_history.previous_interval_days_by_card
                ),
                review_count_by_card=dict(checkpoint_history.review_count_by_card),
            )
        )
        return rwkv_scheduler._rwkv_state_cache_checkpoint_entry(checkpoint_history)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_history_hash_after_review",
        count_hashes,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_write_context",
        lambda reviewer: object(),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_write_rwkv_state_cache_checkpoint",
        write_checkpoint,
    )
    writer = rwkv_scheduler._RwkvStateCacheCheckpointWriter(
        SimpleNamespace(),
        history,
        [2, 4],
    )
    snapshot = RwkvBackendCacheSnapshot({}, {}, {}, {}, None, None)

    assert hashed_review_ids == []
    writer(2, snapshot)
    assert hashed_review_ids == history.review_ids[:2]
    writer(4, snapshot)

    assert hashed_review_ids == history.review_ids[:4]
    assert history_map_ids[0] == history_map_ids[1]
    _assert_rwkv_checkpoint_history_matches(
        written_histories[0],
        _rwkv_checkpoint_test_history(2),
    )
    _assert_rwkv_checkpoint_history_matches(
        written_histories[1],
        _rwkv_checkpoint_test_history(4),
    )


def test_rwkv_checkpoint_writer_extends_base_history_on_demand(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = _rwkv_checkpoint_test_history(5)
    base = rwkv_scheduler._rwkv_history_prefix(history, 2)
    suffix = rwkv_scheduler._rwkv_validated_history_suffix(history, base)
    written_histories: list[RwkvHistoricalReviewInputs] = []

    def write_checkpoint(
        reviewer: object,
        context: object,
        checkpoint_history: RwkvHistoricalReviewInputs,
        snapshot: RwkvBackendCacheSnapshot,
    ) -> rwkv_scheduler._RwkvStateCacheCheckpointEntry:
        written_histories.append(
            replace(
                checkpoint_history,
                previous_review_id_by_card=dict(
                    checkpoint_history.previous_review_id_by_card
                ),
                previous_interval_days_by_card=dict(
                    checkpoint_history.previous_interval_days_by_card
                ),
                review_count_by_card=dict(checkpoint_history.review_count_by_card),
            )
        )
        return rwkv_scheduler._rwkv_state_cache_checkpoint_entry(checkpoint_history)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_write_context",
        lambda reviewer: object(),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_write_rwkv_state_cache_checkpoint",
        write_checkpoint,
    )
    writer = rwkv_scheduler._RwkvStateCacheCheckpointWriter(
        SimpleNamespace(),
        suffix,
        [1, 3],
        base_history=base,
    )
    snapshot = RwkvBackendCacheSnapshot({}, {}, {}, {}, None, None)

    writer(1, snapshot)
    writer(3, snapshot)

    _assert_rwkv_checkpoint_history_matches(
        written_histories[0],
        _rwkv_checkpoint_test_history(3),
    )
    _assert_rwkv_checkpoint_history_matches(written_histories[1], history)


def test_rwkv_checkpoint_writer_without_endpoints_does_not_copy_base_history() -> None:
    history = _rwkv_checkpoint_test_history(3)
    writer = rwkv_scheduler._RwkvStateCacheCheckpointWriter(
        SimpleNamespace(),
        history,
        [],
        base_history=replace(history, replay_key="different"),
    )

    assert writer.context is None
    assert writer.entries == []


def test_rwkv_history_prefix_identities_are_hashed_in_one_pass(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = _rwkv_checkpoint_test_history(5)
    hash_review = rwkv_scheduler._rwkv_history_hash_after_review
    hashed_review_ids: list[int] = []

    def count_hashes(
        previous_hash: str,
        review_id: int,
        review: RwkvReviewInput,
    ) -> str:
        hashed_review_ids.append(review_id)
        return hash_review(previous_hash, review_id, review)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_history_hash_after_review",
        count_hashes,
    )

    identities = rwkv_scheduler._rwkv_history_prefix_identities(
        history,
        [history.review_ids[0], history.review_ids[2], history.review_ids[-1]],
    )

    assert hashed_review_ids == history.review_ids[:3]
    assert identities[history.review_ids[0]].review_count == 1
    assert identities[history.review_ids[2]].review_count == 3
    assert identities[history.review_ids[-1]] == (
        history.last_review_id,
        history.review_count,
        history.history_hash,
    )


def test_rwkv_state_cache_save_computes_shared_metadata_once(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    history = _rwkv_checkpoint_test_history(3)
    checkpoint_histories = rwkv_scheduler._rwkv_history_prefixes(
        history,
        [1, 2],
    )
    snapshot = RwkvBackendCacheSnapshot(
        card_states={},
        note_states={},
        deck_states={},
        preset_states={},
        global_state=None,
        runtime_state=b"runtime",
    )

    class Backend:
        def cache_snapshot(self) -> RwkvBackendCacheSnapshot:
            return snapshot

    calls = {"collection": 0, "model": 0, "dynamic": 0}

    def collection_key(_reviewer: object) -> dict[str, object]:
        calls["collection"] += 1
        return {"collection": "test"}

    def model_key() -> dict[str, object]:
        calls["model"] += 1
        return {"model": "test"}

    def dynamic_replay(_reviewer: object) -> bool:
        calls["dynamic"] += 1
        return False

    set_reviewer_backend(cast(Any, Backend()))
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_cache_key",
        collection_key,
    )
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", model_key)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_dynamic_preset_replay_enabled_for_collection",
        dynamic_replay,
    )
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    checkpoint_writer = rwkv_scheduler._RwkvStateCacheCheckpointWriter(
        reviewer,
        history,
        [1, 2],
    )
    for review_count in (1, 2):
        checkpoint_writer(
            review_count,
            snapshot,
        )
    cache_dir = tmp_path / "rwkv-state-cache"
    assert all(
        (
            cache_dir
            / f"checkpoint-v1-{checkpoint_histories[review_count].last_review_id}.bin"
        ).exists()
        for review_count in (1, 2)
    )
    for filename in rwkv_scheduler._RWKV_STATE_CACHE_LEGACY_DATA_FILES:
        (cache_dir / filename).write_bytes(b"legacy")

    rwkv_scheduler._save_reviewer_backend_cache(
        reviewer,
        history,
        checkpoint_entries=checkpoint_writer.entries,
        write_context=checkpoint_writer.context,
    )

    assert calls == {"collection": 1, "model": 1, "dynamic": 1}
    assert (cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_META_FILE).exists()
    assert all(
        not (cache_dir / filename).exists()
        for filename in rwkv_scheduler._RWKV_STATE_CACHE_LEGACY_DATA_FILES
    )


@pytest.mark.parametrize(
    ("recovered", "current_model", "segment_requested"),
    [
        # the everyday start-up: the new reviews go to the deltas log and the
        # snapshot segment stays, so a segment of the replay would be read by
        # nothing
        (False, True, False),
        # these saves write the replayed state and use what is written
        (True, True, True),
        (False, False, True),
    ],
)
def test_the_startup_replay_writes_a_segment_only_for_a_save_that_uses_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    recovered: bool,
    current_model: bool,
    segment_requested: bool,
) -> None:
    """Each start-up after a day of reviews used to write a new ~58 MB segment
    of the store that the metadata never pointed to; only a full save pruned
    it. Measured on a copy of a 656,441-review collection: segments 3 and 4
    written with parent 2, snapshot segment still 2."""
    history = _rwkv_checkpoint_test_history(2)
    saved = rwkv_scheduler.RwkvHistoricalReviewInputs(
        reviews=[],
        review_ids=[],
        previous_review_id_by_card={},
        previous_interval_days_by_card={},
        review_count_by_card={},
        last_review_id=0,
        review_count=0,
        history_hash=history.history_hash,
        replay_key=history.replay_key,
    )
    stored = rwkv_scheduler.RwkvStoredStateCache(
        metadata={},
        snapshot=None,
        history=saved,
        pending_history=history,
        recovered_from_checkpoint=recovered,
        state_store_path=tmp_path / "state.sqlite3",
        state_store_generation="generation",
        state_store_segment_id=2,
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_read_rwkv_state_cache", lambda *_a, **_k: stored
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_uses_current_model_key",
        lambda _metadata: current_model,
    )
    requested: list[list[int]] = []

    def warm_up_reviews(*_args: object, **kwargs: object) -> None:
        requested.append(list(cast(Sequence[int], kwargs["snapshot_after_reviews"])))

    monkeypatch.setattr(rwkv_scheduler, "_warm_up_rwkv_reviews", warm_up_reviews)
    saves: list[str] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_append_rwkv_state_cache_deltas",
        lambda *_a, **_k: saves.append("append"),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_save_reviewer_backend_cache",
        lambda *_a, **_k: saves.append("save"),
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_refresh_rwkv_state_cache_collection_mod", lambda *_a: None
    )
    backend = SimpleNamespace(
        restore_cache_snapshot=lambda _snapshot: None,
        restore_state_cache_checkpoint=lambda *_args: None,
        warm_up=lambda _reviews: None,
    )

    rwkv_scheduler._restore_reviewer_backend_cache(
        SimpleNamespace(),
        backend=cast(Any, backend),
        is_current=lambda: True,
    )

    assert requested == [[len(history.reviews)] if segment_requested else []]
    assert saves == ["append" if not recovered and current_model else "save"]


def test_rwkv_delta_store_full_checkpoint_starts_new_parent_chain(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "rwkv-state-cache"
    cache_dir.mkdir()
    store_path = cache_dir / "state.sqlite3"
    store_path.write_bytes(b"existing-store")
    history = _rwkv_checkpoint_test_history(3)
    checkpoint_histories = rwkv_scheduler._rwkv_history_prefixes(history, [1, 3])
    calls: list[tuple[Path, str, int | None, int, bool]] = []

    def write_checkpoint(
        path: Path,
        generation: str,
        parent_segment_id: int | None,
        last_review_id: int,
        _review_count: int,
        _history_hash: str,
        _replay_key: str,
        _previous_review_ids: bytes,
        _previous_intervals: bytes,
        _review_counts: bytes,
        full: bool,
        durable: bool,
    ) -> int:
        assert durable is True
        calls.append((path, generation, parent_segment_id, last_review_id, full))
        with path.open("ab") as file:
            file.write(b"segment")
        return len(calls)

    checkpoint_writer = rwkv_scheduler._RwkvStateCacheCheckpointWriter(
        _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[]),
        history,
        [1, 3],
        full_review_counts=[1],
        state_store_path=store_path,
        state_store_generation="generation",
        parent_segment_id=99,
    )
    checkpoint_writer.write_runtime_checkpoint(
        1,
        write_checkpoint,
    )
    checkpoint_writer.write_runtime_checkpoint(
        3,
        write_checkpoint,
    )

    assert calls[0][2:] == (
        None,
        checkpoint_histories[1].last_review_id,
        True,
    )
    assert calls[1][2:] == (
        1,
        checkpoint_histories[3].last_review_id,
        False,
    )
    assert calls[0][0] == calls[1][0]
    assert calls[0][1] == calls[1][1]
    assert [entry["segmentId"] for entry in checkpoint_writer.entries] == [1, 2]
    assert checkpoint_writer.context is not None
    assert checkpoint_writer.context.state_store_head_segment_id == 2


def test_rwkv_delta_store_reuses_final_checkpoint_as_snapshot(
    tmp_path: Path,
) -> None:
    cache_dir = tmp_path / "rwkv-state-cache"
    cache_dir.mkdir()
    temporary_store = cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_STORE_TEMP_FILE
    temporary_store.write_bytes(b"delta-store")
    history = _rwkv_checkpoint_test_history(3)
    checkpoint_history = rwkv_scheduler._rwkv_history_prefix(history, 1)
    context = rwkv_scheduler._RwkvStateCacheWriteContext(
        cache_dir=cache_dir,
        metadata_base={
            "version": rwkv_scheduler._RWKV_STATE_CACHE_VERSION,
            "presetReplaySemantics": (
                rwkv_scheduler._RWKV_PRESET_REPLAY_SEMANTICS_VERSION
            ),
            "collection": {"test": True},
            "model": {"test": True},
            "dynamicPresetReplay": False,
        },
        state_store_path=temporary_store,
        state_store_generation="generation",
        state_store_temporary=True,
        state_store_head_segment_id=2,
    )

    finished_checkpoint_writes = False

    class Backend:
        def write_state_cache_checkpoint(
            self, *_args: object, **_kwargs: object
        ) -> int:
            raise AssertionError("the final checkpoint must be reused")

        def finish_state_cache_checkpoints(self) -> None:
            nonlocal finished_checkpoint_writes
            finished_checkpoint_writes = True

    checkpoint_entry = rwkv_scheduler._rwkv_state_cache_checkpoint_entry(
        checkpoint_history,
        segment_id=1,
    )
    final_entry = rwkv_scheduler._rwkv_state_cache_checkpoint_entry(
        history,
        segment_id=2,
    )
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])

    rwkv_scheduler._save_reviewer_backend_state_store(
        reviewer,
        history,
        backend=cast(Any, Backend()),
        checkpoint_entries=[checkpoint_entry, final_entry],
        context=context,
    )

    live_store = cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_STORE_FILE
    assert finished_checkpoint_writes
    assert live_store.read_bytes() == b"delta-store"
    assert not (cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_SNAPSHOT_FILE).exists()
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["storage"] == rwkv_scheduler._RWKV_STATE_CACHE_STORE_KIND
    assert metadata["snapshotSegmentId"] == 2
    assert metadata["checkpoints"] == [checkpoint_entry]


def test_rwkv_delta_store_prune_removes_unreachable_entity_states(
    tmp_path: Path,
) -> None:
    store_path = tmp_path / "state.sqlite3"
    with sqlite3.connect(store_path) as connection:
        connection.executescript(
            f"""
            pragma user_version = {rwkv_scheduler._RWKV_STATE_CACHE_STORE_SCHEMA_VERSION};
            create table store_metadata (
              key text primary key,
              value text not null
            );
            create table segments (
              id integer primary key,
              parent_id integer
            );
            create table entity_states (
              id integer primary key,
              segment_id integer not null,
              kind integer not null,
              entity_id integer not null,
              state blob
            );
            insert into store_metadata values ('generation', 'generation');
            insert into segments values (1, null), (2, 1), (3, null);
            insert into entity_states values
              (1, 1, 0, 10, X'01'),
              (2, 2, 0, 11, X'02'),
              (3, 3, 0, 12, X'03');
            """
        )

    rwkv_scheduler._prune_rwkv_state_cache_store(
        store_path,
        "generation",
        2,
    )

    with sqlite3.connect(store_path) as connection:
        assert connection.execute("select id from segments order by id").fetchall() == [
            (1,),
            (2,),
        ]
        assert connection.execute(
            "select segment_id from entity_states order by segment_id"
        ).fetchall() == [(1,), (2,)]


def test_rwkv_state_cache_connection_always_closes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    real_connect = sqlite3.connect

    class TrackingConnection:
        def __init__(self, path: Path) -> None:
            self.connection = real_connect(path)
            self.closed = False

        def __enter__(self) -> TrackingConnection:
            self.connection.__enter__()
            return self

        def __exit__(self, *args: object) -> bool:
            return bool(self.connection.__exit__(*args))

        def __getattr__(self, name: str) -> object:
            return getattr(self.connection, name)

        def close(self) -> None:
            self.closed = True
            self.connection.close()

    connections: list[TrackingConnection] = []

    def connect(path: Path) -> TrackingConnection:
        connection = TrackingConnection(path)
        connections.append(connection)
        return connection

    monkeypatch.setattr(rwkv_scheduler.sqlite3, "connect", connect)
    store_path = tmp_path / "state.sqlite3"

    with rwkv_scheduler._rwkv_state_cache_connection(store_path) as connection:
        connection.execute("create table test (value integer)")
    assert connections[-1].closed

    with pytest.raises(RuntimeError):
        with rwkv_scheduler._rwkv_state_cache_connection(store_path):
            raise RuntimeError
    assert connections[-1].closed


def test_unchanged_rwkv_delta_store_reads_effective_segment_without_history_scan(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    history = _rwkv_checkpoint_test_history(3)
    cache_dir = tmp_path / "rwkv-state-cache"
    cache_dir.mkdir()
    (cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_DELTAS_FILE).write_bytes(
        rwkv_scheduler._rwkv_empty_deltas_log()
    )
    metadata: dict[str, object] = {
        "storage": rwkv_scheduler._RWKV_STATE_CACHE_STORE_KIND,
        "storeGeneration": "generation",
        "snapshotSegmentId": 2,
        "snapshotReviewId": history.last_review_id,
        "snapshotHistoryHash": history.history_hash,
        "lastReviewId": history.last_review_id,
        "reviewCount": history.review_count,
        "historyHash": history.history_hash,
        "replayKey": history.replay_key,
    }
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_rwkv_state_cache_store_segment_history",
        lambda _path, _generation, _segment_id: replace(
            history,
            reviews=[],
            review_ids=[],
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_store_segment_chain",
        lambda _path, _generation, _segment_id: [2],
    )

    stored = rwkv_scheduler._read_unchanged_rwkv_state_cache_store(
        backend=cast(
            Any,
            SimpleNamespace(restore_state_cache_checkpoint=lambda *_args: None),
        ),
        cache_dir=cache_dir,
        metadata=metadata,
    )

    assert stored is not None
    assert stored.history.last_review_id == history.last_review_id
    assert stored.history.history_hash == history.history_hash
    assert stored.pending_history is not None
    assert stored.pending_history.reviews == []
    assert stored.pending_history.review_ids == []
    assert stored.state_store_segment_id == 2


def test_rwkv_delta_store_recovers_when_manifest_is_ahead_of_snapshot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    current_history = _rwkv_checkpoint_test_history(3)
    snapshot_history = rwkv_scheduler._rwkv_history_prefix(current_history, 2)
    metadata: dict[str, object] = {
        "storeGeneration": "generation",
        "snapshotSegmentId": 2,
        "snapshotReviewId": current_history.last_review_id,
        "snapshotHistoryHash": current_history.history_hash,
        "lastReviewId": current_history.last_review_id,
        "reviewCount": current_history.review_count,
        "historyHash": current_history.history_hash,
        "checkpoints": [],
    }

    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_rwkv_state_cache_store_segment_history",
        lambda _path, _generation, segment_id: (
            snapshot_history
            if segment_id == 2
            else pytest.fail(f"unexpected segment: {segment_id}")
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_store_segment_chain",
        lambda _path, _generation, _segment_id: [2],
    )

    stored = rwkv_scheduler._read_rwkv_state_cache_store(
        _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[]),
        backend=cast(
            Any,
            SimpleNamespace(restore_state_cache_checkpoint=lambda *_args: None),
        ),
        cache_dir=tmp_path / "rwkv-state-cache",
        metadata=metadata,
        current_history=current_history,
        desired_checkpoint_review_counts=(),
        dynamic_preset_replay_enabled=False,
    )

    assert stored is not None
    assert stored.recovered_from_checkpoint is True
    assert stored.state_store_segment_id == 2
    _assert_rwkv_checkpoint_history_matches(stored.history, snapshot_history)
    assert stored.pending_history is not None
    assert stored.pending_history.review_ids == current_history.review_ids[2:]


def test_rwkv_state_cache_file_replace_retries_windows_lock(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    source = tmp_path / "building.sqlite3"
    destination = tmp_path / "state.sqlite3"
    source.write_bytes(b"new")
    destination.write_bytes(b"old")
    original_replace = os.replace
    attempts = 0
    delays: list[float] = []

    def replace_after_transient_locks(source: Path, destination: Path) -> None:
        nonlocal attempts
        attempts += 1
        if attempts < 3:
            raise PermissionError("simulated Windows sharing violation")
        original_replace(source, destination)

    monkeypatch.setattr(rwkv_scheduler.sys, "platform", "win32")
    monkeypatch.setattr(rwkv_scheduler.os, "replace", replace_after_transient_locks)
    monkeypatch.setattr(rwkv_scheduler.time, "sleep", delays.append)

    rwkv_scheduler._replace_rwkv_state_cache_file(source, destination)

    assert attempts == 3
    assert delays == list(rwkv_scheduler._RWKV_STATE_CACHE_REPLACE_RETRY_DELAYS[:2])
    assert destination.read_bytes() == b"new"
    assert not source.exists()


@pytest.mark.parametrize("value", [None, 0, -1, -(2**63), 2**63 - 1])
def test_rwkv_optional_integer_preserves_cache_bytes(value: int | None) -> None:
    expected = b"\0" if value is None else b"\1" + struct.pack("<q", value)
    buffer = bytearray()
    stream = io.BytesIO()
    for output in (buffer, stream):
        rwkv_scheduler._write_optional_i64(output, value)
    assert bytes(buffer) == stream.getvalue() == expected
    reader = rwkv_scheduler._RwkvBinaryReader(expected)
    assert rwkv_scheduler._read_optional_i64(reader) == value
    reader.expect_end()


@pytest.mark.parametrize(
    ("value", "expected"),
    [(None, b"\0"), ("", b"\1\0\0\0\0"), ("é", b"\1\2\0\0\0\xc3\xa9")],
)
def test_rwkv_optional_string_preserves_cache_bytes(
    value: str | None, expected: bytes
) -> None:
    buffer = bytearray()
    stream = io.BytesIO()
    for output in (buffer, stream):
        rwkv_scheduler._write_optional_string(output, value)
    assert bytes(buffer) == stream.getvalue() == expected
    reader = rwkv_scheduler._RwkvBinaryReader(expected)
    assert rwkv_scheduler._read_optional_string(reader) == value
    reader.expect_end()


def test_rwkv_state_cache_stream_write_matches_binary_encoder(tmp_path: Path) -> None:
    history = _rwkv_checkpoint_test_history(2)
    snapshot = RwkvBackendCacheSnapshot(
        card_states={1: b"card"},
        note_states={10: b"note"},
        deck_states={100: b"deck"},
        preset_states={1000: b"preset"},
        global_state=b"global",
        runtime_state=b"runtime",
    )
    metadata = {
        "lastReviewId": history.last_review_id,
        "reviewCount": history.review_count,
        "historyHash": history.history_hash,
        "replayKey": history.replay_key,
    }
    path = tmp_path / "snapshot.bin"

    rwkv_scheduler._atomic_write_rwkv_state_cache_snapshot(
        path,
        metadata=metadata,
        snapshot=snapshot,
        history=history,
    )

    assert path.read_bytes() == rwkv_scheduler._encode_rwkv_state_cache_snapshot_file(
        metadata=metadata,
        snapshot=snapshot,
        history=history,
    )
    assert rwkv_scheduler._validate_rwkv_state_cache_snapshot_file(path) == metadata
    decoded_metadata, decoded_snapshot, decoded_history = (
        rwkv_scheduler._read_rwkv_state_cache_snapshot_file(path)
    )
    assert decoded_metadata == metadata
    assert decoded_snapshot == snapshot
    _assert_rwkv_checkpoint_history_matches(decoded_history, history)


def test_rwkv_state_cache_runtime_stream_matches_snapshot_writer(
    tmp_path: Path,
) -> None:
    history = _rwkv_checkpoint_test_history(2)
    snapshot = RwkvBackendCacheSnapshot(
        card_states={1: b"card"},
        note_states={10: b"note"},
        deck_states={100: b"deck"},
        preset_states={1000: b"preset"},
        global_state=b"global",
        runtime_state=b"runtime",
    )
    metadata = {
        "lastReviewId": history.last_review_id,
        "reviewCount": history.review_count,
        "historyHash": history.history_hash,
        "replayKey": history.replay_key,
    }
    expected_path = tmp_path / "expected.bin"
    streamed_path = tmp_path / "streamed.bin"

    def append_snapshot(path: Path) -> None:
        with path.open("ab") as file:
            rwkv_scheduler._write_cache_snapshot_binary(file, snapshot)

    rwkv_scheduler._atomic_write_rwkv_state_cache_snapshot(
        expected_path,
        metadata=metadata,
        snapshot=snapshot,
        history=history,
    )
    rwkv_scheduler._atomic_write_rwkv_state_cache_snapshot_from_runtime(
        streamed_path,
        metadata=metadata,
        append_snapshot=append_snapshot,
        history=history,
    )

    assert streamed_path.read_bytes() == expected_path.read_bytes()


def test_rwkv_state_cache_save_prefers_resident_runtime_stream(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    history = _rwkv_checkpoint_test_history(2)
    snapshot = RwkvBackendCacheSnapshot(
        card_states={1: b"card"},
        note_states={10: b"note"},
        deck_states={100: b"deck"},
        preset_states={1000: b"preset"},
        global_state=b"global",
        runtime_state=b"runtime",
    )

    class Backend:
        def __init__(self) -> None:
            self.stream_calls = 0

        def supports_streaming_cache_snapshot(self) -> bool:
            return True

        def append_cache_snapshot_binary(self, path: Path) -> None:
            self.stream_calls += 1
            with path.open("ab") as file:
                rwkv_scheduler._write_cache_snapshot_binary(file, snapshot)

        def cache_snapshot(self) -> RwkvBackendCacheSnapshot:
            raise AssertionError("streaming save must not build a Python snapshot")

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    backend = Backend()
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])

    rwkv_scheduler._save_reviewer_backend_cache(
        reviewer,
        history,
        backend=cast(Any, backend),
    )

    assert backend.stream_calls == 1
    _, decoded_snapshot, decoded_history = (
        rwkv_scheduler._read_rwkv_state_cache_snapshot_file(
            tmp_path
            / "rwkv-state-cache"
            / rwkv_scheduler._RWKV_STATE_CACHE_SNAPSHOT_FILE
        )
    )
    assert decoded_snapshot == snapshot
    _assert_rwkv_checkpoint_history_matches(decoded_history, history)


def test_reviewer_rwkv_warmup_saves_and_reuses_local_state_cache(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert runtime.reviewed == [(1, 2), (1, 3)]
    assert rwkv_scheduler.rwkv_state_cache_usable(reviewer.mw) is True
    assert (tmp_path / "rwkv-state-cache" / "snapshot-v1.bin").exists()
    assert (tmp_path / "rwkv-state-cache" / "deltas-v1.log").exists()
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata.get("checkpoints", []) == []
    assert (
        tmp_path / "rwkv-state-cache" / f"checkpoint-v1-{first_review}.bin"
    ).exists() is False

    restored_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored_runtime))

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    assert restored_runtime.reviewed == []
    assert restored_runtime.restored_cache_states == [b"runtime-cache"]
    snapshot = rwkv_scheduler._reviewer_backend.cache_snapshot()
    assert snapshot.card_states[1] == b"card-1-3"
    assert snapshot.global_state == b"global-2"


def test_reviewer_rwkv_cache_skips_history_scan_when_collection_is_unchanged(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = [
        ((40 * 86_400 + 100) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((41 * 86_400 + 3_700) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_modified",
        lambda _reviewer: 12345,
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    restored_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored_runtime))
    monkeypatch.setattr(
        rwkv_scheduler,
        "_historical_rwkv_review_inputs",
        lambda *_args, **_kwargs: pytest.fail(
            "unchanged collection should not rebuild canonical history"
        ),
    )

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert restored_runtime.reviewed == []
    assert restored_runtime.restored_cache_states == [b"runtime-cache"]


def test_rwkv_historical_fingerprint_passes_stable_addon_preset_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []

    class Backend:
        def rwkv_historical_review_fingerprint(
            self,
            **kwargs: object,
        ) -> SimpleNamespace:
            calls.append(kwargs)
            return SimpleNamespace(
                last_review_id=2_000,
                review_count=2,
                history_hash="a" * 64,
                active_ignored_review_ids=[1_000],
                queried_review_count=2,
                history_is_valid=True,
            )

    overlay = {
        "presets": [{"id": "addon:current"}],
        "rules": [{"preset_id": "addon:rule"}],
        "simulator_rules": [{"preset_id": "addon:simulator"}],
    }
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=Backend(),
                get_config=lambda _key: overlay,
                decks=SimpleNamespace(
                    all_config=lambda: [
                        {
                            "id": 123,
                            "rwkvReviewFirstReviewElapsedFromCardCreation": False,
                        },
                        {
                            "id": 456,
                            "rwkvReviewFirstReviewElapsedFromCardCreation": True,
                        },
                    ]
                ),
            )
        )
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_dynamic_preset_replay_enabled_for_collection",
        lambda _reviewer: True,
    )

    fingerprint = rwkv_scheduler._rwkv_historical_review_fingerprint(
        reviewer,
        ignored_review_ids=(1_000, 3_000),
        expected_identity=rwkv_scheduler._RwkvHistoryPrefixIdentity(
            last_review_id=2_000,
            review_count=2,
            history_hash="a" * 64,
        ),
    )

    assert fingerprint == rwkv_scheduler._RwkvHistoricalReviewFingerprint(
        identity=rwkv_scheduler._RwkvHistoryPrefixIdentity(
            last_review_id=2_000,
            review_count=2,
            history_hash="a" * 64,
        ),
        active_ignored_review_ids=(1_000,),
        queried_review_count=2,
        history_is_valid=True,
    )
    assert calls == [
        {
            "ignored_review_ids": (1_000, 3_000),
            "dynamic_preset_replay": True,
            "stable_preset_ids": {
                preset_id: _expected_preset_hash(preset_id)
                for preset_id in (
                    "addon:current",
                    "addon:rule",
                    "addon:simulator",
                )
            },
            # a stored off value is ignored (spec deck-options.rwkv-fixed-settings)
            "first_review_uses_creation_by_config_id": {123: True, 456: True},
            "expected_identity": scheduler_pb2.RwkvHistoricalReviewIdentity(
                last_review_id=2_000,
                review_count=2,
                history_hash="a" * 64,
            ),
        }
    ]


def test_rwkv_state_cache_uses_matching_rust_history_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    expected = cast(Any, object())
    validation_calls: list[dict[str, object]] = []
    identity = rwkv_scheduler._RwkvHistoryPrefixIdentity(
        last_review_id=2_000,
        review_count=2,
        history_hash="b" * 64,
    )

    def validate_history(
        *_args: object,
        **kwargs: object,
    ) -> rwkv_scheduler._RwkvHistoricalReviewFingerprint:
        validation_calls.append(kwargs)
        return rwkv_scheduler._RwkvHistoricalReviewFingerprint(
            identity=identity,
            active_ignored_review_ids=(1_000,),
            queried_review_count=2,
            history_is_valid=True,
        )

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_historical_review_fingerprint",
        validate_history,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda *_args, **_kwargs: "replay-key",
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_unchanged_rwkv_state_cache_binary",
        lambda *_args, **_kwargs: expected,
    )

    stored = rwkv_scheduler._read_rwkv_state_cache_from_rust_fingerprint(
        SimpleNamespace(),
        backend=cast(Any, object()),
        cache_dir=tmp_path,
        metadata={
            "lastReviewId": identity.last_review_id,
            "reviewCount": identity.review_count,
            "historyHash": identity.history_hash,
            "replayKey": "replay-key",
        },
        ignored_review_ids=(1_000,),
    )

    assert stored is expected
    assert validation_calls == [
        {
            "ignored_review_ids": (1_000,),
            "expected_identity": identity,
        }
    ]


def test_rwkv_state_cache_rejects_mismatched_rust_history_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_historical_review_fingerprint",
        lambda *_args, **_kwargs: rwkv_scheduler._RwkvHistoricalReviewFingerprint(
            identity=rwkv_scheduler._RwkvHistoryPrefixIdentity(
                last_review_id=2_000,
                review_count=2,
                history_hash="b" * 64,
            ),
            active_ignored_review_ids=(),
            queried_review_count=2,
            history_is_valid=False,
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda *_args, **_kwargs: "replay-key",
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_unchanged_rwkv_state_cache_binary",
        lambda *_args, **_kwargs: pytest.fail(
            "mismatched fingerprint must not restore the cache"
        ),
    )

    assert (
        rwkv_scheduler._read_rwkv_state_cache_from_rust_fingerprint(
            SimpleNamespace(),
            backend=cast(Any, object()),
            cache_dir=tmp_path,
            metadata={
                "lastReviewId": 2_000,
                "reviewCount": 2,
                "historyHash": "c" * 64,
                "replayKey": "replay-key",
            },
            ignored_review_ids=(),
        )
        is None
    )


def test_rwkv_state_cache_that_only_newer_reviews_follow_replays_just_those(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A day of reviews since the state was saved used to send every start-up
    through the rebuild of the whole history: 19.1 s on 656,421 reviews, for
    19 new ones, against 0.3 s when nothing was new. When the saved state is
    the start of the history, the cache is taken as it is and the restore
    reads only the reviews after it (`pending_history` None), the same
    incremental read a sync uses."""
    saved = rwkv_scheduler._RwkvHistoryPrefixIdentity(
        last_review_id=2_000,
        review_count=2,
        history_hash="a" * 64,
    )
    fingerprint_says: dict[str, bool] = {}
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_historical_review_fingerprint",
        lambda *_args, **_kwargs: rwkv_scheduler._RwkvHistoricalReviewFingerprint(
            identity=rwkv_scheduler._RwkvHistoryPrefixIdentity(
                last_review_id=4_000,
                review_count=4,
                history_hash="b" * 64,
            ),
            active_ignored_review_ids=(),
            queried_review_count=4,
            **fingerprint_says,  # type: ignore[arg-type]
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda *_args, **_kwargs: "replay-key",
    )
    saved_history = rwkv_scheduler.RwkvHistoricalReviewInputs(
        reviews=[],
        review_ids=[],
        previous_review_id_by_card={10: 2_000},
        previous_interval_days_by_card={10: 3},
        review_count_by_card={10: 2},
        last_review_id=2_000,
        review_count=2,
        history_hash="a" * 64,
        replay_key="replay-key",
    )
    unchanged = rwkv_scheduler.RwkvStoredStateCache(
        metadata={},
        snapshot=None,
        history=saved_history,
        pending_history=rwkv_scheduler._rwkv_empty_history_suffix(saved_history),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_unchanged_rwkv_state_cache_binary",
        lambda *_args, **_kwargs: unchanged,
    )

    def read() -> rwkv_scheduler.RwkvStoredStateCache | None:
        return rwkv_scheduler._read_rwkv_state_cache_from_rust_fingerprint(
            SimpleNamespace(),
            backend=cast(Any, object()),
            cache_dir=tmp_path,
            metadata={
                "lastReviewId": saved.last_review_id,
                "reviewCount": saved.review_count,
                "historyHash": saved.history_hash,
                "replayKey": "replay-key",
            },
            ignored_review_ids=(),
        )

    # the saved state is the start of the history: taken, and the reviews
    # after it are left for the restore to read
    fingerprint_says.update(history_is_valid=False, history_prefix_is_valid=True)
    prefix = read()
    assert prefix is not None
    assert prefix.pending_history is None
    assert prefix.history is saved_history
    # the per-card state the incremental read continues from is the saved one
    assert prefix.history.previous_review_id_by_card == {10: 2_000}
    assert prefix.history.review_count_by_card == {10: 2}

    # nothing new: the empty suffix stands, and nothing is read
    fingerprint_says.update(history_is_valid=True, history_prefix_is_valid=True)
    assert read() is unchanged

    # neither: the history no longer starts with the saved state
    fingerprint_says.update(history_is_valid=False, history_prefix_is_valid=False)
    assert read() is None


def test_the_restore_reads_only_the_reviews_after_a_saved_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """With `pending_history` None the restore reads the reviews after the
    saved state's last one, handing over the saved per-card state and the
    reviews it ignored; it never asks for the whole history. Without the
    ignored reviews the new rows could start where no whole read with them
    starts them (spec sched.rwkv-replay-start-row), and the saved metadata
    would lose them."""
    saved_history = rwkv_scheduler.RwkvHistoricalReviewInputs(
        reviews=[],
        review_ids=[],
        previous_review_id_by_card={10: 2_000},
        previous_interval_days_by_card={10: 3},
        review_count_by_card={10: 2},
        last_review_id=2_000,
        review_count=2,
        history_hash="a" * 64,
        replay_key="replay-key",
        ignored_review_ids=(1_500,),
    )
    stored = rwkv_scheduler.RwkvStoredStateCache(
        metadata={},
        snapshot=cast(Any, object()),
        history=saved_history,
        pending_history=None,
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_read_rwkv_state_cache", lambda *_args, **_kwargs: stored
    )
    reads: list[dict[str, object]] = []

    def inputs(_reviewer: object, **kwargs: object) -> object:
        reads.append(kwargs)
        # stop the restore here: what it asked for is the point
        raise rwkv_scheduler._ReviewerBackendWarmupInvalidated

    monkeypatch.setattr(rwkv_scheduler, "_historical_rwkv_review_inputs", inputs)
    backend = SimpleNamespace(
        restore_cache_snapshot=lambda _snapshot: None,
        warm_up=lambda _reviews: None,
    )

    with pytest.raises(rwkv_scheduler._ReviewerBackendWarmupInvalidated):
        rwkv_scheduler._restore_reviewer_backend_cache(
            SimpleNamespace(),
            backend=cast(Any, backend),
            is_current=lambda: True,
        )

    assert len(reads) == 1
    assert reads[0]["after_review_id"] == 2_000
    assert reads[0]["previous_review_id_by_card"] == {10: 2_000}
    assert reads[0]["previous_interval_days_by_card"] == {10: 3}
    assert reads[0]["review_count_by_card"] == {10: 2}
    assert reads[0]["previous_history_hash"] == "a" * 64
    assert reads[0]["ignored_review_ids"] == frozenset({1_500})


def test_reviewer_rwkv_cache_adds_collection_marker_after_full_validation(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = [((40 * 86_400 + 100) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500)]
    collection_mod: list[int | None] = [None]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_modified",
        lambda _reviewer: collection_mod[0],
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert "collectionMod" not in metadata

    collection_mod[0] = 12345
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["collectionMod"] == 12345


def test_reviewer_rwkv_cache_refreshes_collection_marker_from_resident_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A change the replay does not read (a note edit) moves the marker's
    modification time; the review log and the cards must still be what the
    stored marker says. A raw write (AnkiConnect insertReviews, changeDeck)
    changes them and not the modification time: the marker then stays, and
    the next start checks the history."""
    collection_mod = 2
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_modified",
        lambda _reviewer: collection_mod,
    )
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    identity = _rwkv_resident_identity()
    cache_dir = tmp_path / "rwkv-state-cache"
    cache_dir.mkdir()

    def store(content: list[int]) -> None:
        rwkv_scheduler._atomic_write(
            cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_META_FILE,
            json.dumps(
                {
                    "version": rwkv_scheduler._RWKV_STATE_CACHE_VERSION,
                    "lastReviewId": identity.last_review_id,
                    "reviewCount": identity.review_count,
                    "historyHash": identity.history_hash,
                    "replayKey": identity.replay_key,
                    "collectionMod": 1,
                    "collectionContent": content,
                }
            ).encode("utf8"),
        )

    def stored_mod() -> object:
        metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
        assert metadata is not None
        return metadata["collectionMod"]

    # the review log and the cards as the fake collection has them
    store([0, 0, 0, 2, 0, 0])
    rwkv_scheduler._refresh_rwkv_state_cache_collection_mod(reviewer, identity)
    assert stored_mod() == collection_mod

    # a raw deck move since the marker was stored
    store([0, 0, 0, 2, 0, 0])
    reviewer.mw.col.cards_marker[1] += 1
    rwkv_scheduler._refresh_rwkv_state_cache_collection_mod(reviewer, identity)
    assert stored_mod() == 1


def test_reviewer_rwkv_cache_rebuilds_when_cached_prefix_contents_change(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    collection_mod = [12345]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_modified",
        lambda _reviewer: collection_mod[0],
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    rows[0] = (first_review, 1, 10, 100, 1, 1234, 0, 3, 2500)
    collection_mod[0] += 1
    rebuilt_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(rebuilt_runtime))

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert rebuilt_runtime.reviewed == [(1, 1), (1, 3)]


# Pins spec/deck-options.md#deck-options.rwkv-fixed-settings
def test_reviewer_rwkv_cache_survives_a_stored_creation_elapsed_change(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    card_id = first_review - 3 * 86_400 * 1000
    deck_config_overrides: dict[str, object] = {
        "rwkvReviewFirstReviewElapsedFromCardCreation": False,
    }
    rows = [(first_review, card_id, 10, 100, 2, 1234, 0, 3, 2500)]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(
        profile_folder=tmp_path,
        rows=rows,
        deck_config_overrides=deck_config_overrides,
    )
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    deck_config_overrides["rwkvReviewFirstReviewElapsedFromCardCreation"] = True
    rebuilt_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(rebuilt_runtime))

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    # the stored value is ignored, so the replay semantics are the same and
    # the saved state is restored instead of replayed
    assert rebuilt_runtime.reviewed == []


def test_historical_rwkv_review_inputs_keeps_collection_scope_for_count(
    monkeypatch,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 0, 3, 2500, 1),
        (second_review, 2, 20, 200, 3, 2345, 0, 5, 2400, 1),
    ]
    count_calls: list[tuple[int, int | None]] = []

    monkeypatch.setattr(
        rwkv_scheduler,
        "_timing_today",
        lambda reviewer: SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_historical_rwkv_review_rows",
        lambda reviewer, *, after_review_id=None, deck_id=None, between_parts=None, **_kwargs: (
            rows
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_dynamic_preset_replay_enabled_for_collection",
        lambda reviewer: False,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_historical_deck_config_ids_by_card",
        lambda reviewer, rows, deck_configs_by_deck_id=None: {1: 1000, 2: 2000},
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_resolved_fsrs_preset_ids",
        lambda reviewer, card_ids: {},
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_deck_config_for_deck_id",
        lambda reviewer, deck_id: {"id": deck_id * 10},
    )

    def count_through(
        reviewer: object,
        last_review_id: int,
        *,
        deck_id: int | None = None,
    ) -> int:
        count_calls.append((last_review_id, deck_id))
        return 2

    monkeypatch.setattr(
        rwkv_scheduler,
        "_historical_rwkv_review_count_through",
        count_through,
    )

    history = rwkv_scheduler._historical_rwkv_review_inputs(SimpleNamespace())

    assert count_calls == []
    assert history.deck_id is None
    assert history.review_count == 2
    assert [review.identity.preset_id for review in history.reviews] == [1000, 2000]


def test_historical_rwkv_review_inputs_skips_full_scan_when_cache_is_current(
    monkeypatch,
) -> None:
    queries: list[tuple[str, tuple[object, ...]]] = []

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            queries.append((sql, args))
            return []

    monkeypatch.setattr(
        rwkv_scheduler,
        "_timing_today",
        lambda reviewer: pytest.fail("unchanged history should return before timing"),
    )
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=DB())))

    history = rwkv_scheduler._historical_rwkv_review_inputs(
        reviewer,
        after_review_id=1234,
        previous_review_id_by_card={1: 1234},
        previous_interval_days_by_card={1: 10},
        review_count_by_card={1: 3, 2: 2},
    )

    assert len(queries) == 1
    sql, args = queries[0]
    assert "e.id > ?" in sql
    assert "limit 1" in sql
    assert args == (1234,)
    assert history.reviews == []
    assert history.review_ids == []
    assert history.last_review_id == 1234
    assert history.review_count == 5


def test_historical_rwkv_review_rows_do_not_repeat_note_payloads() -> None:
    captured_sql: list[str] = []

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            captured_sql.append(sql)
            return []

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=DB())))

    assert rwkv_scheduler._historical_rwkv_review_rows(reviewer) == []

    sql = captured_sql[0].lower()
    assert "join cards" in sql
    assert "join notes" not in sql
    assert "n.tags" not in sql
    assert "n.flds" not in sql
    assert "case when c.odid != 0 then c.odid else c.did end" in sql


def test_historical_rwkv_review_count_excludes_deleted_cards() -> None:
    captured_sql: list[str] = []

    class DB:
        def scalar(self, sql: str, *args: object) -> int:
            captured_sql.append(sql)
            assert args == (1234,)
            return 2

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=DB())))

    assert (
        rwkv_scheduler._historical_rwkv_review_count_through(
            reviewer,
            1234,
            deck_id=100,
        )
        == 2
    )

    sql = captured_sql[0].lower()
    assert "from revlog r" in sql
    assert "join cards c on c.id = r.cid" in sql
    assert "(case when c.odid != 0 then c.odid else c.did end) in (100)" in sql
    assert "e.id <= ?" in sql


def test_rwkv_state_cache_refuses_to_persist_deck_scoped_history(
    tmp_path,
    caplog,
) -> None:
    review_id = (40 * 86_400 + 100) * 1000
    reviewer = _rwkv_cache_reviewer(
        profile_folder=tmp_path,
        rows=[(review_id, 1, 10, 100, 2, 1234, 1, 3, 2500)],
    )
    history = rwkv_scheduler._historical_rwkv_review_inputs(reviewer, deck_id=100)

    with caplog.at_level("WARNING", logger="aqt.rwkv_scheduler"):
        rwkv_scheduler._save_reviewer_backend_cache(reviewer, history)
        rwkv_scheduler._append_rwkv_state_cache_deltas(
            reviewer,
            history,
            snapshot_review_id=history.last_review_id,
        )

    cache_dir = tmp_path / "rwkv-state-cache"
    assert not (cache_dir / "snapshot-v1.bin").exists()
    assert not (cache_dir / "deltas-v1.log").exists()
    assert (
        "refusing to save scoped RWKV state cache history: deck_id=100" in caplog.text
    )
    assert (
        "refusing to append deltas scoped RWKV state cache history: deck_id=100"
        in caplog.text
    )


def test_rwkv_delta_writer_batches_small_records(
    monkeypatch,
    tmp_path,
) -> None:
    class RecordingAppendFile:
        def __init__(self) -> None:
            self.writes: list[bytes] = []
            self.flushed = False

        def write(self, data: bytes | bytearray) -> int:
            self.writes.append(bytes(data))
            return len(data)

        def flush(self) -> None:
            self.flushed = True

        def fileno(self) -> int:
            return -1

        def __enter__(self) -> "RecordingAppendFile":
            return self

        def __exit__(self, *args: object) -> None:
            pass

    class RecordingAppendPath:
        def __init__(self) -> None:
            self.file = RecordingAppendFile()

        def exists(self) -> bool:
            return False

        def stat(self) -> SimpleNamespace:
            return SimpleNamespace(st_size=0)

        def open(self, mode: str) -> RecordingAppendFile:
            assert mode == "ab"
            return self.file

    fsynced: list[int] = []
    monkeypatch.setattr(
        rwkv_scheduler.os,
        "fsync",
        lambda fileno: fsynced.append(fileno),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_RWKV_STATE_CACHE_DELTA_WRITE_BUFFER_SIZE",
        1024 * 1024,
    )

    review_ids = [100, 200, 300]
    reviews = [
        _rwkv_review_input(card_id=card_id, note_id=card_id + 1000)
        for card_id in (1, 2, 3)
    ]
    path = RecordingAppendPath()

    rwkv_scheduler._append_rwkv_delta_records(cast(Any, path), review_ids, reviews)

    assert len(path.file.writes) == 1
    assert path.file.flushed
    assert fsynced == [-1]
    delta_path = tmp_path / "deltas-v1.log"
    delta_path.write_bytes(path.file.writes[0])
    assert rwkv_scheduler._read_rwkv_delta_records(
        delta_path,
        after_review_id=0,
        until_review_id=300,
    ) == list(zip(review_ids, reviews))


def test_reviewer_rwkv_warmup_preserves_rated_manual_review_state(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    manual_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (manual_review, 1, 10, 100, 1, 2345, 4, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert runtime.reviewed == [(1, 2), (1, 1)]
    manual_input = runtime.answered_inputs[1]
    assert manual_input.card_type == int(rwkv_scheduler.RwkvReviewState.MANUAL)
    assert manual_input.card_queue == int(rwkv_scheduler.QUEUE_TYPE_REV)
    assert manual_input.current_state_kind == "normal"
    assert manual_input.current_normal_state_kind == "review"
    assert manual_input.current_elapsed_seconds == 90_000
    assert [
        (review_id, prediction, source)
        for review_id, prediction, source, *_ in reviewer.mw.col.rwkv_retrievability_rows
    ] == []


def test_rwkv_model_cache_key_uses_model_content_not_install_path(
    monkeypatch,
    tmp_path,
) -> None:
    first_model_path = (
        tmp_path / "first-install" / "rwkv_inference" / "RWKV_trained_on_5000_10000.bin"
    )
    second_model_path = (
        tmp_path
        / "second-install"
        / "rwkv_inference"
        / "RWKV_trained_on_5000_10000.bin"
    )
    first_model_path.parent.mkdir(parents=True)
    second_model_path.parent.mkdir(parents=True)
    first_model_path.write_bytes(b"same model")
    second_model_path.write_bytes(b"same model")

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: first_model_path,
    )
    first_key = rwkv_scheduler._rwkv_model_cache_key()
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: second_model_path,
    )
    second_key = rwkv_scheduler._rwkv_model_cache_key()

    assert first_key == second_key
    assert first_key is not None
    assert first_key["sha256"] == hashlib.sha256(b"same model").hexdigest()
    assert "path" not in first_key
    assert "mtimeNs" not in first_key


def test_rwkv_model_cache_key_changes_when_model_content_changes(
    monkeypatch,
    tmp_path,
) -> None:
    model_path = tmp_path / "RWKV_trained_on_5000_10000.bin"

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: model_path,
    )

    model_path.write_bytes(b"model one")
    first_key = rwkv_scheduler._rwkv_model_cache_key()
    first_stat = model_path.stat()
    model_path.write_bytes(b"model two")
    # Windows may preserve timestamps across rapid same-size overwrites. Move
    # mtime forward explicitly so this tests cache invalidation instead of the
    # host filesystem's timestamp update behavior.
    os.utime(
        model_path,
        ns=(first_stat.st_atime_ns, first_stat.st_mtime_ns + 1_000_000_000),
    )
    second_key = rwkv_scheduler._rwkv_model_cache_key()

    assert first_key is not None
    assert second_key is not None
    assert first_key["size"] == second_key["size"]
    assert first_key["sha256"] != second_key["sha256"]


def test_rwkv_model_cache_key_memoizes_and_detects_replaced_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    model_path = tmp_path / "RWKV_trained_on_5000_10000.bin"
    model_path.write_bytes(b"model one")
    original_stat = model_path.stat()
    hash_file = rwkv_scheduler._sha256_file
    hashed_paths: list[Path] = []

    def count_hash(path: Path) -> str:
        hashed_paths.append(path)
        return hash_file(path)

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: model_path,
    )
    monkeypatch.setattr(rwkv_scheduler, "_sha256_file", count_hash)

    first_key = rwkv_scheduler._rwkv_model_cache_key()
    assert rwkv_scheduler._rwkv_model_cache_key() == first_key
    assert hashed_paths == [model_path]

    replacement = tmp_path / "replacement.bin"
    replacement.write_bytes(b"model two")
    os.utime(
        replacement,
        ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns),
    )
    replacement.replace(model_path)
    assert model_path.stat().st_mtime_ns == original_stat.st_mtime_ns

    second_key = rwkv_scheduler._rwkv_model_cache_key()

    assert hashed_paths == [model_path, model_path]
    assert first_key is not None
    assert second_key is not None
    assert first_key["size"] == second_key["size"]
    assert first_key["sha256"] != second_key["sha256"]


def test_rwkv_model_cache_key_single_flights_concurrent_hash(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    model_path = tmp_path / "RWKV_trained_on_5000_10000.bin"
    model_path.write_bytes(b"shared model")
    hash_file = rwkv_scheduler._sha256_file
    hash_started = threading.Event()
    release_hash = threading.Event()
    second_lock_attempted = threading.Event()
    counter_lock = threading.Lock()
    hash_calls = 0

    class ObservedLock:
        def __init__(self) -> None:
            self.lock = threading.Lock()
            self.counter_lock = threading.Lock()
            self.attempts = 0
            self.second_attempt_saw_locked: list[bool] = []

        def __enter__(self) -> None:
            with self.counter_lock:
                self.attempts += 1
                if self.attempts == 2:
                    self.second_attempt_saw_locked.append(self.lock.locked())
                    second_lock_attempted.set()
            self.lock.acquire()

        def __exit__(
            self,
            _exc_type: object,
            _exc: object,
            _traceback: object,
        ) -> None:
            self.lock.release()

    observed_lock = ObservedLock()

    def controlled_hash(path: Path) -> str:
        nonlocal hash_calls
        with counter_lock:
            hash_calls += 1
        hash_started.set()
        if not release_hash.wait(timeout=5):
            raise TimeoutError("timed out waiting to release model hash")
        return hash_file(path)

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: model_path,
    )
    monkeypatch.setattr(rwkv_scheduler, "_sha256_file", controlled_hash)
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_lock", observed_lock)
    results: list[dict[str, object] | None] = []
    failures: list[BaseException] = []

    def compute_key() -> None:
        try:
            results.append(rwkv_scheduler._rwkv_model_cache_key())
        except BaseException as error:
            failures.append(error)

    first = threading.Thread(target=compute_key)
    second = threading.Thread(target=compute_key)
    first.start()
    try:
        assert hash_started.wait(timeout=5)
        second.start()
        assert second_lock_attempted.wait(timeout=5)
        assert observed_lock.second_attempt_saw_locked == [True]
    finally:
        release_hash.set()
    first.join(timeout=5)
    second.join(timeout=5)

    assert not first.is_alive()
    assert not second.is_alive()
    assert failures == []
    assert hash_calls == 1
    assert len(results) == 2
    assert results[0] == results[1]


def test_rwkv_state_cache_restores_legacy_embedded_model_key_after_reinstall(
    monkeypatch,
    tmp_path,
) -> None:
    model_bytes = b"same bundled model"
    first_model_path = (
        tmp_path / "first-install" / "rwkv_inference" / "RWKV_trained_on_5000_10000.bin"
    )
    second_model_path = (
        tmp_path
        / "second-install"
        / "rwkv_inference"
        / "RWKV_trained_on_5000_10000.bin"
    )
    first_model_path.parent.mkdir(parents=True)
    second_model_path.parent.mkdir(parents=True)
    first_model_path.write_bytes(model_bytes)
    second_model_path.write_bytes(model_bytes)
    rows = [
        ((40 * 86_400 + 100) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((41 * 86_400 + 3_700) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: first_model_path,
    )

    profile_folder = tmp_path / "profile"
    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=profile_folder, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert runtime.reviewed == [(1, 2), (1, 3)]

    cache_dir = profile_folder / "rwkv-state-cache"
    metadata_path = cache_dir / "state-v1.meta.json"
    snapshot_path = cache_dir / "snapshot-v1.bin"
    legacy_model_key = {
        "path": str(first_model_path),
        "size": first_model_path.stat().st_size,
        "mtimeNs": first_model_path.stat().st_mtime_ns,
    }
    current_metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert current_metadata is not None
    legacy_metadata = {**current_metadata, "model": legacy_model_key}
    snapshot_metadata, snapshot, history = (
        rwkv_scheduler._decode_rwkv_state_cache_snapshot_file(
            snapshot_path.read_bytes()
        )
    )
    assert snapshot_metadata["model"] == current_metadata["model"]
    snapshot_path.write_bytes(
        rwkv_scheduler._encode_rwkv_state_cache_snapshot_file(
            metadata=legacy_metadata,
            snapshot=snapshot,
            history=history,
        )
    )
    metadata_path.write_text(
        json.dumps(legacy_metadata, separators=(",", ":"), sort_keys=True),
        encoding="utf8",
    )

    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: second_model_path,
    )
    restored_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored_runtime))

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert restored_runtime.reviewed == []
    assert restored_runtime.restored_cache_states == [b"runtime-cache"]

    compacted_metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert compacted_metadata is not None
    assert compacted_metadata["model"] == rwkv_scheduler._rwkv_model_cache_key()
    compacted_snapshot_metadata, _, _ = (
        rwkv_scheduler._decode_rwkv_state_cache_snapshot_file(
            snapshot_path.read_bytes()
        )
    )
    assert compacted_snapshot_metadata["model"] == compacted_metadata["model"]


def test_reviewer_rwkv_warmup_cache_replays_only_new_revlogs(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    snapshot_path = tmp_path / "rwkv-state-cache" / "snapshot-v1.bin"
    delta_path = tmp_path / "rwkv-state-cache" / "deltas-v1.log"
    snapshot_size = snapshot_path.stat().st_size
    delta_size = delta_path.stat().st_size

    rows.append((second_review, 1, 10, 100, 3, 2345, 2, 5, 2400))
    restored_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored_runtime))

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    assert restored_runtime.reviewed == [(1, 3)]
    assert restored_runtime.answered_inputs[0].current_elapsed_seconds == 90_000
    assert snapshot_path.stat().st_size == snapshot_size
    assert delta_path.stat().st_size > delta_size

    delta_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(delta_runtime))

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    assert delta_runtime.reviewed == [(1, 3)]
    assert delta_runtime.answered_inputs[0].current_elapsed_seconds == 90_000


@pytest.mark.parametrize("failed_checkpoint_day", [None, 8])
def test_reviewer_rwkv_warmup_recovers_from_checkpoint_after_past_sync(
    monkeypatch,
    tmp_path,
    failed_checkpoint_day: int | None,
) -> None:
    review_ids = {
        day: (day * 86_400 + 100) * 1000 for day in (0, 8, 12, 13, 14, 15, 16)
    }
    rows = [
        (review_ids[day], 1, 10, 100, ease, 1234, 1, day + 1, 2500)
        for day, ease in zip(
            (0, 8, 12, 14, 15, 16),
            (2, 3, 4, 2, 3, 4),
            strict=True,
        )
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    rows.append((review_ids[13], 1, 10, 100, 1, 1234, 1, 14, 2400))
    rows.sort()
    fully_decoded_paths: list[str] = []
    read_snapshot = rwkv_scheduler._read_rwkv_state_cache_snapshot_file

    def track_full_snapshot_decode(
        path: Path,
    ) -> tuple[
        dict[str, object],
        RwkvBackendCacheSnapshot,
        rwkv_scheduler.RwkvHistoricalReviewInputs,
    ]:
        fully_decoded_paths.append(path.name)
        if (
            failed_checkpoint_day is not None
            and path.name == f"checkpoint-v1-{review_ids[failed_checkpoint_day]}.bin"
        ):
            raise ValueError("simulated unreadable RWKV checkpoint")
        return read_snapshot(path)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_rwkv_state_cache_snapshot_file",
        track_full_snapshot_decode,
    )
    restored_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored_runtime))

    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    if failed_checkpoint_day is None:
        assert fully_decoded_paths == [f"checkpoint-v1-{review_ids[8]}.bin"]
        assert restored_runtime.reviewed == [
            (1, 4),
            (1, 1),
            (1, 2),
            (1, 3),
            (1, 4),
        ]
    else:
        assert fully_decoded_paths == [f"checkpoint-v1-{review_ids[8]}.bin"]
        assert restored_runtime.reviewed == [
            (1, 2),
            (1, 3),
            (1, 4),
            (1, 1),
            (1, 2),
            (1, 3),
            (1, 4),
        ]
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["lastReviewId"] == review_ids[16]
    assert metadata["reviewCount"] == 7
    checkpoints = metadata["checkpoints"]
    assert isinstance(checkpoints, list)
    assert [
        {
            "lastReviewId": checkpoint["lastReviewId"],
            "reviewCount": checkpoint["reviewCount"],
        }
        for checkpoint in checkpoints
    ] == [
        {"lastReviewId": review_ids[8], "reviewCount": 2},
    ]
    assert all(
        rwkv_scheduler._rwkv_history_hash_is_valid(checkpoint["historyHash"])
        for checkpoint in checkpoints
    )


def test_reviewer_rwkv_successive_recoveries_reselect_exponential_checkpoints(
    monkeypatch,
    tmp_path,
) -> None:
    review_ids = {
        day: (day * 86_400 + 100) * 1000 for day in (0, 8, 11, 12, 13, 14, 15, 16, 32)
    }
    rows = [
        (review_ids[day], 1, 10, 100, ease, 1234, 1, day + 1, 2500)
        for day, ease in zip(
            (0, 8, 12, 14, 15, 16),
            (2, 3, 4, 2, 3, 4),
            strict=True,
        )
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    rows.append((review_ids[13], 1, 10, 100, 1, 1234, 1, 14, 2400))
    rows.sort()
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    rows.extend(
        [
            (review_ids[11], 1, 10, 100, 2, 1234, 1, 12, 2450),
            (review_ids[32], 1, 10, 100, 3, 1234, 1, 33, 2350),
        ]
    )
    rows.sort()
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    checkpoints = metadata["checkpoints"]
    assert isinstance(checkpoints, list)
    assert [
        (checkpoint["lastReviewId"], checkpoint["reviewCount"])
        for checkpoint in checkpoints
    ] == [
        (review_ids[16], 8),
    ]


def test_post_sync_refresh_replays_from_historical_checkpoint(
    monkeypatch,
    tmp_path,
) -> None:
    review_ids = {
        day: (day * 86_400 + 100) * 1000 for day in (0, 8, 12, 13, 14, 15, 16)
    }
    rows = [
        (review_ids[day], 1, 10, 100, ease, 1234, 1, day + 1, 2500)
        for day, ease in zip(
            (0, 8, 12, 14, 15, 16),
            (2, 3, 4, 2, 3, 4),
            strict=True,
        )
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    runtime.reviewed.clear()

    rows.append((review_ids[13], 1, 10, 100, 1, 1234, 1, 14, 2400))
    rows.sort()
    taskman, _progress_updates = _attach_progress_taskman(reviewer.mw)
    completed: list[bool] = []

    rwkv_scheduler.refresh_rwkv_state_after_sync(
        reviewer.mw,
        lambda: completed.append(True),
    )

    assert completed == [True]
    assert runtime.reviewed == [
        (1, 4),
        (1, 1),
        (1, 2),
        (1, 3),
        (1, 4),
    ]
    assert taskman.with_progress_kwargs is not None
    assert (
        taskman.with_progress_kwargs["label"]
        == _tr().qt_misc_review_history_after_sync()
    )
    assert taskman.with_progress_kwargs["uses_collection"] is True


# Pins spec sched.rwkv-replay-start-row: the ignored reviews a single-card
# read uses are the resident state's, kept in memory with the state, and a
# failed metadata save leaves them and the saved cache consistent. The
# metadata file is the save's commit point: it names the history, the state
# and the ignored reviews together, and it is written before the deltas it
# replaces are emptied, so a failed write leaves the old cache whole.
def test_a_failed_metadata_save_leaves_the_ignored_reviews_consistent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    review_ids = {day: (day * 86_400 + 100) * 1000 for day in (0, 7, 8, 12, 16, 17)}
    rows = [
        (review_ids[day], 1, 10, 100, ease, 1234, 1, day + 1, 2500)
        for day, ease in zip((0, 8, 12, 16), (2, 3, 4, 2), strict=True)
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    def warm_up(**kwargs: Any) -> tuple[_CacheRuntime, tuple[int, int]]:
        runtime = _CacheRuntime()
        set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
        assert rwkv_scheduler._warm_up_reviewer_backend(reviewer, **kwargs) is True
        key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
        assert key is not None
        return runtime, key

    def saved() -> dict[str, object]:
        metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
        assert metadata is not None
        return metadata

    warm_up()
    assert rwkv_scheduler._resident_ignored_review_ids(reviewer) == ()

    # a sync brings a review older than eight days: the state goes on
    # without it
    rows.append((review_ids[7], 1, 10, 100, 1, 1234, 1, 8, 2400))
    rows.sort()
    runtime, _key = warm_up(additional_ignored_review_ids=(review_ids[7],))
    assert runtime.reviewed == []
    assert saved()["ignoredReviewIds"] == [review_ids[7]]
    assert rwkv_scheduler._resident_ignored_review_ids(reviewer) == (review_ids[7],)
    # the single-card read drops it
    reads: list[AbstractSet[int]] = []

    def read(
        _reviewer: object,
        *,
        card_ids: Sequence[int],
        ignored_review_ids: AbstractSet[int],
    ) -> list[Sequence[object]]:
        reads.append(ignored_review_ids)
        return []

    with monkeypatch.context() as patch:
        patch.setattr(rwkv_scheduler, "_historical_rwkv_review_rows", read)
        assert rwkv_scheduler._rwkv_card_history_rows(reviewer, [1]) == []
    assert reads == [frozenset({review_ids[7]})]

    # a new review, and the metadata cannot be written: the restore appends
    # the review to the resident state, which keeps its ignored reviews, and
    # the saved cache stays the one before
    rows.append((review_ids[17], 1, 10, 100, 3, 1234, 1, 18, 2500))
    before = (tmp_path / "rwkv-state-cache" / "state-v1.meta.json").read_bytes()
    atomic_write = rwkv_scheduler._atomic_write

    def failing_write(path: Path, data: bytes) -> None:
        if path.name == rwkv_scheduler._RWKV_STATE_CACHE_META_FILE:
            raise OSError("disk full")
        atomic_write(path, data)

    monkeypatch.setattr(rwkv_scheduler, "_atomic_write", failing_write)
    runtime, _key = warm_up()
    assert runtime.reviewed == [(1, 3)]
    assert rwkv_scheduler._resident_ignored_review_ids(reviewer) == (review_ids[7],)
    assert (tmp_path / "rwkv-state-cache" / "state-v1.meta.json").read_bytes() == (
        before
    )

    # the next start reads the old cache, whole, with its ignored review,
    # and replays only the new review again
    monkeypatch.setattr(rwkv_scheduler, "_atomic_write", atomic_write)
    runtime, _key = warm_up()
    assert runtime.reviewed == [(1, 3)]
    assert rwkv_scheduler._resident_ignored_review_ids(reviewer) == (review_ids[7],)
    assert saved()["ignoredReviewIds"] == [review_ids[7]]
    assert saved()["lastReviewId"] == review_ids[17]


# The other half: the save that would record a new ignored review fails. The
# resident state goes on without the review and says so in memory; the file
# still holds the cache without it, so the next start finds that cache no
# longer describes the history and builds it again, with nothing ignored.
def test_a_failed_save_of_new_ignored_reviews_keeps_memory_and_file_apart(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    review_ids = {day: (day * 86_400 + 100) * 1000 for day in (0, 7, 8, 12, 16)}
    rows = [
        (review_ids[day], 1, 10, 100, ease, 1234, 1, day + 1, 2500)
        for day, ease in zip((0, 8, 12, 16), (2, 3, 4, 2), strict=True)
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    meta_path = tmp_path / "rwkv-state-cache" / "state-v1.meta.json"

    def warm_up(**kwargs: Any) -> _CacheRuntime:
        runtime = _CacheRuntime()
        set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
        assert rwkv_scheduler._warm_up_reviewer_backend(reviewer, **kwargs) is True
        return runtime

    warm_up()
    before = meta_path.read_bytes()
    rows.append((review_ids[7], 1, 10, 100, 1, 1234, 1, 8, 2400))
    rows.sort()
    atomic_write = rwkv_scheduler._atomic_write

    def failing_write(path: Path, data: bytes) -> None:
        if path.name == rwkv_scheduler._RWKV_STATE_CACHE_META_FILE:
            raise OSError("disk full")
        atomic_write(path, data)

    monkeypatch.setattr(rwkv_scheduler, "_atomic_write", failing_write)
    assert warm_up(additional_ignored_review_ids=(review_ids[7],)).reviewed == []
    assert rwkv_scheduler._resident_ignored_review_ids(reviewer) == (review_ids[7],)
    assert meta_path.read_bytes() == before

    monkeypatch.setattr(rwkv_scheduler, "_atomic_write", atomic_write)
    assert len(warm_up().reviewed) == len(rows)
    assert rwkv_scheduler._resident_ignored_review_ids(reviewer) == ()
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert "ignoredReviewIds" not in metadata


def test_a_failed_store_metadata_write_keeps_the_deltas_the_old_metadata_needs(
    tmp_path: Path,
) -> None:
    """The store save writes its metadata, the commit point, before it
    empties the deltas log: a failed write leaves the old metadata with the
    deltas and the segment it names, the old cache whole."""
    cache_dir = tmp_path / "rwkv-state-cache"
    cache_dir.mkdir()
    live_store = cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_STORE_FILE
    live_store.write_bytes(b"delta-store")
    meta_path = cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_META_FILE
    meta_path.write_bytes(b'{"old":true}')
    deltas_path = cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_DELTAS_FILE
    deltas_path.write_bytes(b"old-deltas")
    context = rwkv_scheduler._RwkvStateCacheWriteContext(
        cache_dir=cache_dir,
        metadata_base={"version": rwkv_scheduler._RWKV_STATE_CACHE_VERSION},
        state_store_path=live_store,
        state_store_generation="generation",
        state_store_temporary=False,
        state_store_head_segment_id=2,
    )

    class Backend:
        def finish_state_cache_checkpoints(self) -> None:
            pass

    def failing_write(path: Path, data: bytes) -> None:
        if path == meta_path:
            raise OSError("disk full")
        path.write_bytes(data)

    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rwkv_scheduler, "_atomic_write", failing_write)
        with pytest.raises(OSError, match="disk full"):
            rwkv_scheduler._save_reviewer_backend_state_store(
                reviewer,
                _rwkv_checkpoint_test_history(3),
                backend=cast(Any, Backend()),
                checkpoint_entries=[],
                context=context,
            )

    assert meta_path.read_bytes() == b'{"old":true}'
    assert deltas_path.read_bytes() == b"old-deltas"
    assert live_store.read_bytes() == b"delta-store"


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: a sync that
# brings reviews older than the replay window says nothing and asks for
# nothing; once it has finished, RWKV reads the whole history again by itself.
def test_post_sync_refresh_ignores_reviews_older_than_eight_days(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    review_ids = {day: (day * 86_400 + 100) * 1000 for day in (0, 7, 8, 12, 14, 15, 16)}
    rows = [
        (review_ids[day], 1, 10, 100, ease, 1234, 1, day + 1, 2500)
        for day, ease in zip(
            (0, 8, 12, 14, 15, 16),
            (2, 3, 4, 2, 3, 4),
            strict=True,
        )
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    warnings: list[str] = []
    monkeypatch.setattr(
        "aqt.utils.show_warning",
        lambda message, **_kwargs: warnings.append(message),
    )

    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    runtime.reviewed.clear()

    rows.append((review_ids[7], 1, 10, 100, 1, 1234, 1, 8, 2400))
    rows.sort()
    _taskman, _progress_updates = _attach_progress_taskman(reviewer.mw)
    completed: list[bool] = []

    rebuilds: list[dict[str, object]] = []
    build = rwkv_scheduler.build_rwkv_state_cache_with_progress

    def record_rebuild(mw: object, **kwargs: Any) -> None:
        # the sync itself only skips the old review
        metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
        assert metadata is not None
        assert metadata["ignoredReviewIds"] == [review_ids[7]]
        assert runtime.reviewed == []
        rebuilds.append(kwargs)
        build(mw, **kwargs)

    monkeypatch.setattr(
        rwkv_scheduler, "build_rwkv_state_cache_with_progress", record_rebuild
    )
    monkeypatch.setattr("aqt.utils.tooltip", lambda *args, **kwargs: None)

    rwkv_scheduler.refresh_rwkv_state_after_sync(
        reviewer.mw,
        lambda: completed.append(True),
        remote_review_ids=(review_ids[7],),
    )

    assert completed == [True]
    # no message; the whole history is read again, the old review included
    assert warnings == []
    assert rebuilds == [{"force_rebuild": True}]
    assert len(runtime.reviewed) == len(rows)
    rebuilt_metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert rebuilt_metadata is not None
    assert "ignoredReviewIds" not in rebuilt_metadata
    assert (
        rwkv_scheduler._read_rwkv_state_cache_binary(
            reviewer,
            backend=backend,
        )
        is not None
    )


def test_stale_post_sync_failure_does_not_clobber_newer_ready_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    class Backend:
        def __init__(self) -> None:
            self.state = "pre-sync"
            self.restored: list[str] = []

        def cache_snapshot(self) -> str:
            return self.state

        def restore_cache_snapshot(self, snapshot: str) -> None:
            self.restored.append(snapshot)
            self.state = snapshot

    class DeferredTaskman:
        def __init__(self) -> None:
            self.future: Future[bool] | None = None
            self.on_done: Callable[[Future[bool]], None] | None = None

        def with_progress(
            self,
            task: Callable[[], bool],
            on_done: Callable[[Future[bool]], None],
            **_kwargs: object,
        ) -> None:
            self.future = Future()
            self.future.set_result(task())
            self.on_done = on_done

        def finish(self) -> None:
            assert self.future is not None
            assert self.on_done is not None
            self.on_done(self.future)

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[key] = None
    monkeypatch.setattr(
        rwkv_scheduler,
        "_warm_up_reviewer_backend",
        lambda reviewer, *, progress=None, additional_ignored_review_ids=(), **_kw: (
            False
        ),
    )
    taskman = DeferredTaskman()
    reviewer.mw.taskman = taskman
    completed: list[bool] = []

    rwkv_scheduler.refresh_rwkv_state_after_sync(
        reviewer.mw,
        lambda: completed.append(True),
    )

    assert key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler.rwkv_state_cache_loading(reviewer.mw) is True
    assert completed == []

    backend.state = "newer-ready"
    generation = rwkv_scheduler._reviewer_backend_warmup_generations[key]
    newer_identity = replace(_rwkv_resident_identity(), last_review_id=123)
    assert rwkv_scheduler._publish_reviewer_backend_state(
        key,
        newer_identity,
        expected_generation=generation,
    )

    taskman.finish()

    assert backend.restored == []
    assert backend.state == "newer-ready"
    assert rwkv_scheduler._reviewer_backend_warmup_states[key] == newer_identity
    assert rwkv_scheduler.rwkv_state_cache_loading(reviewer.mw) is False
    assert completed == [True]


def test_post_sync_refresh_cleans_up_when_with_progress_raises(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[key] = None
    restored: list[RwkvBackendCacheSnapshot] = []
    original_restore = backend.restore_cache_snapshot

    def restore(snapshot: RwkvBackendCacheSnapshot) -> None:
        restored.append(snapshot)
        original_restore(snapshot)

    monkeypatch.setattr(backend, "restore_cache_snapshot", restore)

    class Taskman:
        def with_progress(
            self,
            task: Callable[[], bool],
            on_done: Callable[[Future[bool]], None],
            **_kwargs: object,
        ) -> None:
            future: Future[bool] = Future()
            future.set_exception(RuntimeError("failed to launch progress task"))
            on_done(future)
            raise RuntimeError("failed after callback")

    reviewer.mw.taskman = Taskman()
    completed: list[bool] = []

    rwkv_scheduler.refresh_rwkv_state_after_sync(
        reviewer.mw,
        lambda: completed.append(True),
    )

    assert restored == []
    assert key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler.rwkv_state_cache_loading(reviewer.mw) is False
    assert completed == [True]


def test_rwkv_state_cache_build_uses_modal_progress(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    monkeypatch.setattr("aqt.utils.tooltip", lambda *args, **kwargs: None)
    prewarm_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "prewarm_reviewer_queue_score_cache",
        lambda _reviewer, **kwargs: prewarm_calls.append(kwargs),
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    taskman, progress_updates = _attach_progress_taskman(reviewer.mw)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(reviewer.mw)

    assert taskman.with_progress_kwargs is not None
    assert taskman.with_progress_kwargs["immediate"] is True
    assert taskman.with_progress_kwargs["uses_collection"] is True
    assert taskman.with_progress_kwargs["title"] == _tr().qt_misc_review_history_title()
    assert prewarm_calls == [
        {
            "reason": "state cache build",
            "include_parent_scope": False,
        }
    ]
    assert rwkv_scheduler.rwkv_state_cache_usable(reviewer.mw) is True
    assert any(
        update["value"] == 0
        and update["max"] == 2
        and _plain(update["label"]).startswith(
            "Collecting your reviews: 0 of 2 reviews"
        )
        for update in progress_updates
    )
    assert any(
        update["value"] == 2
        and update["max"] == 2
        and _plain(update["label"]).startswith(
            "Collecting your reviews: 2 of 2 reviews"
        )
        for update in progress_updates
    )
    assert any(
        update["value"] == 2
        and update["max"] == 2
        and _plain(update["label"])
        == "Reading your review history: 2 of 2 reviews, about 0s left"
        for update in progress_updates
    )


def test_rwkv_state_cache_build_skips_review_retrievability_cache_by_default(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    monkeypatch.setattr("aqt.utils.tooltip", lambda *args, **kwargs: None)
    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    _attach_progress_taskman(reviewer.mw)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(reviewer.mw)

    assert runtime.reviewed == [(1, 2), (1, 3)]
    assert rwkv_scheduler.rwkv_state_cache_usable(reviewer.mw) is True
    assert reviewer.mw.col.rwkv_retrievability_rows == []


def test_rwkv_state_cache_build_warns_when_only_session_state_is_ready(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    warnings: list[str] = []
    tooltips: list[str] = []

    def warm_up(_mw: object, **kwargs: object) -> bool:
        on_error = kwargs.get("on_cache_persistence_error")
        assert callable(on_error)
        on_error(PermissionError("simulated locked cache file"))
        return True

    monkeypatch.setattr(rwkv_scheduler, "warm_up_rwkv_state", warm_up)
    monkeypatch.setattr(
        "aqt.utils.show_warning",
        lambda text, **_kwargs: warnings.append(text),
    )
    monkeypatch.setattr(
        "aqt.utils.tooltip",
        lambda text, **_kwargs: tooltips.append(text),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "prewarm_reviewer_queue_score_cache",
        lambda *_args, **_kwargs: None,
    )
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    _attach_progress_taskman(reviewer.mw)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(reviewer.mw)

    assert tooltips == []
    assert len(warnings) == 1
    assert "ready for this session" in warnings[0]
    assert "simulated locked cache file" in warnings[0]
    assert str(tmp_path / "rwkv-state-cache") in warnings[0]
    assert rwkv_scheduler.rwkv_state_cache_loading(reviewer.mw) is False


def test_warmup_keeps_resident_identity_when_cache_write_fails(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    review_id = (42 * 86_400 + 1000) * 1000
    rows = [(review_id, 1, 10, 100, 3, 1234, 1, 5, 2500)]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    expected_history = rwkv_scheduler._historical_rwkv_review_inputs(reviewer)

    def fail_write(_path: Path, _data: bytes) -> None:
        raise OSError("simulated state-cache write failure")

    monkeypatch.setattr(rwkv_scheduler, "_atomic_write", fail_write)
    persistence_errors: list[Exception] = []

    assert (
        rwkv_scheduler._warm_up_reviewer_backend(
            reviewer,
            on_cache_persistence_error=persistence_errors.append,
        )
        is True
    )
    assert len(persistence_errors) == 1
    assert str(persistence_errors[0]) == "simulated state-cache write failure"

    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = rwkv_scheduler._reviewer_backend_warmup_states[warmup_key]
    assert resident_identity == rwkv_scheduler._resident_state_identity(
        expected_history
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_rwkv_state_cache_metadata",
        lambda _reviewer: pytest.fail(
            "resident identity must not be recovered from stale disk metadata"
        ),
    )
    assert rwkv_scheduler._rwkv_ready_state_cache_history_identity(
        reviewer
    ) == rwkv_scheduler._resident_state_identity(expected_history)


def test_rwkv_state_cache_build_backfills_missing_review_retrievability_cache(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    monkeypatch.setattr("aqt.utils.tooltip", lambda *args, **kwargs: None)

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    reviewer.mw.col.rwkv_retrievability_rows.clear()
    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    _attach_progress_taskman(reviewer.mw)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(
        reviewer.mw,
        record_retrievability_cache=True,
    )

    assert runtime.reviewed == [(1, 2), (1, 3)]
    assert [
        (review_id, prediction, source)
        for review_id, prediction, source, *_ in reviewer.mw.col.rwkv_retrievability_rows
    ] == [
        (first_review, pytest.approx(0.45), "rwkv_state_cache_build"),
        (second_review, pytest.approx(0.45), "rwkv_state_cache_build"),
    ]


def test_rwkv_state_cache_build_backfills_missing_review_cache_when_already_warm(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    monkeypatch.setattr("aqt.utils.tooltip", lambda *args, **kwargs: None)

    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    reviewer.mw.col.rwkv_retrievability_rows.clear()
    runtime.reviewed.clear()
    _attach_progress_taskman(reviewer.mw)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(
        reviewer.mw,
        record_retrievability_cache=True,
    )

    assert runtime.reviewed == [(1, 2), (1, 3)]
    assert [
        (review_id, prediction, source)
        for review_id, prediction, source, *_ in reviewer.mw.col.rwkv_retrievability_rows
    ] == [
        (first_review, pytest.approx(0.45), "rwkv_state_cache_build"),
        (second_review, pytest.approx(0.45), "rwkv_state_cache_build"),
    ]


def test_ensure_rwkv_calibration_data_generates_once_and_restores_state(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    runtime = _CacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler.warm_up_rwkv_state(reviewer.mw) is True
    before = backend.cache_snapshot()
    assert reviewer.mw.col.rwkv_retrievability_rows == []
    assert rwkv_scheduler.rwkv_calibration_data_available(reviewer.mw) is False

    runtime.reviewed.clear()
    assert rwkv_scheduler.ensure_rwkv_calibration_data(reviewer.mw) is True
    assert runtime.reviewed == [(1, 2), (1, 3)]
    assert backend.cache_snapshot() == before
    assert rwkv_scheduler.rwkv_calibration_data_available(reviewer.mw) is True
    assert {row[4] for row in reviewer.mw.col.rwkv_retrievability_rows} == {
        rwkv_scheduler._RWKV_RETRIEVABILITY_SAMPLE_ROLE_FINAL_FIT,
        rwkv_scheduler._RWKV_RETRIEVABILITY_SAMPLE_ROLE_TEST_FOLD,
    }

    runtime.reviewed.clear()
    assert rwkv_scheduler.ensure_rwkv_calibration_data(reviewer.mw) is True
    assert runtime.reviewed == []


def test_rwkv_calibration_recompute_uses_fsrs_validation_folds(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_active_fsrs_validation_fold_indices",
        lambda _reviewer, *, last_review_id, **_kwargs: {first_review: 3},
    )

    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler.warm_up_rwkv_state(reviewer.mw) is True

    assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True
    cache_rows = {
        review_id: (sample_role, fold_index)
        for review_id, _prediction, _source, _updated_at, sample_role, fold_index in (
            reviewer.mw.col.rwkv_retrievability_rows
        )
    }
    assert cache_rows == {
        first_review: (
            rwkv_scheduler._RWKV_RETRIEVABILITY_SAMPLE_ROLE_TEST_FOLD,
            3,
        ),
        second_review: (
            rwkv_scheduler._RWKV_RETRIEVABILITY_SAMPLE_ROLE_FINAL_FIT,
            -1,
        ),
    }


def test_rwkv_calibration_fold_roles_fall_back_to_chronological_split(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    history = _rwkv_checkpoint_test_history(10)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_active_fsrs_validation_fold_indices",
        lambda _reviewer, *, last_review_id, **_kwargs: None,
    )

    sample_roles, fold_indices = rwkv_scheduler._rwkv_calibration_fold_role_maps(
        object(),
        history,
    )

    assert [sample_roles[review_id] for review_id in history.review_ids] == [
        *[rwkv_scheduler._RWKV_RETRIEVABILITY_SAMPLE_ROLE_FINAL_FIT] * 7,
        *[rwkv_scheduler._RWKV_RETRIEVABILITY_SAMPLE_ROLE_TEST_FOLD] * 3,
    ]
    assert [fold_indices[review_id] for review_id in history.review_ids] == [
        *[-1] * 7,
        *[0] * 3,
    ]


def test_rwkv_calibration_alignment_rejects_legacy_fold_indices(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        rwkv_scheduler,
        "_active_fsrs_validation_fold_indices",
        lambda _reviewer, *, last_review_id: {1_000: 3},
    )

    class DB:
        def all(self, _sql: str, _last_review_id: int) -> list[tuple[int, int]]:
            return [(1_000, 0)]

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=DB())))

    assert (
        rwkv_scheduler._rwkv_calibration_test_folds_match_fsrs(
            reviewer,
            last_review_id=1_000,
        )
        is False
    )


def test_active_fsrs_validation_folds_follow_graph_role_precedence() -> None:
    connection = sqlite3.connect(":memory:")
    connection.execute(
        """
create table search_stats_fsrs_review_retrievability (
  revlog_id integer not null,
  prediction real not null,
  source text not null,
  updated_at integer not null,
  sample_role text not null,
  fold_index integer not null
)
"""
    )
    connection.executemany(
        """
insert into search_stats_fsrs_review_retrievability
  (revlog_id, prediction, source, updated_at, sample_role, fold_index)
values (?, 0.5, 'test', ?, ?, ?)
""",
        [
            (1_000, 10, "final_fit", -1),
            (1_000, 10, "validation_fold", 2),
            (2_000, 10, "validation_fold", 3),
            (2_000, 11, "post_optimization", -1),
            (3_000, 12, "validation_fold", 4),
            (4_000, 13, "validation_fold", 1),
        ],
    )

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[int, int]]:
            return cast(list[tuple[int, int]], connection.execute(sql, args).fetchall())

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=DB())))

    assert rwkv_scheduler._active_fsrs_validation_fold_indices(
        reviewer,
        last_review_id=3_000,
    ) == {1_000: 2, 3_000: 4}


def _fold_cache_connection() -> sqlite3.Connection:
    """An FSRS prediction cache with every case of the fold read: reviews
    whose newest row is a validation fold, a final fit or a post-optimization
    row, reviews with an older validation row, reviews past the last one,
    and reviews without rows."""
    connection = sqlite3.connect(":memory:")
    connection.execute(
        """
create table search_stats_fsrs_review_retrievability (
  revlog_id integer not null,
  prediction real not null,
  source text not null,
  updated_at integer not null,
  sample_role text not null,
  fold_index integer not null
)
"""
    )
    rows = []
    for review in range(1, 400):
        review_id = review * 1_000
        kind = review % 5
        if kind == 0:
            continue
        rows.append((review_id, 10, "final_fit", -1))
        if kind in (1, 2):
            rows.append((review_id, 10 + kind, "validation_fold", review % 4))
        if kind == 2:
            rows.append((review_id, 13, "post_optimization", -1))
        if kind == 3:
            rows.append((review_id, 9, "validation_fold", 3))
        if kind == 4:
            rows.append((review_id, 20, "validation_fold", 1))
            rows.append((review_id, 15, "validation_fold", 2))
    connection.executemany(
        """
insert into search_stats_fsrs_review_retrievability
  (revlog_id, prediction, source, updated_at, sample_role, fold_index)
values (?, 0.5, 'test', ?, ?, ?)
""",
        rows,
    )
    return connection


class _FoldCacheDB:
    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection
        self.queries = 0
        self.sqls: list[str] = []
        self.before_query: Callable[[int], None] = lambda _query: None

    def all(self, sql: str, *args: object) -> list[tuple[int, int]]:
        self.queries += 1
        self.sqls.append(sql)
        self.before_query(self.queries)
        return cast(
            list[tuple[int, int]], self.connection.execute(sql, args).fetchall()
        )

    def scalar(self, sql: str, *args: object) -> object:
        return self.connection.execute(sql, args).fetchone()[0]


def _fold_reviewer(db: object) -> SimpleNamespace:
    return SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=db)))


def test_fsrs_validation_folds_read_in_parts_are_the_one_query() -> None:
    """The folds read in ranges of review ids are those of the one query, in
    the same order, whatever the review ids the ranges are cut at."""
    db = _FoldCacheDB(_fold_cache_connection())
    reviewer = _fold_reviewer(db)
    last_review_id = 350_000
    one_query = rwkv_scheduler._active_fsrs_validation_fold_indices(
        reviewer, last_review_id=last_review_id
    )
    assert db.queries == 1
    assert one_query and len(one_query) > 100
    review_id_sets = [
        [review * 1_000 for review in range(1, 351)],
        [review * 1_000 for review in range(351, 0, -1)],
        [review * 1_000 for review in range(100, 200)],
        [7_000] * 64,
    ]
    for review_ids in review_id_sets:
        db.queries = 0
        in_parts = rwkv_scheduler._active_fsrs_validation_fold_indices(
            reviewer, last_review_id=last_review_id, review_ids=review_ids
        )
        assert list(in_parts.items()) == list(one_query.items())
        assert db.queries > 1


def test_fsrs_validation_folds_read_again_after_a_write_between_parts() -> None:
    """A write between two ranges makes the read start again, so the folds
    are those of one moment; writes that keep coming make it one query."""
    connection = _fold_cache_connection()
    db = _FoldCacheDB(connection)
    reviewer = _fold_reviewer(db)
    review_ids = [review * 1_000 for review in range(1, 400)]

    def write_once(query: int) -> None:
        if query == 3:
            connection.execute(
                "update search_stats_fsrs_review_retrievability "
                "set updated_at = 30 where revlog_id = 4000 and fold_index = 2"
            )

    db.before_query = write_once
    in_parts = rwkv_scheduler._active_fsrs_validation_fold_indices(
        reviewer, last_review_id=500_000, review_ids=review_ids
    )
    db.before_query = lambda _query: None
    after_the_write = rwkv_scheduler._active_fsrs_validation_fold_indices(
        reviewer, last_review_id=500_000
    )
    assert in_parts == after_the_write
    assert in_parts[4_000] == 2

    def write_always(_query: int) -> None:
        connection.execute(
            "update search_stats_fsrs_review_retrievability set prediction = 0.5"
        )

    db.before_query = write_always
    db.sqls.clear()
    kept_writing = rwkv_scheduler._active_fsrs_validation_fold_indices(
        reviewer, last_review_id=500_000, review_ids=review_ids
    )
    part_queries = sum("?2" in sql for sql in db.sqls)
    attempts = rwkv_scheduler._FSRS_VALIDATION_FOLD_READ_ATTEMPTS
    assert part_queries > attempts and part_queries % attempts == 0
    # then the one query
    assert len(db.sqls) == part_queries + 1 and "?2" not in db.sqls[-1]
    assert kept_writing == after_the_write


def test_rwkv_state_cache_build_satisfies_sse_explicit_revlog_contract(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    assert (
        rwkv_scheduler.warm_up_rwkv_state(
            reviewer.mw,
            force_rebuild=True,
            require_retrievability_cache=True,
        )
        is True
    )

    assert _rwkv_sse_harness_review_retrievability(
        reviewer.mw.col,
        [first_review, second_review],
    ) == {
        "column": "search_stats_rwkv_review_retrievability",
        "data": [
            (first_review, pytest.approx(0.45)),
            (second_review, pytest.approx(0.45)),
        ],
    }
    assert _rwkv_sse_harness_review_retrievability(
        reviewer.mw.col,
        [first_review, second_review + 1],
    ) == {"column": None, "data": []}


def test_srs_benchmark_state_cache_build_satisfies_sse_explicit_revlog_contract(
    monkeypatch,
    tmp_path,
) -> None:
    from aqt.rwkv_srs_benchmark import SrsBenchmarkRwkvReviewerBackend

    class Probability:
        def item(self) -> float:
            return 0.72

    class Process:
        def __init__(self) -> None:
            self.query_rows: list[dict[str, object]] = []
            self.answer_rows: list[dict[str, object]] = []

        def imm_predict(self, row: dict[str, object]) -> Probability:
            self.query_rows.append(row)
            return Probability()

        def process_row(self, row: dict[str, object]) -> object:
            self.answer_rows.append(row)
            return object()

    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    process = Process()
    set_reviewer_backend(SrsBenchmarkRwkvReviewerBackend(process=process))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    assert (
        rwkv_scheduler.warm_up_rwkv_state(
            reviewer.mw,
            force_rebuild=True,
            require_retrievability_cache=True,
        )
        is True
    )

    assert [row["rating"] for row in process.query_rows] == [1, 1]
    assert [row["rating"] for row in process.answer_rows] == [2, 3]
    assert process.query_rows[0]["elapsed_seconds"] > 0
    assert process.answer_rows[0]["elapsed_days"] == -1
    assert process.answer_rows[0]["elapsed_seconds"] == -1
    assert _rwkv_sse_harness_review_retrievability(
        reviewer.mw.col,
        [first_review, second_review],
    ) == {
        "column": "search_stats_rwkv_review_retrievability",
        "data": [
            (first_review, pytest.approx(0.72)),
            (second_review, pytest.approx(0.72)),
        ],
    }


def test_rwkv_state_cache_force_rebuild_replays_full_history(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    assert rwkv_scheduler.warm_up_rwkv_state(reviewer.mw) is True
    assert runtime.reviewed == [(1, 2), (1, 3)]

    runtime.reviewed.clear()
    assert rwkv_scheduler.warm_up_rwkv_state(reviewer.mw) is True
    assert runtime.reviewed == []

    assert (
        rwkv_scheduler.warm_up_rwkv_state(
            reviewer.mw,
            force_rebuild=True,
        )
        is True
    )

    assert runtime.reviewed == [(1, 2), (1, 3)]
    assert runtime.restored_cache_states[-1] == b"runtime-cache"
    assert reviewer.mw.col.rwkv_retrievability_rows == []


def test_stateful_backend_uses_runtime_bulk_warmup_for_empty_state() -> None:
    class BulkWarmUpRuntime:
        def __init__(self) -> None:
            self.reviews: list[RwkvReviewInput] = []

        def warm_up_reviews(
            self,
            reviews: list[RwkvReviewInput],
            *,
            review_ids: list[int] | None,
            prediction_recorder: Any,
            progress: Any,
        ) -> RwkvBackendCacheSnapshot:
            self.reviews = list(reviews)
            if prediction_recorder is not None and review_ids is not None:
                prediction_recorder(review_ids[0], 0.31)
                prediction_recorder(review_ids[1], 0.42)
            if progress is not None:
                progress(RwkvWarmUpProgress(processed_reviews=2, total_reviews=2))

            return RwkvBackendCacheSnapshot(
                card_states={1: b"card-1", 2: b"card-2"},
                note_states={10: b"note-10", 20: b"note-20"},
                deck_states={100: b"deck-100"},
                preset_states={1000: b"preset-1000"},
                global_state=b"global",
                runtime_state=b"runtime",
            )

        def review(self, **kwargs: object) -> RwkvReviewTransition:
            raise AssertionError("bulk warm-up should replace per-review replay")

    first = RwkvReviewInput(
        identity=RwkvReviewIdentity(card_id=1, note_id=10, deck_id=100, preset_id=1000),
        is_query=False,
        ease=2,
        duration_millis=1234,
        card_type=2,
        card_queue=2,
        card_due=50,
        interval_days=4,
        ease_factor=2500,
        reps=5,
        lapses=1,
        day_offset=42,
        current_state_kind="normal",
        current_normal_state_kind="review",
        current_elapsed_days=7,
        current_elapsed_seconds=604800,
    )
    second = RwkvReviewInput(
        identity=RwkvReviewIdentity(card_id=2, note_id=20, deck_id=100, preset_id=1000),
        is_query=False,
        ease=3,
        duration_millis=2345,
        card_type=2,
        card_queue=2,
        card_due=50,
        interval_days=5,
        ease_factor=2400,
        reps=6,
        lapses=1,
        day_offset=43,
        current_state_kind="normal",
        current_normal_state_kind="review",
        current_elapsed_days=8,
        current_elapsed_seconds=691200,
    )
    runtime = BulkWarmUpRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    recorded: list[tuple[int, float]] = []
    progress_updates: list[RwkvWarmUpProgress] = []

    backend.warm_up(
        [first, second],
        review_ids=[101, 102],
        prediction_recorder=lambda review_id, retrievability: recorded.append(
            (review_id, retrievability)
        ),
        progress=progress_updates.append,
    )

    snapshot = backend.cache_snapshot()
    assert runtime.reviews == [first, second]
    assert recorded == [(101, 0.31), (102, 0.42)]
    assert snapshot.card_states == {1: b"card-1", 2: b"card-2"}
    assert snapshot.note_states == {10: b"note-10", 20: b"note-20"}
    assert snapshot.deck_states == {100: b"deck-100"}
    assert snapshot.preset_states == {1000: b"preset-1000"}
    assert snapshot.global_state == b"global"
    assert snapshot.runtime_state is None
    assert progress_updates[-1] == RwkvWarmUpProgress(
        processed_reviews=2,
        total_reviews=2,
    )


def test_stateful_backend_keeps_resident_runtime_state_out_of_python() -> None:
    runtime = _ResidentCacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviews = [
        _warm_up_review_input(card_id=1, note_id=10, ease=2),
        _warm_up_review_input(card_id=2, note_id=20, ease=3),
    ]

    backend.warm_up(reviews)

    assert runtime.return_snapshot_flags == [False]
    assert backend._card_states == {}
    assert backend._note_states == {}
    assert backend._deck_states == {}
    assert backend._preset_states == {}
    assert backend._global_state is None
    snapshot = backend.cache_snapshot()
    assert snapshot.card_states == {1: b"card-1-2", 2: b"card-2-3"}
    assert snapshot.note_states == {10: b"note-10-2", 20: b"note-20-3"}
    assert snapshot.global_state == b"global-2"


def test_stateful_backend_records_final_warmup_checkpoint() -> None:
    runtime = _ResidentCacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviews = [
        _warm_up_review_input(card_id=1, note_id=10, ease=2),
        _warm_up_review_input(card_id=2, note_id=20, ease=3),
    ]
    recorded: list[int] = []

    backend.warm_up(
        reviews,
        snapshot_after_reviews=[1, len(reviews)],
        snapshot_recorder=lambda review_count, _snapshot: recorded.append(review_count),
    )

    assert recorded == [1, 2]


def test_stateful_backend_continues_resident_state_after_cache_restore() -> None:
    runtime = _ResidentCacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    restored = RwkvBackendCacheSnapshot(
        card_states={1: b"card-1-2"},
        note_states={10: b"note-10-2"},
        deck_states={100: b"deck-100-2"},
        preset_states={1000: b"preset-1000-2"},
        global_state=b"global-1",
        runtime_state=b"runtime",
    )

    backend.restore_cache_snapshot(restored)
    backend.warm_up([_warm_up_review_input(card_id=2, note_id=20, ease=3)])

    assert runtime.reset_count == 0
    snapshot = backend.cache_snapshot()
    assert snapshot.card_states == {1: b"card-1-2", 2: b"card-2-3"}
    assert snapshot.global_state == b"global-2"
    assert backend._card_states == {}


def test_stateful_backend_answer_and_undo_restore_resident_runtime_state() -> None:
    runtime = _ResidentCacheRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviewer = _rwkv_reviewer()
    counter = _UndoCounter(reviewer)
    backend.warm_up([_warm_up_review_input(card_id=1, note_id=10, ease=2)])
    before = backend.cache_snapshot()

    counter.set(1)
    backend.review_answered(
        reviewer=reviewer,
        card=_rwkv_card(card_id=1, note_id=10, duration_millis=1234),
        ease=3,
    )
    assert backend.cache_snapshot().card_states[1] == b"card-1-3"

    assert backend.answer_undone(1, 2) == 1
    assert backend.cache_snapshot() == before
    assert backend._card_states == {}


def test_warmup_capable_backend_records_review_retrievability_cache(tmp_path) -> None:
    class Backend:
        def warm_up(
            self,
            reviews: list[RwkvReviewInput],
            *,
            review_ids: list[int] | None = None,
            prediction_recorder: Any = None,
            progress: Any = None,
        ) -> None:
            assert [review.identity.card_id for review in reviews] == [1, 2]
            if prediction_recorder is not None and review_ids is not None:
                prediction_recorder(review_ids[0], 0.21)
                prediction_recorder(review_ids[1], 0.32)
            if progress is not None:
                progress(RwkvWarmUpProgress(processed_reviews=2, total_reviews=2))

    backend = Backend()
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    progress_labels: list[str] = []

    rwkv_scheduler._warm_up_rwkv_reviews(
        reviewer,
        backend,
        backend.warm_up,
        [
            _rwkv_review_input(card_id=1, note_id=10),
            _rwkv_review_input(card_id=2, note_id=20),
        ],
        review_ids=[101, 102],
        progress=lambda label, value, max_value: progress_labels.append(label),
        label="Building RWKV state cache",
    )

    assert [
        (review_id, prediction, source)
        for review_id, prediction, source, *_ in reviewer.mw.col.rwkv_retrievability_rows
    ] == [
        (101, pytest.approx(0.21), "rwkv_state_cache_build"),
        (102, pytest.approx(0.32), "rwkv_state_cache_build"),
    ]
    assert any(
        _plain(label).startswith("Building RWKV state cache: 2 of 2 reviews")
        for label in progress_labels
    )


def test_state_cache_build_skips_prediction_metadata_without_cache_rows(
    tmp_path,
) -> None:
    class Backend:
        def warm_up(
            self,
            reviews: list[RwkvReviewInput],
            **kwargs: object,
        ) -> None:
            assert len(reviews) == 2
            assert kwargs.get("prediction_recorder") is None

    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    backend = Backend()

    rwkv_scheduler._warm_up_rwkv_reviews(
        reviewer,
        backend,
        backend.warm_up,
        [
            _rwkv_review_input(card_id=1, note_id=10),
            _rwkv_review_input(card_id=2, note_id=20),
        ],
        review_ids=[101, 102],
        progress=None,
        label="Building RWKV state cache",
        record_retrievability_cache=False,
    )


def test_embedded_warmup_batches_prediction_recording() -> None:
    from aqt.rwkv_srs_benchmark import _record_warm_up_predictions

    class Recorder:
        def __call__(self, review_id: int, retrievability: float) -> None:
            pytest.fail("batch-capable recorder should not be called per prediction")

        def record_many(self, rows: list[tuple[int, float]]) -> None:
            self.rows.append(rows)

        def __init__(self) -> None:
            self.rows: list[list[tuple[int, float]]] = []

    recorder = Recorder()
    _record_warm_up_predictions(
        recorder,
        [101, 102, 103, 104],
        1,
        [(0, 0.21), (2, 0.43), (9, 0.99)],
    )

    assert recorder.rows == [[(102, 0.21), (104, 0.43)]]


def test_startup_loads_usable_rwkv_state_cache_without_a_window(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    prewarm_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "prewarm_reviewer_queue_score_cache",
        lambda _reviewer, **kwargs: prewarm_calls.append(kwargs),
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    restored_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored_runtime))
    taskman, progress_updates = _attach_progress_taskman(reviewer.mw)
    history_builds = 0
    history_kwargs: list[dict[str, object]] = []
    build_history = rwkv_scheduler._historical_rwkv_review_inputs

    def counted_history_build(*args: object, **kwargs: object) -> object:
        nonlocal history_builds
        history_builds += 1
        history_kwargs.append(kwargs)
        return build_history(*args, **kwargs)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_historical_rwkv_review_inputs",
        counted_history_build,
    )

    rwkv_scheduler.prepare_rwkv_state_cache_on_startup(reviewer.mw)

    # pins spec/scheduling.md#sched.rwkv-startup-no-window: no window opens,
    # and the restore runs off the main thread all the same
    assert taskman.with_progress_kwargs is None
    assert taskman.background_runs == 1
    assert progress_updates == []
    assert restored_runtime.restored_cache_states == [b"runtime-cache"]
    assert restored_runtime.reviewed == []
    assert prewarm_calls == [
        {
            "reason": "startup cache load",
            "include_parent_scope": False,
        }
    ]
    assert rwkv_scheduler.rwkv_state_cache_loading(reviewer.mw) is False
    assert history_builds == 1
    # the whole-history read runs in short steps, so the collection and the
    # machine are free between them while the user works (spec
    # sched.rwkv-recordings-automatic)
    assert [kwargs.get("between_steps") for kwargs in history_kwargs] == [
        rwkv_scheduler._split_whole_history_query
    ]


def test_deck_browser_counts_wait_for_startup_cache_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    updates: list[tuple[int, object | None]] = []
    completed: list[bool] = []
    refreshes: list[str] = []
    prewarm_calls: list[int] = []

    class Taskman:
        """Holds the background work until the test releases it, so the deck
        list can be asked for its counts while the load still runs."""

        progress_task: Callable[[], bool] | None = None
        progress_done: Callable[[Future[bool]], None] | None = None

        def run_on_main(self, callback: Callable[[], None]) -> None:
            callback()

        def with_progress(
            self,
            task: Callable[[], bool],
            on_done: Callable[[Future[bool]], None],
            **_kwargs: object,
        ) -> None:
            raise AssertionError("the start-up load must open no window")

        def run_in_background(
            self,
            task: Callable[[], object],
            on_done: Callable[[Future[object]], None],
            *,
            uses_collection: bool = True,
        ) -> None:
            if self.progress_task is None:
                # the start-up load: held until the test releases it
                self.progress_task = cast(Callable[[], bool], task)
                self.progress_done = cast(Callable[[Future[bool]], None], on_done)
                return
            # the deck list's own work, which runs while that load is held
            future: Future[object] = Future()
            future.set_result(task())
            on_done(future)

    taskman = Taskman()
    mw = SimpleNamespace(
        taskman=taskman,
        state="deckBrowser",
        onRefreshTimer=lambda: refreshes.append("refresh"),
        # an open collection: a load that ends after the close refreshes
        # nothing (spec ui.close-stops-rwkv-work)
        col=SimpleNamespace(),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "load_rwkv_state_cache",
        lambda _mw, *, progress=None: True,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_score_prewarm_work_for_deck",
        lambda _reviewer, *, deck_id, reason: prewarm_calls.append(deck_id),
    )

    rwkv_scheduler.load_rwkv_state_cache_with_progress(mw)

    assert rwkv_scheduler.rwkv_state_cache_loading(mw) is True
    rwkv_scheduler.prepare_deck_browser_rwkv_counts_incrementally(
        mw,
        [10],
        should_continue=lambda: True,
        on_update=lambda deck_id, tree: updates.append((deck_id, tree)),
        on_done=completed.append,
    )
    assert updates == []
    assert completed == [False]
    assert prewarm_calls == []

    assert taskman.progress_task is not None
    assert taskman.progress_done is not None
    future: Future[bool] = Future()
    future.set_result(taskman.progress_task())
    taskman.progress_done(future)

    assert rwkv_scheduler.rwkv_state_cache_loading(mw) is False
    assert refreshes == ["refresh"]


def test_startup_load_skips_full_cache_preflight(monkeypatch) -> None:
    config_reads = 0
    load_calls: list[tuple[object, bool]] = []

    class Decks:
        def all_config(self) -> list[dict[str, object]]:
            nonlocal config_reads
            config_reads += 1
            return [
                {
                    "rwkvReviewEnabled": True,
                    "rwkvReviewDynamicPresetReplay": True,
                }
            ]

    monkeypatch.setattr(
        rwkv_scheduler,
        "rwkv_state_cache_usable",
        lambda *_args, **_kwargs: pytest.fail(
            "startup load must not run a separate full validation"
        ),
    )

    def load(
        mw: object,
        *,
        build_if_unavailable: bool = False,
    ) -> None:
        load_calls.append((mw, build_if_unavailable))

    monkeypatch.setattr(
        rwkv_scheduler,
        "load_rwkv_state_cache_with_progress",
        load,
    )
    mw = SimpleNamespace(col=SimpleNamespace(decks=Decks()))

    rwkv_scheduler.prepare_rwkv_state_cache_on_startup(mw)

    assert config_reads == 1
    assert load_calls == [(mw, True)]


def test_startup_cache_load_can_wait_until_after_sync(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    mw = SimpleNamespace()

    monkeypatch.setattr(
        rwkv_scheduler,
        "_invalidate_reviewer_backend_runtime_state_for_profile_open",
        lambda: events.append("invalidate"),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_config_state",
        lambda _reviewer: rwkv_scheduler._RwkvCollectionConfigState(True, False),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "load_rwkv_state_cache_with_progress",
        lambda _mw, *, build_if_unavailable=False: events.append(
            f"load:{build_if_unavailable}"
        ),
    )

    rwkv_scheduler.begin_rwkv_state_cache_startup(mw)
    assert events == ["invalidate"]
    assert rwkv_scheduler.rwkv_state_cache_loading(mw) is True

    events.append("sync")
    rwkv_scheduler.finish_rwkv_state_cache_startup(mw)

    assert events == ["invalidate", "sync", "load:True"]


def test_disabled_rwkv_clears_deferred_startup_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mw = SimpleNamespace()
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_config_state",
        lambda _reviewer: rwkv_scheduler._RwkvCollectionConfigState(False, False),
    )

    rwkv_scheduler.begin_rwkv_state_cache_startup(mw)
    assert rwkv_scheduler.rwkv_state_cache_loading(mw) is True

    rwkv_scheduler.finish_rwkv_state_cache_startup(mw)
    assert rwkv_scheduler.rwkv_state_cache_loading(mw) is False


def test_startup_load_launch_failure_builds_the_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    builds: list[object] = []

    class Taskman:
        def run_on_main(self, callback: Callable[[], None]) -> None:
            callback()

        def with_progress(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError("simulated launch failure")

    mw = SimpleNamespace(taskman=Taskman())
    monkeypatch.setattr(
        rwkv_scheduler,
        "_start_rwkv_state_cache_build",
        builds.append,
    )

    rwkv_scheduler.load_rwkv_state_cache_with_progress(
        mw,
        build_if_unavailable=True,
    )

    assert builds == [mw]
    assert rwkv_scheduler.rwkv_state_cache_loading(mw) is False


def test_startup_cache_miss_builds_before_refreshing_active_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    mw = SimpleNamespace(
        state="overview",
        onRefreshTimer=lambda: events.append("refresh"),
    )
    _attach_progress_taskman(mw)
    monkeypatch.setattr(
        rwkv_scheduler,
        "load_rwkv_state_cache",
        lambda _mw, *, progress=None: False,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_start_rwkv_state_cache_build",
        lambda _mw: events.append("build"),
    )

    rwkv_scheduler.load_rwkv_state_cache_with_progress(
        mw,
        build_if_unavailable=True,
    )

    assert events == ["build"]
    assert rwkv_scheduler.rwkv_state_cache_loading(mw) is False


def test_queued_startup_build_skips_a_state_that_became_ready(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    queued: list[Callable[[], None]] = []
    build_calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "build_rwkv_state_cache_with_progress",
        lambda _mw, **kwargs: build_calls.append(kwargs),
    )

    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    reviewer.mw.taskman = SimpleNamespace(run_on_main=queued.append)

    rwkv_scheduler._start_rwkv_state_cache_build(reviewer.mw)

    assert len(queued) == 1
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    with rwkv_scheduler._reviewer_backend_state_lock:
        rwkv_scheduler._reviewer_backend_warmup_states[key] = _rwkv_resident_identity()

    queued[0]()

    assert build_calls == []


# Pins spec/scheduling.md#sched.rwkv-state-cache-startup-build
def test_startup_builds_the_state_and_the_calibration_data_without_asking(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    monkeypatch.setattr("aqt.utils.tooltip", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        "aqt.utils.ask_user_dialog",
        lambda *args, **kwargs: pytest.fail("the startup build must not ask"),
    )

    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    taskman, _progress_updates = _attach_progress_taskman(reviewer.mw)

    rwkv_scheduler.prepare_rwkv_state_cache_on_startup(reviewer.mw)

    # the restore finds nothing and the build follows, neither in a window
    # (spec sched.rwkv-startup-no-window)
    assert taskman.with_progress_kwargs is None
    assert taskman.background_runs == 2
    assert runtime.reviewed == [(1, 2), (1, 3)]
    assert rwkv_scheduler.rwkv_state_cache_usable(reviewer.mw) is True
    assert [
        (review_id, prediction, source)
        for review_id, prediction, source, *_ in reviewer.mw.col.rwkv_retrievability_rows
    ] == [
        (first_review, pytest.approx(0.45), "rwkv_state_cache_build"),
        (second_review, pytest.approx(0.45), "rwkv_state_cache_build"),
    ]


def test_reviewer_rwkv_undo_restores_previous_review_state() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    counter = _UndoCounter(reviewer)
    card_a = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card_b = _rwkv_card(card_id=2, note_id=20, duration_millis=5678)
    card_c = _rwkv_card(card_id=3, note_id=30, duration_millis=6789)

    counter.set(1)
    record_reviewer_answer(reviewer, card_a, ease=3)
    counter.set(2)
    record_reviewer_answer(reviewer, card_b, ease=4)
    assert update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_c)
    assert current_reviewer_retrievability(reviewer, card_c) == pytest.approx(0.65)
    assert runtime.runtime_review_count == 2

    assert record_collection_undo(_undo_result(counter=2, next_counter=3)) == [2]
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_c)
    assert current_reviewer_retrievability(reviewer, card_c) == pytest.approx(0.55)
    assert runtime.runtime_review_count == 1

    assert record_collection_undo(_undo_result(counter=1, next_counter=4)) == [1]
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_c)
    assert current_reviewer_retrievability(reviewer, card_c) == pytest.approx(0.45)
    assert runtime.runtime_review_count == 0


def test_reviewer_rwkv_undo_restores_resident_runtime_state() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.resident_restores: list[
                tuple[RwkvReviewIdentity, RwkvReviewerStateSnapshot]
            ] = []

        def restore_warm_up_state(
            self,
            identity: RwkvReviewIdentity,
            snapshot: RwkvReviewerStateSnapshot,
        ) -> None:
            self.resident_restores.append((identity, snapshot))

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    counter = _UndoCounter(reviewer)
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )

    counter.set(1)
    record_reviewer_answer(reviewer, card, ease=3)
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
    resident_identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    record_collection_undo(_undo_result(counter=1, next_counter=2))

    assert len(runtime.resident_restores) == 1
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 2
    identity, snapshot = runtime.resident_restores[0]
    assert identity == RwkvReviewIdentity(1, 10, 100, 1000)
    assert snapshot.card_state is None
    assert snapshot.note_state is None
    assert snapshot.deck_state is None
    assert snapshot.preset_state is None
    assert snapshot.global_state is None


@pytest.mark.parametrize(
    ("operation", "handler_name"),
    [
        (record_collection_undo, "answer_undone"),
        (record_collection_redo, "answer_redone"),
    ],
)
def test_collection_undo_redo_skips_runtime_while_backend_state_is_pending(
    operation: Callable[[object], list[int]],
    handler_name: str,
) -> None:
    class Backend:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def answer_undone(self, counter: int, next_counter: int | None) -> int:
            self.calls.append("answer_undone")
            return 1

        def answer_redone(self, counter: int, next_counter: int | None) -> int:
            self.calls.append("answer_redone")
            return 1

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(historical_review_rows=[])
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[key] = identity
    rwkv_scheduler._reviewer_backend_warmup_generations[key] = 7
    rwkv_scheduler._reviewer_backend_warmup_pending_generations[key] = 7

    assert operation(_undo_result(counter=1, next_counter=2)) == []

    assert handler_name not in backend.calls
    assert key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[key] == 8
    assert rwkv_scheduler._reviewer_backend_warmup_pending_generations[key] == 7


@pytest.mark.parametrize(
    ("operation", "handler_name"),
    [
        (record_collection_undo, "answer_undone"),
        (record_collection_redo, "answer_redone"),
    ],
)
def test_collection_undo_redo_waits_for_backend_execution_without_losing_state(
    operation: Callable[[object], list[int]],
    handler_name: str,
) -> None:
    class Backend:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def answer_undone(self, counter: int, next_counter: int | None) -> int:
            self.calls.append("answer_undone")
            return 1

        def answer_redone(self, counter: int, next_counter: int | None) -> int:
            self.calls.append("answer_redone")
            return 1

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(historical_review_rows=[])
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[key] = identity

    held = threading.Event()
    release = threading.Event()

    def hold_execution_lock() -> None:
        with rwkv_scheduler._reviewer_backend_execution_lock:
            held.set()
            assert release.wait(timeout=5)

    holder = threading.Thread(target=hold_execution_lock)
    holder.start()
    assert held.wait(timeout=5)

    results: list[list[int]] = []
    completed = threading.Event()

    def invoke_operation() -> None:
        results.append(operation(_undo_result(counter=1, next_counter=2)))
        completed.set()

    worker = threading.Thread(target=invoke_operation)
    worker.start()
    try:
        assert not completed.wait(timeout=0.1)
        assert key in rwkv_scheduler._reviewer_backend_warmup_states
    finally:
        release.set()
        holder.join(timeout=5)
        worker.join(timeout=5)

    assert completed.is_set()
    assert results == [[1]]
    assert backend.calls == [handler_name]
    assert rwkv_scheduler._reviewer_backend_warmup_states[key] is None
    assert rwkv_scheduler._reviewer_backend_warmup_generations[key] == 1


@pytest.mark.parametrize(
    ("operation", "handler_name"),
    [
        (record_collection_undo, "answer_undone"),
        (record_collection_redo, "answer_redone"),
    ],
)
def test_collection_undo_redo_handler_failure_invalidates_state_without_raising(
    operation: Callable[[object], list[int]],
    handler_name: str,
) -> None:
    class Backend:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def answer_undone(self, counter: int, next_counter: int | None) -> int:
            self.calls.append("answer_undone")
            raise RuntimeError("undo failed")

        def answer_redone(self, counter: int, next_counter: int | None) -> int:
            self.calls.append("answer_redone")
            raise RuntimeError("redo failed")

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(historical_review_rows=[])
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    identity = _rwkv_resident_identity()
    rwkv_scheduler._reviewer_backend_warmup_states[key] = identity

    assert operation(_undo_result(counter=1, next_counter=2)) == []

    assert backend.calls == [handler_name]
    assert key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[key] == 1


def test_reviewer_rwkv_undo_queues_restored_cards_in_reverse_answer_order() -> None:
    reviewer = SimpleNamespace(_answeredIds=[1, 2, 3])

    rwkv_scheduler.queue_reviewer_undo_card_ids(reviewer, [3, 2])

    assert reviewer._answeredIds == [1]
    assert rwkv_scheduler.reviewer_has_undo_card_ids(reviewer)
    assert rwkv_scheduler.pop_reviewer_undo_card_id(reviewer) == 3
    assert rwkv_scheduler.reviewer_has_undo_card_ids(reviewer)
    assert rwkv_scheduler.pop_reviewer_undo_card_id(reviewer) == 2
    assert not rwkv_scheduler.reviewer_has_undo_card_ids(reviewer)
    assert rwkv_scheduler.pop_reviewer_undo_card_id(reviewer) is None


def test_reviewer_rwkv_undo_marks_queue_scores_stale_without_dropping_patch_base() -> (
    None
):
    runtime = _SharedReviewRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    rpc = _RwkvQueueScoreRpc()
    rpc.active_scores.update({1: 0.77, 2: 0.66})
    reviewer = _rwkv_reviewer(
        rpc=rpc, rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
    )
    reviewer._answeredIds = [1]
    reviewer._rwkv_review_prediction = RwkvReviewerPrediction(
        card_id=1,
        retrievability=0.45,
        review_enabled=True,
        interval_override_used=False,
    )

    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.77, 2: 0.66}
    rwkv_scheduler._rwkv_review_queue_target_maps[100] = {1: 0.90, 2: 0.90}
    rwkv_scheduler._rwkv_review_queue_score_generations[100] = 12
    rwkv_scheduler._rwkv_review_queue_score_config_keys[100] = (
        (),
        (),
    )
    cache_key = rwkv_scheduler._rwkv_review_input_batch_cache_key(
        reviewer=reviewer,
        deck_id=100,
        batch_size_override=512,
        include_new_cards=False,
    )
    assert cache_key is not None
    rwkv_scheduler._rwkv_review_input_batch_cache(reviewer)[cache_key] = (
        rwkv_scheduler.RwkvReviewInputBatchBuild(
            inputs_by_batch_size={
                512: [(1, _rwkv_review_input(card_id=1, note_id=10))]
            },
            loaded_rows=1,
            parsed_cards=1,
            cards_with_state=1,
            disabled_config_cards=0,
            eligible_cards=1,
            deck_configs=1,
            preset_elapsed_ms=0.0,
            load_elapsed_ms=0.0,
            candidate_elapsed_ms=0.0,
        )
    )

    rwkv_scheduler.queue_reviewer_undo_card_ids(reviewer, [1])

    assert reviewer._answeredIds == []
    assert rpc.calls == []
    assert rpc.active_scores == {2: pytest.approx(0.66)}
    assert rpc.card_info_calls[-1] == {"card_id": 1, "retrievability": None}
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {
        100: {1: 0.77, 2: 0.66},
    }
    assert rwkv_scheduler._rwkv_review_queue_target_maps == {
        100: {1: 0.90, 2: 0.90},
    }
    assert rwkv_scheduler._rwkv_review_queue_score_generations == {}
    assert rwkv_scheduler._rwkv_review_queue_score_config_keys == {
        100: ((), ()),
    }
    cached = rwkv_scheduler._rwkv_review_input_batch_cache(reviewer)[cache_key]
    assert cached.dirty_card_ids == (1,)
    assert cached.session_answered_ids == ()
    rows = rwkv_card_info_rows(
        reviewer=reviewer,
        card=_rwkv_card(
            card_id=1, note_id=10, duration_millis=1234, last_review_time=_RATED_AT
        ),
        fallback_source="FSRS",
    )
    assert dict(rows)["RWKV computed R"] == "45%"
    assert runtime.queries == [(1, None, None)]
    assert rpc.active_score_calls == []


def test_reviewer_rwkv_undo_refreshes_only_dirty_cached_cards(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer._answeredIds = [1, 2, 3]
    cache_key = rwkv_scheduler._rwkv_review_input_batch_cache_key(
        reviewer=reviewer,
        deck_id=100,
        batch_size_override=512,
        include_new_cards=False,
    )
    assert cache_key is not None
    cached = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={
            512: [
                (card_id, _rwkv_review_input(card_id=card_id, note_id=card_id * 10))
                for card_id in (1, 2, 3)
            ]
        },
        loaded_rows=3,
        parsed_cards=3,
        cards_with_state=3,
        disabled_config_cards=0,
        eligible_cards=3,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
        session_answered_ids=(1, 2, 3),
    )
    rwkv_scheduler._rwkv_review_input_batch_cache(reviewer)[cache_key] = cached
    refreshed_card_ids: list[list[int]] = []

    def refresh(**kwargs: object) -> rwkv_scheduler.RwkvReviewInputBatchBuild:
        card_ids = list(cast(Sequence[int], kwargs["card_ids"]))
        refreshed_card_ids.append(card_ids)
        return replace(
            cached,
            inputs_by_batch_size={
                512: [
                    (
                        3,
                        replace(
                            _rwkv_review_input(card_id=3, note_id=30),
                            current_elapsed_days=7,
                        ),
                    )
                ]
            },
        )

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_input_batches_from_backend_for_ids",
        refresh,
    )

    rwkv_scheduler.queue_reviewer_undo_card_ids(reviewer, [3])
    result = rwkv_scheduler._cached_rwkv_review_input_batch_build(
        reviewer,
        cache_key,
    )

    assert reviewer._answeredIds == [1, 2]
    assert refreshed_card_ids == [[3]]
    assert result is not None
    assert result.session_answered_ids == (1, 2)
    assert result.dirty_card_ids == ()
    assert {
        card_id
        for inputs in result.inputs_by_batch_size.values()
        for card_id, _ in inputs
    } == {1, 2, 3}


def test_reviewer_rwkv_record_undo_does_not_clear_scores_without_reviewer() -> None:
    class Backend:
        def __init__(self) -> None:
            self.undone: list[tuple[int, int | None]] = []

        def answer_undone(self, counter: int, next_counter: int | None) -> bool:
            self.undone.append((counter, next_counter))
            return True

    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer()
    reviewer.mw.col._backend = rpc
    previous_backend = set_reviewer_backend(Backend())
    try:
        record_collection_undo(_undo_result(counter=2, next_counter=3))
    finally:
        backend = set_reviewer_backend(previous_backend)

    assert isinstance(backend, Backend)
    assert backend.undone == [(2, 3)]
    assert rpc.calls == []


def test_reviewer_rwkv_redo_reapplies_review_state_with_new_counter() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    counter = _UndoCounter(reviewer)
    card_a = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card_b = _rwkv_card(card_id=2, note_id=20, duration_millis=5678)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )

    counter.set(1)
    record_reviewer_answer(reviewer, card_a, ease=3)
    record_collection_undo(_undo_result(counter=1, next_counter=2))
    record_collection_redo(_undo_result(counter=2, next_counter=3))

    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_b)
    assert current_reviewer_retrievability(reviewer, card_b) == pytest.approx(0.55)
    assert runtime.runtime_review_count == 1

    record_collection_undo(_undo_result(counter=3, next_counter=4))
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card_b)
    assert current_reviewer_retrievability(reviewer, card_b) == pytest.approx(0.45)
    assert runtime.runtime_review_count == 0


# Pins spec/ui.md#ui.fsrs7-no-rwkv-values
def test_fsrs7_card_gets_no_rwkv_prediction_and_no_card_info_rows() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(rwkv_review_enabled=False)
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    assert rwkv_review_enabled(reviewer, card) is False
    assert updated.good.normal.review.scheduled_days == 3
    assert updated.good.normal.review.fuzz_delta_days == 3
    # a loaded model predicts nothing for an FSRS-7 card
    assert current_reviewer_retrievability(reviewer, card) is None
    assert current_reviewer_diagnostics(reviewer, card, fallback_source="FSRS") is None
    assert (
        rwkv_card_info_rows(reviewer=reviewer, card=card, fallback_source="FSRS") == []
    )


def _recording_stats_scores(record: Callable[..., object]) -> Callable[[bytes], bytes]:
    """A backend's set_rwkv_stats_graph_scores_raw that hands the request's
    search and scores to `record`, as keywords."""

    def set_scores_raw(message: bytes) -> bytes:
        request = scheduler_pb2.RwkvStatsGraphScoresRequest()
        request.ParseFromString(message)
        record(search=request.search, scores=list(request.scores))
        return b""

    return set_scores_raw


# Pins spec/scheduling.md#sched.rwkv-no-first-review-retrievability
def test_rwkv_instant_reviewer_does_not_predict_a_new_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _card_runs_rwkv(monkeypatch)
    curve = False
    monkeypatch.setattr(rwkv_scheduler, "rwkv_review_enabled", lambda *args: curve)
    runtime = _SharedReviewRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    reviewer = SimpleNamespace()
    new_card = SimpleNamespace(id=1, type=0)
    review_card = SimpleNamespace(id=2, type=2)

    # RWKV-Instant: no query for a first review, so the answer stores none
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, new_card)
    assert current_reviewer_retrievability(reviewer, new_card) is None
    assert runtime.queries == []

    update_reviewer_scheduling_states(SchedulingStates(), reviewer, review_card)
    assert current_reviewer_retrievability(reviewer, review_card) == pytest.approx(0.45)
    assert [card_id for card_id, _, _ in runtime.queries] == [2]

    # RWKV-Curve still needs the curve for the first answer's intervals
    curve = True
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, new_card)
    assert [card_id for card_id, _, _ in runtime.queries] == [2, 1]


# Pins spec/scheduling.md#sched.rwkv-no-first-review-retrievability
def test_rwkv_instant_card_info_has_no_value_for_a_new_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _SharedReviewRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    monkeypatch.setattr(
        rwkv_scheduler, "_prepare_reviewer_backend_for_card_info", lambda *args: True
    )
    reviewer = _rwkv_reviewer(
        rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
    )
    review_card = _rwkv_card(card_id=2, note_id=20, duration_millis=0)
    new_card = _rwkv_card(card_id=1, note_id=10, duration_millis=0)
    new_card.type = 0
    new_card.queue = 0

    # a review card gets its RWKV-Instant row
    assert (
        rwkv_card_info_rows(reviewer=reviewer, card=review_card, fallback_source="FSRS")
        != []
    )
    queries = len(runtime.queries)
    # a new card gets no row and no query, and AnkiConnect's prop:r reads
    # the same diagnostics
    assert (
        rwkv_card_info_rows(reviewer=reviewer, card=new_card, fallback_source="SM2")
        == []
    )
    assert (
        rwkv_scheduler._queried_card_info_diagnostics(
            reviewer, new_card, fallback_source="SM2"
        )
        is None
    )
    assert len(runtime.queries) == queries


# Pins spec/scheduling.md#sched.rwkv-no-first-review-retrievability
def test_rwkv_instant_scores_no_new_card() -> None:
    """Every Python path that scores cards for Stats, a Browser search, a
    filtered deck or the queue reads a card's state from these fields."""
    timing = SimpleNamespace(
        now=42 * 86_400 + 100, days_elapsed=42, next_day_at=43 * 86_400
    )
    for from_creation in (False, True):
        fields = rwkv_scheduler._rwkv_state_fields_for_stats_graph_values(
            card_id=1_000,
            card_type=0,
            queue=0,
            last_review_time=None,
            timing=timing,
            include_suspended_review=True,
            first_review_elapsed_from_card_creation=from_creation,
        )
        assert fields[0] is rwkv_scheduler._UNSUPPORTED_RWKV_STATE
    review = rwkv_scheduler._rwkv_state_fields_for_stats_graph_values(
        card_id=1_000,
        card_type=2,
        queue=2,
        last_review_time=40 * 86_400,
        timing=timing,
        include_suspended_review=True,
        first_review_elapsed_from_card_creation=False,
    )
    assert review[:2] == ("normal", "review")


# Pins spec/ui.md#ui.fsrs7-no-rwkv-values
def test_fsrs7_collection_prepares_no_rwkv_stats_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configured: list[bool] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "configure_reviewer_backend_from_environment",
        lambda: configured.append(True) or False,
    )
    set_reviewer_backend(None)
    published: list[tuple[str, list[tuple[int, float]]]] = []
    backend = SimpleNamespace(
        set_rwkv_stats_graph_scores_raw=_recording_stats_scores(
            lambda **kwargs: published.append(
                (kwargs["search"], list(kwargs["scores"]))
            )
        )
    )
    algorithm = {"schedulingAlgorithm": "fsrs7"}
    col = SimpleNamespace(
        get_config=lambda key, default=None: algorithm.get(key, default),
        _backend=backend,
    )
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=col))

    status = prepare_stats_retrievability_scores(reviewer, "deck:current")

    assert status == rwkv_scheduler.RwkvStatsPreparationStatus.READY
    # no model is loaded, and stale RWKV scores are dropped
    assert configured == []
    assert published == [("deck:current", [])]

    algorithm["schedulingAlgorithm"] = "rwkvCurve"
    assert rwkv_scheduler.rwkv_collection_active(reviewer)


# Pins spec/scheduling.md#sched.rwkv-no-model-error
def test_startup_without_a_model_warns_instead_of_offering_a_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_config_state",
        lambda reviewer: rwkv_scheduler._RwkvCollectionConfigState(True, False),
    )
    monkeypatch.setattr(rwkv_scheduler, "rwkv_model_available", lambda: False)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_set_rwkv_state_cache_loading",
        lambda mw, loading: events.append(f"loading={loading}"),
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_show_rwkv_model_missing", lambda mw: events.append("warn")
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "load_rwkv_state_cache_with_progress",
        lambda *args, **kwargs: pytest.fail("no state to load without a model"),
    )

    rwkv_scheduler.finish_rwkv_state_cache_startup(SimpleNamespace())

    assert events == ["loading=False", "warn"]


# Pins spec/scheduling.md#sched.rwkv-no-model-error
def test_rwkv_instant_card_info_says_the_model_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_reviewer_backend(None)
    monkeypatch.setattr(
        rwkv_scheduler, "configure_reviewer_backend_from_environment", lambda: False
    )
    reviewer = _rwkv_reviewer(
        rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
    )
    card = _rwkv_card(
        card_id=1, note_id=10, duration_millis=1234, last_review_time=_RATED_AT
    )

    rows = rwkv_card_info_rows(reviewer=reviewer, card=card, fallback_source="FSRS")

    from aqt.utils import tr

    assert rows == [("RWKV computed R", tr.qt_misc_rwkv_model_not_found())]


# Pins spec/ui.md#ui.stats-one-algorithm
def test_rwkv_curve_collection_active_reads_the_algorithm() -> None:
    def reviewer(algorithm: str | None) -> SimpleNamespace:
        values = {"schedulingAlgorithm": algorithm}
        col = SimpleNamespace(get_config=lambda key, default=None: values.get(key))
        return SimpleNamespace(mw=SimpleNamespace(col=col))

    assert rwkv_scheduler.rwkv_curve_collection_active(reviewer("rwkvCurve"))
    for other in ("rwkvInstant", "fsrs7", None):
        assert not rwkv_scheduler.rwkv_curve_collection_active(reviewer(other))
    assert not rwkv_scheduler.rwkv_curve_collection_active(SimpleNamespace())


def test_rwkv_review_enabled_reads_legacy_fsrs_other_key() -> None:
    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "id": 1,
                "other": {
                    "jschoreels.fsrs": {
                        "rwkv_review_enabled": True,
                    },
                },
            }

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(decks=Decks())))
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    assert rwkv_review_enabled(reviewer, card) is True


def test_rwkv_review_enabled_reads_top_level_rwkv_key() -> None:
    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "id": 1,
                "other": {},
                "jschoreels.rwkv": {
                    "rwkv_review_enabled": True,
                },
            }

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(decks=Decks())))
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    assert rwkv_review_enabled(reviewer, card) is True


def test_rwkv_grade_order_enforcement_defaults_on_and_reads_rwkv_key() -> None:
    assert rwkv_scheduler._rwkv_review_enforce_grade_order_config({}) is True
    assert (
        rwkv_scheduler._rwkv_review_enforce_grade_order_config(
            {
                "jschoreels.rwkv": {
                    "rwkv_review_enforce_grade_order": False,
                }
            }
        )
        is False
    )


def test_reviewer_rwkv_curve_only_uses_curve_prediction_for_grade_intervals() -> None:
    class Backend:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def predict_review_retrievability(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            raise AssertionError("RWKV-Instant-only prediction should not be used")

        def predict_review_uncached(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            self.calls.append("curve")
            return RwkvReviewPrediction(
                retrievability=0.62,
                interval_overrides=RwkvIntervalOverride(
                    again=1,
                    hard=4,
                    good=9,
                    easy=18,
                ),
            )

        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            pass

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    assert rwkv_review_enabled(reviewer, card) is True
    assert updated.good.normal.review.scheduled_days == 9
    assert backend.calls == ["curve"]
    diagnostics = current_reviewer_diagnostics(
        reviewer,
        card,
        fallback_source="FSRS",
    )
    assert diagnostics is not None
    assert diagnostics.retrievability == pytest.approx(0.62)
    assert diagnostics.retrievability_source == "RWKV"


@pytest.mark.parametrize(
    ("curve", "instant", "instant_active"),
    [
        (False, False, False),
        (True, False, False),
        (False, True, True),
        (True, True, False),
    ],
)
def test_one_algorithm_per_preset_both_rwkv_modes_read_as_curve(
    curve: bool, instant: bool, instant_active: bool
) -> None:
    """Pins spec/deck-options.md#deck-options.scheduler-choice (one algorithm)
    and spec/scheduling.md#sched.rwkv-instant-no-intervals"""
    reviewer = _rwkv_reviewer(
        rwkv_review_enabled=curve, rwkv_review_instant_order_enabled=instant
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    config = reviewer.mw.col.decks.config_dict_for_deck_id(100)

    assert rwkv_scheduler._rwkv_review_instant_order_enabled(config) is instant_active
    assert rwkv_scheduler.answer_intervals_hidden(reviewer, card) is instant_active


def test_reviewer_rwkv_instant_only_keeps_fsrs_intervals() -> None:
    class Backend:
        def __init__(self) -> None:
            self.calls: list[str] = []

        def predict_review_retrievability(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            self.calls.append("instant")
            return RwkvReviewPrediction(retrievability=0.62)

        def predict_review_uncached(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            raise AssertionError("RWKV-Curve prediction should not be used")

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(
        rwkv_review_enabled=False,
        rwkv_review_instant_order_enabled=True,
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    states = SchedulingStates()
    states.good.CopyFrom(_normal_review_state(interval=3, fuzz_delta=3))

    updated = update_reviewer_scheduling_states(states, reviewer, card)

    assert rwkv_review_enabled(reviewer, card) is False
    assert rwkv_scheduler.rwkv_review_active(reviewer, card) is True
    assert updated.good.normal.review.scheduled_days == 3
    assert updated.good.normal.review.fuzz_delta_days == 3
    assert backend.calls == ["instant"]
    diagnostics = current_reviewer_diagnostics(
        reviewer,
        card,
        fallback_source="FSRS",
    )
    assert diagnostics is not None
    assert diagnostics.retrievability == pytest.approx(0.62)
    assert diagnostics.retrievability_source == "RWKV"


def test_prepare_reviewer_queue_order_works_with_rwkv_curve_disabled() -> None:
    class Backend:
        def __init__(self) -> None:
            self.predicted_card_ids: list[int] = []

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            self.predicted_card_ids.append(card.id)
            return RwkvReviewPrediction(retrievability={1: 0.80, 2: 0.20}[card.id])

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        rwkv_curve_enabled=False,
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert backend.predicted_card_ids == [1, 2]
    assert rpc.preset_id_calls == [[1, 2]]
    assert len(rpc.calls) == 1
    assert rpc.calls[0]["deck_id"] == 100
    scores = rpc.calls[0]["scores"]
    assert isinstance(scores, list)
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [(1, pytest.approx(0.80)), (2, pytest.approx(0.20))]


def test_prepare_reviewer_queue_order_uses_backend_deck_review_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.68 for _ in requests]

    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.deck_row_calls: list[dict[str, object]] = []

        def rwkv_review_input_rows_for_deck_review_queue(
            self,
            *,
            deck_id: int,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            self.deck_row_calls.append(
                {
                    "deck_id": deck_id,
                    "include_disabled_decks": include_disabled_decks,
                    "include_new_cards": include_new_cards,
                }
            )
            return SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        card_id=1,
                        note_id=10,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=2,
                        card_queue=2,
                        card_due=50,
                        interval_days=4,
                        ease_factor=2500,
                        reps=5,
                        lapses=1,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=39,
                        target_retention=0.86,
                        batch_size=512,
                    )
                ],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=2,
            )

    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            raise AssertionError("queue scoring should use backend deck rows")

    class Decks:
        def get_current_id(self) -> int:
            return 100

        def deck_and_child_ids(self, deck_id: int) -> list[int]:
            raise AssertionError("queue scoring should use backend deck rows")

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "id": 1000,
                "rwkvReviewEnabled": False,
                "rwkvReviewInstantOrderEnabled": True,
                "rwkvReviewBatchSize": 64,
                "reviewOrder": 7,
            }

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(
                now=42 * 86_400 + 100,
                days_elapsed=42,
                next_day_at=43 * 86_400,
            )

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=rpc,
                db=DB(),
                decks=Decks(),
                sched=Scheduler(),
            )
        )
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_warm_up_reviewer_backend", lambda reviewer: True
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert rpc.deck_row_calls == [
        {"deck_id": 100, "include_disabled_decks": False, "include_new_cards": False}
    ]
    assert len(rpc.calls) == 1
    assert rpc.calls[0]["deck_id"] == 100
    scores = rpc.calls[0]["scores"]
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [
        (1, pytest.approx(0.68)),
    ]
    assert [review_input.identity.card_id for review_input in runtime.query_inputs] == [
        1
    ]


@pytest.mark.parametrize(
    "new_gather_priority",
    [
        rwkv_scheduler._NEW_GATHER_PRIORITY_ASCENDING_RETRIEVABILITY,
        rwkv_scheduler._NEW_GATHER_PRIORITY_DESCENDING_RETRIEVABILITY,
    ],
)
def test_prepare_reviewer_queue_order_scores_new_gather_retrievability(
    monkeypatch: pytest.MonkeyPatch,
    new_gather_priority: int,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.74, 0.51]

    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.deck_row_calls: list[dict[str, object]] = []

        def rwkv_review_input_rows_for_deck_review_queue(
            self,
            *,
            deck_id: int,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            self.deck_row_calls.append(
                {
                    "deck_id": deck_id,
                    "include_disabled_decks": include_disabled_decks,
                    "include_new_cards": include_new_cards,
                }
            )
            return SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        card_id=1,
                        note_id=10,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=0,
                        card_queue=0,
                        card_due=50,
                        interval_days=0,
                        ease_factor=0,
                        reps=0,
                        lapses=0,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="new",
                        target_retention=0.86,
                        batch_size=512,
                    ),
                    SimpleNamespace(
                        card_id=2,
                        note_id=20,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=2,
                        card_queue=2,
                        card_due=51,
                        interval_days=4,
                        ease_factor=2500,
                        reps=5,
                        lapses=1,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=39,
                        target_retention=0.86,
                        batch_size=512,
                    ),
                ],
                loaded_cards=2,
                cards_with_supported_state=2,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=2,
            )

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=0,
        new_gather_priority=new_gather_priority,
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_prepare_reviewer_backend_for_review", lambda reviewer: True
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_warm_up_reviewer_backend", lambda reviewer: True
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert rwkv_scheduler.reviewer_queue_order_enabled(reviewer)
    assert rpc.deck_row_calls == [
        {"deck_id": 100, "include_disabled_decks": False, "include_new_cards": True}
    ]
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in cast(list[object], rpc.calls[0]["scores"])
    ] == [(1, pytest.approx(0.74)), (2, pytest.approx(0.51))]
    assert runtime.query_inputs[0].current_normal_state_kind == "new"


def test_prepare_reviewer_queue_order_reuses_backend_deck_review_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.deck_row_calls: list[dict[str, object]] = []

        def rwkv_review_input_rows_for_deck_review_queue(
            self,
            *,
            deck_id: int,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            self.deck_row_calls.append(
                {
                    "deck_id": deck_id,
                    "include_disabled_decks": include_disabled_decks,
                    "include_new_cards": include_new_cards,
                }
            )
            return SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        card_id=1,
                        note_id=10,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=2,
                        card_queue=2,
                        card_due=50,
                        interval_days=4,
                        ease_factor=2500,
                        reps=5,
                        lapses=1,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=39,
                        current_elapsed_seconds=39 * 86_400,
                        target_retention=0.86,
                        batch_size=512,
                    )
                ],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            raise AssertionError("queue scoring should use backend deck rows")

    class Decks:
        def get_current_id(self) -> int:
            return 100

        def deck_and_child_ids(self, deck_id: int) -> list[int]:
            raise AssertionError("queue scoring should use backend deck rows")

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "id": 1000,
                "rwkvReviewEnabled": False,
                "rwkvReviewInstantOrderEnabled": True,
                "rwkvReviewBatchSize": 64,
                "reviewOrder": 7,
            }

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(
                now=42 * 86_400 + 100,
                days_elapsed=42,
                next_day_at=43 * 86_400,
            )

    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=rpc,
                db=DB(),
                decks=Decks(),
                sched=Scheduler(),
            )
        )
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_warm_up_reviewer_backend", lambda reviewer: True
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
        prepare_reviewer_queue_order(reviewer)
        backend.review_input_answered(
            replace(runtime.query_inputs[0], is_query=False, ease=3)
        )
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert rpc.deck_row_calls == [
        {"deck_id": 100, "include_disabled_decks": False, "include_new_cards": False},
    ]
    assert len(rpc.calls) == 3
    assert [
        getattr(cast(list[object], call["scores"])[0], "retrievability")
        for call in rpc.calls
    ] == [pytest.approx(0.45), pytest.approx(0.45), pytest.approx(0.55)]
    assert [review_input.identity.card_id for review_input in runtime.query_inputs] == [
        1,
        1,
    ]


def test_prepare_reviewer_queue_order_refreshes_answered_cached_backend_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def row(elapsed_days: int) -> SimpleNamespace:
        return SimpleNamespace(
            card_id=1,
            note_id=10,
            deck_id=100,
            preset_id="addon-preset",
            card_type=2,
            card_queue=2,
            card_due=50,
            interval_days=4,
            ease_factor=2500,
            reps=5,
            lapses=1,
            day_offset=42,
            current_state_kind="normal",
            current_normal_state_kind="review",
            current_elapsed_days=elapsed_days,
            current_elapsed_seconds=elapsed_days * 86_400,
            target_retention=0.86,
            batch_size=512,
        )

    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.deck_row_calls: list[dict[str, object]] = []
            self.card_row_calls: list[dict[str, object]] = []

        def rwkv_review_input_rows_for_deck_review_queue(
            self,
            *,
            deck_id: int,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            self.deck_row_calls.append(
                {
                    "deck_id": deck_id,
                    "include_disabled_decks": include_disabled_decks,
                    "include_new_cards": include_new_cards,
                }
            )
            return SimpleNamespace(
                rows=[row(39)],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

        def rwkv_review_input_rows_for_cards(
            self,
            *,
            card_ids: list[int],
            include_suspended_review: bool,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            self.card_row_calls.append(
                {
                    "card_ids": list(card_ids),
                    "include_suspended_review": include_suspended_review,
                    "include_disabled_decks": include_disabled_decks,
                    "include_new_cards": include_new_cards,
                }
            )
            return SimpleNamespace(
                rows=[row(0)],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        rwkv_min_intervening_reviews=2,
    )
    reviewer._answeredIds = []
    monkeypatch.setattr(
        rwkv_scheduler, "_warm_up_reviewer_backend", lambda reviewer: True
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
        prepare_reviewer_queue_order(reviewer)
        reviewer._answeredIds.append(1)
        prepare_reviewer_queue_order(reviewer)
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert rpc.deck_row_calls == [
        {"deck_id": 100, "include_disabled_decks": False, "include_new_cards": False},
    ]
    assert rpc.card_row_calls == [
        {
            "card_ids": [1],
            "include_suspended_review": False,
            "include_disabled_decks": False,
            "include_new_cards": False,
        }
    ]
    assert [
        review_input.current_elapsed_days for review_input in runtime.query_inputs
    ] == [
        39,
        0,
    ]
    scores = cast(list[object], rpc.calls[-1]["scores"])
    assert scores[0].intervening_reviews == 0


def test_cached_queue_inputs_add_newly_eligible_answered_card(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def row(card_id: int, elapsed_days: int) -> SimpleNamespace:
        return SimpleNamespace(
            card_id=card_id,
            note_id=card_id * 10,
            deck_id=100,
            preset_id="addon-preset",
            card_type=2,
            card_queue=2,
            card_due=50,
            interval_days=4,
            ease_factor=2500,
            reps=5,
            lapses=1,
            day_offset=42,
            current_state_kind="normal",
            current_normal_state_kind="review",
            current_elapsed_days=elapsed_days,
            current_elapsed_seconds=elapsed_days * 86_400,
            target_retention=0.86,
            batch_size=512,
        )

    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.card_row_calls: list[list[int]] = []

        def rwkv_review_input_rows_for_deck_review_queue(
            self,
            *,
            deck_id: int,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            return SimpleNamespace(
                rows=[row(1, 39)],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

        def rwkv_review_input_rows_for_cards(
            self,
            *,
            card_ids: list[int],
            include_suspended_review: bool,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            self.card_row_calls.append(list(card_ids))
            return SimpleNamespace(
                rows=[row(2, 0)],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

    backend = RwkvStatefulReviewerBackend(_SharedReviewRuntime())
    rpc = Rpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        rwkv_min_intervening_reviews=2,
    )
    reviewer._answeredIds = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_warm_up_reviewer_backend",
        lambda reviewer: True,
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
        reviewer._answeredIds.append(2)
        prepare_reviewer_queue_order(reviewer)
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert rpc.card_row_calls == [[2]]
    assert set(rpc.active_scores) == {1, 2}


def test_cached_queue_input_refresh_retries_after_backend_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer._answeredIds = [2]
    cache_key = rwkv_scheduler._rwkv_review_input_batch_cache_key(
        reviewer=reviewer,
        deck_id=100,
        batch_size_override=512,
        include_new_cards=False,
    )
    assert cache_key is not None
    cached = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={512: [(1, _rwkv_review_input(card_id=1, note_id=10))]},
        loaded_rows=1,
        parsed_cards=1,
        cards_with_state=1,
        disabled_config_cards=0,
        eligible_cards=1,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    rwkv_scheduler._rwkv_review_input_batch_cache(reviewer)[cache_key] = cached
    refreshed = replace(
        cached,
        inputs_by_batch_size={512: [(2, _rwkv_review_input(card_id=2, note_id=20))]},
    )
    responses = iter([None, refreshed])
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_input_batches_from_backend_for_ids",
        lambda **kwargs: next(responses),
    )

    first = rwkv_scheduler._cached_rwkv_review_input_batch_build(reviewer, cache_key)
    second = rwkv_scheduler._cached_rwkv_review_input_batch_build(reviewer, cache_key)

    assert first is not None
    assert first.session_answered_ids == ()
    assert second is not None
    assert second.session_answered_ids == (2,)
    assert {
        card_id
        for inputs in second.inputs_by_batch_size.values()
        for card_id, _ in inputs
    } == {1, 2}


def test_cached_queue_input_refresh_excludes_cards_from_other_decks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer._answeredIds = [2]
    reviewer.mw.col.db = SimpleNamespace(
        list=lambda sql: [] if "from cards" in sql else pytest.fail(sql)
    )
    cache_key = rwkv_scheduler._rwkv_review_input_batch_cache_key(
        reviewer=reviewer,
        deck_id=100,
        batch_size_override=512,
        include_new_cards=False,
    )
    assert cache_key is not None
    cached = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={512: [(1, _rwkv_review_input(card_id=1, note_id=10))]},
        loaded_rows=1,
        parsed_cards=1,
        cards_with_state=1,
        disabled_config_cards=0,
        eligible_cards=1,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    rwkv_scheduler._rwkv_review_input_batch_cache(reviewer)[cache_key] = cached
    outside_input = replace(
        _rwkv_review_input(card_id=2, note_id=20),
        identity=RwkvReviewIdentity(
            card_id=2,
            note_id=20,
            deck_id=200,
            preset_id=2000,
        ),
    )
    refreshed = replace(
        cached,
        inputs_by_batch_size={512: [(2, outside_input)]},
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_input_batches_from_backend_for_ids",
        lambda **kwargs: refreshed,
    )

    result = rwkv_scheduler._cached_rwkv_review_input_batch_build(
        reviewer,
        cache_key,
    )

    assert result is not None
    assert {
        card_id
        for inputs in result.inputs_by_batch_size.values()
        for card_id, _ in inputs
    } == {1}
    assert result.session_answered_ids == (2,)


def test_current_deck_count_scoring_uses_active_reviewer_answered_ids(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def row(elapsed_days: int) -> SimpleNamespace:
        return SimpleNamespace(
            card_id=1,
            note_id=10,
            deck_id=100,
            preset_id="addon-preset",
            card_type=2,
            card_queue=2,
            card_due=50,
            interval_days=4,
            ease_factor=2500,
            reps=5,
            lapses=1,
            day_offset=42,
            current_state_kind="normal",
            current_normal_state_kind="review",
            current_elapsed_days=elapsed_days,
            current_elapsed_seconds=elapsed_days * 86_400,
            target_retention=0.86,
            batch_size=512,
        )

    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.card_row_calls: list[list[int]] = []

        def rwkv_review_input_rows_for_deck_review_queue(
            self,
            *,
            deck_id: int,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            return SimpleNamespace(
                rows=[row(39)],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

        def rwkv_review_input_rows_for_cards(
            self,
            *,
            card_ids: list[int],
            include_suspended_review: bool,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            self.card_row_calls.append(list(card_ids))
            return SimpleNamespace(
                rows=[row(0)],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)
    reviewer._answeredIds = [1]
    reviewer.mw.reviewer = reviewer
    monkeypatch.setattr(
        rwkv_scheduler, "_warm_up_reviewer_backend", lambda reviewer: True
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
        rwkv_scheduler.prepare_current_deck_review_queue_scores(
            reviewer.mw,
            reason="overview counts",
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert rpc.card_row_calls == [[1]]
    scores = cast(list[object], rpc.calls[-1]["scores"])
    assert scores[0].intervening_reviews == 0
    assert runtime.query_inputs[-1].current_elapsed_days == 0


def test_prepare_reviewer_queue_order_candidate_refresh_scores_stale_window() -> None:
    class Backend:
        def __init__(self) -> None:
            self.predicted_card_ids: list[int] = []

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            self.predicted_card_ids.append(card.id)
            return RwkvReviewPrediction(retrievability=card.id / 1000)

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        batch_size=64,
        card_count=65,
        rwkv_candidate_refresh_enabled=True,
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        stale_scores = [(1, 0.99)] + [
            (card_id, card_id / 100) for card_id in range(2, 66)
        ]
        rwkv_scheduler._set_rwkv_review_queue_scores(
            reviewer,
            100,
            stale_scores,
            fresh_for_backend_state=False,
        )
        rpc.calls.clear()

        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert backend.predicted_card_ids == list(range(2, 66))
    assert len(rpc.calls) == 1
    assert rpc.calls[0]["deck_id"] == 100
    scores = rpc.calls[0]["scores"]
    score_pairs = [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ]
    assert score_pairs[0] == (1, pytest.approx(0.99))
    assert score_pairs[1] == (2, pytest.approx(0.002))
    assert score_pairs[-1] == (65, pytest.approx(0.065))


def test_rwkv_candidate_refresh_relative_overdueness_uses_card_targets() -> None:
    assert rwkv_scheduler._rwkv_review_candidate_refresh_card_ids(
        {"reviewOrder": 12},
        {1: 0.90, 2: 0.79},
        {1: 0.95, 2: 0.80},
        limit=1,
    ) == [1]


def test_prepare_reviewer_queue_order_skips_when_instant_order_disabled() -> None:
    class Backend:
        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            raise AssertionError("RWKV-Instant scoring should be disabled")

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        rwkv_instant_order_enabled=False,
    )
    previous_backend = set_reviewer_backend(Backend())
    try:
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert len(rpc.calls) == 1
    assert rpc.calls[0]["deck_id"] == 100
    assert rpc.calls[0]["scores"] == []


def test_refresh_answered_card_queue_score_replaces_stale_score() -> None:
    class Backend:
        def __init__(self) -> None:
            self.retrievability_by_card_id = {1: 0.20, 2: 0.40}

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(
                retrievability=self.retrievability_by_card_id[card.id]
            )

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
        backend.retrievability_by_card_id[1] = 0.95
        rwkv_scheduler.refresh_answered_card_queue_score(reviewer, reviewer.cards[1])
    finally:
        set_reviewer_backend(previous_backend)

    assert len(rpc.calls) == 1
    assert len(rpc.patch_calls) == 1
    patch = rpc.patch_calls[0]
    assert patch.deck_id == 100
    assert patch.card_id == 1
    assert patch.score.retrievability == pytest.approx(0.95)
    assert rpc.active_scores == {
        1: pytest.approx(0.95),
        2: pytest.approx(0.40),
    }


def test_answered_card_queue_score_patch_can_remove_score() -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)
    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25), (2, 0.75)],
    )

    assert rwkv_scheduler._patch_answered_card_rwkv_review_queue_score(
        reviewer,
        100,
        1,
        None,
        target_retention=None,
    )

    assert not rpc.patch_calls[0].HasField("score")
    assert rpc.active_scores == {2: pytest.approx(0.75)}
    assert rwkv_scheduler._rwkv_review_queue_score_map_for_deck(
        reviewer,
        100,
    ) == {2: pytest.approx(0.75)}


def test_invalidate_reviewer_queue_for_card_answer_preserves_queue_scores() -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25), (2, 0.75)],
    )
    rpc.calls.clear()

    rwkv_scheduler.invalidate_reviewer_queue_for_card_answer(
        reviewer,
        reviewer.cards[1],
    )

    assert len(rpc.calls) == 1
    assert rpc.calls[0]["deck_id"] == 100
    scores = rpc.calls[0]["scores"]
    assert isinstance(scores, list)
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [(1, pytest.approx(0.25)), (2, pytest.approx(0.75))]


def test_invalidate_reviewer_queue_for_child_card_preserves_current_deck_scores() -> (
    None
):
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)
    reviewer.cards[1].did = 101

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25), (2, 0.75)],
    )
    rpc.calls.clear()

    rwkv_scheduler.invalidate_reviewer_queue_for_card_answer(
        reviewer,
        reviewer.cards[1],
    )

    assert len(rpc.calls) == 1
    assert rpc.calls[0]["deck_id"] == 100
    scores = rpc.calls[0]["scores"]
    assert isinstance(scores, list)
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [(1, pytest.approx(0.25)), (2, pytest.approx(0.75))]


def test_update_reviewer_queue_intervening_reviews_patches_session_cards_only() -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        card_count=4,
        rwkv_min_intervening_reviews=1,
    )
    reviewer._answeredIds = [1, 3, 1, 2]

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25), (2, 0.75), (4, 0.50)],
    )
    rpc.calls.clear()

    rwkv_scheduler.update_reviewer_queue_intervening_reviews(
        reviewer,
        reviewer.cards[2],
    )

    assert rpc.calls == []
    assert len(rpc.intervening_calls) == 1
    request = rpc.intervening_calls[0]
    assert request.deck_id == 100
    assert [(item.card_id, item.intervening_reviews) for item in request.items] == [
        (1, 1),
        (2, 0),
    ]


def test_prepare_reviewer_queue_order_reuses_resolved_preset_ids() -> None:
    class Backend:
        def __init__(self) -> None:
            self.predicted_card_ids: list[int] = []

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            self.predicted_card_ids.append(card.id)
            return RwkvReviewPrediction(retrievability=0.80)

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert backend.predicted_card_ids == [1, 2, 1, 2]
    assert rpc.preset_id_calls == [[1, 2]]


def test_set_rwkv_review_queue_scores_prefers_raw_backend() -> None:
    class Rpc:
        def __init__(self) -> None:
            self.raw_calls: list[scheduler_pb2.RwkvReviewQueueScoresRequest] = []

        def set_rwkv_review_queue_scores_raw(self, message: bytes) -> bytes:
            request = scheduler_pb2.RwkvReviewQueueScoresRequest()
            request.ParseFromString(message)
            self.raw_calls.append(request)
            return b""

        def set_rwkv_review_queue_scores(
            self,
            *,
            deck_id: int,
            scores: list[object],
        ) -> None:
            raise AssertionError("raw queue score setter should be used")

    rpc = Rpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(_backend=rpc)))

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25), (2, 0.75)],
    )

    assert len(rpc.raw_calls) == 1
    request = rpc.raw_calls[0]
    assert request.deck_id == 100
    assert [(score.card_id, score.retrievability) for score in request.scores] == [
        (1, pytest.approx(0.25)),
        (2, pytest.approx(0.75)),
    ]


def test_set_rwkv_review_queue_scores_includes_session_intervening_reviews() -> None:
    class Rpc:
        def __init__(self) -> None:
            self.raw_calls: list[scheduler_pb2.RwkvReviewQueueScoresRequest] = []

        def set_rwkv_review_queue_scores_raw(self, message: bytes) -> bytes:
            request = scheduler_pb2.RwkvReviewQueueScoresRequest()
            request.ParseFromString(message)
            self.raw_calls.append(request)
            return b""

    rpc = Rpc()
    reviewer = SimpleNamespace(
        _answeredIds=[1, 3, 1, 2],
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=rpc,
                decks=SimpleNamespace(
                    config_dict_for_deck_id=lambda deck_id: {
                        "rwkvReviewMinInterveningReviews": 2,
                    }
                ),
            )
        ),
    )

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25), (2, 0.75), (3, 0.60), (4, 0.50)],
    )

    request = rpc.raw_calls[0]
    scores_by_card_id = {score.card_id: score for score in request.scores}
    assert scores_by_card_id[1].intervening_reviews == 1
    assert scores_by_card_id[2].intervening_reviews == 0
    assert not scores_by_card_id[3].HasField("intervening_reviews")
    assert not scores_by_card_id[4].HasField("intervening_reviews")


def test_set_rwkv_review_queue_scores_includes_revlog_intervening_reviews_for_deck_tree() -> (
    None
):
    class Rpc:
        def __init__(self) -> None:
            self.raw_calls: list[scheduler_pb2.RwkvReviewQueueScoresRequest] = []

        def set_rwkv_review_queue_scores_raw(self, message: bytes) -> bytes:
            request = scheduler_pb2.RwkvReviewQueueScoresRequest()
            request.ParseFromString(message)
            self.raw_calls.append(request)
            return b""

    class DB:
        def __init__(self) -> None:
            self.calls: list[tuple[str, tuple[object, ...]]] = []

        def all(self, sql: str, *args: object) -> list[tuple[int]]:
            self.calls.append((sql, args))
            assert "from revlog r" in sql
            assert "join cards c on c.id = r.cid" in sql
            assert (
                "(case when c.odid != 0 then c.odid else c.did end) in (100,101)"
            ) in sql
            assert args == (3,)
            return [(2,), (1,), (2,)]

    class Decks:
        def deck_and_child_ids(self, deck_id: int) -> list[int]:
            assert deck_id == 100
            return [100, 101]

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {"rwkvReviewMinInterveningReviews": 3}

    rpc = Rpc()
    db = DB()
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=rpc,
                db=db,
                decks=Decks(),
            )
        )
    )

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25), (2, 0.75), (3, 0.50)],
    )

    assert len(db.calls) == 1
    request = rpc.raw_calls[0]
    scores_by_card_id = {score.card_id: score for score in request.scores}
    assert scores_by_card_id[2].intervening_reviews == 0
    assert scores_by_card_id[1].intervening_reviews == 1
    assert not scores_by_card_id[3].HasField("intervening_reviews")


def test_set_rwkv_review_queue_scores_includes_target_retention() -> None:
    class Rpc:
        def __init__(self) -> None:
            self.raw_calls: list[scheduler_pb2.RwkvReviewQueueScoresRequest] = []

        def set_rwkv_review_queue_scores_raw(self, message: bytes) -> bytes:
            request = scheduler_pb2.RwkvReviewQueueScoresRequest()
            request.ParseFromString(message)
            self.raw_calls.append(request)
            return b""

    rpc = Rpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(_backend=rpc)))

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25), (2, 0.75)],
        target_retentions_by_card_id={1: 0.50, 2: 1.25, 3: 0.40},
    )

    request = rpc.raw_calls[0]
    scores_by_card_id = {score.card_id: score for score in request.scores}
    assert scores_by_card_id[1].target_retention == pytest.approx(0.50)
    assert not scores_by_card_id[2].HasField("target_retention")
    target_map = rwkv_scheduler._rwkv_review_queue_target_map_for_deck(
        reviewer,
        100,
    )
    assert target_map is not None
    assert set(target_map) == {1}
    assert target_map[1] == pytest.approx(0.50)


def test_set_rwkv_review_queue_scores_replaces_cached_deck_scores() -> None:
    class Rpc:
        def set_rwkv_review_queue_scores_raw(self, message: bytes) -> bytes:
            return b""

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(_backend=Rpc())))

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25)],
    )
    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        200,
        [(2, 0.75)],
    )

    assert rwkv_scheduler._rwkv_review_queue_score_map_for_deck(reviewer, 100) is None
    deck_scores = rwkv_scheduler._rwkv_review_queue_score_map_for_deck(reviewer, 200)
    assert deck_scores is not None
    assert deck_scores[2] == pytest.approx(0.75)
    fresh_scores = rwkv_scheduler._fresh_rwkv_review_queue_score_map(reviewer)
    assert fresh_scores[2] == pytest.approx(0.75)
    assert list(fresh_scores) == [2]


def test_clear_rwkv_review_queue_scores_clears_cached_deck_scores() -> None:
    class Rpc:
        def set_rwkv_review_queue_scores_raw(self, message: bytes) -> bytes:
            return b""

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(_backend=Rpc())))

    rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25)],
    )
    rwkv_scheduler._clear_rwkv_review_queue_scores(reviewer, deck_id=200)

    assert rwkv_scheduler._rwkv_review_queue_score_map_for_deck(reviewer, 100) is None
    assert rwkv_scheduler._fresh_rwkv_review_queue_score_map(reviewer) == {}


def test_resident_invalidation_clears_scores_without_runtime_generation_change() -> (
    None
):
    class Backend:
        def state_generation(self) -> int:
            return 0

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.col.db = object()
    set_reviewer_backend(cast(Any, backend))
    resident_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert resident_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[resident_key] = None
    assert rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25)],
    )
    assert rwkv_scheduler._fresh_rwkv_review_queue_score_map(reviewer) == {
        1: pytest.approx(0.25)
    }

    rwkv_scheduler._invalidate_reviewer_backend_state(
        reviewer,
        reason="test resident loss",
    )

    assert rwkv_scheduler._fresh_rwkv_review_queue_score_map(reviewer) == {}
    assert rpc.calls[-1] == {"deck_id": 0, "scores": []}


def test_unknown_resident_identity_keeps_patch_map_but_marks_it_stale() -> None:
    class Backend:
        def state_generation(self) -> int:
            return 0

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(rpc=rpc)
    reviewer.mw.col.db = object()
    set_reviewer_backend(cast(Any, backend))
    resident_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert resident_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[resident_key] = None
    assert rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25)],
    )

    rwkv_scheduler._mark_reviewer_backend_identity_unknown(
        reviewer,
        reason="test answer",
    )

    assert rwkv_scheduler._rwkv_review_queue_score_map_for_deck(
        reviewer,
        100,
    ) == {1: pytest.approx(0.25)}
    assert rwkv_scheduler._fresh_rwkv_review_queue_score_map(reviewer) == {}
    assert len(rpc.calls) == 1


def test_queue_score_install_aborts_if_collection_swaps_during_request_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rpc_a = _RwkvQueueScoreRpc()
    rpc_b = _RwkvQueueScoreRpc()
    col_a = SimpleNamespace(_backend=rpc_a)
    col_b = SimpleNamespace(_backend=rpc_b)
    mw = SimpleNamespace(col=col_a)
    reviewer = SimpleNamespace(mw=mw)
    original = rwkv_scheduler._rwkv_score_request

    def swap_collection(
        scoped_reviewer: object,
        deck_id: int,
        scores: Sequence[tuple[int, float]],
        *,
        target_retentions_by_card_id: Mapping[int, float] | None = None,
    ) -> scheduler_pb2.RwkvReviewQueueScoresRequest:
        assert rwkv_scheduler._collection(scoped_reviewer) is col_a
        mw.col = col_b
        return original(
            scoped_reviewer,
            deck_id,
            scores,
            target_retentions_by_card_id=target_retentions_by_card_id,
        )

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_score_request", swap_collection)

    installed = rwkv_scheduler._set_rwkv_review_queue_scores(
        reviewer,
        100,
        [(1, 0.25)],
        collection_backend=rpc_a,
        collection=col_a,
        collection_owner=mw,
    )

    assert not installed
    assert rpc_a.calls == []
    assert rpc_b.calls == []
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {}


def test_deck_count_install_aborts_if_collection_swaps_during_request_build(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Rpc:
        def __init__(self) -> None:
            self.calls: list[object] = []

        def set_rwkv_deck_count_scores(
            self,
            *,
            deck_id: int,
            scores: list[object],
        ) -> None:
            self.calls.append((deck_id, scores))

    rpc_a = Rpc()
    rpc_b = Rpc()
    col_a = SimpleNamespace(_backend=rpc_a)
    col_b = SimpleNamespace(_backend=rpc_b)
    mw = SimpleNamespace(col=col_a)
    reviewer = SimpleNamespace(mw=mw)
    original = rwkv_scheduler._rwkv_score_request

    def swap_collection(
        scoped_reviewer: object,
        deck_id: int,
        scores: Sequence[tuple[int, float]],
        *,
        target_retentions_by_card_id: Mapping[int, float] | None = None,
    ) -> scheduler_pb2.RwkvReviewQueueScoresRequest:
        assert rwkv_scheduler._collection(scoped_reviewer) is col_a
        mw.col = col_b
        return original(
            scoped_reviewer,
            deck_id,
            scores,
            target_retentions_by_card_id=target_retentions_by_card_id,
        )

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_score_request", swap_collection)

    installed = rwkv_scheduler._set_rwkv_deck_count_scores(
        reviewer,
        100,
        [(1, 0.25)],
        collection_backend=rpc_a,
        collection=col_a,
        collection_owner=mw,
    )

    assert not installed
    assert rpc_a.calls == []
    assert rpc_b.calls == []


def test_install_async_reviewer_queue_order_discards_stale_generation() -> None:
    class Backend:
        def state_generation(self) -> int:
            return 1

    rpc = _RwkvQueueScoreRpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(_backend=rpc)))
    result = rwkv_scheduler.RwkvReviewQueueOrderAsyncResult(
        context=rwkv_scheduler.RwkvReviewQueueContext(
            collection_key=(1, 2),
            selected_deck_id=100,
            deck_id=100,
            deck_scope=(100,),
            days_elapsed=42,
            next_day_at=43 * 86_400,
            config_key="",
            review_input_generation=0,
            study_queue_generation=0,
        ),
        deck_id=100,
        reason="review queue",
        state_generation=0,
        scores=((1, 0.25),),
        input_build=rwkv_scheduler.RwkvReviewInputBatchBuild(
            inputs_by_batch_size={},
            loaded_rows=0,
            parsed_cards=0,
            cards_with_state=0,
            disabled_config_cards=0,
            eligible_cards=0,
            deck_configs=0,
            preset_elapsed_ms=0.0,
            load_elapsed_ms=0.0,
            candidate_elapsed_ms=0.0,
        ),
        cache_hits=0,
        runtime_requests=1,
        warmup_elapsed_ms=0.0,
        build_elapsed_ms=0.0,
        score_elapsed_ms=0.0,
    )
    previous_backend = set_reviewer_backend(Backend())
    try:
        installed = rwkv_scheduler.install_reviewer_queue_order_async_result(
            reviewer,
            result,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert installed is False
    assert rpc.calls == []


def test_async_scoring_skips_runtime_while_backend_execution_is_busy() -> None:
    class Backend:
        def __init__(self) -> None:
            self.runtime_calls: list[list[RwkvReviewInput]] = []

        def state_generation(self) -> int:
            return 0

        def predict_retrievability_inputs_from_warm_up_uncached(
            self,
            review_inputs: list[RwkvReviewInput],
        ) -> list[RwkvReviewPrediction]:
            self.runtime_calls.append(review_inputs)
            return [RwkvReviewPrediction(retrievability=0.5)]

    backend = Backend()
    set_reviewer_backend(cast(Any, backend))
    work = _rwkv_async_test_work(backend)
    lock_acquired = threading.Event()
    release_lock = threading.Event()

    def hold_execution_lock() -> None:
        with rwkv_scheduler._reviewer_backend_execution_lock:
            lock_acquired.set()
            assert release_lock.wait(timeout=5)

    thread = threading.Thread(target=hold_execution_lock)
    thread.start()
    try:
        assert lock_acquired.wait(timeout=5)
        result = rwkv_scheduler.score_reviewer_queue_order_async_work(work)
    finally:
        release_lock.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert result.state_generation == -1
    assert result.scores == ()
    assert backend.runtime_calls == []


def test_required_async_scoring_waits_for_backend_execution() -> None:
    class Backend:
        def __init__(self) -> None:
            self.runtime_calls: list[list[RwkvReviewInput]] = []

        def state_generation(self) -> int:
            return 0

        def predict_retrievability_inputs_from_warm_up_uncached(
            self,
            review_inputs: list[RwkvReviewInput],
        ) -> list[RwkvReviewPrediction]:
            self.runtime_calls.append(review_inputs)
            return [RwkvReviewPrediction(retrievability=0.5)]

    backend = Backend()
    set_reviewer_backend(cast(Any, backend))
    work = _rwkv_async_test_work(backend)
    lock_acquired = threading.Event()
    release_lock = threading.Event()
    scoring_started = threading.Event()
    result: Future[rwkv_scheduler.RwkvReviewQueueOrderAsyncResult] = Future()

    def hold_execution_lock() -> None:
        with rwkv_scheduler._reviewer_backend_execution_lock:
            lock_acquired.set()
            assert release_lock.wait(timeout=5)

    def score() -> None:
        scoring_started.set()
        try:
            result.set_result(
                rwkv_scheduler.score_reviewer_queue_order_async_work(
                    work,
                    wait_for_backend=True,
                )
            )
        except BaseException as exc:
            result.set_exception(exc)

    lock_thread = threading.Thread(target=hold_execution_lock)
    lock_thread.start()
    assert lock_acquired.wait(timeout=5)
    score_thread = threading.Thread(target=score)
    score_thread.start()
    try:
        assert scoring_started.wait(timeout=5)
        assert not result.done()
    finally:
        release_lock.set()
    lock_thread.join(timeout=5)
    score_thread.join(timeout=5)

    assert not lock_thread.is_alive()
    assert not score_thread.is_alive()
    assert result.result(timeout=5).scores == ((1, pytest.approx(0.5)),)
    assert len(backend.runtime_calls) == 1


def test_async_scoring_discards_answer_epoch_invalidated_during_runtime() -> None:
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()

    class Backend:
        def __init__(self) -> None:
            self.runtime_calls = 0

        def state_generation(self) -> int:
            return 0

        def predict_retrievability_inputs_from_warm_up_uncached(
            self,
            review_inputs: list[RwkvReviewInput],
        ) -> list[RwkvReviewPrediction]:
            assert review_inputs
            self.runtime_calls += 1
            rwkv_scheduler._invalidate_reviewer_backend_state(
                reviewer,
                reason="test answer",
            )
            return [RwkvReviewPrediction(retrievability=0.5)]

    backend = Backend()
    set_reviewer_backend(cast(Any, backend))
    resident_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert resident_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[resident_key] = (
        _rwkv_resident_identity()
    )
    work = replace(
        _rwkv_async_test_work(backend),
        resident_state_key=resident_key,
        resident_state_generation=0,
    )

    result = rwkv_scheduler.score_reviewer_queue_order_async_work(work)

    assert backend.runtime_calls == 1
    assert result.state_generation == -1
    assert result.scores == ()
    assert resident_key not in rwkv_scheduler._reviewer_backend_warmup_states


def test_async_work_does_not_cross_backend_replacement_at_same_generation() -> None:
    class Backend:
        def __init__(self) -> None:
            self.runtime_calls: list[list[RwkvReviewInput]] = []
            self.cache_calls: list[object] = []

        def state_generation(self) -> int:
            return 0

        def predict_retrievability_inputs_from_warm_up_uncached(
            self,
            review_inputs: list[RwkvReviewInput],
        ) -> list[RwkvReviewPrediction]:
            self.runtime_calls.append(review_inputs)
            return [RwkvReviewPrediction(retrievability=0.5)]

        def cache_review_input_predictions(self, entries: object) -> None:
            self.cache_calls.append(entries)

    original = Backend()
    replacement = Backend()
    set_reviewer_backend(cast(Any, original))
    work = _rwkv_async_test_work(original)

    set_reviewer_backend(cast(Any, replacement))
    result = rwkv_scheduler.score_reviewer_queue_order_async_work(work)

    assert result.state_generation == -1
    assert result.backend is original
    assert original.runtime_calls == []
    assert replacement.runtime_calls == []
    assert not rwkv_scheduler._cache_reviewer_queue_order_async_result_predictions(
        result
    )
    assert not rwkv_scheduler.install_reviewer_queue_order_async_result(
        SimpleNamespace(),
        result,
    )
    assert original.cache_calls == []
    assert replacement.cache_calls == []


def test_async_work_does_not_cross_same_backend_reset() -> None:
    class Backend:
        def __init__(self) -> None:
            self.runtime_calls = 0

        def state_generation(self) -> int:
            return 0

        def predict_retrievability_inputs_from_warm_up_uncached(
            self,
            review_inputs: list[RwkvReviewInput],
        ) -> list[RwkvReviewPrediction]:
            assert review_inputs
            self.runtime_calls += 1
            return [RwkvReviewPrediction(retrievability=0.5)]

    backend = Backend()
    set_reviewer_backend(cast(Any, backend))
    work = replace(
        _rwkv_async_test_work(backend),
        backend_assignment_generation=(
            rwkv_scheduler._reviewer_backend_assignment_generation
        ),
    )

    set_reviewer_backend(cast(Any, backend))
    result = rwkv_scheduler.score_reviewer_queue_order_async_work(work)

    assert result.state_generation == -1
    assert backend.runtime_calls == 0


def test_async_prepare_rejects_backend_swap_after_warmup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Backend:
        def state_generation(self) -> int:
            return 0

        def cached_review_input_predictions(self, inputs: object) -> object:
            raise AssertionError("swapped backend must not prepare cache work")

    original = Backend()
    replacement = Backend()
    set_reviewer_backend(cast(Any, original))
    reviewer = _rwkv_queue_reviewer(
        rpc=_RwkvQueueScoreRpc(),
        review_order=7,
    )

    def warm_up(_reviewer: object) -> bool:
        set_reviewer_backend(cast(Any, replacement))
        return True

    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_review",
        warm_up,
    )

    work = rwkv_scheduler.prepare_reviewer_queue_order_async_work(reviewer)

    assert work is None
    assert rwkv_scheduler._reviewer_backend is replacement


def test_async_queue_order_supports_stateless_backend_without_warmup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Backend:
        def state_generation(self) -> int:
            return 0

        def cached_review_input_predictions(
            self,
            inputs_by_index: Sequence[tuple[int, RwkvReviewInput]],
        ) -> tuple[
            list[RwkvReviewPrediction | None],
            list[tuple[int, RwkvReviewPredictionRequest]],
            int,
        ]:
            return (
                [
                    RwkvReviewPrediction(
                        retrievability=review_input.identity.card_id / 10,
                    )
                    for _, review_input in inputs_by_index
                ],
                [],
                len(inputs_by_index),
            )

    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        card_count=1,
    )
    review_input = _rwkv_review_input(card_id=1, note_id=10)
    input_build = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={512: [(1, review_input)]},
        loaded_rows=1,
        parsed_cards=1,
        cards_with_state=1,
        disabled_config_cards=0,
        eligible_cards=1,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_input_batches_for_deck_review_queue",
        lambda **kwargs: input_build,
    )

    backend = Backend()
    previous_backend = set_reviewer_backend(cast(Any, backend))
    try:
        work = rwkv_scheduler.prepare_reviewer_queue_order_async_work(reviewer)
        assert work is not None
        assert work.resident_state_key is None
        assert work.collection is reviewer.mw.col
        assert work.collection_backend is rpc

        result = rwkv_scheduler.score_reviewer_queue_order_async_work(work)
        installed = rwkv_scheduler.install_reviewer_queue_order_async_result(
            reviewer,
            result,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert installed
    assert result.scores == ((1, pytest.approx(0.1)),)
    assert len(rpc.calls) == 1
    assert rpc.calls[0]["deck_id"] == 100


def test_async_reviewer_queue_order_scores_resident_inputs() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.resident_card_ids: list[list[int]] = []

        def predict_retrievability_many_from_warm_up(
            self,
            review_inputs: list[RwkvReviewInput],
        ) -> list[float]:
            card_ids = [review_input.identity.card_id for review_input in review_inputs]
            self.resident_card_ids.append(card_ids)
            return [0.10 * card_id for card_id in card_ids]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    inputs = (
        (2, _rwkv_review_input(card_id=2, note_id=20)),
        (3, _rwkv_review_input(card_id=3, note_id=30)),
    )
    work = rwkv_scheduler.RwkvReviewQueueOrderAsyncWork(
        context=rwkv_scheduler.RwkvReviewQueueContext(
            collection_key=(1, 2),
            selected_deck_id=100,
            deck_id=100,
            deck_scope=(100,),
            days_elapsed=42,
            next_day_at=43 * 86_400,
            config_key="",
            review_input_generation=0,
            study_queue_generation=0,
        ),
        deck_id=100,
        reason="review queue",
        batch_size=512,
        state_generation=0,
        input_build=rwkv_scheduler.RwkvReviewInputBatchBuild(
            inputs_by_batch_size={512: list(inputs)},
            loaded_rows=2,
            parsed_cards=2,
            cards_with_state=2,
            disabled_config_cards=0,
            eligible_cards=2,
            deck_configs=1,
            preset_elapsed_ms=0.0,
            load_elapsed_ms=0.0,
            candidate_elapsed_ms=0.0,
        ),
        inputs_by_card_id=inputs,
        predictions=(None, None),
        requests_by_index=(),
        resident_inputs_by_index=((0, inputs[0][1]), (1, inputs[1][1])),
        cache_hits=0,
        warmup_elapsed_ms=0.0,
        build_elapsed_ms=0.0,
    )

    result = rwkv_scheduler.score_reviewer_queue_order_async_work(work)
    backend.cache_review_input_predictions(result.prediction_cache_entries)
    cached = backend.cached_retrievability_inputs_from_warm_up(
        [(0, inputs[0][1]), (1, inputs[1][1])]
    )

    assert result.scores == ((2, pytest.approx(0.20)), (3, pytest.approx(0.30)))
    assert result.runtime_requests == 2
    assert cached is not None
    cached_predictions, misses, cache_hits = cached
    assert [
        prediction.retrievability for prediction in cached_predictions if prediction
    ] == [
        pytest.approx(0.20),
        pytest.approx(0.30),
    ]
    assert misses == []
    assert cache_hits == 2

    overlapping_inputs = (
        *inputs,
        (4, _rwkv_review_input(card_id=4, note_id=40)),
    )
    overlapping_build = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={512: list(overlapping_inputs)},
        loaded_rows=3,
        parsed_cards=3,
        cards_with_state=3,
        disabled_config_cards=0,
        eligible_cards=3,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    collection_backend = object()
    collection = SimpleNamespace(_backend=collection_backend)
    scoped_reviewer = SimpleNamespace(mw=SimpleNamespace(col=collection))
    overlapping_work = rwkv_scheduler._rwkv_review_queue_async_work_from_input_build(
        reviewer=scoped_reviewer,
        deck_id=10,
        reason="parent prewarm",
        batch_size=512,
        state_generation=0,
        context=replace(
            work.context,
            collection_key=(id(collection), id(collection_backend)),
            deck_id=10,
        ),
        input_build=overlapping_build,
        warmup_elapsed_ms=0.0,
        build_start=time.monotonic(),
        fresh_for_backend_state=False,
    )

    assert overlapping_work is not None
    assert overlapping_work.cache_hits == 2
    assert len(overlapping_work.resident_inputs_by_index) == 1
    overlapping_result = rwkv_scheduler.score_reviewer_queue_order_async_work(
        overlapping_work
    )
    assert overlapping_result.scores == (
        (2, pytest.approx(0.20)),
        (3, pytest.approx(0.30)),
        (4, pytest.approx(0.40)),
    )
    assert runtime.resident_card_ids == [[2, 3], [4]]


def test_prewarm_reviewer_queue_score_cache_scores_parent_scope() -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.retrievability_card_ids: list[list[int]] = []

        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            card_ids = [request.review_input.identity.card_id for request in requests]
            self.retrievability_card_ids.append(card_ids)
            return [0.10 * card_id for card_id in card_ids]

    cards = {
        1: _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
        2: _rwkv_card(card_id=2, note_id=20, duration_millis=1234),
        3: _rwkv_card(card_id=3, note_id=30, duration_millis=1234),
    }
    cards[1].did = 100
    cards[2].did = 101
    cards[3].did = 200

    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            # RWKV-Instant scores review and interday learning cards (spec
            # sched.rwkv-review-order)
            assert "queue in (2,3)" in sql
            assert args == ()
            did_start = sql.index("did in (") + len("did in (")
            did_end = sql.index(")", did_start)
            deck_ids = {int(deck_id) for deck_id in sql[did_start:did_end].split(",")}
            return [
                card.id
                for card in cards.values()
                if card.did in deck_ids and card.queue in (2, 3)
            ]

        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            assert "from cards" in sql
            id_start = sql.index("id in (") + len("id in (")
            id_end = sql.index(")", id_start)
            card_ids = {int(card_id) for card_id in sql[id_start:id_end].split(",")}
            data = json.dumps({"lrt": 4 * 86_400})
            return [
                (
                    card.id,
                    card.nid,
                    card.did,
                    0,
                    card.type,
                    card.queue,
                    card.due,
                    0,
                    card.ivl,
                    card.factor,
                    card.reps,
                    card.lapses,
                    data,
                )
                for card in cards.values()
                if card.id in card_ids
            ]

    class Decks:
        def get_current_id(self) -> int:
            return 100

        def get(self, deck_id: int) -> dict[str, object]:
            names = {
                10: "Parent",
                100: "Parent::Child",
                101: "Parent::Child::Grandchild",
                200: "Parent::Sibling",
            }
            return {"id": deck_id, "name": names[deck_id]}

        def id_for_name(self, name: str, create: bool = True) -> int | None:
            return {"Parent": 10, "Parent::Child": 100}.get(name)

        def all_names_and_ids(self) -> list[SimpleNamespace]:
            return [SimpleNamespace(id=deck_id) for deck_id in (10, 100, 101, 200)]

        def deck_and_child_ids(self, deck_id: int) -> list[int]:
            if deck_id == 100:
                return [100, 101]
            if deck_id == 10:
                return [10, 100, 101, 200]
            raise AssertionError(f"unexpected deck {deck_id}")

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            return {
                "id": deck_id * 10,
                "rwkvReviewEnabled": False,
                "rwkvReviewInstantOrderEnabled": True,
                "reviewOrder": 7,
            }

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    col = SimpleNamespace(
        _backend=_RwkvQueueScoreRpc(),
        db=DB(),
        decks=Decks(),
        sched=Scheduler(),
    )
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=col))
    previous_backend = set_reviewer_backend(backend)
    try:
        rwkv_scheduler._reviewer_backend_warmup_states[(id(backend), id(col))] = None
        assert rwkv_scheduler._rwkv_score_prewarm_deck_ids(
            reviewer,
            include_parent_scope=False,
        ) == [100]
        prewarm_reviewer_queue_score_cache(reviewer, reason="test")
    finally:
        set_reviewer_backend(previous_backend)

    assert runtime.retrievability_card_ids == [[1, 2], [1, 2, 3]]
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {}


def test_async_score_prewarm_releases_collection_while_scoring(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, int]] = []
    collection_flags: list[bool] = []
    cached_deck_ids: list[int] = []
    finished: list[bool] = []

    def prepare(
        reviewer: object,
        *,
        deck_id: int,
        reason: str,
    ) -> SimpleNamespace | None:
        events.append(("prepare", deck_id))
        if deck_id == 100:
            return None
        return SimpleNamespace(
            deck_id=deck_id,
            input_build=SimpleNamespace(searched_rows=3),
        )

    def score(work: SimpleNamespace) -> SimpleNamespace:
        events.append(("score", work.deck_id))
        return SimpleNamespace(
            deck_id=work.deck_id,
            scores=((1, 0.5), (2, 0.6)),
        )

    def cache_predictions(
        reviewer: object,
        result: SimpleNamespace,
    ) -> bool:
        cached_deck_ids.append(result.deck_id)
        return True

    class Taskman:
        def run_in_background(
            self,
            task: Callable[[], object],
            on_done: Callable[[Future[object]], None],
            *,
            uses_collection: bool,
        ) -> None:
            collection_flags.append(uses_collection)
            future: Future[object] = Future()
            try:
                future.set_result(task())
            except Exception as error:
                future.set_exception(error)
            on_done(future)

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_score_prewarm_work_for_deck", prepare)
    monkeypatch.setattr(rwkv_scheduler, "score_reviewer_queue_order_async_work", score)
    monkeypatch.setattr(
        rwkv_scheduler,
        "cache_reviewer_queue_order_async_result_predictions",
        cache_predictions,
    )

    rwkv_scheduler._prewarm_rwkv_review_scores_for_decks_async(
        SimpleNamespace(),
        [100, 10],
        reason="test",
        taskman=Taskman(),
        on_done=lambda: finished.append(True),
    )

    assert events == [("prepare", 100), ("prepare", 10), ("score", 10)]
    assert collection_flags == [True, True, False, True]
    assert cached_deck_ids == [10]
    assert finished == [True]


def test_deck_browser_count_scopes_are_disjoint_and_prioritize_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tree = SimpleNamespace(
        children=[
            SimpleNamespace(
                deck_id=10,
                children=[SimpleNamespace(deck_id=11, children=[])],
            ),
            SimpleNamespace(
                deck_id=20,
                children=[SimpleNamespace(deck_id=21, children=[])],
            ),
        ]
    )
    enabled_decks = {10, 21}
    monkeypatch.setattr(rwkv_scheduler, "_current_deck_id", lambda reviewer: 11)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_deck_config_for_deck_id",
        lambda reviewer, deck_id: {
            "rwkvReviewEnabled": False,
            "rwkvReviewInstantOrderEnabled": deck_id in enabled_decks,
            "reviewOrder": 0,
        },
    )

    assert rwkv_scheduler.deck_browser_rwkv_count_scope_ids(
        SimpleNamespace(),
        tree,
    ) == (10, 21)


def test_deck_browser_counts_score_off_collection_and_update_incrementally(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[tuple[str, int]] = []
    collection_flags: list[bool] = []
    updates: list[tuple[int, int | None]] = []
    installed_scores: list[int] = []
    due_tree_calls = 0
    context = SimpleNamespace(
        review_input_generation=0,
        study_queue_generation=0,
    )

    def prepare(
        reviewer: object,
        *,
        deck_id: int,
        reason: str,
    ) -> SimpleNamespace | None:
        events.append(("prepare", deck_id))
        if deck_id == 20:
            return None
        return SimpleNamespace(deck_id=deck_id, context=context)

    def score(work: SimpleNamespace) -> SimpleNamespace:
        events.append(("score", work.deck_id))
        return SimpleNamespace(
            deck_id=work.deck_id,
            context=work.context,
            state_generation=0,
            scores=((work.deck_id, 0.5),),
            target_retentions_by_card_id={},
        )

    def install(
        reviewer: object,
        deck_id: int,
        scores: Sequence[tuple[int, float]],
        *,
        target_retentions_by_card_id: Mapping[int, float],
        **_kwargs: object,
    ) -> bool:
        installed_scores.append(deck_id)
        return True

    class Scheduler:
        def deck_due_tree(self) -> SimpleNamespace:
            nonlocal due_tree_calls
            due_tree_calls += 1
            return SimpleNamespace(version=due_tree_calls)

    class Taskman:
        def run_in_background(
            self,
            task: Callable[[], object],
            on_done: Callable[[Future[object]], None],
            *,
            uses_collection: bool,
        ) -> None:
            collection_flags.append(uses_collection)
            future: Future[object] = Future()
            try:
                future.set_result(task())
            except Exception as error:
                future.set_exception(error)
            on_done(future)

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_score_prewarm_work_for_deck", prepare)
    monkeypatch.setattr(rwkv_scheduler, "score_reviewer_queue_order_async_work", score)
    monkeypatch.setattr(rwkv_scheduler, "_set_rwkv_deck_count_scores", install)
    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend_state_generation", lambda: 0)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_queue_context",
        lambda reviewer, deck_id: context,
    )
    mw = SimpleNamespace(
        col=SimpleNamespace(sched=Scheduler()),
        taskman=Taskman(),
    )

    rwkv_scheduler.prepare_deck_browser_rwkv_counts_incrementally(
        mw,
        [10, 20, 30],
        should_continue=lambda: True,
        on_update=lambda deck_id, tree: updates.append(
            (deck_id, tree.version if tree is not None else None)
        ),
    )

    assert events == [
        ("prepare", 10),
        ("score", 10),
        ("prepare", 20),
        ("prepare", 30),
        ("score", 30),
    ]
    assert collection_flags == [True, False, True, True, True, False, True]
    assert installed_scores == [10, 30]
    # deck 20 had nothing to score: its count stays pending
    assert updates == [(10, 1), (30, 2)]


def test_deck_browser_count_prepare_skips_work_cancelled_while_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued: list[tuple[Callable[[], object], Callable[[Future[object]], None]]] = []
    prepared_deck_ids: list[int] = []
    finished: list[bool] = []
    active = True

    class Taskman:
        def run_in_background(
            self,
            task: Callable[[], object],
            on_done: Callable[[Future[object]], None],
            *,
            uses_collection: bool,
        ) -> None:
            assert uses_collection
            queued.append((task, on_done))

    def prepare(
        reviewer: object,
        *,
        deck_id: int,
        reason: str,
    ) -> None:
        prepared_deck_ids.append(deck_id)

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_score_prewarm_work_for_deck", prepare)
    mw = SimpleNamespace(col=SimpleNamespace(), taskman=Taskman())
    rwkv_scheduler.prepare_deck_browser_rwkv_counts_incrementally(
        mw,
        [10],
        should_continue=lambda: active,
        on_update=lambda _deck_id, _tree: pytest.fail("cancelled work was installed"),
        on_done=finished.append,
    )

    assert len(queued) == 1
    active = False
    task, on_done = queued.pop()
    future: Future[object] = Future()
    future.set_result(task())
    on_done(future)

    assert prepared_deck_ids == []
    assert finished == [True]


def test_deck_browser_count_prepare_failure_after_cancellation_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    queued: list[tuple[Callable[[], object], Callable[[Future[object]], None]]] = []
    finished: list[bool] = []
    active = True

    class Taskman:
        def run_in_background(
            self,
            task: Callable[[], object],
            on_done: Callable[[Future[object]], None],
            *,
            uses_collection: bool,
        ) -> None:
            assert uses_collection
            queued.append((task, on_done))

    def prepare(
        reviewer: object,
        *,
        deck_id: int,
        reason: str,
    ) -> None:
        nonlocal active
        active = False
        raise RuntimeError("CollectionNotOpen")

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_score_prewarm_work_for_deck", prepare)
    monkeypatch.setattr(
        rwkv_scheduler.logger,
        "exception",
        lambda *_args, **_kwargs: pytest.fail(
            "cancelled failure was logged as an error"
        ),
    )
    mw = SimpleNamespace(col=SimpleNamespace(), taskman=Taskman())
    rwkv_scheduler.prepare_deck_browser_rwkv_counts_incrementally(
        mw,
        [10],
        should_continue=lambda: active,
        on_update=lambda _deck_id, _tree: pytest.fail("cancelled work was installed"),
        on_done=finished.append,
    )

    task, on_done = queued.pop()
    future: Future[object] = Future()
    try:
        future.set_result(task())
    except Exception as error:
        future.set_exception(error)
    on_done(future)

    assert finished == [True]


# Pins spec/scheduling.md#sched.rwkv-instant-waits
def test_deck_browser_count_failure_keeps_the_review_count_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    finished: list[bool] = []

    class Taskman:
        def run_in_background(
            self,
            task: Callable[[], object],
            on_done: Callable[[Future[object]], None],
            *,
            uses_collection: bool,
        ) -> None:
            future: Future[object] = Future()
            try:
                future.set_result(task())
            except Exception as error:
                future.set_exception(error)
            on_done(future)

    def prepare(reviewer: object, *, deck_id: int, reason: str) -> None:
        if deck_id == 10:
            raise RuntimeError("scoring failed")
        return None

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_score_prewarm_work_for_deck", prepare)
    monkeypatch.setattr(rwkv_scheduler.logger, "exception", lambda *a, **k: None)
    mw = SimpleNamespace(col=SimpleNamespace(), taskman=Taskman())

    for deck_ids in ([10], [20]):
        rwkv_scheduler.prepare_deck_browser_rwkv_counts_incrementally(
            mw,
            deck_ids,
            should_continue=lambda: True,
            on_update=lambda _deck_id, _tree: pytest.fail("no count to show"),
            on_done=finished.append,
        )

    # a failure (10) and nothing to score (20) both keep "…"
    assert finished == [False, False]


def test_selecting_deck_cancels_counts_and_defers_overview_until_after_hooks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aqt.deckbrowser import DeckBrowser

    events: list[str] = []
    timers: list[Callable[[], None]] = []

    class Operation:
        def __init__(self) -> None:
            self.callback: Callable[[object], None] | None = None

        def success(self, callback: Callable[[object], None]) -> Operation:
            self.callback = callback
            return self

        def run_in_background(self, *, initiator: object) -> None:
            assert initiator is browser
            assert self.callback is not None
            self.callback(object())
            events.append("operation hooks")

    monkeypatch.setattr(
        "aqt.deckbrowser.set_current_deck",
        lambda *, parent, deck_id: Operation(),
    )
    browser = DeckBrowser.__new__(DeckBrowser)
    browser._rwkv_count_generation = 3
    browser.mw = SimpleNamespace(
        onOverview=lambda: events.append("overview"),
        progress=SimpleNamespace(
            single_shot=lambda delay, callback: timers.append(callback)
        ),
    )

    browser.set_current_deck(DeckId(10))

    assert browser._rwkv_count_generation == 4
    assert events == ["operation hooks"]
    assert len(timers) == 1
    timers.pop()()
    assert events == ["operation hooks", "overview"]


def test_deck_browser_pending_rwkv_scopes_render_review_counts_as_ellipsis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aqt.utils import tr

    monkeypatch.setattr(tr, "_translate", lambda *args, **kwargs: "")
    from aqt.deckbrowser import DeckBrowser

    child = SimpleNamespace(
        deck_id=11,
        new_count=3,
        learn_count=4,
        review_count=5,
        review_uncapped=5,
        children=[],
    )
    pending_scope = SimpleNamespace(
        deck_id=10,
        new_count=1,
        learn_count=2,
        review_count=60,
        review_uncapped=60,
        children=[child],
    )
    ready_scope = SimpleNamespace(
        deck_id=20,
        new_count=6,
        learn_count=7,
        review_count=8,
        review_uncapped=8,
        children=[],
    )
    tree = SimpleNamespace(children=[pending_scope, ready_scope])
    scripts: list[str] = []
    browser = DeckBrowser.__new__(DeckBrowser)
    browser.mw = SimpleNamespace(advanced_ui=lambda: True)
    browser.web = SimpleNamespace(eval=scripts.append)
    browser._render_data = SimpleNamespace(tree=tree)
    browser._rwkv_pending_deck_ids = browser._deck_ids_in_rwkv_scopes(tree, [10])

    browser._render_rwkv_deck_counts()

    assert browser._rwkv_pending_deck_ids == {10, 11}
    assert "[[10, 1, 2, null], [11, 3, 4, null], [20, 6, 7, 8]]" in scripts[0]


def test_deck_browser_keeps_pending_counts_when_cache_load_is_deferred() -> None:
    from aqt.deckbrowser import DeckBrowser

    renders: list[set[int]] = []
    browser = DeckBrowser.__new__(DeckBrowser)
    browser.mw = SimpleNamespace(state="deckBrowser")
    browser._rwkv_count_generation = 2
    browser._rwkv_pending_deck_ids = {10, 11}
    browser._render_rwkv_deck_counts = lambda: renders.append(
        set(browser._rwkv_pending_deck_ids)
    )

    browser._finish_rwkv_count_refresh(2, clear_pending=False)
    browser._finish_rwkv_count_refresh(2, clear_pending=True)

    assert renders == [{10, 11}, set()]


def test_deck_browser_reschedule_all_decks_uses_global_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aqt.deckbrowser import DeckBrowser

    calls: list[tuple[object, int | None]] = []

    def reschedule(mw: object, *, deck_id: int | None = None) -> None:
        calls.append((mw, deck_id))

    monkeypatch.setattr(
        rwkv_scheduler,
        "reschedule_rwkv_review_cards_with_progress",
        reschedule,
    )
    mw = object()
    browser = DeckBrowser.__new__(DeckBrowser)
    browser.mw = mw

    browser._reschedule_all_decks_with_rwkv_curve()

    assert calls == [(mw, None)]


def test_overview_renders_pending_rwkv_review_count_as_ellipsis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aqt.overview import Overview
    from aqt.utils import tr

    monkeypatch.setattr(tr, "_translate", lambda *args, **kwargs: "")
    scheduler = SimpleNamespace(
        counts=lambda: (1, 2, 4_000),
        deck_due_counts=lambda _deck_id: SimpleNamespace(
            new_count=1,
            learn_count=2,
            review_count=4_000,
        ),
    )
    overview = Overview.__new__(Overview)
    overview.mw = SimpleNamespace(
        col=SimpleNamespace(
            sched=scheduler,
            decks=SimpleNamespace(get_current_id=lambda: 10),
            v3_scheduler=lambda: True,
        ),
        button=lambda *args, **kwargs: "",
        advanced_ui=lambda: True,
    )
    overview._rwkv_counts_pending = True

    table = overview._table()

    assert "<span class=review-count>…</span>" in table
    assert "4000" not in table


def _pending_overview(
    monkeypatch: pytest.MonkeyPatch, *, model: bool
) -> tuple[object, list[str]]:
    from aqt.overview import Overview

    monkeypatch.setattr(
        "aqt.overview.tr",
        SimpleNamespace(
            qt_misc_rwkv_instant_scores_pending=lambda: "WAITING",
            qt_misc_rwkv_model_not_found=lambda: "NO MODEL",
        ),
    )
    monkeypatch.setattr(rwkv_scheduler, "rwkv_model_available", lambda: model)
    pages: list[str] = []
    overview = Overview.__new__(Overview)
    overview.mw = SimpleNamespace(
        col=SimpleNamespace(
            sched=SimpleNamespace(_is_finished=lambda: True),
            decks=SimpleNamespace(current=lambda: {"name": "Deck", "dyn": 0}),
        ),
    )
    overview.web = SimpleNamespace(
        stdHtml=lambda body, **kwargs: pages.append(body),
        load_sveltekit_page=lambda page: pages.append(f"sveltekit:{page}"),
    )
    overview._table = lambda: "TABLE"
    overview._desc = lambda deck: ""
    overview._rwkv_counts_pending = True
    return overview, pages


# Pins spec/scheduling.md#sched.rwkv-instant-waits
def test_overview_waits_for_rwkv_instant_instead_of_congratulating(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    overview, pages = _pending_overview(monkeypatch, model=True)
    overview._renderPage()
    assert "TABLE" in pages[0] and "WAITING" in pages[0]

    overview, pages = _pending_overview(monkeypatch, model=False)
    overview._renderPage()
    assert "NO MODEL" in pages[0]

    overview, pages = _pending_overview(monkeypatch, model=True)
    overview._rwkv_counts_pending = False
    overview._renderPage()
    assert pages == ["sveltekit:congrats"]


# Pins spec/scheduling.md#sched.rwkv-instant-waits
def test_overview_retries_while_rwkv_instant_scores_are_pending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aqt.overview import Overview

    timers: list[tuple[int, Callable[[], None]]] = []
    refreshes: list[int] = []
    monkeypatch.setattr(rwkv_scheduler, "rwkv_model_available", lambda: True)
    overview = Overview.__new__(Overview)
    overview.mw = SimpleNamespace(
        state="overview",
        progress=SimpleNamespace(
            single_shot=lambda delay, callback, *args: timers.append((delay, callback))
        ),
    )
    overview.refresh = lambda: refreshes.append(1)
    overview._rwkv_counts_pending = True
    overview._rwkv_retry_scheduled = False

    overview._retry_rwkv_counts()
    overview._retry_rwkv_counts()
    assert [delay for delay, _ in timers] == [2000]
    timers[0][1]()
    assert refreshes == [1]

    # no retry once the scores came, and none without a model
    overview._rwkv_counts_pending = False
    overview._retry_rwkv_counts()
    timers[1][1]()
    assert refreshes == [1]
    monkeypatch.setattr(rwkv_scheduler, "rwkv_model_available", lambda: False)
    overview._rwkv_retry_scheduled = False
    overview._retry_rwkv_counts()
    assert len(timers) == 2

    col = SimpleNamespace(
        sched=SimpleNamespace(
            get_queued_cards_without_states=lambda fetch_limit: SimpleNamespace(
                rwkv_scores_pending=fetch_limit == 0
            )
        )
    )
    assert rwkv_scheduler.rwkv_review_scores_pending(col)


def _backend_proto_row_input(
    row: scheduler_pb2.RwkvReviewInputRowsForCardsResponse.Row,
) -> RwkvReviewInput:
    """The input the backend's raw rows give for `row`."""
    response = scheduler_pb2.RwkvReviewInputRowsForCardsResponse()
    response.rows.append(row)
    build = rwkv_scheduler._rwkv_review_input_batch_build_from_backend_response(
        reviewer=None,
        response=rwkv_scheduler._rsbridge.RwkvReviewInputRows(
            response.SerializeToString()
        ),
        batch_size_override=None,
        load_start=time.monotonic(),
        source_label="test",
        source_size=1,
    )
    ((_, review_input),) = rwkv_scheduler._rwkv_review_input_build_inputs(build)
    return review_input


@pytest.mark.parametrize("enforce_grade_order", [True, False])
def test_backend_review_input_rows_preserve_grade_order(
    enforce_grade_order: bool,
) -> None:
    object_input = rwkv_scheduler._rwkv_review_input_from_backend_row(
        SimpleNamespace(card_id=1, enforce_grade_order=enforce_grade_order)
    )
    proto_input = _backend_proto_row_input(
        scheduler_pb2.RwkvReviewInputRowsForCardsResponse.Row(
            card_id=1,
            enforce_grade_order=enforce_grade_order,
        )
    )

    assert object_input is not None
    assert object_input.enforce_grade_order is enforce_grade_order
    assert proto_input.enforce_grade_order is enforce_grade_order


def test_backend_review_input_rows_default_to_enforced_grade_order() -> None:
    object_input = rwkv_scheduler._rwkv_review_input_from_backend_row(
        SimpleNamespace(card_id=1)
    )
    proto_input = _backend_proto_row_input(
        scheduler_pb2.RwkvReviewInputRowsForCardsResponse.Row(card_id=1)
    )

    assert object_input is not None
    assert object_input.enforce_grade_order is True
    assert proto_input.enforce_grade_order is True


def test_backend_row_failure_logs_exception_details(
    caplog: pytest.LogCaptureFixture,
) -> None:
    class Backend:
        def rwkv_review_input_rows_for_cards_raw(self, message: bytes) -> bytes:
            raise RuntimeError("backend row failure")

    with caplog.at_level("DEBUG", logger="aqt.rwkv_scheduler"):
        response = rwkv_scheduler._rwkv_review_input_rows_backend_response(
            Backend(),
            card_ids=[1],
            include_suspended_review=False,
            include_new_cards=False,
        )

    assert response is None
    record = next(
        record
        for record in caplog.records
        if record.message == "failed to load RWKV review input rows from backend"
    )
    assert record.exc_info is not None
    assert record.exc_info[0] is RuntimeError


def test_rwkv_resolved_preset_cache_invalidates_selected_cards() -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)

    assert rwkv_scheduler._resolved_fsrs_preset_ids(reviewer, [1, 2]) == {
        1: "1000",
        2: "1000",
    }
    assert rwkv_scheduler._resolved_fsrs_preset_ids(reviewer, [1, 2]) == {
        1: "1000",
        2: "1000",
    }

    rwkv_scheduler._invalidate_resolved_preset_id_cache(reviewer, card_ids=[1])

    assert rwkv_scheduler._resolved_fsrs_preset_ids(reviewer, [1, 2]) == {
        1: "1000",
        2: "1000",
    }
    assert rpc.preset_id_calls == [[1, 2], [1]]


def test_prepare_stats_retrievability_scores_ignores_review_order() -> None:
    class Backend:
        def __init__(self) -> None:
            self.predicted_card_ids: list[int] = []

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            self.predicted_card_ids.append(card.id)
            return RwkvReviewPrediction(
                retrievability={1: 0.75, 3: 0.25, 4: 0.55, 5: 0.71}[card.id]
            )

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            if deck_id == 100:
                return {"id": 1000, "rwkvReviewEnabled": True}
            if deck_id == 200:
                return {"id": 2000, "rwkvReviewEnabled": False}
            if deck_id == 300:
                return {
                    "id": 3000,
                    "other": {"jschoreels.fsrs": {"rwkv_review_enabled": True}},
                }
            if deck_id == 400:
                return {
                    "id": 4000,
                    "other": {"jschoreels.rwkv": {"rwkv_review_enabled": True}},
                }
            raise AssertionError(f"unexpected deck {deck_id}")

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

        def get_scheduling_states(self, card_id: int) -> SchedulingStates:
            raise AssertionError("stats graph scores should bulk-load card rows")

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            if "from revlog" in sql:
                assert "ease between 1 and 4" in sql
                assert "type = 4" in sql
                return []
            assert "from cards" in sql
            assert "id in (1,2,3,4,5)" in sql
            assert "type = 2 and queue in (2, -1)" in sql
            assert "type = 1 and queue in (1, 3)" in sql
            assert "type = 3 and queue in (1, 3)" in sql
            return [
                (1, 10, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, ""),
                (2, 20, 200, 0, 2, 2, 50, 0, 4, 2500, 5, 1, ""),
                (3, 30, 300, 0, 2, 2, 50, 0, 4, 2500, 5, 1, ""),
                (4, 40, 400, 0, 2, 2, 50, 0, 4, 2500, 5, 1, ""),
                (5, 50, 100, 0, 2, -1, 50, 0, 4, 2500, 5, 1, ""),
            ]

    class Collection:
        def __init__(self, rpc: _RwkvQueueScoreRpc) -> None:
            self._backend = rpc
            self.db = DB()
            self.decks = Decks()
            self.sched = Scheduler()

        def find_cards(self, search: str, order: bool = False) -> list[int]:
            assert search == "rated:7"
            assert order is False
            return [1, 2, 3, 4, 5]

        def get_card(self, card_id: int) -> SimpleNamespace:
            raise AssertionError("stats graph scores should bulk-load card rows")

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(rpc)))
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)

    assert backend.predicted_card_ids == [1, 3, 4, 5]
    assert rpc.preset_id_calls == [[1, 3, 4, 5]]
    assert rpc.calls == []
    assert len(rpc.stats_calls) == 1
    assert rpc.stats_calls[0]["search"] == "rated:7"
    scores = rpc.stats_calls[0]["scores"]
    assert isinstance(scores, list)
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [
        (1, pytest.approx(0.75)),
        (3, pytest.approx(0.25)),
        (4, pytest.approx(0.55)),
        (5, pytest.approx(0.71)),
    ]


@pytest.mark.parametrize(
    ("search", "instant_due", "curve_due"),
    [
        ("deck:current is:rwkv:due", True, False),
        ("deck:current -is:rwkv:due", True, False),
        ("deck:current IS:RWKV-CURVE:DUE", False, True),
        ("tag:prefix-is:rwkv:due", False, False),
    ],
)
def test_rwkv_due_search_detection(
    search: str,
    instant_due: bool,
    curve_due: bool,
) -> None:
    assert rwkv_scheduler._search_uses_rwkv_instant_due(search) is instant_due
    assert rwkv_scheduler._search_uses_rwkv_curve_due(search) is curve_due


@pytest.mark.parametrize(
    (
        "search",
        "order",
        "prepare_instant_due",
        "prepare_curve_due",
        "prepare_curve_retrievability",
    ),
    [
        (
            '"deck:Japan::1. Vocabulary" prop:rwkv:r<0.9',
            FilteredDeckConfig.SearchTerm.DUE,
            False,
            False,
            False,
        ),
        (
            '"deck:Japan::1. Vocabulary" prop:rwkv-curve:r<0.9',
            FilteredDeckConfig.SearchTerm.DUE,
            False,
            False,
            True,
        ),
        (
            '"deck:Japan::1. Vocabulary"',
            FilteredDeckConfig.SearchTerm.RETRIEVABILITY_ASCENDING,
            False,
            False,
            False,
        ),
        (
            '"deck:Japan::1. Vocabulary" is:rwkv:due',
            FilteredDeckConfig.SearchTerm.DUE,
            True,
            False,
            False,
        ),
        (
            '"deck:Japan::1. Vocabulary" is:rwkv-curve:due',
            FilteredDeckConfig.SearchTerm.DUE,
            False,
            True,
            False,
        ),
    ],
)
def test_filtered_deck_retrievability_prepares_rwkv_candidate_scores(
    monkeypatch: pytest.MonkeyPatch,
    search: str,
    order: int,
    prepare_instant_due: bool,
    prepare_curve_due: bool,
    prepare_curve_retrievability: bool,
) -> None:
    class Collection:
        def __init__(self) -> None:
            self.build_calls: list[tuple[tuple[str, ...], str]] = []

        def build_search_string(self, *searches: str, joiner: str) -> str:
            self.build_calls.append((searches, joiner))
            return "combined search"

    col = Collection()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=col))
    config = FilteredDeckConfig(
        search_terms=[
            FilteredDeckConfig.SearchTerm(
                search=search,
                limit=9999,
                order=order,
            )
        ]
    )
    prepared: list[tuple[object, str, bool, bool, bool]] = []

    def prepare(
        reviewer: object,
        search: str,
        *,
        warm_up_if_needed: bool = False,
        prepare_instant_due: bool = False,
        prepare_curve_due: bool = False,
        prepare_curve_retrievability: bool = False,
        prepare_instant_retrievability: bool = False,
        publish_as: str | None = None,
        reuse_kept_scores: bool = True,
    ) -> rwkv_scheduler.RwkvStatsPreparationStatus:
        assert warm_up_if_needed
        # the deck's own map (spec sched.filtered-deck-one-algorithm)
        assert publish_as == rwkv_scheduler.FILTERED_DECK_RWKV_SCORES_SEARCH
        # scored now, never an earlier map (spec sched.rwkv-r-freshness)
        assert reuse_kept_scores is False
        # outside RWKV-Curve, a retrievability order reads the rating head
        assert prepare_instant_retrievability == (
            order == FilteredDeckConfig.SearchTerm.RETRIEVABILITY_ASCENDING
        )
        prepared.append(
            (
                reviewer,
                search,
                prepare_instant_due,
                prepare_curve_due,
                prepare_curve_retrievability,
            )
        )
        return rwkv_scheduler.RwkvStatsPreparationStatus.READY

    monkeypatch.setattr(
        rwkv_scheduler,
        "prepare_stats_retrievability_scores",
        prepare,
    )

    status = prepare_filtered_deck_retrievability_scores(reviewer, config)

    assert status == rwkv_scheduler.RwkvStatsPreparationStatus.READY
    assert col.build_calls == [((search,), "OR")]
    assert prepared == [
        (
            reviewer,
            "combined search",
            prepare_instant_due,
            prepare_curve_due,
            prepare_curve_retrievability,
        )
    ]


def test_filtered_deck_key_matches_the_rust_build() -> None:
    """The Python preparation and the Rust build name the deck's own map the
    same way (rslib `FILTERED_DECK_RWKV_SCORES_SEARCH`)."""

    source = (
        Path(__file__).resolve().parents[2] / "rslib/src/scheduler/filtered/mod.rs"
    ).read_text(encoding="utf-8")
    assert (
        'pub const FILTERED_DECK_RWKV_SCORES_SEARCH: &str = "\\u{0}filtered-deck";'
        in source
    )
    assert rwkv_scheduler.FILTERED_DECK_RWKV_SCORES_SEARCH == "\x00filtered-deck"


@pytest.mark.parametrize(
    ("algorithm", "curve", "rating_head"),
    [("rwkvCurve", True, False), ("rwkvInstant", False, True)],
)
def test_filtered_deck_retrievability_order_scores_its_own_cards(
    monkeypatch: pytest.MonkeyPatch,
    algorithm: str,
    curve: bool,
    rating_head: bool,
) -> None:
    """Pins spec/scheduling.md#sched.filtered-deck-one-algorithm: a
    retrievability order scores the deck's own cards with the collection's
    algorithm (RWKV-Curve's stored curves, or RWKV-Instant's rating head, not
    both) and publishes them under the deck's own name, never borrowing
    another search's map; when that fails, the deck's map is emptied."""

    class Collection:
        def build_search_string(self, *searches: str, joiner: str) -> str:
            return "combined search"

        def get_config(self, key: str, default: object = None) -> object:
            return algorithm if key == "schedulingAlgorithm" else default

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection()))
    config = FilteredDeckConfig(
        search_terms=[
            FilteredDeckConfig.SearchTerm(
                search="deck:Japan",
                limit=300,
                order=FilteredDeckConfig.SearchTerm.RETRIEVABILITY_ASCENDING,
            )
        ]
    )
    calls: list[dict[str, Any]] = []
    status = [rwkv_scheduler.RwkvStatsPreparationStatus.READY]

    def prepare(
        _reviewer: object, search: str, **kwargs: Any
    ) -> rwkv_scheduler.RwkvStatsPreparationStatus:
        calls.append({"search": search, **kwargs})
        return status[0]

    published: list[tuple[str, list[object]]] = []
    monkeypatch.setattr(rwkv_scheduler, "prepare_stats_retrievability_scores", prepare)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_set_rwkv_stats_graph_scores",
        lambda _reviewer, search, scores, **_kwargs: published.append(
            (search, list(scores))
        ),
    )

    assert prepare_filtered_deck_retrievability_scores(reviewer, config) == status[0]
    (call,) = calls
    assert call["search"] == "combined search"
    assert call["publish_as"] == rwkv_scheduler.FILTERED_DECK_RWKV_SCORES_SEARCH
    assert call["prepare_curve_retrievability"] is curve
    assert call["prepare_instant_retrievability"] is rating_head
    assert published == []

    status[0] = rwkv_scheduler.RwkvStatsPreparationStatus.UNAVAILABLE
    prepare_filtered_deck_retrievability_scores(reviewer, config)
    assert published == [(rwkv_scheduler.FILTERED_DECK_RWKV_SCORES_SEARCH, [])]


def test_filtered_deck_fsrs_retrievability_does_not_prepare_rwkv_scores() -> None:
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=object()))
    config = FilteredDeckConfig(
        search_terms=[
            FilteredDeckConfig.SearchTerm(
                search='"deck:Japan::1. Vocabulary" prop:r<0.9',
                limit=9999,
                order=FilteredDeckConfig.SearchTerm.DUE,
            )
        ]
    )

    assert prepare_filtered_deck_retrievability_scores(reviewer, config) is None


def test_filtered_deck_retrievability_warms_cold_rwkv_backend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(col=SimpleNamespace(db=object())),
    )
    set_reviewer_backend(object())  # type: ignore[arg-type]
    warmups: list[object] = []

    def warm_up(candidate: object) -> bool:
        warmups.append(candidate)
        return True

    monkeypatch.setattr(rwkv_scheduler, "_warm_up_reviewer_backend", warm_up)

    assert rwkv_scheduler._prepare_reviewer_backend_for_filtered_deck(reviewer)
    assert warmups == [reviewer]


def test_filtered_deck_curve_due_uses_current_curve_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    due_input = replace(
        _rwkv_review_input(card_id=1, note_id=10),
        current_elapsed_days=7,
        target_retentions=(0.8, 0.8, 0.8, 0.8),
    )
    future_input = replace(
        _rwkv_review_input(card_id=2, note_id=20),
        current_elapsed_days=2,
        target_retentions=(0.9, 0.9, 0.9, 0.9),
    )
    input_build = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={512: [(1, due_input), (2, future_input)]},
        loaded_rows=2,
        parsed_cards=2,
        cards_with_state=2,
        disabled_config_cards=0,
        eligible_cards=2,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_input_batches_for_search",
        lambda **_kwargs: input_build,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_curve_enabled_input_build",
        lambda _reviewer, build: build,
    )
    # the current interval is the stored curve's (spec
    # sched.rwkv-curve-reschedule); the Instant score is the rating head's
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_current_interval_predictions_for_inputs",
        lambda inputs, **_kwargs: [
            RwkvReviewPrediction(curve_retrievability=0.6, current_interval=5)
            for _ in inputs
        ],
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_scores_for_inputs",
        lambda inputs, **_kwargs: [
            (card_id, {1: 0.7, 2: 0.9}[card_id]) for card_id, _ in inputs
        ],
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_fresh_rwkv_review_queue_score_map",
        lambda _reviewer: {},
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_filtered_deck_intervening_reviews_by_card_id",
        lambda _reviewer, _inputs: {1: 3},
    )
    # the curve value is the stored curve (spec ui.rwkv-curve-r-stored-curve)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_stored_curve_retrievabilities_for_inputs",
        lambda inputs, **_kwargs: [
            (card_id, {1: 0.55, 2: 0.85}[card_id]) for card_id, _ in inputs
        ],
    )

    backend = SimpleNamespace(cached_review_input_predictions=lambda _inputs: None)
    previous_backend = set_reviewer_backend(backend)  # type: ignore[arg-type]
    try:
        result = rwkv_scheduler._rwkv_stats_graph_scores_for_search(
            reviewer=SimpleNamespace(),
            search="is:rwkv-curve:due",
            prepare_instant_due=True,
            prepare_curve_due=True,
            prepare_curve_retrievability=True,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert result is not None
    assert result.scores == [(1, 0.7), (2, 0.9)]
    assert result.curve_scores == [(1, 0.55), (2, 0.85)]
    assert result.target_retentions_by_card_id == {1: 0.8, 2: 0.9}
    assert result.intervening_reviews_by_card_id == {1: 3}
    assert result.curve_due_card_ids == frozenset({1})


def test_stats_score_transport_includes_due_metadata() -> None:
    class Backend:
        def __init__(self) -> None:
            self.scores: list[object] = []

        def set_rwkv_stats_graph_scores_raw(self, message: bytes) -> bytes:
            request = scheduler_pb2.RwkvStatsGraphScoresRequest()
            request.ParseFromString(message)
            assert request.search == "is:rwkv:due"
            self.scores = list(request.scores)
            return b""

    backend = Backend()
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(col=SimpleNamespace(_backend=backend))
    )
    rwkv_scheduler._set_rwkv_stats_graph_scores(
        reviewer,
        "is:rwkv:due",
        [(1, 0.7), (2, 0.9)],
        target_retentions_by_card_id={1: 0.8},
        intervening_reviews_by_card_id={1: 3},
        curve_due_card_ids={2},
        curve_retrievabilities_by_card_id={1: 0.6},
    )

    first, second = backend.scores
    assert getattr(first, "target_retention") == pytest.approx(0.8)
    assert getattr(first, "intervening_reviews") == 3
    assert getattr(first, "curve_retrievability") == pytest.approx(0.6)
    assert not first.HasField("curve_due")
    assert second.HasField("curve_due")
    assert getattr(second, "curve_due") is True


def test_stats_graph_scores_build_direct_review_inputs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.64 for _ in requests]

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {
                "id": 1000,
                "rwkvReviewEnabled": True,
                "rwkvReviewFirstReviewElapsedFromCardCreation": True,
                "desiredRetention": 0.86,
            }

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            if "from revlog" in sql:
                return []
            assert "from cards" in sql
            data = json.dumps({"lrt": 4 * 86_400})
            return [(1, 10, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, data)]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=SimpleNamespace(),
                db=DB(),
                decks=Decks(),
                sched=Scheduler(),
            )
        )
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_stats_graph_scheduling_states",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("stats scoring should build RWKV inputs directly")
        ),
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        scores = rwkv_scheduler._rwkv_stats_graph_scores(
            reviewer=reviewer, card_ids=[1]
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert scores == [(1, pytest.approx(0.64))]
    assert len(runtime.query_inputs) == 1
    review_input = runtime.query_inputs[0]
    assert review_input.identity == RwkvReviewIdentity(
        card_id=1,
        note_id=10,
        deck_id=100,
        preset_id=1000,
    )
    assert review_input.current_state_kind == "normal"
    assert review_input.current_normal_state_kind == "review"
    assert review_input.current_elapsed_days == 39
    assert review_input.target_retentions == (0.86, 0.86, 0.86, 0.86)


def test_stats_graph_scores_backend_card_rows_can_include_new_cards() -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.83 for _ in requests]

    class Rpc:
        def rwkv_review_input_rows_for_cards(
            self,
            *,
            card_ids: list[int],
            include_suspended_review: bool,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            assert card_ids == [1]
            assert include_suspended_review is True
            assert include_disabled_decks is False
            assert include_new_cards is True
            return SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        card_id=1,
                        note_id=10,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=0,
                        card_queue=0,
                        card_due=50,
                        interval_days=0,
                        ease_factor=0,
                        reps=0,
                        lapses=0,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="new",
                        current_elapsed_days=1,
                        current_elapsed_seconds=90_000,
                        target_retention=0.86,
                        batch_size=512,
                    )
                ],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(
                now=42 * 86_400 + 100,
                days_elapsed=42,
                next_day_at=43 * 86_400,
            )

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=Rpc(),
                db=object(),
                sched=Scheduler(),
            )
        )
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        scores = rwkv_scheduler._rwkv_stats_graph_scores(
            reviewer=reviewer,
            card_ids=[1],
            include_new_cards=True,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert scores == [(1, pytest.approx(0.83))]
    assert len(runtime.query_inputs) == 1
    assert runtime.query_inputs[0].current_normal_state_kind == "new"


def test_stats_graph_scores_use_backend_review_input_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.71 for _ in requests]

    class Rpc:
        def rwkv_review_input_rows_for_cards(
            self,
            *,
            card_ids: list[int],
            include_suspended_review: bool,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            assert card_ids == [1]
            assert include_suspended_review is True
            assert include_disabled_decks is False
            assert include_new_cards is False
            return SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        card_id=1,
                        note_id=10,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=2,
                        card_queue=2,
                        card_due=50,
                        interval_days=4,
                        ease_factor=2500,
                        reps=5,
                        lapses=1,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=39,
                        target_retention=0.86,
                        batch_size=512,
                    )
                ],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
            )

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            raise AssertionError("backend row path should not query cards directly")

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=Rpc(),
                db=DB(),
                sched=Scheduler(),
            )
        )
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_stats_graph_scheduling_states",
        lambda *args, **kwargs: (_ for _ in ()).throw(
            AssertionError("backend rows should build RWKV inputs directly")
        ),
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        scores = rwkv_scheduler._rwkv_stats_graph_scores(
            reviewer=reviewer,
            card_ids=[1],
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert scores == [(1, pytest.approx(0.71))]
    assert len(runtime.query_inputs) == 1
    review_input = runtime.query_inputs[0]
    assert review_input.identity == RwkvReviewIdentity(
        card_id=1,
        note_id=10,
        deck_id=100,
        preset_id=rwkv_scheduler._stable_preset_id("addon-preset"),
    )
    assert review_input.current_state_kind == "normal"
    assert review_input.current_normal_state_kind == "review"
    assert review_input.current_elapsed_days == 39
    assert review_input.current_elapsed_seconds is None
    assert review_input.target_retentions == (0.86, 0.86, 0.86, 0.86)


def test_prepare_stats_uses_backend_search_review_input_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.69 for _ in requests]

    class Rpc(_RwkvQueueScoreRpc):
        def __init__(self) -> None:
            super().__init__()
            self.search_row_calls: list[dict[str, object]] = []

        def rwkv_review_input_rows_for_search(
            self,
            *,
            search: str,
            include_suspended_review: bool,
            include_disabled_decks: bool,
        ) -> SimpleNamespace:
            self.search_row_calls.append(
                {
                    "search": search,
                    "include_suspended_review": include_suspended_review,
                    "include_disabled_decks": include_disabled_decks,
                }
            )
            return SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        card_id=1,
                        note_id=10,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=2,
                        card_queue=2,
                        card_due=50,
                        interval_days=4,
                        ease_factor=2500,
                        reps=5,
                        lapses=1,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=39,
                        target_retention=0.86,
                        batch_size=512,
                    )
                ],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=2,
            )

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class Collection:
        def __init__(self, rpc: Rpc) -> None:
            self._backend = rpc
            self.db = object()
            self.sched = Scheduler()

        def find_cards(self, search: str, order: bool = False) -> list[int]:
            raise AssertionError("stats graph should use backend search rows")

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(rpc)))
    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_stats",
        lambda reviewer: True,
    )
    previous_backend = set_reviewer_backend(backend)
    resident_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert resident_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[resident_key] = None
    try:
        prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)

    assert rpc.search_row_calls == [
        {
            "search": "rated:7",
            "include_suspended_review": True,
            "include_disabled_decks": False,
        }
    ]
    assert len(rpc.stats_calls) == 1
    scores = rpc.stats_calls[0]["scores"]
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [
        (1, pytest.approx(0.69)),
    ]
    assert [review_input.identity.card_id for review_input in runtime.query_inputs] == [
        1
    ]


# Pins spec/scheduling.md#sched.rwkv-r-freshness: the study queue's scores
# carry no time, so a Stats map scores every card now instead of reusing them
def test_prepare_stats_scores_every_card_now_not_from_the_queue_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.69 for _ in requests]

    class Rpc(_RwkvQueueScoreRpc):
        def rwkv_review_input_rows_for_search(
            self,
            *,
            search: str,
            include_suspended_review: bool,
            include_disabled_decks: bool,
        ) -> SimpleNamespace:
            assert search == "rated:7"
            assert include_suspended_review is True
            assert include_disabled_decks is False
            rows = []
            for card_id in (1, 2):
                rows.append(
                    SimpleNamespace(
                        card_id=card_id,
                        note_id=card_id * 10,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=2,
                        card_queue=2,
                        card_due=50,
                        interval_days=4,
                        ease_factor=2500,
                        reps=5,
                        lapses=1,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=39,
                        target_retention=0.86,
                        batch_size=512,
                    )
                )
            return SimpleNamespace(
                rows=rows,
                loaded_cards=2,
                cards_with_supported_state=2,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=2,
            )

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class Collection:
        def __init__(self, rpc: Rpc) -> None:
            self._backend = rpc
            self.db = object()
            self.sched = Scheduler()

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(rpc)))
    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_stats",
        lambda reviewer: True,
    )
    previous_backend = set_reviewer_backend(backend)
    resident_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert resident_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[resident_key] = None
    try:
        rwkv_scheduler._set_rwkv_review_queue_scores(reviewer, 100, [(1, 0.42)])
        prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)

    assert [review_input.identity.card_id for review_input in runtime.query_inputs] == [
        1,
        2,
    ]
    scores = rpc.stats_calls[0]["scores"]
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [
        (1, pytest.approx(0.69)),
        (2, pytest.approx(0.69)),
    ]


def test_prepare_stats_ignores_stale_review_queue_scores(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.69 for _ in requests]

    class Rpc(_RwkvQueueScoreRpc):
        def rwkv_review_input_rows_for_search(
            self,
            *,
            search: str,
            include_suspended_review: bool,
            include_disabled_decks: bool,
        ) -> SimpleNamespace:
            return SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        card_id=1,
                        note_id=10,
                        deck_id=100,
                        preset_id="addon-preset",
                        card_type=2,
                        card_queue=2,
                        card_due=50,
                        interval_days=4,
                        ease_factor=2500,
                        reps=5,
                        lapses=1,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=39,
                        target_retention=0.86,
                        batch_size=512,
                    )
                ],
                loaded_cards=1,
                cards_with_supported_state=1,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=1,
            )

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class Collection:
        def __init__(self, rpc: Rpc) -> None:
            self._backend = rpc
            self.db = object()
            self.sched = Scheduler()

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(rpc)))
    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_stats",
        lambda reviewer: True,
    )
    previous_backend = set_reviewer_backend(backend)
    resident_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert resident_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[resident_key] = None
    try:
        rwkv_scheduler._set_rwkv_review_queue_scores(
            reviewer,
            100,
            [(1, 0.42)],
            fresh_for_backend_state=False,
        )
        prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)

    assert [review_input.identity.card_id for review_input in runtime.query_inputs] == [
        1
    ]
    scores = rpc.stats_calls[0]["scores"]
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [
        (1, pytest.approx(0.69)),
    ]


def test_stats_graph_scores_filters_disabled_decks_in_sql() -> None:
    class Runtime(_SharedReviewRuntime):
        def predict_retrievability_many(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[float]:
            self.query_inputs.extend(request.review_input for request in requests)
            return [0.73 for _ in requests]

    class Decks:
        def all_names_and_ids(self) -> list[SimpleNamespace]:
            return [SimpleNamespace(id=100), SimpleNamespace(id=200)]

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            return {
                "id": deck_id * 10,
                "rwkvReviewEnabled": deck_id == 100,
                "desiredRetention": 0.86,
            }

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class Rpc:
        def __init__(self) -> None:
            self.preset_id_calls: list[list[int]] = []

        def get_fsrs_preset_ids_for_cards(
            self,
            card_ids: list[int],
        ) -> SimpleNamespace:
            self.preset_id_calls.append(card_ids)
            return SimpleNamespace(
                items=[
                    SimpleNamespace(card_id=card_id, preset_id="1000")
                    for card_id in card_ids
                ]
            )

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            if "from revlog" in sql:
                return []
            assert "from cards" in sql
            assert "id in (1,2)" in sql
            assert "case when odid != 0 then odid else did end" in sql
            assert "in (100)" in sql
            data = json.dumps({"lrt": 4 * 86_400})
            return [(1, 10, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, data)]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    rpc = Rpc()
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=rpc,
                db=DB(),
                decks=Decks(),
                sched=Scheduler(),
            )
        )
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        scores = rwkv_scheduler._rwkv_stats_graph_scores(
            reviewer=reviewer,
            card_ids=[1, 2],
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert scores == [(1, pytest.approx(0.73))]
    assert [review_input.identity.card_id for review_input in runtime.query_inputs] == [
        1
    ]
    assert rpc.preset_id_calls == [[1]]


def test_rwkv_reschedule_items_use_current_interval_and_s90() -> None:
    class Backend:
        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            raise AssertionError("reschedule should batch predictions")

        def predict_reviews(
            self,
            candidates: list[RwkvReviewCandidate],
        ) -> list[RwkvReviewPrediction]:
            return [
                RwkvReviewPrediction(
                    retrievability=0.50,
                    current_interval=11 + candidate.card.id,
                    current_s90=21 + candidate.card.id,
                    interval_overrides=RwkvIntervalOverride(
                        again=1,
                        hard=2,
                        good=999,
                        easy=4,
                    ),
                    s90_overrides=RwkvIntervalOverride(
                        again=5,
                        hard=6,
                        good=999,
                        easy=8,
                    ),
                )
                for candidate in candidates
            ]

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            if deck_id == 100:
                return {
                    "id": 1000,
                    "rwkvReviewEnabled": True,
                    "rwkvReviewBatchSize": 64,
                }
            if deck_id == 200:
                return {
                    "id": 2000,
                    "rwkvReviewEnabled": False,
                    "rwkvReviewInstantOrderEnabled": True,
                }
            raise AssertionError(f"unexpected deck {deck_id}")

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            if "from revlog" in sql:
                return []
            assert "from cards" in sql
            assert "id in (1,2,3)" in sql
            data = json.dumps({"lrt": 4 * 86_400})
            return [
                (1, 10, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, data),
                (2, 20, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, data),
                (3, 30, 200, 0, 2, 2, 50, 0, 4, 2500, 5, 1, data),
            ]

    class Collection:
        def __init__(self, rpc: _RwkvQueueScoreRpc) -> None:
            self._backend = rpc
            self.db = DB()
            self.decks = Decks()
            self.sched = Scheduler()

    rpc = _RwkvQueueScoreRpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(rpc)))
    previous_backend = set_reviewer_backend(Backend())
    try:
        items = rwkv_scheduler._rwkv_review_reschedule_items(reviewer, [1, 2, 3])
    finally:
        set_reviewer_backend(previous_backend)

    assert rpc.preset_id_calls == [[1, 2, 3]]
    assert [
        (item.card_id, item.interval_days, item.elapsed_days, item.s90)
        for item in items
    ] == [
        (1, 12, 39, 22),
        (2, 13, 39, 23),
    ]


def test_rwkv_reschedule_uses_fixed_batch_size(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    inputs = [
        (card_id, _rwkv_review_input(card_id=card_id, note_id=card_id + 1000))
        for card_id in range(1, 130)
    ]
    input_build = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={8192: inputs},
        loaded_rows=len(inputs),
        parsed_cards=len(inputs),
        cards_with_state=len(inputs),
        disabled_config_cards=0,
        eligible_cards=len(inputs),
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    prediction_batches: list[tuple[int, int]] = []

    def predict(
        inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]],
        *,
        batch_size: int,
    ) -> list[RwkvReviewPrediction]:
        prediction_batches.append((len(inputs_by_card_id), batch_size))
        return [
            RwkvReviewPrediction(
                retrievability=0.5,
                current_interval=10,
                current_s90=20,
            )
            for _ in inputs_by_card_id
        ]

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_predictions_for_inputs",
        predict,
    )

    items = rwkv_scheduler._rwkv_review_reschedule_items_from_input_build(input_build)

    assert len(items) == 129
    assert prediction_batches == [(128, 128), (1, 128)]


def test_rwkv_reschedule_card_ids_use_requested_deck_tree() -> None:
    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            assert "did in (100,101)" in sql
            assert "queue = ?" in sql
            assert args == (2,)
            return [1, 2]

    class Decks:
        def deck_and_child_ids(self, deck_id: int) -> list[int]:
            assert deck_id == 100
            return [100, 101]

    mw = SimpleNamespace(col=SimpleNamespace(db=DB(), decks=Decks()))

    assert rwkv_scheduler._rwkv_review_reschedule_card_ids(mw, deck_id=100) == [
        1,
        2,
    ]


def test_rwkv_reschedule_items_use_backend_deck_review_rows() -> None:
    class Backend:
        def __init__(self) -> None:
            self.requests: list[RwkvReviewPredictionRequest] = []

        def cached_review_input_predictions(
            self,
            inputs_by_index: list[tuple[int, RwkvReviewInput]],
        ) -> tuple[
            list[RwkvReviewPrediction | None],
            list[tuple[int, RwkvReviewPredictionRequest]],
            int,
        ]:
            return (
                [None] * len(inputs_by_index),
                [
                    (
                        index,
                        RwkvReviewPredictionRequest(review_input=review_input),
                    )
                    for index, review_input in inputs_by_index
                ],
                0,
            )

        def predict_review_requests(
            self,
            requests: list[RwkvReviewPredictionRequest],
        ) -> list[RwkvReviewPrediction]:
            self.requests.extend(requests)
            return [
                RwkvReviewPrediction(
                    retrievability=0.50,
                    current_interval=10 + request.review_input.identity.card_id,
                    current_s90=20 + request.review_input.identity.card_id,
                )
                for request in requests
            ]

    class Rpc:
        def __init__(self) -> None:
            self.deck_row_calls: list[dict[str, object]] = []

        def rwkv_review_input_rows_for_deck_review_queue(
            self,
            *,
            deck_id: int,
            include_disabled_decks: bool,
            include_new_cards: bool,
        ) -> SimpleNamespace:
            self.deck_row_calls.append(
                {
                    "deck_id": deck_id,
                    "include_disabled_decks": include_disabled_decks,
                    "include_new_cards": include_new_cards,
                }
            )
            return SimpleNamespace(
                rows=[
                    SimpleNamespace(
                        card_id=1,
                        note_id=10,
                        deck_id=100,
                        preset_id="1000",
                        card_type=2,
                        card_queue=2,
                        card_due=50,
                        interval_days=4,
                        ease_factor=2500,
                        reps=5,
                        lapses=1,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=39,
                        target_retention=0.86,
                        batch_size=64,
                    ),
                    SimpleNamespace(
                        card_id=2,
                        note_id=20,
                        deck_id=101,
                        preset_id="1000",
                        card_type=2,
                        card_queue=2,
                        card_due=52,
                        interval_days=6,
                        ease_factor=2400,
                        reps=7,
                        lapses=0,
                        day_offset=42,
                        current_state_kind="normal",
                        current_normal_state_kind="review",
                        current_elapsed_days=36,
                        target_retention=0.86,
                        batch_size=64,
                    ),
                ],
                loaded_cards=2,
                cards_with_supported_state=2,
                disabled_config_cards=0,
                deck_configs=1,
                searched_cards=3,
            )

    rpc = Rpc()

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            return {
                "id": deck_id * 10,
                "rwkvReviewEnabled": deck_id == 100,
                "rwkvReviewInstantOrderEnabled": deck_id == 101,
            }

    reviewer = SimpleNamespace(
        mw=SimpleNamespace(col=SimpleNamespace(_backend=rpc, decks=Decks()))
    )
    backend = Backend()
    previous_backend = set_reviewer_backend(backend)
    try:
        items = rwkv_scheduler._rwkv_review_reschedule_items_for_deck(
            reviewer,
            100,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert rpc.deck_row_calls == [
        {"deck_id": 100, "include_disabled_decks": False, "include_new_cards": False}
    ]
    assert [request.review_input.identity.card_id for request in backend.requests] == [
        1,
    ]
    assert [
        (
            item.card_id,
            item.interval_days,
            item.elapsed_days,
            item.s90,
            item.target_retention,
        )
        for item in items or []
    ] == [
        (1, 11, 39, 21, pytest.approx(0.86)),
    ]


def test_apply_rwkv_review_reschedule_includes_target_retention() -> None:
    class Rpc:
        def __init__(self) -> None:
            self.requests: list[scheduler_pb2.RwkvReviewRescheduleRequest] = []

        def apply_rwkv_review_reschedule_raw(self, message: bytes) -> bytes:
            request = scheduler_pb2.RwkvReviewRescheduleRequest()
            request.ParseFromString(message)
            self.requests.append(request)
            return b""

    rpc = Rpc()
    mw = SimpleNamespace(col=SimpleNamespace(_backend=rpc))

    rwkv_scheduler._apply_rwkv_review_reschedule(
        mw,
        [
            rwkv_scheduler.RwkvReviewRescheduleItem(
                card_id=1,
                interval_days=12.4,
                elapsed_days=4,
                s90=9.5,
                target_retention=0.50,
            )
        ],
    )

    item = rpc.requests[0].items[0]
    assert item.card_id == 1
    # unrounded (spec sched.rwkv-curve-reschedule)
    assert item.interval == pytest.approx(12.4)
    assert item.target_retention == pytest.approx(0.50)


def test_rwkv_reschedule_items_carry_the_unrounded_interval() -> None:
    """Pins spec/scheduling.md#sched.rwkv-curve-reschedule: the reschedule sends
    RWKV-Curve's unrounded current interval, not the whole days rounded up;
    a backend with whole days only sends those."""

    review_input = _rwkv_review_input(card_id=1, note_id=10)
    items = rwkv_scheduler._rwkv_review_reschedule_items_from_input_predictions(
        [(1, review_input), (2, review_input)],
        [
            RwkvReviewPrediction(
                retrievability=0.8,
                current_interval=11,
                current_interval_unrounded=10.2,
                current_s90=12.5,
            ),
            RwkvReviewPrediction(
                retrievability=0.8, current_interval=11, current_s90=12.5
            ),
        ],
    )

    assert [item.interval_days for item in items] == [
        pytest.approx(10.2),
        pytest.approx(11.0),
    ]


def test_prepare_stats_retrievability_scores_waits_for_pending_warmup(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Backend:
        def cache_snapshot(self) -> object:
            return object()

        def restore_cache_snapshot(self, snapshot: object) -> None:
            pass

        def predict_reviews(
            self,
            candidates: list[RwkvReviewCandidate],
        ) -> list[RwkvReviewPrediction]:
            return [RwkvReviewPrediction(retrievability=0.64) for _ in candidates]

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            raise AssertionError("stats graph scores should use batch prediction")

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {"id": 1000, "rwkvReviewEnabled": True}

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            if "from revlog" in sql:
                assert "ease between 1 and 4" in sql
                assert "type = 4" in sql
                return []
            assert "from cards" in sql
            assert "id in (1)" in sql
            return [(1, 10, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, "")]

    class Collection:
        def __init__(self, rpc: _RwkvQueueScoreRpc) -> None:
            self._backend = rpc
            self.db = DB()
            self.decks = Decks()
            self.sched = Scheduler()

        def find_cards(self, search: str, order: bool = False) -> list[int]:
            assert search == "rated:7"
            assert order is False
            return [1]

    rpc = _RwkvQueueScoreRpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(rpc)))
    previous_backend = set_reviewer_backend(Backend())
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    rwkv_scheduler._reviewer_backend_warmup_pending_generations[key] = 0
    monkeypatch.setattr(rwkv_scheduler, "_RWKV_STATS_WARMUP_WAIT_TIMEOUT_SECS", 1.0)
    monkeypatch.setattr(rwkv_scheduler, "_RWKV_STATS_WARMUP_WAIT_INTERVAL_SECS", 0.001)

    def finish_warmup() -> None:
        time.sleep(0.01)
        rwkv_scheduler._reviewer_backend_warmup_pending_generations.pop(key, None)
        rwkv_scheduler._reviewer_backend_warmup_states[key] = None

    thread = threading.Thread(target=finish_warmup)
    thread.start()
    try:
        prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        thread.join()
        set_reviewer_backend(previous_backend)

    assert len(rpc.stats_calls) == 1
    scores = rpc.stats_calls[0]["scores"]
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in scores
    ] == [
        (1, pytest.approx(0.64)),
    ]


def test_prepare_stats_retrievability_scores_reports_pending_after_warmup_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rpc = _RwkvQueueScoreRpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(_backend=rpc)))
    previous_backend = set_reviewer_backend(object())
    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_stats",
        lambda reviewer: False,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_reviewer_backend_warmup_pending",
        lambda reviewer: True,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_wait_for_reviewer_backend_warmup",
        lambda reviewer, *, timeout_secs: False,
    )

    try:
        status = prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)

    assert status == rwkv_scheduler.RwkvStatsPreparationStatus.PENDING
    assert len(rpc.stats_calls) == 1
    assert rpc.stats_calls[0]["search"] == "rated:7"
    assert rpc.stats_calls[0]["scores"] == []


@pytest.mark.parametrize(
    ("outcome", "expected_status"),
    [
        ("ready", rwkv_scheduler.RwkvStatsPreparationStatus.READY),
        ("error", rwkv_scheduler.RwkvStatsPreparationStatus.FAILED),
        ("state_advance", rwkv_scheduler.RwkvStatsPreparationStatus.FAILED),
    ],
)
def test_prepare_stats_retrievability_scores_shares_in_flight_status(
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
    expected_status: rwkv_scheduler.RwkvStatsPreparationStatus,
) -> None:
    class Backend:
        def __init__(self) -> None:
            self.predict_calls = 0
            self.started = threading.Event()
            self.release = threading.Event()
            self.generation = 7

        def predict_reviews(
            self,
            candidates: list[RwkvReviewCandidate],
        ) -> list[RwkvReviewPrediction]:
            self.predict_calls += 1
            self.started.set()
            assert self.release.wait(timeout=2)
            if outcome == "error":
                raise RuntimeError("prediction failed")
            if outcome == "state_advance":
                self.generation += 1
            return [RwkvReviewPrediction(retrievability=0.64) for _ in candidates]

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            raise AssertionError("stats graph scores should use batch prediction")

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

        def state_generation(self) -> int:
            return self.generation

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {"id": 1000, "rwkvReviewEnabled": True}

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            assert "from cards" in sql
            assert "id in (1)" in sql
            data = json.dumps({"lrt": 4 * 86_400})
            return [(1, 10, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, data)]

    class Collection:
        def __init__(self, rpc: _RwkvQueueScoreRpc) -> None:
            self._backend = rpc
            self.db = DB()
            self.decks = Decks()
            self.sched = Scheduler()

        def find_cards(self, search: str, order: bool = False) -> list[int]:
            assert search == "rated:7"
            assert order is False
            return [1]

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(rpc)))
    # the memo key holds id()s of the backend and the collection: an earlier
    # parameter's freed objects can hand theirs on, and a kept memo would
    # then answer READY before the backend is asked at all
    rwkv_scheduler.forget_rwkv_stats_scores()
    previous_backend = set_reviewer_backend(backend)
    errors: list[BaseException] = []
    statuses: list[rwkv_scheduler.RwkvStatsPreparationStatus] = []
    waiter_started = threading.Event()
    original_begin = rwkv_scheduler._begin_rwkv_stats_prepare

    def begin(
        key: rwkv_scheduler.RwkvStatsPrepareKey,
    ) -> tuple[Future[rwkv_scheduler.RwkvStatsPreparationStatus], bool]:
        result = original_begin(key)
        if not result[1]:
            waiter_started.set()
        return result

    monkeypatch.setattr(rwkv_scheduler, "_begin_rwkv_stats_prepare", begin)

    def prepare() -> None:
        try:
            statuses.append(prepare_stats_retrievability_scores(reviewer, "rated:7"))
        except BaseException as exc:
            errors.append(exc)

    first = threading.Thread(target=prepare)
    second = threading.Thread(target=prepare)
    try:
        first.start()
        assert backend.started.wait(timeout=2)
        second.start()
        assert waiter_started.wait(timeout=2)
        backend.release.set()
        first.join(timeout=2)
        second.join(timeout=2)
    finally:
        backend.release.set()
        set_reviewer_backend(previous_backend)

    assert not first.is_alive()
    assert not second.is_alive()
    assert errors == []
    assert statuses == [expected_status, expected_status]
    assert backend.predict_calls == 1
    if outcome == "state_advance":
        assert rpc.stats_calls == []
    else:
        assert len(rpc.stats_calls) == 1
        scores = rpc.stats_calls[0]["scores"]
        assert [
            (getattr(score, "card_id"), getattr(score, "retrievability"))
            for score in scores
        ] == ([(1, pytest.approx(0.64))] if outcome == "ready" else [])


def test_concurrent_stats_search_retries_after_backend_contention(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Backend:
        def __init__(self) -> None:
            self.predict_calls = 0
            self.started = threading.Event()
            self.release = threading.Event()

        def predict_reviews(
            self,
            candidates: list[RwkvReviewCandidate],
        ) -> list[RwkvReviewPrediction]:
            self.predict_calls += 1
            if self.predict_calls == 1:
                self.started.set()
                assert self.release.wait(timeout=2)
            return [RwkvReviewPrediction(retrievability=0.64) for _ in candidates]

        def state_generation(self) -> int:
            return 7

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {"id": 1000, "rwkvReviewEnabled": True}

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            assert "from cards" in sql
            assert "id in (1)" in sql
            data = json.dumps({"lrt": 4 * 86_400})
            return [(1, 10, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, data)]

    class Collection:
        def __init__(self, rpc: _RwkvQueueScoreRpc) -> None:
            self._backend = rpc
            self.db = DB()
            self.decks = Decks()
            self.sched = Scheduler()

        def find_cards(self, search: str, order: bool = False) -> list[int]:
            assert search in {"deck:current", "(deck:current) (-is:suspended)"}
            assert order is False
            return [1]

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(rpc)))
    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_stats",
        lambda reviewer: True,
    )
    previous_backend = set_reviewer_backend(backend)
    first_statuses: list[rwkv_scheduler.RwkvStatsPreparationStatus] = []

    def prepare_first_search() -> None:
        first_statuses.append(
            prepare_stats_retrievability_scores(reviewer, "deck:current")
        )

    first = threading.Thread(target=prepare_first_search)
    try:
        first.start()
        assert backend.started.wait(timeout=2)

        scoring_contended_status = prepare_stats_retrievability_scores(
            reviewer,
            "(deck:current) (-is:suspended)",
        )
        backend.release.set()
        first.join(timeout=2)

        original_publish = rwkv_scheduler._set_rwkv_stats_graph_scores_if_current
        publish_attempts = 0

        def publish(*args: Any, **kwargs: Any) -> bool:
            nonlocal publish_attempts
            publish_attempts += 1
            if publish_attempts == 1:
                return False
            return original_publish(*args, **kwargs)

        monkeypatch.setattr(
            rwkv_scheduler,
            "_set_rwkv_stats_graph_scores_if_current",
            publish,
        )
        publish_contended_status = prepare_stats_retrievability_scores(
            reviewer,
            "(deck:current) (-is:suspended)",
        )
        retry_status = prepare_stats_retrievability_scores(
            reviewer,
            "(deck:current) (-is:suspended)",
        )
    finally:
        backend.release.set()
        first.join(timeout=2)
        set_reviewer_backend(previous_backend)

    assert not first.is_alive()
    assert first_statuses == [rwkv_scheduler.RwkvStatsPreparationStatus.READY]
    assert scoring_contended_status == rwkv_scheduler.RwkvStatsPreparationStatus.PENDING
    assert publish_contended_status == rwkv_scheduler.RwkvStatsPreparationStatus.PENDING
    assert retry_status == rwkv_scheduler.RwkvStatsPreparationStatus.READY
    assert backend.predict_calls == 3
    assert [call["search"] for call in rpc.stats_calls] == [
        "deck:current",
        "(deck:current) (-is:suspended)",
    ]


def test_prepare_reviewer_queue_order_batches_with_deck_option() -> None:
    class Backend:
        def __init__(self) -> None:
            self.batch_card_ids: list[list[int]] = []

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            raise AssertionError("single-card prediction should not be used")

        def predict_reviews(self, candidates) -> list[RwkvReviewPrediction]:
            self.batch_card_ids.append(
                [getattr(getattr(candidate, "card"), "id") for candidate in candidates]
            )
            return [
                RwkvReviewPrediction(retrievability=0.50) for candidate in candidates
            ]

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        batch_size=64,
        card_count=65,
        rwkv_config_in_other=True,
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert backend.batch_card_ids == [list(range(1, 65)), [65]]
    assert rpc.preset_id_calls == [list(range(1, 66))]
    scores = rpc.calls[0]["scores"]
    assert isinstance(scores, list)
    assert len(scores) == 65


def test_prepare_reviewer_queue_order_uses_per_card_scheduling_states() -> None:
    class Backend:
        def __init__(self) -> None:
            self.elapsed_by_card_id: dict[int, int | None] = {}

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            identity = rwkv_review_identity(reviewer, card)
            assert identity is not None
            review_input = rwkv_review_input(
                reviewer=reviewer,
                card=card,
                identity=identity,
                ease=None,
            )
            self.elapsed_by_card_id[card.id] = review_input.current_elapsed_days
            return RwkvReviewPrediction(retrievability=0.50)

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert backend.elapsed_by_card_id == {1: 4, 2: 1}


def test_prepare_reviewer_queue_order_uses_unknown_elapsed_without_history() -> None:
    class Backend:
        def __init__(self) -> None:
            self.inputs_by_card_id: dict[int, RwkvReviewInput] = {}

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            identity = rwkv_review_identity(reviewer, card)
            assert identity is not None
            self.inputs_by_card_id[card.id] = rwkv_review_input(
                reviewer=reviewer,
                card=card,
                identity=identity,
                ease=None,
            )
            return RwkvReviewPrediction(retrievability=0.50)

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    backend = Backend()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(
        rpc=rpc,
        review_order=7,
        latest_review_elapsed_days_by_card={},
    )
    previous_backend = set_reviewer_backend(backend)
    try:
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert {
        card_id: review_input.current_elapsed_days
        for card_id, review_input in backend.inputs_by_card_id.items()
    } == {1: None, 2: None}
    assert {
        card_id: review_input.current_state_kind
        for card_id, review_input in backend.inputs_by_card_id.items()
    } == {1: None, 2: None}


def test_prepare_reviewer_queue_order_supports_due_day_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _SharedReviewRuntime()
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=0)
    monkeypatch.setattr(
        rwkv_scheduler, "_warm_up_reviewer_backend", lambda reviewer: True
    )
    previous_backend = set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    try:
        prepare_reviewer_queue_order(reviewer)
    finally:
        set_reviewer_backend(previous_backend)

    assert rwkv_scheduler.reviewer_queue_order_enabled(reviewer)
    assert len(rpc.calls) == 1
    assert rpc.calls[0]["deck_id"] == 100
    assert [
        (getattr(score, "card_id"), getattr(score, "retrievability"))
        for score in cast(list[object], rpc.calls[0]["scores"])
    ] == [(1, pytest.approx(0.45)), (2, pytest.approx(0.45))]


def test_reviewer_rwkv_uses_resolved_fsrs_preset_for_card() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(resolved_preset_id="addon:test:medical")
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card)

    assert runtime.query_inputs[0].identity.preset_id == _expected_preset_hash(
        "addon:test:medical"
    )


def test_card_info_queries_rwkv_without_cached_reviewer_prediction() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(
        rpc=rpc, rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
    )
    card = _rwkv_card(
        card_id=1, note_id=10, duration_millis=1234, last_review_time=36 * 86_400
    )
    scheduler = reviewer.mw.col.sched
    original_get_scheduling_states = scheduler.get_scheduling_states
    scheduling_state_calls: list[int] = []

    def get_scheduling_states(card_id: int) -> SchedulingStates:
        scheduling_state_calls.append(card_id)
        return original_get_scheduling_states(card_id)

    scheduler.get_scheduling_states = get_scheduling_states

    assert rwkv_card_info_rows(
        reviewer=reviewer,
        card=card,
        fallback_source="FSRS",
    ) == [("RWKV computed R", "45%")]
    assert runtime.query_inputs[0].current_normal_state_kind == "review"
    assert runtime.query_inputs[0].current_elapsed_days == 7
    assert scheduling_state_calls == [1]
    assert rpc.card_info_calls == [
        {"card_id": 1, "retrievability": pytest.approx(0.45)}
    ]


def test_card_info_says_no_prediction_for_a_never_rated_review_card() -> None:
    """Pins spec/ui.md#ui.rwkv-no-prediction-never-rated: a review card with
    no answered review (Set Due Date on a new card) gets "No prediction" in
    card info, and RWKV is not queried for it."""

    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(
        rpc=rpc, rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
    )
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    assert rwkv_card_info_rows(
        reviewer=reviewer,
        card=card,
        fallback_source="FSRS",
    ) == [("RWKV computed R", "No prediction")]
    assert runtime.query_inputs == []
    assert rpc.card_info_calls == [{"card_id": 1, "retrievability": None}]


def test_card_info_does_not_reinstall_score_after_answer_race(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_reviewer(
        rpc=rpc, rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
    )
    card = _rwkv_card(
        card_id=1, note_id=10, duration_millis=1234, last_review_time=_RATED_AT
    )
    original = rwkv_scheduler._queried_card_info_diagnostics

    def query_then_answer(
        query_reviewer: object,
        query_card: object,
        *,
        fallback_source: str,
        _candidate: RwkvReviewCandidate | None = None,
    ) -> rwkv_scheduler.RwkvReviewerDiagnostics | None:
        diagnostics = original(
            query_reviewer,
            query_card,
            fallback_source=fallback_source,
            _candidate=_candidate,
        )
        record_reviewer_answer(reviewer, card, ease=3)
        return diagnostics

    monkeypatch.setattr(
        rwkv_scheduler,
        "_queried_card_info_diagnostics",
        query_then_answer,
    )

    rwkv_card_info_rows(
        reviewer=reviewer,
        card=card,
        fallback_source="FSRS",
    )

    assert rpc.card_info_calls == [
        {"card_id": 1, "retrievability": pytest.approx(0.45)},
        {"card_id": 1, "retrievability": None},
    ]
    assert 1 not in rpc.active_scores


def test_card_info_reports_rwkv_retrievability_after_review() -> None:
    expected_snapshot = RwkvBackendCacheSnapshot(
        card_states={},
        note_states={},
        deck_states={},
        preset_states={},
        global_state=None,
        runtime_state=b"runtime",
    )

    class Backend:
        def __init__(self) -> None:
            self.answers: list[RwkvReviewInput] = []
            self.queries: list[RwkvReviewInput] = []
            self.call_count = 0

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(
                retrievability=0.45,
                button_probabilities=(0.55, 0.10, 0.20, 0.15),
            )

        def cache_snapshot(self) -> RwkvBackendCacheSnapshot:
            return expected_snapshot

        def predict_retrievability_after_reviews(
            self,
            *,
            answers: Sequence[RwkvReviewInput],
            inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]],
            snapshot: RwkvBackendCacheSnapshot,
        ) -> list[list[tuple[int, float]]]:
            self.call_count += 1
            assert snapshot is expected_snapshot
            score_batches: list[list[tuple[int, float]]] = []
            for answer in answers:
                self.answers.append(answer)
                self.queries.extend(
                    review_input for _, review_input in inputs_by_card_id
                )
                assert answer.ease is not None
                score_batches.append(
                    [
                        (
                            card_id,
                            0.6
                            + answer.ease * 0.05
                            + (0.01 if review_input.current_elapsed_seconds else 0),
                        )
                        for card_id, review_input in inputs_by_card_id
                    ]
                )
            return score_batches

    backend = Backend()
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    rwkv_scheduler._reviewer_backend_warmup_states[
        (id(backend), id(reviewer.mw.col))
    ] = None
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card.time_taken = lambda capped=True: (_ for _ in ()).throw(
        AssertionError("Card Info after-review predictions should not read answer time")
    )

    assert rwkv_card_info_after_review_rows(reviewer, card) == [
        (
            "RWKV : R After Review",
            "Again:65% Hard:70% Good:75% Easy:80%",
        ),
        (
            "RWKV : R After 10min",
            "Again:66% Hard:71% Good:76% Easy:81%",
        ),
    ]
    assert backend.call_count == 1
    assert [answer.ease for answer in backend.answers] == [1, 2, 3, 4]
    assert all(query.is_query for query in backend.queries)
    assert all(query.ease is None for query in backend.queries)
    assert [
        (query.current_elapsed_days, query.current_elapsed_seconds)
        for query in backend.queries
    ] == [(0, 0), (0, 600)] * 4


def test_card_info_uses_resident_after_review_prediction_without_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    class Runtime(_SharedReviewRuntime):
        def __init__(self) -> None:
            super().__init__()
            self.future_answers: list[RwkvReviewInput] = []
            self.future_queries: list[RwkvReviewInput] = []

        def predict_retrievability_many_after_reviews_from_warm_up(
            self,
            *,
            answers: Sequence[RwkvReviewInput],
            query_inputs: Sequence[RwkvReviewInput],
        ) -> list[list[float]]:
            self.future_answers.extend(answers)
            self.future_queries.extend(query_inputs)
            return [
                [
                    0.6
                    + cast(int, answer.ease) * 0.05
                    + (0.01 if query.current_elapsed_seconds else 0)
                    for query in query_inputs
                ]
                for answer in answers
            ]

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    rwkv_scheduler._reviewer_backend_warmup_states[
        (id(backend), id(reviewer.mw.col))
    ] = None
    monkeypatch.setattr(
        backend,
        "cache_snapshot",
        lambda: pytest.fail("Card Info should not build a full RWKV snapshot"),
    )

    rows = dict(
        rwkv_card_info_after_review_rows(
            reviewer,
            _rwkv_card(card_id=1, note_id=10, duration_millis=1234),
        )
    )

    assert rows["RWKV : R After Review"] == ("Again:65% Hard:70% Good:75% Easy:80%")
    assert rows["RWKV : R After 10min"] == ("Again:66% Hard:71% Good:76% Easy:81%")
    assert [answer.ease for answer in runtime.future_answers] == [1, 2, 3, 4]
    assert [
        (query.current_elapsed_days, query.current_elapsed_seconds)
        for query in runtime.future_queries
    ] == [(0, 0), (0, 600)]


def test_future_prediction_snapshot_only_includes_referenced_states() -> None:
    first = _rwkv_review_input(card_id=1, note_id=10)
    second = replace(
        _rwkv_review_input(card_id=2, note_id=20),
        identity=RwkvReviewIdentity(
            card_id=2,
            note_id=20,
            deck_id=200,
            preset_id=2000,
        ),
    )
    snapshot = RwkvBackendCacheSnapshot(
        card_states={1: b"card-1", 2: b"card-2", 3: b"unused-card"},
        note_states={10: b"note-10", 20: b"note-20", 30: b"unused-note"},
        deck_states={100: b"deck-100", 200: b"deck-200", 300: b"unused-deck"},
        preset_states={
            1000: b"preset-1000",
            2000: b"preset-2000",
            3000: b"unused-preset",
        },
        global_state=b"global",
        runtime_state=b"runtime",
    )

    assert _workload_snapshot_for_review_inputs(snapshot, (first, second)) == (
        [(1, b"card-1"), (2, b"card-2")],
        [(10, b"note-10"), (20, b"note-20")],
        [(100, b"deck-100"), (200, b"deck-200")],
        [(1000, b"preset-1000"), (2000, b"preset-2000")],
        b"global",
        b"runtime",
    )


def test_bulk_card_load_qualifies_cards_data_column() -> None:
    queries: list[str] = []

    class DB:
        def all(self, sql: str) -> list[tuple[object, ...]]:
            queries.append(sql)
            return []

    reviewer = SimpleNamespace(
        mw=SimpleNamespace(col=SimpleNamespace(db=DB())),
    )

    assert (
        rwkv_scheduler._rwkv_card_rows_for_ids(
            reviewer,
            [1],
            reason="test",
        )
        == []
    )
    assert len(queries) == 1
    assert "cards.data" in queries[0]


def test_card_info_refreshes_after_global_rwkv_state_changes() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    rpc = _RwkvQueueScoreRpc()
    rpc.active_scores[1] = 0.67
    reviewer = _rwkv_reviewer(
        rpc=rpc, rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
    )
    card = _rwkv_card(
        card_id=1, note_id=10, duration_millis=1234, last_review_time=_RATED_AT
    )

    first_rows = rwkv_card_info_rows(
        reviewer=reviewer,
        card=card,
        fallback_source="FSRS",
    )

    backend.review_answered(
        reviewer=reviewer,
        card=_rwkv_card(
            card_id=2, note_id=20, duration_millis=1234, last_review_time=_RATED_AT
        ),
        ease=1,
    )
    second_rows = rwkv_card_info_rows(
        reviewer=reviewer,
        card=card,
        fallback_source="FSRS",
    )

    assert dict(first_rows)["RWKV computed R"] == "45%"
    assert dict(second_rows)["RWKV computed R"] == "55%"
    assert runtime.queries == [
        (1, None, None),
        (1, 1, ("deck", 100, 1)),
    ]
    assert rpc.active_score_calls == []
    assert rpc.card_info_calls == [
        {"card_id": 1, "retrievability": pytest.approx(0.45)},
        {"card_id": 1, "retrievability": pytest.approx(0.55)},
    ]


def test_card_info_uses_shared_card_row_context_for_rwkv_query() -> None:
    class Backend:
        def __init__(self) -> None:
            self.review_inputs: list[RwkvReviewInput] = []

        def predict_reviews(
            self,
            candidates: list[RwkvReviewCandidate],
        ) -> list[RwkvReviewPrediction]:
            candidate = candidates[0]
            identity = rwkv_review_identity(candidate.reviewer, candidate.card)
            assert identity is not None
            self.review_inputs.append(
                rwkv_review_input(
                    reviewer=candidate.reviewer,
                    card=candidate.card,
                    identity=identity,
                    ease=None,
                )
            )
            return [
                RwkvReviewPrediction(
                    retrievability=0.61,
                    interval_overrides=RwkvIntervalOverride(
                        again=1,
                        hard=2,
                        good=4,
                        easy=8,
                    ),
                )
            ]

    backend = Backend()
    set_reviewer_backend(backend)
    rpc = _RwkvQueueScoreRpc()
    reviewer = _rwkv_queue_reviewer(rpc=rpc, review_order=7)
    rwkv_scheduler._reviewer_backend_warmup_states[
        (id(backend), id(reviewer.mw.col))
    ] = None

    assert rwkv_card_info_rows(
        reviewer=reviewer,
        card=reviewer.cards[2],
        fallback_source="FSRS",
    ) == [("RWKV computed R", "61%")]
    assert backend.review_inputs[0].current_normal_state_kind == "review"
    assert backend.review_inputs[0].current_elapsed_days == 1
    assert backend.review_inputs[0].card_due == 45
    assert rpc.card_info_calls == [
        {"card_id": 2, "retrievability": pytest.approx(0.61)}
    ]


def test_card_info_restores_local_state_cache_before_query(
    monkeypatch,
    tmp_path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(
        profile_folder=tmp_path,
        rows=rows,
        deck_config_overrides={
            "rwkvReviewEnabled": False,
            "rwkvReviewInstantOrderEnabled": True,
        },
    )
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    restored_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored_runtime))

    assert rwkv_card_info_rows(
        reviewer=reviewer,
        card=_rwkv_card(
            card_id=1, note_id=10, duration_millis=1234, last_review_time=_RATED_AT
        ),
        fallback_source="FSRS",
    ) == [("RWKV computed R", "45%")]
    assert restored_runtime.restored_cache_states == [b"runtime-cache"]
    assert restored_runtime.reviewed == []


def test_card_info_skips_rwkv_query_until_background_warmup_finishes() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer(
        historical_review_rows=[],
        rwkv_review_enabled=False,
        rwkv_review_instant_order_enabled=True,
    )
    card = _rwkv_card(
        card_id=1, note_id=10, duration_millis=1234, last_review_time=_RATED_AT
    )

    assert rwkv_card_info_rows(
        reviewer=reviewer,
        card=card,
        fallback_source="FSRS",
    ) == [("RWKV computed R", "Calculating…")]
    assert runtime.queries == []


def test_card_info_configures_embedded_backend_for_rwkv_enabled_card(
    monkeypatch, tmp_path
) -> None:
    created: list[dict[str, object]] = []
    model_path = tmp_path / "rwkv.pth"
    model_path.write_bytes(b"model")

    class Backend:
        def __init__(self, **kwargs: object) -> None:
            created.append(kwargs)

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(
                retrievability=0.66,
                interval_overrides=RwkvIntervalOverride(
                    again=1,
                    hard=2,
                    good=4,
                    easy=8,
                ),
            )

        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            pass

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: model_path,
    )
    monkeypatch.setattr(
        "aqt.rwkv_srs_benchmark.EmbeddedRwkvReviewerBackend",
        Backend,
    )

    assert rwkv_card_info_rows(
        reviewer=_rwkv_reviewer(
            rwkv_review_enabled=False, rwkv_review_instant_order_enabled=True
        ),
        card=_rwkv_card(
            card_id=1, note_id=10, duration_millis=1234, last_review_time=_RATED_AT
        ),
        fallback_source="FSRS",
    ) == [("RWKV computed R", "66%")]
    assert created == [
        {
            "model_path": model_path,
            "device": "cpu",
            "dtype": "float",
        }
    ]


def _card_runs_rwkv(monkeypatch: pytest.MonkeyPatch) -> None:
    """The bare reviewers below have no presets: their card counts as an RWKV
    card with a ready state (an FSRS-7 card gets no prediction, spec
    ui.fsrs7-no-rwkv-values)."""
    for name in (
        "rwkv_review_active",
        "_reviewer_backend_ready_for_review",
        "_reviewer_backend_warmed_up",
    ):
        monkeypatch.setattr(rwkv_scheduler, name, lambda *args: True)


def test_reviewer_rwkv_prediction_is_a_query_until_review_recorded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _card_runs_rwkv(monkeypatch)
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    set_reviewer_backend(backend)
    reviewer = SimpleNamespace()
    card = SimpleNamespace(id=1)

    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card)
    update_reviewer_scheduling_states(SchedulingStates(), reviewer, card)

    assert current_reviewer_retrievability(reviewer, card) == pytest.approx(0.45)
    assert runtime.reviewed == []


def test_srs_benchmark_backend_builds_query_and_answer_rows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from aqt.rwkv_srs_benchmark import SrsBenchmarkRwkvReviewerBackend

    class Probability:
        def item(self) -> float:
            return 0.72

    class Process:
        def __init__(self) -> None:
            self.query_rows: list[dict[str, object]] = []
            self.answer_rows: list[dict[str, object]] = []

        def imm_predict(self, row: dict[str, object]) -> Probability:
            self.query_rows.append(row)
            return Probability()

        def process_row(self, row: dict[str, object]) -> None:
            self.answer_rows.append(row)

    process = Process()
    backend = SrsBenchmarkRwkvReviewerBackend(process=process)
    reviewer = _rwkv_reviewer()
    now = 42 * 86_400 + 100
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: now)
    card = _rwkv_card(
        card_id=1,
        note_id=10,
        duration_millis=1234,
        last_review_time=now - 7 * 86_400,
    )

    prediction = backend.predict_review(reviewer=reviewer, card=card)
    backend.review_answered(reviewer=reviewer, card=card, ease=3)

    assert prediction is not None
    assert prediction.retrievability == pytest.approx(0.72)
    assert process.query_rows == [
        {
            "card_id": 1,
            "note_id": 10,
            "deck_id": 100,
            "preset_id": 1000,
            "elapsed_days": 7,
            "elapsed_seconds": 604800,
            "day_offset": 42,
            "duration": 0.0,
            "state": 2,
            "rating": 1,
        }
    ]
    assert process.answer_rows[0]["duration"] == pytest.approx(1234.0)
    assert process.answer_rows[0]["rating"] == 3


def test_srs_benchmark_backend_warmup_processes_historical_rows() -> None:
    from aqt.rwkv_srs_benchmark import SrsBenchmarkRwkvReviewerBackend

    class Probability:
        def item(self) -> float:
            return 0.72

    class Process:
        def __init__(self) -> None:
            self.query_rows: list[dict[str, object]] = []
            self.answer_rows: list[dict[str, object]] = []

        def imm_predict(self, row: dict[str, object]) -> Probability:
            self.query_rows.append(row)
            return Probability()

        def process_row(self, row: dict[str, object]) -> object:
            self.answer_rows.append(row)
            return object()

    process = Process()
    backend = SrsBenchmarkRwkvReviewerBackend(process=process)
    recorded: list[tuple[int, float]] = []
    progress: list[RwkvWarmUpProgress] = []
    backend.warm_up(
        [
            RwkvReviewInput(
                identity=RwkvReviewIdentity(
                    card_id=1,
                    note_id=10,
                    deck_id=100,
                    preset_id=1000,
                ),
                is_query=False,
                ease=3,
                duration_millis=1234,
                card_type=2,
                card_queue=2,
                card_due=None,
                interval_days=4,
                ease_factor=2500,
                reps=None,
                lapses=None,
                day_offset=42,
                current_state_kind="normal",
                current_normal_state_kind="review",
                current_elapsed_days=7,
                current_elapsed_seconds=604800,
            )
        ],
        review_ids=[123],
        prediction_recorder=lambda review_id, retrievability: recorded.append(
            (review_id, retrievability)
        ),
        progress=progress.append,
    )

    assert recorded == [(123, pytest.approx(0.72))]
    assert progress == [
        RwkvWarmUpProgress(processed_reviews=0, total_reviews=1),
        RwkvWarmUpProgress(processed_reviews=1, total_reviews=1),
    ]
    assert process.query_rows == [
        {
            "card_id": 1,
            "note_id": 10,
            "deck_id": 100,
            "preset_id": 1000,
            "elapsed_days": 7,
            "elapsed_seconds": 604800,
            "day_offset": 42,
            "duration": 0.0,
            "state": 2,
            "rating": 1,
        }
    ]
    assert len(process.answer_rows) == 1
    assert process.answer_rows[0]["card_id"] == 1
    assert process.answer_rows[0]["rating"] == 3
    assert process.answer_rows[0]["duration"] == pytest.approx(1234.0)


def test_srs_benchmark_backend_updates_other_card_retrievability() -> None:
    from aqt.rwkv_srs_benchmark import SrsBenchmarkRwkvReviewerBackend

    class Probability:
        def __init__(self, value: float) -> None:
            self.value = value

        def item(self) -> float:
            return self.value

    class Process:
        def __init__(self) -> None:
            self.review_count = 0

        def imm_predict(self, row: dict[str, object]) -> Probability:
            return Probability(0.40 + 0.20 * self.review_count)

        def process_row(self, row: dict[str, object]) -> None:
            self.review_count += 1

    backend = SrsBenchmarkRwkvReviewerBackend(process=Process())
    reviewer = _rwkv_reviewer()
    card_a = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card_b = _rwkv_card(card_id=2, note_id=20, duration_millis=5678)

    before = backend.predict_review(reviewer=reviewer, card=card_b)
    backend.review_answered(reviewer=reviewer, card=card_a, ease=3)
    after = backend.predict_review(reviewer=reviewer, card=card_b)

    assert before is not None
    assert after is not None
    assert before.retrievability == pytest.approx(0.40)
    assert after.retrievability == pytest.approx(0.60)


def test_srs_benchmark_backend_predict_review_retrievability_skips_curve() -> None:
    from aqt.rwkv_srs_benchmark import SrsBenchmarkRwkvReviewerBackend

    class Probability:
        def __init__(self, value: float) -> None:
            self.value = value

        def item(self) -> float:
            return self.value

    class Process:
        def imm_predict(self, row: dict[str, object]) -> Probability:
            return Probability(0.75)

        def predict_func(self, curve: object, elapsed_seconds: int) -> Probability:
            raise AssertionError("RWKV-Curve should not be used for live grades")

    backend = SrsBenchmarkRwkvReviewerBackend(process=Process())
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    prediction = backend.predict_review_retrievability(reviewer=reviewer, card=card)

    assert prediction is not None
    assert prediction.retrievability == pytest.approx(0.75)
    assert prediction.current_interval is None
    assert prediction.current_s90 is None
    assert prediction.interval_overrides == RwkvIntervalOverride()
    assert prediction.s90_overrides == RwkvIntervalOverride()


def test_srs_benchmark_backend_uses_ahead_curve_for_interval_overrides() -> None:
    from aqt.rwkv_srs_benchmark import SrsBenchmarkRwkvReviewerBackend

    class Probability:
        def __init__(self, value: float) -> None:
            self.value = value

        def item(self) -> float:
            return self.value

    class Process:
        def imm_predict(self, row: dict[str, object]) -> Probability:
            return Probability(0.80)

        def process_row(self, row: dict[str, object]) -> object:
            return object()

        def predict_func(self, curve: object, elapsed_seconds: int) -> Probability:
            elapsed_days = elapsed_seconds // 86_400
            return Probability(1.0 - elapsed_days * 0.025)

    backend = SrsBenchmarkRwkvReviewerBackend(
        process=Process(),
        target_retention=0.90,
        max_interval_days=30,
    )
    reviewer = _rwkv_reviewer()
    card = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)

    before = backend.predict_review(reviewer=reviewer, card=card)
    backend.review_answered(reviewer=reviewer, card=card, ease=3)
    after = backend.predict_review(reviewer=reviewer, card=card)

    assert before is not None
    assert before.current_interval is None
    assert before.current_s90 is None
    assert before.interval_overrides == RwkvIntervalOverride()
    assert before.s90_overrides == RwkvIntervalOverride()
    assert after is not None
    assert after.retrievability == pytest.approx(0.80)
    assert after.current_interval == 4
    assert after.current_s90 == 4
    assert after.interval_overrides == RwkvIntervalOverride(
        again=4,
        hard=4,
        good=4,
        easy=4,
    )
    assert after.s90_overrides == RwkvIntervalOverride(
        again=4,
        hard=4,
        good=4,
        easy=4,
    )


def test_srs_benchmark_backend_batches_predictions() -> None:
    from aqt.rwkv_srs_benchmark import SrsBenchmarkRwkvReviewerBackend

    class Probability:
        def __init__(self, value: float) -> None:
            self.value = value

        def item(self) -> float:
            return self.value

    class Process:
        def __init__(self) -> None:
            self.rows: list[list[dict[str, object]]] = []

        def imm_predict(self, row: dict[str, object]) -> Probability:
            raise AssertionError("single-card prediction should not be used")

        def imm_predict_many(self, rows: list[dict[str, object]]) -> list[Probability]:
            self.rows.append(rows)
            return [Probability(0.10 * int(row["card_id"])) for row in rows]

        def process_row(self, row: dict[str, object]) -> object:
            return object()

        def predict_func(self, curve: object, elapsed_seconds: int) -> Probability:
            return Probability(0.80)

    process = Process()
    backend = SrsBenchmarkRwkvReviewerBackend(process=process)
    reviewer = _rwkv_reviewer()
    card_a = _rwkv_card(card_id=1, note_id=10, duration_millis=1234)
    card_b = _rwkv_card(card_id=2, note_id=20, duration_millis=2345)

    predictions = backend.predict_reviews(
        [
            SimpleNamespace(reviewer=reviewer, card=card_a),
            SimpleNamespace(reviewer=reviewer, card=card_b),
        ]
    )

    assert [prediction.retrievability for prediction in predictions if prediction] == [
        pytest.approx(0.10),
        pytest.approx(0.20),
    ]
    assert [[row["card_id"] for row in rows] for rows in process.rows] == [[1, 2]]


def test_embedded_rust_runtime_batches_bridge_predictions() -> None:
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    class Process:
        def __init__(self) -> None:
            self.requests: list[list[tuple[object, ...]]] = []

        def predict_many(
            self,
            requests: list[tuple[object, ...]],
        ) -> list[
            tuple[
                float,
                float | None,
                int | None,
                int | None,
                tuple[int | None, ...],
                tuple[int | None, ...],
                tuple[float, float, float, float],
                float | None,
            ]
        ]:
            self.requests.append(requests)
            return [
                (
                    0.25,
                    0.65,
                    9,
                    19,
                    (1, 3, 7, 14),
                    (2, 4, 17, 28),
                    (0.75, 0.05, 0.15, 0.05),
                    8.4,
                ),
                (
                    0.75,
                    None,
                    None,
                    None,
                    (None, None, None, None),
                    (None, None, None, None),
                    (0.25, 0.10, 0.50, 0.15),
                    None,
                ),
            ]

    process = Process()
    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = process
    requests = [
        RwkvReviewPredictionRequest(
            review_input=_rwkv_review_input(card_id=1, note_id=10),
            card_state=b"card-1",
            note_state=b"note-10",
            deck_state=b"deck-100",
            preset_state=b"preset-1000",
            global_state=b"global",
        ),
        RwkvReviewPredictionRequest(
            review_input=_rwkv_review_input(card_id=2, note_id=20),
            card_state=b"card-2",
            note_state=b"note-20",
            deck_state=b"deck-100",
            preset_state=b"preset-1000",
            global_state=b"global",
        ),
    ]

    predictions = runtime.predict_many(requests)

    assert [prediction.retrievability for prediction in predictions if prediction] == [
        pytest.approx(0.25),
        pytest.approx(0.75),
    ]
    first, second = predictions
    assert first is not None
    assert first.curve_retrievability == pytest.approx(0.65)
    assert first.current_interval == 9
    assert first.current_interval_unrounded == pytest.approx(8.4)
    assert first.current_s90 == 19
    assert first.interval_overrides == RwkvIntervalOverride(
        again=1,
        hard=3,
        good=7,
        easy=14,
    )
    assert first.s90_overrides == RwkvIntervalOverride(
        again=2,
        hard=4,
        good=17,
        easy=28,
    )
    assert first.button_probabilities == pytest.approx((0.75, 0.05, 0.15, 0.05))
    assert second is not None
    assert second.curve_retrievability is None
    assert second.current_interval is None
    assert second.current_interval_unrounded is None
    assert second.current_s90 is None
    assert second.interval_overrides == RwkvIntervalOverride()
    assert second.s90_overrides == RwkvIntervalOverride()
    assert second.button_probabilities == pytest.approx((0.25, 0.10, 0.50, 0.15))
    assert process.requests == [
        [
            (
                1,
                10,
                100,
                1000,
                True,
                None,
                None,
                2,
                42,
                7,
                604800,
                None,
                None,
                None,
                None,
                True,
                b"card-1",
                b"note-10",
                b"deck-100",
                b"preset-1000",
                b"global",
            ),
            (
                2,
                20,
                100,
                1000,
                True,
                None,
                None,
                2,
                42,
                7,
                604800,
                None,
                None,
                None,
                None,
                True,
                b"card-2",
                b"note-20",
                b"deck-100",
                b"preset-1000",
                b"global",
            ),
        ]
    ]


def test_embedded_rust_runtime_batches_retrievability_bridge_predictions() -> None:
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    class Process:
        def __init__(self) -> None:
            self.requests: list[list[tuple[object, ...]]] = []

        def predict_retrievability_many(
            self,
            requests: list[tuple[object, ...]],
        ) -> list[float]:
            self.requests.append(requests)
            return [0.25, 0.75]

    process = Process()
    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = process
    requests = [
        RwkvReviewPredictionRequest(
            review_input=_rwkv_review_input(card_id=1, note_id=10),
            card_state=b"card-1",
            note_state=b"note-10",
            deck_state=b"deck-100",
            preset_state=b"preset-1000",
            global_state=b"global",
        ),
        RwkvReviewPredictionRequest(
            review_input=_rwkv_review_input(card_id=2, note_id=20),
            card_state=b"card-2",
            note_state=b"note-20",
            deck_state=b"deck-100",
            preset_state=b"preset-1000",
            global_state=b"global",
        ),
    ]

    retrievabilities = runtime.predict_retrievability_many(requests)

    assert retrievabilities == [pytest.approx(0.25), pytest.approx(0.75)]
    assert process.requests == [
        [
            (
                1,
                10,
                100,
                1000,
                True,
                None,
                None,
                2,
                42,
                7,
                604800,
                None,
                None,
                None,
                None,
                True,
                b"card-1",
                b"note-10",
                b"deck-100",
                b"preset-1000",
                b"global",
            ),
            (
                2,
                20,
                100,
                1000,
                True,
                None,
                None,
                2,
                42,
                7,
                604800,
                None,
                None,
                None,
                None,
                True,
                b"card-2",
                b"note-20",
                b"deck-100",
                b"preset-1000",
                b"global",
            ),
        ]
    ]


def test_embedded_rust_runtime_prefers_tuple_retrievability_bridge() -> None:
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    class Process:
        def __init__(self) -> None:
            self.requests: list[list[tuple[object, ...]]] = []

        def predict_retrievability_many_packed(
            self,
            requests: bytes,
            state_columns: tuple[
                list[bytes | None],
                list[bytes | None],
                list[bytes | None],
                list[bytes | None],
                list[bytes | None],
            ],
        ) -> list[float]:
            raise AssertionError("packed path should not be used")

        def predict_retrievability_many(
            self,
            requests: list[tuple[object, ...]],
        ) -> list[float]:
            self.requests.append(requests)
            return [0.25, 0.75]

    process = Process()
    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = process
    requests = [
        RwkvReviewPredictionRequest(
            review_input=_rwkv_review_input(card_id=1, note_id=10),
            card_state=b"card-1",
            note_state=b"note-10",
            deck_state=b"deck-100",
            preset_state=b"preset-1000",
            global_state=b"global",
        ),
        RwkvReviewPredictionRequest(
            review_input=_rwkv_review_input(card_id=2, note_id=20),
            card_state=b"card-2",
            note_state=b"note-20",
            deck_state=b"deck-100",
            preset_state=b"preset-1000",
            global_state=b"global",
        ),
    ]

    retrievabilities = runtime.predict_retrievability_many(requests)

    assert retrievabilities == [pytest.approx(0.25), pytest.approx(0.75)]
    assert len(process.requests) == 1
    assert [request[0] for request in process.requests[0]] == [1, 2]


def _warm_up_review_input(*, card_id: int, note_id: int, ease: int) -> RwkvReviewInput:
    return replace(
        _rwkv_review_input(card_id=card_id, note_id=note_id),
        is_query=False,
        ease=ease,
        duration_millis=1234,
    )


def test_embedded_rust_runtime_prefers_packed_warm_up_reviews() -> None:
    import struct

    from aqt.rwkv_srs_benchmark import (
        _PACKED_PREDICTION_REQUEST_HEADER,
        _PACKED_PREDICTION_REQUEST_ROW,
        _PACKED_WARM_UP_REVIEW_MAGIC,
        _RustRwkvRuntime,
    )

    class Process:
        def __init__(self) -> None:
            self.payloads: list[bytes] = []
            self.record_flags: list[bool] = []

        def warm_up_reviews_packed(
            self,
            reviews: bytes,
            record_predictions: bool,
        ) -> list[tuple[int, float]]:
            self.payloads.append(reviews)
            self.record_flags.append(record_predictions)
            return [(0, 0.31 if len(self.payloads) == 1 else 0.42)]

        def warm_up_reviews(self, *args: object) -> list[tuple[int, float]]:
            raise AssertionError("packed warm-up path should be used")

        def warm_up_snapshot(
            self,
        ) -> tuple[object, object, object, object, bytes | None, bytes]:
            return (
                [(1, b"card-1"), (2, b"card-2")],
                [(10, b"note-10")],
                [(100, b"deck-100")],
                [(1000, b"preset-1000")],
                b"global",
                b"runtime",
            )

    process = Process()
    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = process
    recorded: list[tuple[int, float]] = []
    checkpoint_snapshots: list[tuple[int, RwkvBackendCacheSnapshot]] = []

    snapshot = runtime.warm_up_reviews(
        [
            _warm_up_review_input(card_id=1, note_id=10, ease=2),
            _warm_up_review_input(card_id=2, note_id=20, ease=3),
        ],
        review_ids=[101, 102],
        prediction_recorder=lambda review_id, retrievability: recorded.append(
            (review_id, retrievability)
        ),
        snapshot_after_reviews=[1],
        snapshot_recorder=lambda review_count, state: checkpoint_snapshots.append(
            (review_count, state)
        ),
    )

    # Small histories chunk at the progress interval, so each review arrives
    # in its own packed call.
    assert process.record_flags == [True, True]
    assert recorded == [(101, pytest.approx(0.31)), (102, pytest.approx(0.42))]
    assert snapshot.card_states == {1: b"card-1", 2: b"card-2"}
    assert snapshot.runtime_state == b"runtime"
    assert checkpoint_snapshots == [(1, snapshot)]

    # note/deck/preset/ease/duration/card_type/day_offset/elapsed presence
    # bits 0-8 set, target retention bits 9-12 clear.
    presence = 0b1_1111_1111
    header = _PACKED_PREDICTION_REQUEST_HEADER.pack(_PACKED_WARM_UP_REVIEW_MAGIC, 1)
    assert process.payloads == [
        header
        + _PACKED_PREDICTION_REQUEST_ROW.pack(
            presence,
            1,
            10,
            100,
            1000,
            0,
            2,
            1234,
            2,
            42,
            7,
            604800,
            0.0,
            0.0,
            0.0,
            0.0,
            1,
        ),
        header
        + _PACKED_PREDICTION_REQUEST_ROW.pack(
            presence,
            2,
            20,
            100,
            1000,
            0,
            3,
            1234,
            2,
            42,
            7,
            604800,
            0.0,
            0.0,
            0.0,
            0.0,
            1,
        ),
    ]
    header_size = struct.calcsize("<8sI")
    assert len(process.payloads[0]) == header_size + _PACKED_PREDICTION_REQUEST_ROW.size


def test_embedded_rust_runtime_packs_memorised_day_queries() -> None:
    import struct

    from aqt.rwkv_srs_benchmark import (
        _PACKED_PREDICTION_REQUEST_HEADER,
        _PACKED_PREDICTION_REQUEST_ROW,
        _PACKED_WARM_UP_REVIEW_MAGIC,
        _RustRwkvRuntime,
    )

    class Process:
        def __init__(self) -> None:
            self.payloads: list[bytes] = []

        def predict_retrievability_many_from_warm_up_packed(
            self,
            inputs: bytes,
        ) -> bytes:
            self.payloads.append(inputs)
            return struct.pack("<2f", 0.25, 0.75)

        def predict_retrievability_many_from_warm_up(
            self,
            _inputs: object,
        ) -> list[float]:
            raise AssertionError("tuple resident path should not be used")

    process = Process()
    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = process
    reviews = [
        replace(
            _warm_up_review_input(card_id=1, note_id=10, ease=2),
            day_offset=40,
        ),
        replace(
            _warm_up_review_input(card_id=2, note_id=20, ease=3),
            day_offset=41,
        ),
    ]

    raw = runtime.predict_memorised_retrievability_from_warm_up(reviews, day=42)

    assert struct.unpack("<2f", raw) == pytest.approx((0.25, 0.75))
    # Query rows keep identity and state-shaping fields, while answer-only
    # ease/duration are absent. Bits: note/deck/preset/card_type/day/elapsed.
    presence = 0b1_1110_0111
    header = _PACKED_PREDICTION_REQUEST_HEADER.pack(
        _PACKED_WARM_UP_REVIEW_MAGIC,
        2,
    )
    assert process.payloads == [
        header
        + _PACKED_PREDICTION_REQUEST_ROW.pack(
            presence,
            1,
            10,
            100,
            1000,
            1,
            0,
            0,
            2,
            42,
            2,
            172_800,
            0.0,
            0.0,
            0.0,
            0.0,
            1,
        )
        + _PACKED_PREDICTION_REQUEST_ROW.pack(
            presence,
            2,
            20,
            100,
            1000,
            1,
            0,
            0,
            2,
            42,
            1,
            86_400,
            0.0,
            0.0,
            0.0,
            0.0,
            1,
        )
    ]


def test_embedded_rust_runtime_warm_up_falls_back_to_tuple_rows() -> None:
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    class Process:
        def __init__(self) -> None:
            self.calls: list[tuple[list[tuple[object, ...]], bool]] = []

        def warm_up_reviews(
            self,
            rows: list[tuple[object, ...]],
            record_predictions: bool,
        ) -> list[tuple[int, float]]:
            self.calls.append((list(rows), record_predictions))
            return []

        def warm_up_snapshot(
            self,
        ) -> tuple[object, object, object, object, bytes | None, bytes]:
            return ([], [], [], [], None, b"runtime")

    process = Process()
    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = process

    runtime.warm_up_reviews(
        [
            _warm_up_review_input(card_id=1, note_id=10, ease=2),
            _warm_up_review_input(card_id=2, note_id=20, ease=3),
        ]
    )

    # State-only replay keeps a small history together so the native
    # wavefront can schedule all available review chunks.
    assert len(process.calls) == 1
    assert all(record_predictions is False for _, record_predictions in process.calls)
    rows = [row for chunk_rows, _ in process.calls for row in chunk_rows]
    assert [row[0] for row in rows] == [1, 2]
    assert [row[5] for row in rows] == [2, 3]


def test_embedded_rust_runtime_serializes_retrievability_bridge_calls() -> None:
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    class Process:
        def __init__(self) -> None:
            self.active = False
            self.entered = threading.Event()
            self.release = threading.Event()
            self.calls: list[list[int]] = []
            self.overlapped = False

        def predict_retrievability_many(
            self,
            requests: list[tuple[object, ...]],
        ) -> list[float]:
            if self.active:
                self.overlapped = True
                raise RuntimeError("Already borrowed")

            self.active = True
            self.calls.append([int(request[0]) for request in requests])
            try:
                if len(self.calls) == 1:
                    self.entered.set()
                    assert self.release.wait(2)
                return [0.25 for _ in requests]
            finally:
                self.active = False

    def request(card_id: int) -> RwkvReviewPredictionRequest:
        return RwkvReviewPredictionRequest(
            review_input=_rwkv_review_input(card_id=card_id, note_id=card_id * 10),
        )

    process = Process()
    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = process
    errors: list[Exception] = []
    outputs: list[list[float]] = []

    def predict(card_id: int) -> None:
        try:
            outputs.append(
                list(runtime.predict_retrievability_many([request(card_id)]))
            )
        except Exception as exc:
            errors.append(exc)

    first = threading.Thread(target=lambda: predict(1))
    first.start()
    assert process.entered.wait(2)

    second = threading.Thread(target=lambda: predict(2))
    second.start()
    time.sleep(0.05)
    assert second.is_alive()

    process.release.set()
    first.join(2)
    second.join(2)

    assert not first.is_alive()
    assert not second.is_alive()
    assert errors == []
    assert outputs == [[pytest.approx(0.25)], [pytest.approx(0.25)]]
    assert process.calls == [[1], [2]]
    assert not process.overlapped


def test_configure_reviewer_backend_uses_srs_benchmark_override(monkeypatch) -> None:
    created: list[dict[str, object]] = []

    class Backend:
        def __init__(self, **kwargs: object) -> None:
            created.append(kwargs)

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(retrievability=0.61)

        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            pass

    monkeypatch.setenv("ANKI_RWKV_BENCHMARK_PATH", "/tmp/srs-benchmark")
    monkeypatch.setenv("ANKI_RWKV_MODEL_PATH", "/tmp/rwkv.pth")
    monkeypatch.setenv("ANKI_RWKV_DEVICE", "cpu")
    monkeypatch.setenv("ANKI_RWKV_DTYPE", "float")
    monkeypatch.setattr(
        "aqt.rwkv_srs_benchmark.SrsBenchmarkRwkvReviewerBackend",
        Backend,
    )

    assert configure_reviewer_backend_from_environment() is True
    assert created == [
        {
            "benchmark_path": "/tmp/srs-benchmark",
            "model_path": "/tmp/rwkv.pth",
            "device": "cpu",
            "dtype": "float",
        }
    ]
    reviewer = SimpleNamespace()
    card = SimpleNamespace(id=1)
    _card_runs_rwkv(monkeypatch)
    update_reviewer_scheduling_states(
        SchedulingStates(),
        reviewer,
        card,
    )
    assert current_reviewer_retrievability(reviewer, card) == pytest.approx(0.61)


def test_configure_reviewer_backend_uses_embedded_default(
    monkeypatch, tmp_path
) -> None:
    created: list[dict[str, object]] = []
    model_path = tmp_path / "rwkv.pth"
    model_path.write_bytes(b"model")

    class Backend:
        def __init__(self, **kwargs: object) -> None:
            created.append(kwargs)

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(retrievability=0.73)

        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            pass

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
    monkeypatch.setenv("ANKI_RWKV_DEVICE", "cpu")
    monkeypatch.setenv("ANKI_RWKV_DTYPE", "float")
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: model_path,
    )
    monkeypatch.setattr(
        "aqt.rwkv_srs_benchmark.EmbeddedRwkvReviewerBackend",
        Backend,
    )

    assert configure_reviewer_backend_from_environment() is True
    assert created == [
        {
            "model_path": model_path,
            "device": "cpu",
            "dtype": "float",
        }
    ]


def test_configure_reviewer_backend_treats_missing_torch_as_unavailable(
    monkeypatch, tmp_path, caplog
) -> None:
    model_path = tmp_path / "rwkv.pth"
    model_path.write_bytes(b"model")

    class Backend:
        def __init__(self, **kwargs: object) -> None:
            raise ModuleNotFoundError("No module named 'torch'", name="torch")

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.delenv("ANKI_RWKV_MODEL_PATH", raising=False)
    monkeypatch.setattr(
        "aqt.rwkv_scheduler.embedded_rwkv_model_path",
        lambda: model_path,
    )
    monkeypatch.setattr(
        "aqt.rwkv_srs_benchmark.EmbeddedRwkvReviewerBackend",
        Backend,
    )

    with caplog.at_level("ERROR", logger="aqt.rwkv_scheduler"):
        assert configure_reviewer_backend_from_environment() is False

    assert "failed to configure RWKV scheduler backend" not in caplog.text


def test_configure_reviewer_backend_uses_model_env_with_embedded_runner(
    monkeypatch,
) -> None:
    created: list[dict[str, object]] = []

    class Backend:
        def __init__(self, **kwargs: object) -> None:
            created.append(kwargs)

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            return RwkvReviewPrediction(retrievability=0.73)

        def review_answered(
            self,
            *,
            reviewer: object,
            card: object,
            ease: int,
        ) -> None:
            pass

    monkeypatch.delenv("ANKI_RWKV_BENCHMARK_PATH", raising=False)
    monkeypatch.setenv("ANKI_RWKV_MODEL_PATH", "/tmp/custom-rwkv.pth")
    monkeypatch.setenv("ANKI_RWKV_DEVICE", "mps")
    monkeypatch.setenv("ANKI_RWKV_DTYPE", "bfloat16")
    monkeypatch.setattr(
        "aqt.rwkv_srs_benchmark.EmbeddedRwkvReviewerBackend",
        Backend,
    )

    assert configure_reviewer_backend_from_environment() is True
    assert created == [
        {
            "model_path": Path("/tmp/custom-rwkv.pth"),
            "device": "mps",
            "dtype": "bfloat16",
        }
    ]


class _SharedReviewRuntime:
    def __init__(self) -> None:
        self.reviewed: list[tuple[int, int]] = []
        self.queries: list[tuple[int, object | None, object | None]] = []
        self.query_inputs: list[RwkvReviewInput] = []
        self.answered_inputs: list[RwkvReviewInput] = []
        self.runtime_review_count = 0

    def review(
        self,
        *,
        review_input: RwkvReviewInput,
        card_state: object | None,
        note_state: object | None,
        deck_state: object | None,
        preset_state: object | None,
        global_state: object | None,
    ) -> RwkvReviewTransition:
        identity = review_input.identity
        review_count = global_state if isinstance(global_state, int) else 0
        ease = review_input.ease
        if ease is None:
            self.query_inputs.append(review_input)
            self.queries.append((identity.card_id, global_state, deck_state))
            return RwkvReviewTransition(
                prediction=RwkvReviewPrediction(
                    retrievability=0.45 + review_count * 0.10,
                    interval_overrides=RwkvIntervalOverride(
                        again=2 + review_count,
                        hard=3 + review_count,
                        good=5 + review_count,
                        easy=8 + review_count,
                    ),
                    s90_overrides=RwkvIntervalOverride(
                        again=3 + review_count,
                        hard=4 + review_count,
                        good=6 + review_count,
                        easy=9 + review_count,
                    ),
                ),
            )

        self.answered_inputs.append(review_input)
        self.reviewed.append((identity.card_id, ease))
        self.runtime_review_count += 1
        return RwkvReviewTransition(
            card_state=("card", identity.card_id, ease),
            note_state=("note", identity.note_id, ease),
            deck_state=("deck", identity.deck_id, review_count + 1),
            preset_state=("preset", identity.preset_id, review_count + 1),
            global_state=review_count + 1,
        )

    def snapshot(self, review_input: RwkvReviewInput) -> object:
        return self.runtime_review_count

    def restore(self, state: object | None) -> None:
        self.runtime_review_count = state if isinstance(state, int) else 0


class _CacheRuntime:
    def __init__(self) -> None:
        self.reviewed: list[tuple[int, int]] = []
        self.answered_inputs: list[RwkvReviewInput] = []
        self.restored_cache_states: list[bytes] = []

    def review(
        self,
        *,
        review_input: RwkvReviewInput,
        card_state: object | None,
        note_state: object | None,
        deck_state: object | None,
        preset_state: object | None,
        global_state: object | None,
    ) -> RwkvReviewTransition:
        del card_state, note_state, deck_state, preset_state, global_state
        identity = review_input.identity
        ease = review_input.ease
        if ease is None:
            return RwkvReviewTransition(
                prediction=RwkvReviewPrediction(retrievability=0.45)
            )

        self.reviewed.append((identity.card_id, ease))
        self.answered_inputs.append(review_input)
        return RwkvReviewTransition(
            card_state=f"card-{identity.card_id}-{ease}".encode(),
            note_state=f"note-{identity.note_id}-{ease}".encode(),
            deck_state=f"deck-{identity.deck_id}-{ease}".encode(),
            preset_state=f"preset-{identity.preset_id}-{ease}".encode(),
            global_state=f"global-{len(self.reviewed)}".encode(),
        )

    def cache_state(self) -> bytes:
        return b"runtime-cache"

    def restore_cache_state(self, state: bytes) -> None:
        self.restored_cache_states.append(state)


class _ResidentCacheRuntime:
    resident_warm_up_state = True

    def __init__(self) -> None:
        self.card_states: dict[int, bytes] = {}
        self.note_states: dict[int, bytes] = {}
        self.deck_states: dict[int, bytes] = {}
        self.preset_states: dict[int, bytes] = {}
        self.global_state: bytes | None = None
        self.return_snapshot_flags: list[bool] = []
        self.reset_count = 0

    def review(
        self,
        *,
        review_input: RwkvReviewInput,
        card_state: object | None,
        note_state: object | None,
        deck_state: object | None,
        preset_state: object | None,
        global_state: object | None,
    ) -> RwkvReviewTransition:
        del card_state, note_state, deck_state, preset_state, global_state
        identity = review_input.identity
        ease = review_input.ease
        if ease is None:
            return RwkvReviewTransition(
                prediction=RwkvReviewPrediction(retrievability=0.45)
            )

        card = f"card-{identity.card_id}-{ease}".encode()
        note = f"note-{identity.note_id}-{ease}".encode()
        deck = f"deck-{identity.deck_id}-{ease}".encode()
        preset = f"preset-{identity.preset_id}-{ease}".encode()
        global_value = f"global-{len(self.card_states) + 1}".encode()
        self.card_states[identity.card_id] = card
        if identity.note_id is not None:
            self.note_states[identity.note_id] = note
        if identity.deck_id is not None:
            self.deck_states[identity.deck_id] = deck
        if identity.preset_id is not None:
            self.preset_states[identity.preset_id] = preset
        self.global_state = global_value
        return RwkvReviewTransition(
            card_state=card,
            note_state=note,
            deck_state=deck,
            preset_state=preset,
            global_state=global_value,
        )

    def warm_up_reviews(
        self,
        reviews: Sequence[RwkvReviewInput],
        *,
        review_ids: Sequence[int] | None = None,
        prediction_recorder: object | None = None,
        progress: object | None = None,
        snapshot_after_reviews: Sequence[int] = (),
        snapshot_recorder: object | None = None,
        return_snapshot: bool = True,
    ) -> RwkvBackendCacheSnapshot | None:
        del review_ids, prediction_recorder, progress
        endpoints = set(snapshot_after_reviews)
        for processed, review_input in enumerate(reviews, start=1):
            state = self.warm_up_state(review_input)
            self.review(
                review_input=review_input,
                card_state=state.card_state,
                note_state=state.note_state,
                deck_state=state.deck_state,
                preset_state=state.preset_state,
                global_state=state.global_state,
            )
            if processed in endpoints and callable(snapshot_recorder):
                snapshot_recorder(processed, self.warm_up_snapshot())
        self.return_snapshot_flags.append(return_snapshot)
        return self.warm_up_snapshot() if return_snapshot else None

    def warm_up_state(
        self,
        review_input: RwkvReviewInput,
    ) -> RwkvReviewerStateSnapshot:
        identity = review_input.identity
        return RwkvReviewerStateSnapshot(
            card_state=self.card_states.get(identity.card_id),
            note_state=(
                self.note_states.get(identity.note_id)
                if identity.note_id is not None
                else None
            ),
            deck_state=(
                self.deck_states.get(identity.deck_id)
                if identity.deck_id is not None
                else None
            ),
            preset_state=(
                self.preset_states.get(identity.preset_id)
                if identity.preset_id is not None
                else None
            ),
            global_state=self.global_state,
        )

    def warm_up_snapshot(self) -> RwkvBackendCacheSnapshot:
        return RwkvBackendCacheSnapshot(
            card_states=dict(self.card_states),
            note_states=dict(self.note_states),
            deck_states=dict(self.deck_states),
            preset_states=dict(self.preset_states),
            global_state=self.global_state,
            runtime_state=b"runtime",
        )

    def restore_warm_up_snapshot(self, snapshot: RwkvBackendCacheSnapshot) -> None:
        self.card_states = dict(snapshot.card_states)
        self.note_states = dict(snapshot.note_states)
        self.deck_states = dict(snapshot.deck_states)
        self.preset_states = dict(snapshot.preset_states)
        self.global_state = snapshot.global_state

    def restore_warm_up_state(
        self,
        identity: RwkvReviewIdentity,
        snapshot: RwkvReviewerStateSnapshot,
    ) -> None:
        _set_or_remove_test_state(
            self.card_states,
            identity.card_id,
            snapshot.card_state,
        )
        _set_or_remove_test_state(
            self.note_states, identity.note_id, snapshot.note_state
        )
        _set_or_remove_test_state(
            self.deck_states, identity.deck_id, snapshot.deck_state
        )
        _set_or_remove_test_state(
            self.preset_states,
            identity.preset_id,
            snapshot.preset_state,
        )
        self.global_state = cast(bytes | None, snapshot.global_state)

    def reset_warm_up_state(self) -> None:
        self.reset_count += 1
        self.card_states.clear()
        self.note_states.clear()
        self.deck_states.clear()
        self.preset_states.clear()
        self.global_state = None

    def cache_state(self) -> bytes:
        return b"runtime"

    def restore_cache_state(self, state: bytes) -> None:
        assert state == b"runtime"


def _set_or_remove_test_state(
    states: dict[int, bytes],
    identity: int | None,
    state: object | None,
) -> None:
    if identity is None:
        return
    if isinstance(state, bytes):
        states[identity] = state
    else:
        states.pop(identity, None)


class _UndoCounter:
    def __init__(self, reviewer: SimpleNamespace) -> None:
        self.value = 0
        reviewer.mw.col.undo_status = self.undo_status

    def set(self, value: int) -> None:
        self.value = value

    def undo_status(self) -> SimpleNamespace:
        return SimpleNamespace(last_step=self.value)


def _undo_result(*, counter: int, next_counter: int) -> SimpleNamespace:
    return SimpleNamespace(
        counter=counter,
        new_status=SimpleNamespace(last_step=next_counter),
    )


class _RwkvQueueScoreRpc:
    def __init__(self) -> None:
        self.calls: list[dict[str, object]] = []
        self.patch_calls: list[
            scheduler_pb2.RwkvAnsweredCardQueueScorePatchRequest
        ] = []
        self.intervening_calls: list[
            scheduler_pb2.RwkvReviewQueueInterveningReviewsRequest
        ] = []
        self.stats_calls: list[dict[str, object]] = []
        self.card_info_calls: list[dict[str, object]] = []
        self.preset_id_calls: list[list[int]] = []
        self.active_scores: dict[int, float] = {}
        self.active_score_calls: list[int] = []

    def set_rwkv_review_queue_scores(
        self,
        *,
        deck_id: int,
        scores: list[object],
    ) -> None:
        self.calls.append({"deck_id": deck_id, "scores": scores})
        if not scores:
            self.active_scores.clear()
        else:
            self.active_scores = {
                getattr(score, "card_id"): getattr(score, "retrievability")
                for score in scores
            }

    def patch_answered_card_rwkv_review_queue_score_raw(
        self,
        message: bytes,
    ) -> bytes:
        request = scheduler_pb2.RwkvAnsweredCardQueueScorePatchRequest()
        request.ParseFromString(message)
        self.patch_calls.append(request)
        if request.HasField("score"):
            self.active_scores[request.card_id] = request.score.retrievability
        else:
            self.active_scores.pop(request.card_id, None)
        return b""

    def update_rwkv_review_queue_intervening_reviews_raw(
        self,
        message: bytes,
    ) -> bytes:
        request = scheduler_pb2.RwkvReviewQueueInterveningReviewsRequest()
        request.ParseFromString(message)
        self.intervening_calls.append(request)
        return b""

    def set_rwkv_stats_graph_scores_raw(self, message: bytes) -> bytes:
        request = scheduler_pb2.RwkvStatsGraphScoresRequest()
        request.ParseFromString(message)
        self.stats_calls.append(
            {"search": request.search, "scores": list(request.scores)}
        )
        return b""

    def set_rwkv_card_info_score(self, message: Any) -> None:
        card_id = getattr(message, "card_id")
        retrievability = (
            getattr(message, "retrievability")
            if message.HasField("retrievability")
            else None
        )
        self.card_info_calls.append(
            {
                "card_id": card_id,
                "retrievability": retrievability,
            }
        )
        if retrievability is None:
            self.active_scores.pop(card_id, None)
        else:
            self.active_scores[card_id] = retrievability

    def _active_score_response(
        self,
        card_id: int,
    ) -> scheduler_pb2.RwkvRetrievabilityScoreResponse:
        self.active_score_calls.append(card_id)
        score = self.active_scores.get(card_id)
        response = scheduler_pb2.RwkvRetrievabilityScoreResponse()
        if score is not None:
            response.retrievability = score
        return response

    def get_rwkv_retrievability_score_raw(self, message: bytes) -> bytes:
        request = cards_pb2.CardId()
        request.ParseFromString(message)
        return self._active_score_response(request.cid).SerializeToString()

    def get_rwkv_retrievability_score(self, card_id: int) -> object:
        return self._active_score_response(card_id)

    def get_fsrs_preset_ids_for_cards(self, cids: list[int]) -> SimpleNamespace:
        self.preset_id_calls.append(list(cids))
        return SimpleNamespace(
            items=[
                SimpleNamespace(card_id=card_id, preset_id="1000") for card_id in cids
            ]
        )


def _rwkv_queue_reviewer(
    *,
    rpc: _RwkvQueueScoreRpc,
    review_order: int,
    new_gather_priority: int | None = None,
    batch_size: int | None = None,
    card_count: int = 2,
    rwkv_config_in_other: bool = False,
    rwkv_curve_enabled: bool = False,
    rwkv_instant_order_enabled: bool = True,
    rwkv_candidate_refresh_enabled: bool = False,
    rwkv_min_intervening_reviews: int = 0,
    latest_review_elapsed_days_by_card: dict[int, int] | None = None,
) -> SimpleNamespace:
    cards = {
        card_id: _rwkv_card(
            card_id=card_id,
            note_id=card_id * 10,
            duration_millis=1234,
        )
        for card_id in range(1, card_count + 1)
    }
    if 1 in cards:
        cards[1].due = 42
    if 2 in cards:
        cards[2].due = 45

    if latest_review_elapsed_days_by_card is None:
        latest_review_elapsed_days_by_card = {1: 4, 2: 1}

    class DB:
        def list(self, sql: str, *args: object) -> list[int]:
            assert "did in (100,101)" in sql
            if "queue = ?" in sql:
                # the RWKV-Curve reschedule: review cards
                assert args == (2,)
            else:
                # RWKV-Instant's scores: review and interday learning cards
                assert "queue in (2,3)" in sql
                assert args == ()
            return list(cards)

        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            id_prefix = "cid in (" if "from revlog" in sql else "id in ("
            requested_ids_start = sql.index(id_prefix) + len(id_prefix)
            requested_ids_end = sql.index(")", requested_ids_start)
            requested_ids = {
                int(card_id)
                for card_id in sql[requested_ids_start:requested_ids_end].split(",")
            }
            assert requested_ids <= set(cards)
            if "from revlog" in sql:
                assert "ease between 1 and 4" in sql
                assert "type in (0, 1, 2, 3, 4, 5)" in sql
                assert "not (type = 3 and factor = 0)" in sql
                return [
                    (
                        card_id,
                        (43 - elapsed_days) * 86_400 * 1000,
                    )
                    for card_id, elapsed_days in latest_review_elapsed_days_by_card.items()
                    if card_id in requested_ids
                ]

            assert "from cards" in sql
            return [
                (
                    card.id,
                    card.nid,
                    card.did,
                    0,
                    card.type,
                    card.queue,
                    card.due,
                    0,
                    card.ivl,
                    card.factor,
                    card.reps,
                    card.lapses,
                    "",
                )
                for card in cards.values()
                if card.id in requested_ids
            ]

    class Decks:
        def get_current_id(self) -> int:
            return 100

        def deck_and_child_ids(self, deck_id: int) -> list[int]:
            assert deck_id == 100
            return [100, 101]

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            config: dict[str, object] = {
                "id": deck_id * 10,
                "reviewOrder": review_order,
            }
            if new_gather_priority is not None:
                config["newCardGatherPriority"] = new_gather_priority
            if rwkv_config_in_other:
                nested: dict[str, object] = {"rwkv_review_enabled": rwkv_curve_enabled}
                nested["rwkv_review_instant_order_enabled"] = rwkv_instant_order_enabled
                nested["rwkv_review_min_intervening_reviews"] = (
                    rwkv_min_intervening_reviews
                )
                nested["rwkv_review_min_elapsed_secs"] = 0
                if rwkv_candidate_refresh_enabled:
                    nested["rwkv_review_candidate_refresh_enabled"] = True
                if batch_size is not None:
                    nested["rwkv_review_batch_size"] = batch_size
                config["other"] = {"jschoreels.rwkv": nested}
            else:
                config["rwkvReviewEnabled"] = rwkv_curve_enabled
                config["rwkvReviewInstantOrderEnabled"] = rwkv_instant_order_enabled
                config["rwkvReviewMinInterveningReviews"] = rwkv_min_intervening_reviews
                config["rwkvReviewMinElapsedSecs"] = 0
                if rwkv_candidate_refresh_enabled:
                    config["rwkvReviewCandidateRefreshEnabled"] = True
                if batch_size is not None:
                    config["rwkvReviewBatchSize"] = batch_size
            return config

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

        def get_scheduling_states(self, card_id: int) -> SchedulingStates:
            raise AssertionError("queue scores should bulk-load card rows")

    col = SimpleNamespace(
        _backend=rpc,
        db=DB(),
        decks=Decks(),
        sched=Scheduler(),
        get_card=lambda card_id: (_ for _ in ()).throw(
            AssertionError("queue scores should bulk-load card rows")
        ),
    )
    return SimpleNamespace(mw=SimpleNamespace(col=col), cards=cards)


def _rwkv_reviewer(
    *,
    rwkv_review_enabled: bool = True,
    rwkv_review_enforce_grade_order: bool = True,
    rwkv_review_instant_order_enabled: bool = False,
    rwkv_review_dynamic_preset_replay: bool = False,
    rwkv_review_first_review_elapsed_from_card_creation: bool = False,
    resolved_preset_id: str | None = "1000",
    preset_desired_retention: float | None = None,
    deck_desired_retention: float | None = None,
    rpc: _RwkvQueueScoreRpc | None = None,
    historical_review_rows: (list[tuple[object, ...]] | None) = None,
) -> SimpleNamespace:
    if historical_review_rows is not None:
        historical_review_rows = _benchmark_valid_historical_rows(
            historical_review_rows
        )
    states = SchedulingStates()
    states.current.normal.review.elapsed_days = 7

    class Scheduler:
        def __init__(self) -> None:
            self.states = states

        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(
                now=42 * 86_400 + 100,
                days_elapsed=42,
                next_day_at=43 * 86_400,
            )

        def get_scheduling_states(self, card_id: int) -> SchedulingStates:
            return self.states

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            return self._config(deck_id)

        def all_config(self) -> list[dict[str, object]]:
            return [self._config(10)]

        def _config(self, deck_id: int) -> dict[str, object]:
            config: dict[str, object] = {
                "id": deck_id * 10,
                "rwkvReviewEnabled": rwkv_review_enabled,
                "rwkvReviewEnforceGradeOrder": rwkv_review_enforce_grade_order,
                "rwkvReviewInstantOrderEnabled": (rwkv_review_instant_order_enabled),
                "rwkvReviewDynamicPresetReplay": rwkv_review_dynamic_preset_replay,
                "rwkvReviewFirstReviewElapsedFromCardCreation": (
                    rwkv_review_first_review_elapsed_from_card_creation
                ),
            }
            if deck_desired_retention is not None:
                config["desiredRetention"] = deck_desired_retention
            return config

    col = SimpleNamespace(
        sched=Scheduler(),
        decks=Decks(),
    )
    if rpc is not None:
        col._backend = rpc
    if historical_review_rows is not None:

        class DB:
            def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
                if sql == "select cid, count() from revlog group by cid order by cid":
                    # the card-id ranges a split whole-history query runs in
                    # (spec sched.rwkv-startup-no-window)
                    counts: dict[int, int] = {}
                    for row in historical_review_rows or []:
                        counts[cast(int, row[1])] = counts.get(cast(int, row[1]), 0) + 1
                    return sorted(counts.items())
                assert "from revlog r" in sql
                assert "join cards c" in sql
                assert args == ()
                card_range = re.search(r"and r\.cid between (\d+) and (\d+)", sql)
                if card_range is None:
                    return historical_review_rows
                low, high = int(card_range[1]), int(card_range[2])
                return [
                    row
                    for row in (historical_review_rows or [])
                    if low <= cast(int, row[1]) <= high
                ]

            def execute(self, sql: str) -> None:
                pytest.fail(f"unexpected DB execute: {sql}")

            def executemany(
                self,
                sql: str,
                rows: list[tuple[int, float, str, int, str, int]],
            ) -> None:
                pytest.fail(f"unexpected DB executemany: {sql}, {rows}")

        col.db = DB()
    if resolved_preset_id is not None:
        col.fsrs_preset_for_card = lambda card_id: SimpleNamespace(
            id=resolved_preset_id,
            desired_retention=preset_desired_retention,
        )

    return SimpleNamespace(
        _v3=SimpleNamespace(states=states),
        mw=SimpleNamespace(col=col),
    )


def _rwkv_cache_reviewer(
    *,
    profile_folder: Path,
    rows: list[tuple[int, ...]],
    deck_config_overrides: dict[str, object] | None = None,
) -> SimpleNamespace:
    rows[:] = cast(list[tuple[int, ...]], _benchmark_valid_historical_rows(rows))
    states = SchedulingStates()
    rwkv_retrievability_rows: list[tuple[int, float, str, int, str, int]] = []
    review_prediction_rows: list[tuple[int, int, float, str, str]] = []
    saved_deck_configs: list[dict[str, object]] = []

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[int, ...]]:
            if "PRAGMA table_info" in sql:
                if "revlog" in sql:
                    return [
                        (0, "id"),
                        (1, "cid"),
                        (2, "ease"),
                        (3, "ivl"),
                        (4, "lastIvl"),
                        (5, "time"),
                        (6, "factor"),
                        (7, "type"),
                    ]
                return [
                    (0, "revlog_id"),
                    (1, "prediction"),
                    (2, "source"),
                    (3, "updated_at"),
                    (4, "sample_role"),
                    (5, "fold_index"),
                ]
            if "FROM search_stats_rwkv_review_retrievability cache" in sql:
                requested_ids = _sql_integers_inside_first_in_clause(sql)
                return [
                    (review_id, prediction)
                    for review_id, prediction, *_ in rwkv_retrievability_rows
                    if review_id in requested_ids
                ]
            if sql.startswith("select cid, count() from revlog"):
                # the card-id ranges a split history query runs in (spec
                # sched.rwkv-startup-no-window): every card, or after a
                # review id only the cards with a later review
                recent = (
                    {row[1] for row in rows if row[0] > cast(int, args[0])}
                    if "where cid in" in sql
                    else None
                )
                counts: dict[int, int] = {}
                for row in rows:
                    if recent is None or row[1] in recent:
                        counts[row[1]] = counts.get(row[1], 0) + 1
                return sorted(counts.items())
            assert "from revlog r" in sql
            active = re.search(r"and r\.id in \(([^)]*)\)", sql)
            if active is not None:
                # which ignored reviews are rated reviews of the history, of
                # a card that exists or not (spec
                # sched.rwkv-replay-deleted-cards)
                requested = {int(value) for value in active[1].split(",")}
                return [
                    (row[0],)
                    for row in rows
                    if row[0] in requested
                    and 1 <= row[4] <= 4
                    and 0 <= row[6] <= 5
                    and not (row[6] == 3 and row[8] == 0)
                ]
            assert "join cards c" in sql
            ignored = re.search(r"and r\.id not in \(([^)]*)\)", sql)
            ignored_ids = (
                {int(value) for value in ignored[1].split(",")} if ignored else set()
            )
            # Normalize here too, not only at fixture time: a test may append a
            # raw row after the reviewer is built, and the query it stands in
            # for always returns the `is_learning_start` column. The ignored
            # reviews leave first, as the query drops them before it finds the
            # start rows.
            query_rows = cast(
                list[tuple[int, ...]],
                _benchmark_valid_historical_rows(
                    [row for row in rows if row[0] not in ignored_ids]
                ),
            )
            card_range = re.search(r"and r\.cid between (\d+) and (\d+)", sql)
            if card_range is not None:
                low, high = int(card_range[1]), int(card_range[2])
                query_rows = [row for row in query_rows if low <= row[1] <= high]
            if args:
                assert len(args) == 1
                after_review_id = args[0]
                assert isinstance(after_review_id, int)
                return [row for row in query_rows if row[0] > after_review_id]
            return query_rows

        def scalar(self, sql: str, *args: object) -> int | None:
            if "select crt from col" in sql:
                assert args == ()
                return 12345
            if sql == "select count() from revlog":
                return len(rows)
            if "sample_role =" in sql:
                assert len(args) == 2
                last_review_id, sample_role = args
                assert isinstance(last_review_id, int)
                return next(
                    (
                        1
                        for review_id, prediction, _, _, row_sample_role, _ in rwkv_retrievability_rows
                        if review_id <= last_review_id
                        and 0 <= prediction <= 1
                        and row_sample_role == sample_role
                    ),
                    None,
                )
            assert "from revlog" in sql
            assert len(args) == 1
            if "order by id desc" in sql:
                card_id = args[0]
                assert isinstance(card_id, int)
                review_ids = [
                    row[0]
                    for row in rows
                    if row[1] == card_id
                    and 1 <= row[4] <= 4
                    and (row[6] in (0, 1, 2, 3) or row[6] == 4)
                ]
                return max(review_ids, default=None)

            last_review_id = args[0]
            assert isinstance(last_review_id, int)
            if "search_stats_rwkv_review_retrievability" in sql:
                review_ids = {
                    row[0]
                    for row in rows
                    if row[0] <= last_review_id
                    and 1 <= row[4] <= 4
                    and (row[6] in (0, 1, 2, 3) or row[6] == 4)
                }
                return sum(
                    1
                    for review_id, prediction, *_ in rwkv_retrievability_rows
                    if review_id in review_ids and 0 <= prediction <= 1
                )
            return sum(1 for row in rows if row[0] <= last_review_id)

        def first(self, sql: str) -> list[int] | None:
            # the collection marker (`_RWKV_COLLECTION_MARKER_SQL`): the
            # modification time as the test sets it, the review log from the
            # rows, and the cards from `cards_marker` (a raw deck move)
            assert "from col c" in sql
            mod = rwkv_scheduler._rwkv_collection_modified(
                SimpleNamespace(mw=SimpleNamespace(col=col))
            )
            if mod is None:
                return None
            ids = [cast(int, row[0]) for row in rows]
            return [
                mod,
                len(ids),
                max(ids, default=0),
                sum(review_id % 1_000_000_007 for review_id in ids),
                *col.cards_marker,
            ]

        def execute(self, sql: str) -> None:
            pytest.fail(f"unexpected DB execute: {sql}")

        def executemany(
            self,
            sql: str,
            cache_rows: list[tuple[int, float, str, int, str, int]],
        ) -> None:
            pytest.fail(f"unexpected DB executemany: {sql}, {cache_rows}")

    class Backend:
        def set_rwkv_review_retrievability_cache_rows(
            self,
            *,
            source: str,
            rows: Sequence[object],
        ) -> None:
            existing = {row[0]: row for row in rwkv_retrievability_rows}
            for row in rows:
                review_id = getattr(row, "revlog_id")
                prediction = getattr(row, "prediction")
                sample_role = getattr(row, "sample_role", "final_fit")
                fold_index = getattr(row, "fold_index", -1)
                existing[review_id] = (
                    review_id,
                    prediction,
                    source,
                    0,
                    sample_role,
                    fold_index,
                )
            rwkv_retrievability_rows[:] = [
                existing[review_id] for review_id in sorted(existing)
            ]

        def set_review_predictions(
            self,
            *,
            algorithm: int,
            source: str,
            rows: Sequence[object],
        ) -> None:
            for row in rows:
                review_prediction_rows.append(
                    (
                        int(algorithm),
                        getattr(row, "revlog_id"),
                        getattr(row, "prediction"),
                        source,
                        getattr(row, "sample_role", "final_fit"),
                    )
                )

    class Scheduler:
        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(days_elapsed=42, next_day_at=43 * 86_400)

        def get_scheduling_states(self, card_id: int) -> SchedulingStates:
            return states

    class Decks:
        def all_names_and_ids(self) -> list[SimpleNamespace]:
            return [SimpleNamespace(id=100)]

        def all_config(self) -> list[dict[str, object]]:
            return [self.config_dict_for_deck_id(100)]

        def deck_and_child_ids(self, deck_id: int) -> list[int]:
            assert deck_id == 100
            return [100]

        def get_config(self, config_id: int) -> dict[str, object] | None:
            if config_id == 1000:
                return self.config_dict_for_deck_id(100)
            return None

        def update_config(self, config: dict[str, object]) -> None:
            saved_deck_configs.append(config)

        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            config: dict[str, object] = {
                "id": deck_id * 10,
                "rwkvReviewEnabled": True,
            }
            if deck_config_overrides is not None:
                config.update(deck_config_overrides)
            return config

    col = SimpleNamespace(
        db=DB(),
        sched=Scheduler(),
        decks=Decks(),
        _backend=Backend(),
        path=str(profile_folder / "collection.anki2"),
        fsrs_preset_for_card=lambda card_id: SimpleNamespace(id="1000"),
        rwkv_retrievability_rows=rwkv_retrievability_rows,
        review_prediction_rows=review_prediction_rows,
        saved_deck_configs=saved_deck_configs,
        cards_marker=[2, 0, 0],
    )
    mw = SimpleNamespace(
        col=col,
        pm=SimpleNamespace(profileFolder=lambda: str(profile_folder)),
    )
    return SimpleNamespace(_v3=SimpleNamespace(states=states), mw=mw)


def _benchmark_valid_historical_rows(
    rows: Sequence[tuple[object, ...]],
) -> list[tuple[object, ...]]:
    """Rows shaped the way the replay query returns them.

    Each card's first row is made a Learning row and flagged
    `is_learning_start`, which is the tenth column the query itself computes
    (`sched.rwkv-replay-start-row`). These rows stand in for the query's
    output; the rule itself is pinned by the tests that run the real SQL.
    """
    seen_cards: set[int] = set()
    normalized: list[tuple[object, ...]] = []
    for row in rows:
        if len(row) < 7 or not isinstance(row[1], int):
            normalized.append(row)
            continue
        card_id = row[1]
        body = row[:9] if len(row) >= 9 else row
        if card_id in seen_cards:
            normalized.append((*body, 0))
            continue
        seen_cards.add(card_id)
        normalized.append((*body[:6], 0, *body[7:], 1))
    return normalized


def _rwkv_sse_harness_review_retrievability(
    col: SimpleNamespace,
    revlog_ids: list[int],
) -> dict[str, object]:
    requested_review_ids = list(dict.fromkeys(revlog_ids))
    if not requested_review_ids:
        return {"column": None, "data": []}

    table = "search_stats_rwkv_review_retrievability"
    reviews = ",".join(str(revlog_id) for revlog_id in requested_review_ids)
    predictions_by_revlog_id = {
        row[0]: row[1]
        for row in col.db.all(f"""
        SELECT cache.revlog_id, cache.prediction
        FROM {table} cache
        WHERE cache.revlog_id IN ({reviews})
        ORDER BY cache.revlog_id
        """)
        if row[0] in requested_review_ids
        and _rwkv_sse_harness_valid_probability(row[1])
    }

    if set(requested_review_ids) - set(predictions_by_revlog_id):
        return {"column": None, "data": []}

    return {
        "column": table,
        "data": sorted(predictions_by_revlog_id.items()),
    }


def _rwkv_sse_harness_valid_probability(value: object) -> bool:
    return (
        isinstance(value, int | float)
        and not isinstance(value, bool)
        and 0 <= value <= 1
    )


def _sql_integers_inside_first_in_clause(sql: str) -> set[int]:
    _, _, after_in = sql.partition(" IN (")
    inside, _, _ = after_in.partition(")")
    return {int(value.strip()) for value in inside.split(",") if value.strip()}


def _attach_progress_taskman(
    mw: SimpleNamespace,
) -> tuple[Any, list[dict[str, object]]]:
    progress_updates: list[dict[str, object]] = []

    class Progress:
        def update(self, **kwargs: object) -> None:
            progress_updates.append(kwargs)

    class Taskman:
        def __init__(self) -> None:
            self.with_progress_kwargs: dict[str, object] | None = None
            self.background_runs = 0

        def run_on_main(self, callback: object) -> None:
            assert callable(callback)
            callback()

        def _run(self, task: object, on_done: object) -> None:
            assert callable(task)
            assert callable(on_done)
            future: Future[Any] = Future()
            try:
                future.set_result(task())
            except Exception as exc:
                future.set_exception(exc)
            on_done(future)

        def with_progress(
            self,
            task: object,
            on_done: object,
            **kwargs: object,
        ) -> None:
            self.with_progress_kwargs = kwargs
            self._run(task, on_done)

        def run_in_background(
            self,
            task: object,
            on_done: object,
            *,
            uses_collection: bool = True,
        ) -> None:
            self.background_runs += 1
            self._run(task, on_done)

    taskman = Taskman()
    mw.taskman = taskman
    mw.progress = Progress()
    mw.inMainThread = lambda: True
    return taskman, progress_updates


def _expected_preset_hash(preset_id: str) -> int:
    digest = hashlib.blake2b(preset_id.encode("utf8"), digest_size=8).digest()
    return int.from_bytes(digest, "big") & ((1 << 63) - 1)


# a last answered review for a card fixture: a review card without one is
# never rated and gets no RWKV prediction (spec ui.rwkv-no-prediction-never-rated)
_RATED_AT = 36 * 86_400


def _rwkv_card(
    *,
    card_id: int,
    note_id: int,
    duration_millis: int,
    deck_id: int = 100,
    last_review_time: int | None = None,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=card_id,
        nid=note_id,
        did=deck_id,
        type=2,
        queue=2,
        due=50,
        ivl=4,
        factor=2500,
        reps=5,
        lapses=1,
        last_review_time=last_review_time,
        time_taken=lambda capped=True: duration_millis,
    )


def _rwkv_review_input(*, card_id: int, note_id: int) -> RwkvReviewInput:
    return RwkvReviewInput(
        identity=RwkvReviewIdentity(
            card_id=card_id,
            note_id=note_id,
            deck_id=100,
            preset_id=1000,
        ),
        is_query=True,
        ease=None,
        duration_millis=None,
        card_type=2,
        card_queue=2,
        card_due=50,
        interval_days=4,
        ease_factor=2500,
        reps=5,
        lapses=1,
        day_offset=42,
        current_state_kind="normal",
        current_normal_state_kind="review",
        current_elapsed_days=7,
        current_elapsed_seconds=604800,
    )


class _MultiBatchStateTokenBackend:
    def __init__(self) -> None:
        self.generation = 0
        self.prediction_calls: list[list[int]] = []

    def warm_up(self, *_args: object, **_kwargs: object) -> None:
        raise AssertionError("test warm-up is pre-seeded")

    def state_generation(self) -> int:
        return self.generation

    def cached_review_input_predictions(
        self,
        inputs_by_index: Sequence[tuple[int, RwkvReviewInput]],
    ) -> tuple[
        list[RwkvReviewPrediction | None],
        list[tuple[int, RwkvReviewPredictionRequest]],
        int,
    ]:
        return (
            [None] * len(inputs_by_index),
            [
                (
                    index,
                    RwkvReviewPredictionRequest(review_input=review_input),
                )
                for index, review_input in inputs_by_index
            ],
            0,
        )

    def predict_review_requests(
        self,
        requests: Sequence[RwkvReviewPredictionRequest],
    ) -> list[RwkvReviewPrediction]:
        self.prediction_calls.append(
            [request.review_input.identity.card_id for request in requests]
        )
        return [
            RwkvReviewPrediction(
                retrievability=0.60,
                current_interval=10,
                current_s90=20,
            )
            for _ in requests
        ]


def _mutate_multi_batch_prediction_state(
    mutation: str,
    *,
    reviewer: object,
    backend_a: _MultiBatchStateTokenBackend,
    backend_b: _MultiBatchStateTokenBackend,
) -> None:
    if mutation == "backend_swap":
        set_reviewer_backend(backend_b)
    elif mutation == "same_backend_reset":
        set_reviewer_backend(backend_a)
    elif mutation == "backend_aba":
        set_reviewer_backend(backend_b)
        set_reviewer_backend(backend_a)
    elif mutation == "runtime_generation":
        backend_a.generation += 1
    elif mutation == "input_epoch":
        with rwkv_scheduler._reviewer_backend_state_lock:
            rwkv_scheduler._rwkv_review_input_generation += 1
    elif mutation == "study_epoch":
        with rwkv_scheduler._reviewer_backend_state_lock:
            rwkv_scheduler._rwkv_study_queue_generation += 1
    else:
        assert mutation == "resident_invalidation"
        rwkv_scheduler._invalidate_reviewer_backend_state(
            reviewer,
            reason="multi-batch test",
        )


def _start_multi_batch_execution_lock_holder(
    release: threading.Event,
) -> threading.Thread:
    acquired = threading.Event()

    def hold() -> None:
        rwkv_scheduler._reviewer_backend_execution_lock.acquire()
        try:
            acquired.set()
            assert release.wait(timeout=5)
        finally:
            rwkv_scheduler._reviewer_backend_execution_lock.release()

    thread = threading.Thread(target=hold)
    thread.start()
    assert acquired.wait(timeout=5)
    return thread


@pytest.mark.parametrize(
    "mutation",
    (
        "backend_swap",
        "same_backend_reset",
        "backend_aba",
        "runtime_generation",
        "input_epoch",
        "study_epoch",
        "resident_invalidation",
        "collection_swap",
        "collection_backend_swap",
        "contention",
    ),
)
def test_stats_multi_batch_discards_scores_after_prediction_state_change(
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    backend_a = _MultiBatchStateTokenBackend()
    backend_b = _MultiBatchStateTokenBackend()
    rpc = _RwkvQueueScoreRpc()
    replacement_rpc = _RwkvQueueScoreRpc()
    col = SimpleNamespace(
        _backend=rpc,
        db=object(),
        sched=SimpleNamespace(
            _timing_today=lambda: SimpleNamespace(
                days_elapsed=42,
                next_day_at=43 * 86_400,
            )
        ),
    )
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=col))
    input_build = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={
            64: [(1, _rwkv_review_input(card_id=1, note_id=101))],
            128: [(2, _rwkv_review_input(card_id=2, note_id=102))],
        },
        loaded_rows=2,
        parsed_cards=2,
        cards_with_state=2,
        disabled_config_cards=0,
        eligible_cards=2,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_stats",
        lambda reviewer: True,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_input_batches_for_search",
        lambda **kwargs: input_build,
    )

    original_predict = rwkv_scheduler._rwkv_review_scores_for_inputs
    predict_calls = 0
    lock_release = threading.Event()
    lock_thread: threading.Thread | None = None

    def predict(
        inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]],
        *,
        batch_size: int,
        state_token: (
            rwkv_scheduler._ReviewerBackendPredictionStateToken | None
        ) = None,
    ) -> list[tuple[int, float]] | None:
        nonlocal lock_thread, predict_calls
        second_contended_batch = mutation == "contention" and predict_calls == 1
        try:
            result = original_predict(
                inputs_by_card_id,
                batch_size=batch_size,
                state_token=state_token,
            )
        finally:
            if second_contended_batch:
                lock_release.set()
                assert lock_thread is not None
                lock_thread.join(timeout=5)
                assert not lock_thread.is_alive()
        predict_calls += 1
        if predict_calls == 1:
            if mutation == "contention":
                lock_thread = _start_multi_batch_execution_lock_holder(lock_release)
            elif mutation == "collection_swap":
                reviewer.mw.col = SimpleNamespace(
                    _backend=replacement_rpc,
                    db=object(),
                    sched=col.sched,
                )
            elif mutation == "collection_backend_swap":
                col._backend = replacement_rpc
            else:
                _mutate_multi_batch_prediction_state(
                    mutation,
                    reviewer=reviewer,
                    backend_a=backend_a,
                    backend_b=backend_b,
                )
        return result

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_scores_for_inputs",
        predict,
    )

    previous_backend = set_reviewer_backend(backend_a)
    resident_key = (id(backend_a), id(col))
    rwkv_scheduler._reviewer_backend_warmup_states[resident_key] = None
    try:
        status = prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        lock_release.set()
        if lock_thread is not None:
            lock_thread.join(timeout=5)
            assert not lock_thread.is_alive()
        set_reviewer_backend(previous_backend)

    expected_status = (
        rwkv_scheduler.RwkvStatsPreparationStatus.PENDING
        if mutation == "contention"
        else rwkv_scheduler.RwkvStatsPreparationStatus.FAILED
    )
    assert status == expected_status
    assert rpc.stats_calls == []
    assert replacement_rpc.stats_calls == []
    assert backend_a.prediction_calls == [[1]]
    assert backend_b.prediction_calls == []


def test_stats_single_flight_key_changes_after_same_backend_reset() -> None:
    backend = cast(Any, SimpleNamespace(state_generation=lambda: 0))
    rpc = _RwkvQueueScoreRpc()
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=rpc,
                db=object(),
                sched=SimpleNamespace(
                    _timing_today=lambda: SimpleNamespace(
                        days_elapsed=42,
                        next_day_at=43 * 86_400,
                    )
                ),
            )
        )
    )

    set_reviewer_backend(backend)
    first_token = rwkv_scheduler._capture_reviewer_backend_prediction_state_token(
        reviewer,
        expected_backend=backend,
    )
    assert first_token is not None
    first_key = rwkv_scheduler._rwkv_stats_prepare_key(
        reviewer,
        "rated:7",
        state_token=first_token,
    )

    set_reviewer_backend(backend)
    second_token = rwkv_scheduler._capture_reviewer_backend_prediction_state_token(
        reviewer,
        expected_backend=backend,
    )
    assert second_token is not None
    second_key = rwkv_scheduler._rwkv_stats_prepare_key(
        reviewer,
        "rated:7",
        state_token=second_token,
    )

    assert first_key is not None
    assert second_key is not None
    assert first_key != second_key
    assert not rwkv_scheduler._reviewer_backend_prediction_state_token_is_current(
        first_token
    )


def test_tokenized_candidate_prediction_aborts_on_contention() -> None:
    prediction_calls = 0

    def predict_reviews(
        candidates: Sequence[RwkvReviewCandidate],
    ) -> list[RwkvReviewPrediction]:
        nonlocal prediction_calls
        prediction_calls += 1
        return [RwkvReviewPrediction(retrievability=0.5) for _ in candidates]

    backend = cast(
        Any,
        SimpleNamespace(
            predict_reviews=predict_reviews,
            state_generation=lambda: 0,
        ),
    )
    reviewer = SimpleNamespace(
        mw=SimpleNamespace(
            col=SimpleNamespace(
                _backend=_RwkvQueueScoreRpc(),
                db=object(),
            )
        )
    )
    set_reviewer_backend(backend)
    state_token = rwkv_scheduler._capture_reviewer_backend_prediction_state_token(
        reviewer,
        expected_backend=backend,
    )
    assert state_token is not None

    release = threading.Event()
    thread = _start_multi_batch_execution_lock_holder(release)
    try:
        with pytest.raises(rwkv_scheduler._ReviewerBackendPredictionAborted):
            rwkv_scheduler._predict_review_batch(
                [
                    RwkvReviewCandidate(
                        reviewer=reviewer,
                        card=SimpleNamespace(id=1),
                    )
                ],
                state_token=state_token,
            )
    finally:
        release.set()
        thread.join(timeout=5)

    assert not thread.is_alive()
    assert prediction_calls == 0


@pytest.mark.parametrize(
    "mutation",
    (
        "backend_swap",
        "same_backend_reset",
        "backend_aba",
        "runtime_generation",
        "input_epoch",
        "study_epoch",
        "resident_invalidation",
        "collection_swap",
        "collection_backend_swap",
        "contention",
    ),
)
def test_reschedule_multi_batch_discards_items_after_prediction_state_change(
    monkeypatch: pytest.MonkeyPatch,
    mutation: str,
) -> None:
    class Rpc:
        def __init__(self) -> None:
            self.apply_calls: list[bytes] = []

        def apply_rwkv_review_reschedule_raw(self, message: bytes) -> bytes:
            self.apply_calls.append(message)
            return b""

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {"id": 1000, "rwkvReviewEnabled": True}

    backend_a = _MultiBatchStateTokenBackend()
    backend_b = _MultiBatchStateTokenBackend()
    rpc = Rpc()
    replacement_rpc = Rpc()
    col = SimpleNamespace(
        _backend=rpc,
        db=object(),
        decks=Decks(),
    )
    mw = SimpleNamespace(col=col)
    reviewer = SimpleNamespace(mw=mw)
    inputs = [
        (
            card_id,
            _rwkv_review_input(card_id=card_id, note_id=card_id + 1000),
        )
        for card_id in range(1, 130)
    ]
    input_build = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={8192: inputs},
        loaded_rows=len(inputs),
        parsed_cards=len(inputs),
        cards_with_state=len(inputs),
        disabled_config_cards=0,
        eligible_cards=len(inputs),
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "warm_up_rwkv_state",
        lambda mw, *, progress=None: True,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_input_batches_for_deck_review_queue",
        lambda **kwargs: input_build,
    )

    original_predict = rwkv_scheduler._rwkv_review_predictions_for_inputs
    predict_calls = 0
    lock_release = threading.Event()
    lock_thread: threading.Thread | None = None

    def predict(
        inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]],
        *,
        batch_size: int,
        state_token: (
            rwkv_scheduler._ReviewerBackendPredictionStateToken | None
        ) = None,
    ) -> list[RwkvReviewPrediction | None] | None:
        nonlocal lock_thread, predict_calls
        second_contended_batch = mutation == "contention" and predict_calls == 1
        try:
            result = original_predict(
                inputs_by_card_id,
                batch_size=batch_size,
                state_token=state_token,
            )
        finally:
            if second_contended_batch:
                lock_release.set()
                assert lock_thread is not None
                lock_thread.join(timeout=5)
                assert not lock_thread.is_alive()
        predict_calls += 1
        if predict_calls == 1:
            if mutation == "contention":
                lock_thread = _start_multi_batch_execution_lock_holder(lock_release)
            elif mutation == "collection_swap":
                mw.col = SimpleNamespace(
                    _backend=replacement_rpc,
                    db=object(),
                    decks=Decks(),
                )
            elif mutation == "collection_backend_swap":
                col._backend = replacement_rpc
            else:
                _mutate_multi_batch_prediction_state(
                    mutation,
                    reviewer=reviewer,
                    backend_a=backend_a,
                    backend_b=backend_b,
                )
        return result

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_predictions_for_inputs",
        predict,
    )

    previous_backend = set_reviewer_backend(backend_a)
    resident_key = (id(backend_a), id(col))
    rwkv_scheduler._reviewer_backend_warmup_states[resident_key] = None
    try:
        result = rwkv_scheduler.reschedule_rwkv_review_cards(mw, deck_id=100)
    finally:
        lock_release.set()
        if lock_thread is not None:
            lock_thread.join(timeout=5)
            assert not lock_thread.is_alive()
        set_reviewer_backend(previous_backend)

    assert result.built is False
    assert result.changes is None
    assert rpc.apply_calls == []
    assert replacement_rpc.apply_calls == []
    assert backend_a.prediction_calls == [list(range(1, 129))]
    assert backend_b.prediction_calls == []


def _rwkv_async_test_work(
    backend: object,
    *,
    state_generation: int = 0,
) -> rwkv_scheduler.RwkvReviewQueueOrderAsyncWork:
    review_input = _rwkv_review_input(card_id=1, note_id=10)
    input_build = rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={512: [(1, review_input)]},
        loaded_rows=1,
        parsed_cards=1,
        cards_with_state=1,
        disabled_config_cards=0,
        eligible_cards=1,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )
    return rwkv_scheduler.RwkvReviewQueueOrderAsyncWork(
        context=rwkv_scheduler.RwkvReviewQueueContext(
            collection_key=(1, 2),
            selected_deck_id=100,
            deck_id=100,
            deck_scope=(100,),
            days_elapsed=42,
            next_day_at=43 * 86_400,
            config_key="",
            review_input_generation=0,
            study_queue_generation=0,
        ),
        deck_id=100,
        reason="review queue",
        batch_size=512,
        state_generation=state_generation,
        input_build=input_build,
        inputs_by_card_id=((1, review_input),),
        predictions=(None,),
        requests_by_index=(),
        resident_inputs_by_index=((0, review_input),),
        cache_hits=0,
        warmup_elapsed_ms=0.0,
        build_elapsed_ms=0.0,
        backend=cast(Any, backend),
    )


def _rwkv_checkpoint_test_history(
    review_count: int,
) -> rwkv_scheduler.RwkvHistoricalReviewInputs:
    reviews = [
        replace(
            _rwkv_review_input(
                card_id=(index % 2) + 1,
                note_id=10 + (index % 2),
            ),
            is_query=False,
            ease=(index % 4) + 1,
            interval_days=index + 1,
        )
        for index in range(review_count)
    ]
    review_ids = [1_000 + index * 1_000 for index in range(review_count)]
    previous_ids: dict[int, int] = {}
    previous_intervals: dict[int, int] = {}
    review_counts: dict[int, int] = {}
    history_hash = rwkv_scheduler._RWKV_STATE_CACHE_EMPTY_HISTORY_HASH
    for review_id, review in zip(review_ids, reviews, strict=True):
        card_id = review.identity.card_id
        previous_ids[card_id] = review_id
        if review.interval_days is not None:
            previous_intervals[card_id] = review.interval_days
        review_counts[card_id] = review_counts.get(card_id, 0) + 1
        history_hash = rwkv_scheduler._rwkv_history_hash_after_review(
            history_hash,
            review_id,
            review,
        )

    return rwkv_scheduler.RwkvHistoricalReviewInputs(
        reviews=reviews,
        review_ids=review_ids,
        previous_review_id_by_card=previous_ids,
        previous_interval_days_by_card=previous_intervals,
        review_count_by_card=review_counts,
        last_review_id=review_ids[-1],
        review_count=review_count,
        history_hash=history_hash,
        replay_key="checkpoint-replay",
    )


def _assert_rwkv_checkpoint_history_matches(
    actual: rwkv_scheduler.RwkvHistoricalReviewInputs,
    expected: rwkv_scheduler.RwkvHistoricalReviewInputs,
) -> None:
    assert actual.reviews == []
    assert actual.review_ids == []
    assert actual.previous_review_id_by_card == expected.previous_review_id_by_card
    assert (
        actual.previous_interval_days_by_card == expected.previous_interval_days_by_card
    )
    assert actual.review_count_by_card == expected.review_count_by_card
    assert actual.last_review_id == expected.last_review_id
    assert actual.review_count == expected.review_count
    assert actual.history_hash == expected.history_hash
    assert actual.replay_key == expected.replay_key


def _rwkv_resident_identity(
    *,
    last_review_id: int = 2000,
    review_count: int = 2,
    history_hash: str = "c" * 64,
    replay_key: str = "canonical-replay",
) -> rwkv_scheduler.RwkvResidentStateIdentity:
    return rwkv_scheduler.RwkvResidentStateIdentity(
        last_review_id=last_review_id,
        review_count=review_count,
        history_hash=history_hash,
        replay_key=replay_key,
    )


def _rwkv_canonical_history() -> rwkv_scheduler.RwkvHistoricalReviewInputs:
    return rwkv_scheduler.RwkvHistoricalReviewInputs(
        reviews=[],
        review_ids=[],
        previous_review_id_by_card={},
        previous_interval_days_by_card={},
        review_count_by_card={},
        last_review_id=2000,
        review_count=2,
        history_hash="d" * 64,
        replay_key="canonical-replay",
    )


def _rwkv_memorised_test_identity(
    *,
    day_offset: int,
    review_ids: Sequence[int],
    reviews: Sequence[RwkvReviewInput],
    model: str = "same",
    replay_key: str = "same-replay",
) -> str:
    history_hash = rwkv_scheduler._RWKV_STATE_CACHE_EMPTY_HISTORY_HASH
    for review_id, review in zip(review_ids, reviews, strict=True):
        history_hash = rwkv_scheduler._rwkv_history_hash_after_review(
            history_hash,
            review_id,
            review,
        )
    return json.dumps(
        {
            "version": 3,
            "model": model,
            "replayKey": replay_key,
            "historyHash": history_hash,
            "dayOffset": day_offset,
            "lastReviewId": review_ids[-1] if review_ids else 0,
            "reviewCount": len(review_ids),
        },
        sort_keys=True,
    )


def _normal_review_state(interval: int, fuzz_delta: int) -> SchedulingState:
    state = SchedulingState()
    state.normal.review.scheduled_days = interval
    state.normal.review.fuzz_delta_days = fuzz_delta
    return state


def _learning_state() -> SchedulingState:
    state = SchedulingState()
    state.normal.learning.scheduled_secs = 60
    return state


def _relearning_state() -> SchedulingState:
    state = SchedulingState()
    state.normal.relearning.review.scheduled_days = 2
    state.normal.relearning.learning.scheduled_secs = 120
    return state


def _filtered_preview_state() -> SchedulingState:
    state = SchedulingState()
    state.filtered.preview.scheduled_secs = 180
    return state


# ---- deck-options.reschedule-on-change --------------------------------------


def _reschedule_request(
    *,
    configs: Sequence[tuple[int, float, bool] | tuple[int, float, bool, bool]] = (),
    deck_desired_retention: float | None = None,
) -> deck_config_pb2.UpdateDeckConfigsRequest:
    request = deck_config_pb2.UpdateDeckConfigsRequest()
    request.target_deck_id = 1
    for entry in configs:
        config_id, desired_retention, curve = entry[:3]
        instant = bool(entry[3]) if len(entry) > 3 else False
        config = request.configs.add()
        config.id = config_id
        config.config.desired_retention = desired_retention
        config.config.rwkv_review_enabled = curve
        config.config.rwkv_review_instant_order_enabled = instant
    if deck_desired_retention is not None:
        request.limits.desired_retention = deck_desired_retention
    return request


def _reschedule_snapshot(
    presets: dict[int, tuple[float, bool] | tuple[float, bool, bool]],
    deck_desired_retention: float | None = None,
    *,
    reschedule_on_change: bool = True,
) -> rwkv_scheduler.RwkvCurveRescheduleSnapshot:
    return rwkv_scheduler.RwkvCurveRescheduleSnapshot(
        preset_desired_retention={k: v[0] for k, v in presets.items()},
        preset_curve_enabled={k: v[1] for k, v in presets.items()},
        deck_desired_retention=deck_desired_retention,
        preset_instant_enabled={
            k: bool(v[2]) if len(v) > 2 else False for k, v in presets.items()
        },
        reschedule_on_change=reschedule_on_change,
    )


def test_reschedule_snapshot_reads_the_stored_reschedule_choice() -> None:
    """Pins spec/deck-options.md#deck-options.collection-wide-in-preferences."""

    def make_mw(stored: bool) -> SimpleNamespace:
        def get_config(key: str, default: object = None) -> object:
            assert key == "fsrsReschedule"
            return stored

        return SimpleNamespace(
            col=SimpleNamespace(decks=SimpleNamespace(), get_config=get_config)
        )

    request = _reschedule_request(configs=[(10, 0.85, True)])
    assert rwkv_scheduler.rwkv_curve_reschedule_snapshot(
        make_mw(True), request
    ).reschedule_on_change
    assert not rwkv_scheduler.rwkv_curve_reschedule_snapshot(
        make_mw(False), request
    ).reschedule_on_change
    # no collection at all: the choice reads as off
    assert not rwkv_scheduler.rwkv_curve_reschedule_snapshot(
        SimpleNamespace(col=None), request
    ).reschedule_on_change


def test_rwkv_curve_reschedule_needed_when_curve_preset_retention_changes() -> None:
    snapshot = _reschedule_snapshot({10: (0.9, True)})
    assert rwkv_scheduler.rwkv_curve_reschedule_needed(
        snapshot, _reschedule_request(configs=[(10, 0.85, True)])
    )
    assert not rwkv_scheduler.rwkv_curve_reschedule_needed(
        snapshot, _reschedule_request(configs=[(10, 0.9, True)])
    )


def test_rwkv_curve_reschedule_not_needed_without_the_switch() -> None:
    snapshot = _reschedule_snapshot({10: (0.9, True)}, reschedule_on_change=False)
    assert not rwkv_scheduler.rwkv_curve_reschedule_needed(
        snapshot,
        _reschedule_request(configs=[(10, 0.85, True)]),
    )


def test_rwkv_curve_reschedule_ignores_presets_without_curve() -> None:
    snapshot = _reschedule_snapshot({10: (0.9, False), 11: (0.9, True)})
    assert not rwkv_scheduler.rwkv_curve_reschedule_needed(
        snapshot,
        _reschedule_request(configs=[(11, 0.9, True), (10, 0.8, False)]),
    )


def test_rwkv_curve_reschedule_needed_when_preset_becomes_curve() -> None:
    snapshot = _reschedule_snapshot({10: (0.9, False)})
    assert rwkv_scheduler.rwkv_curve_reschedule_needed(
        snapshot, _reschedule_request(configs=[(10, 0.9, True)])
    )
    # A preset the collection did not know (new preset) counts as newly Curve.
    assert rwkv_scheduler.rwkv_curve_reschedule_needed(
        snapshot, _reschedule_request(configs=[(0, 0.9, True)])
    )


def test_rwkv_curve_reschedule_needed_when_deck_override_changes() -> None:
    snapshot = _reschedule_snapshot({10: (0.9, True)}, deck_desired_retention=0.9)
    assert rwkv_scheduler.rwkv_curve_reschedule_needed(
        snapshot,
        _reschedule_request(configs=[(10, 0.9, True)], deck_desired_retention=0.8),
    )
    assert rwkv_scheduler.rwkv_curve_reschedule_needed(
        snapshot, _reschedule_request(configs=[(10, 0.9, True)])
    )
    # The override only matters for the preset the deck ends up with.
    assert not rwkv_scheduler.rwkv_curve_reschedule_needed(
        _reschedule_snapshot({10: (0.9, True), 11: (0.9, False)}, 0.9),
        _reschedule_request(
            configs=[(10, 0.9, True), (11, 0.9, False)],
            deck_desired_retention=0.8,
        ),
    )


def test_rwkv_curve_reschedule_snapshot_reads_legacy_dicts() -> None:
    class Decks:
        def get_config(self, config_id: int) -> dict[str, object] | None:
            return {
                10: {
                    "desiredRetention": 0.9,
                    "other": {"jschoreels.rwkv": {"rwkv_review_enabled": True}},
                },
                11: {"desiredRetention": 0.85},
            }.get(config_id)

        def get(self, deck_id: int, default: bool = True) -> dict[str, object] | None:
            return {"id": deck_id, "desiredRetention": 80} if deck_id == 1 else None

    mw = SimpleNamespace(col=SimpleNamespace(decks=Decks()))
    snapshot = rwkv_scheduler.rwkv_curve_reschedule_snapshot(
        mw,
        _reschedule_request(
            configs=[(10, 0.9, True), (11, 0.85, False), (12, 0.9, False)]
        ),
    )
    assert snapshot.preset_desired_retention == {10: 0.9, 11: 0.85}
    assert snapshot.preset_curve_enabled == {10: True, 11: False}
    assert snapshot.preset_instant_enabled == {10: False, 11: False}
    assert snapshot.deck_desired_retention == pytest.approx(0.8)


def test_reschedule_rwkv_curve_after_save_runs_only_when_needed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[int | None] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "reschedule_rwkv_review_cards_with_progress",
        lambda _mw, *, deck_id=None: calls.append(deck_id),
    )
    mw = SimpleNamespace()
    snapshot = _reschedule_snapshot({10: (0.9, True)})
    assert not rwkv_scheduler.reschedule_rwkv_curve_after_save(
        mw, snapshot, _reschedule_request(configs=[(10, 0.9, True)])
    )
    assert calls == []
    assert rwkv_scheduler.reschedule_rwkv_curve_after_save(
        mw, snapshot, _reschedule_request(configs=[(10, 0.85, True)])
    )
    assert calls == [None]


def test_rwkv_instant_refresh_needed_when_instant_retention_changes() -> None:
    snapshot = _reschedule_snapshot({10: (0.9, False, True)})
    assert rwkv_scheduler.rwkv_instant_refresh_needed(
        snapshot, _reschedule_request(configs=[(10, 0.85, False, True)])
    )
    assert not rwkv_scheduler.rwkv_instant_refresh_needed(
        snapshot, _reschedule_request(configs=[(10, 0.9, False, True)])
    )
    assert not rwkv_scheduler.rwkv_instant_refresh_needed(
        _reschedule_snapshot({10: (0.9, False, True)}, reschedule_on_change=False),
        _reschedule_request(configs=[(10, 0.85, False, True)]),
    )
    # An RWKV-Curve change is not an RWKV-Instant change.
    assert not rwkv_scheduler.rwkv_instant_refresh_needed(
        _reschedule_snapshot({10: (0.9, True)}),
        _reschedule_request(configs=[(10, 0.85, True)]),
    )


def test_rwkv_instant_refresh_needed_when_preset_becomes_instant() -> None:
    snapshot = _reschedule_snapshot({10: (0.9, False, False)})
    assert rwkv_scheduler.rwkv_instant_refresh_needed(
        snapshot, _reschedule_request(configs=[(10, 0.9, False, True)])
    )


def test_refresh_rwkv_instant_after_save_invalidates_and_resets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    invalidated: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_invalidate_rwkv_review_input_caches",
        lambda mw: invalidated.append(mw) or 7,
    )
    resets: list[int] = []
    mw = SimpleNamespace(reset=lambda: resets.append(1))
    snapshot = _reschedule_snapshot({10: (0.9, False, True)})
    assert not rwkv_scheduler.refresh_rwkv_instant_after_save(
        mw, snapshot, _reschedule_request(configs=[(10, 0.9, False, True)])
    )
    assert invalidated == [] and resets == []
    assert rwkv_scheduler.refresh_rwkv_instant_after_save(
        mw, snapshot, _reschedule_request(configs=[(10, 0.8, False, True)])
    )
    assert invalidated == [mw] and resets == [1]


class _CardCurveBackend:
    def __init__(self, result: tuple[list[float], float] | None) -> None:
        self.result = result
        self.calls: list[tuple[int, tuple[float, ...]]] = []

    def card_curve(
        self, card_id: int, elapsed_days: Sequence[float]
    ) -> tuple[list[float], float] | None:
        self.calls.append((card_id, tuple(elapsed_days)))
        return self.result


def _card_curve_ready(
    monkeypatch: pytest.MonkeyPatch, backend: object, *, curve_preset: bool = True
) -> None:
    from contextlib import contextmanager

    @contextmanager
    def access(**_kwargs: Any) -> Iterator[object]:
        yield backend

    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend", backend)
    monkeypatch.setattr(
        rwkv_scheduler, "rwkv_review_enabled", lambda reviewer, card: curve_preset
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_prepare_reviewer_backend_for_card_info", lambda reviewer: True
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_capture_reviewer_backend_prediction_state_token",
        lambda reviewer, expected_backend: object(),
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_try_reviewer_backend_prediction_access", access
    )


def test_rwkv_card_info_curve_samples_the_stored_curve(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-rwkv-curve"""
    grid = rwkv_scheduler.RWKV_CARD_INFO_CURVE_DAYS
    backend = _CardCurveBackend(([1.0 - day / 1e5 for day in grid], 3.25))
    _card_curve_ready(monkeypatch, backend)

    curve = rwkv_scheduler.rwkv_card_info_curve(object(), SimpleNamespace(id=42))

    assert curve is not None
    assert backend.calls == [(42, grid)]
    assert curve.elapsed_days == grid
    assert curve.recall[0] == 1.0 and curve.s90 == 3.25
    # 0, then one minute to 100 years, evenly in log time
    assert grid[0] == 0.0 and len(grid) == 301
    assert grid[1] == pytest.approx(60 / 86_400) and grid[-1] == pytest.approx(36_500)
    assert grid[2] / grid[1] == pytest.approx(grid[-1] / grid[-2])


class _SavedCurveSources:
    """A collection backend holding three saved curve sources of one card."""

    def __init__(self) -> None:
        self.requests: list[tuple[int, str, int, int]] = []

    def get_rwkv_curve_sources(
        self, *, card_id: int, tag: scheduler_pb2.RwkvCurveSourceTag
    ) -> scheduler_pb2.RwkvCurveSources:
        self.requests.append((card_id, tag.model, tag.format, tag.kernel))
        return scheduler_pb2.RwkvCurveSources(
            revlog_ids=[1000, 5000, 9000], width=2, sources=b"aabbcc"
        )


class _RebuildingCurveBackend(_CardCurveBackend):
    def __init__(self, result: tuple[list[float], float] | None) -> None:
        super().__init__(result)
        self.rebuilt: list[rwkv_scheduler.RwkvCurveSources] = []

    def curve_source_tag(self) -> tuple[int, int]:
        return 7, 3

    def curves_from_sources(
        self,
        sources: rwkv_scheduler.RwkvCurveSources,
        elapsed_days: Sequence[float],
    ) -> list[tuple[list[float], float] | None]:
        self.rebuilt.append(sources)
        return [
            ([0.5] * len(elapsed_days), 1.5),
            None,
            ([0.25] * len(elapsed_days), 2.5),
        ]


def test_rwkv_card_info_rebuilds_the_saved_curve_of_each_review(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-rwkv-curve: card info reads the card's
    sources saved under the running model's tag and has that model rebuild
    them; a source that rebuilds nothing gets no curve, and none stands in."""
    grid = rwkv_scheduler.RWKV_CARD_INFO_CURVE_DAYS
    backend = _RebuildingCurveBackend(([1.0] * len(grid), 3.25))
    _card_curve_ready(monkeypatch, backend)
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"sha256": "abc"}
    )
    saved = _SavedCurveSources()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(_backend=saved)))

    curve = rwkv_scheduler.rwkv_card_info_curve(reviewer, SimpleNamespace(id=42))

    assert curve is not None
    assert saved.requests == [(42, "abc", 7, 3)]
    assert backend.rebuilt == [
        rwkv_scheduler.RwkvCurveSources(
            review_ids=[1000, 5000, 9000],
            sources=b"aabbcc",
            width=2,
            format=7,
            kernel=3,
        )
    ]
    assert [(past.review_id, past.s90) for past in curve.past] == [
        (1000, 1.5),
        (9000, 2.5),
    ]
    assert curve.past[0].recall == (0.5,) * len(grid)

    # without the model's identity no source can be matched to it: none is read
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", lambda: None)
    curve = rwkv_scheduler.rwkv_card_info_curve(reviewer, SimpleNamespace(id=42))
    assert curve is not None and curve.past == ()
    assert len(saved.requests) == 1


def test_rwkv_curve_source_writer_tags_every_source_with_the_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-rwkv-curve: the saved sources carry the
    model's identity and their format and kernel; without the identity nothing
    is saved."""
    stored: list[scheduler_pb2.RwkvCurveSources] = []

    class ColBackend:
        def set_rwkv_curve_sources(
            self, message: scheduler_pb2.RwkvCurveSources
        ) -> None:
            stored.append(message)

    reviewer = SimpleNamespace(
        mw=SimpleNamespace(col=SimpleNamespace(_backend=ColBackend()))
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"sha256": "abc"}
    )
    writer = rwkv_scheduler._RwkvCurveSourceWriter(reviewer)
    for review_ids, sources in (([11, 12], b"aabb"), ([13], b"cc")):
        writer(
            rwkv_scheduler.RwkvCurveSources(
                review_ids=review_ids, sources=sources, width=2, format=1, kernel=4
            )
        )
    writer.flush()
    assert len(stored) == 1
    assert (stored[0].tag.model, stored[0].tag.format, stored[0].tag.kernel) == (
        "abc",
        1,
        4,
    )
    assert list(stored[0].revlog_ids) == [11, 12, 13]
    assert (stored[0].width, stored[0].sources) == (2, b"aabbcc")
    assert writer.written == 3

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", lambda: None)
    writer = rwkv_scheduler._RwkvCurveSourceWriter(reviewer)
    writer(
        rwkv_scheduler.RwkvCurveSources(
            review_ids=[14], sources=b"dd", width=2, format=1, kernel=4
        )
    )
    writer.flush()
    assert len(stored) == 1


def test_rust_runtime_hands_each_chunks_curve_sources_with_review_ids() -> None:
    """Pins spec/ui.md#ui.card-info-rwkv-curve: the replay records each
    answered review's source and hands it over under its review id; the
    recording stops when the replay ends."""
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    class Process:
        def __init__(self) -> None:
            self.recording: list[bool] = []
            self.calls = 0

        def record_curve_sources(self, on: bool) -> None:
            self.recording.append(on)

        def warm_up_reviews_packed(
            self, reviews: bytes, record_predictions: bool
        ) -> list[tuple[int, float, float | None]]:
            self.calls += 1
            return []

        def take_curve_sources(self) -> tuple[bytes, bytes, int]:
            # the first review of each chunk only
            return struct.pack("<I", 0), bytes([self.calls, self.calls]), 2

        def curve_source_tag(self) -> tuple[int, int, int]:
            return 1, 1, 2

    process = Process()
    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = process
    handed: list[rwkv_scheduler.RwkvCurveSources] = []

    runtime.warm_up_reviews(
        [
            _warm_up_review_input(card_id=1, note_id=10, ease=2),
            _warm_up_review_input(card_id=2, note_id=20, ease=3),
        ],
        review_ids=[101, 102],
        prediction_recorder=lambda review_id, retrievability: None,
        curve_source_recorder=handed.append,
        return_snapshot=False,
    )

    # on for each batch and off again after it, so the recording is never
    # left on while the runtime is free between two batches; off at the end
    assert process.recording == [True, False] * process.calls
    assert process.recording[-1] is False
    assert [(list(batch.review_ids), batch.sources) for batch in handed] == [
        ([101], b"\x01\x01"),
        ([102], b"\x02\x02"),
    ]
    assert {(batch.width, batch.format, batch.kernel) for batch in handed} == {
        (2, 1, 1)
    }


def test_live_answer_saves_its_curve_source_under_its_review_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-rwkv-curve: a live answer's source is
    saved under the answer's own review, the card's newest answered one."""
    saved: list[rwkv_scheduler.RwkvCurveSources] = []

    class Writer:
        def __init__(self, reviewer: object) -> None:
            pass

        def __call__(self, sources: rwkv_scheduler.RwkvCurveSources) -> None:
            saved.append(sources)

        def flush(self) -> None:
            pass

    class Backend:
        def take_curve_sources(self) -> tuple[list[int], bytes, int]:
            return [0, 0], b"aabb", 2

        def curve_source_tag(self) -> tuple[int, int]:
            return 1, 1

    queries: list[tuple[str, tuple[object, ...]]] = []

    class Db:
        def scalar(self, sql: str, *args: object) -> int:
            queries.append((sql, args))
            return 777

    monkeypatch.setattr(rwkv_scheduler, "_RwkvCurveSourceWriter", Writer)
    sources = rwkv_scheduler._take_curve_sources(Backend())
    assert sources is not None
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=Db())))
    rwkv_scheduler._save_answered_curve_source(reviewer, 42, sources)

    # the last source recorded is the answer's own
    assert [(list(batch.review_ids), batch.sources) for batch in saved] == [
        ([777], b"bb")
    ]
    assert queries[0][1] == (42,)
    assert "ease > 0" in queries[0][0]


def test_rwkv_card_info_curve_gives_the_recall_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-one-algorithm"""
    grid = rwkv_scheduler.RWKV_CARD_INFO_CURVE_DAYS

    class Backend(_CardCurveBackend):
        def card_curve(
            self, card_id: int, elapsed_days: Sequence[float]
        ) -> tuple[list[float], float]:
            self.calls.append((card_id, tuple(elapsed_days)))
            return [1.0 - day / 100 for day in elapsed_days], 3.25

    backend = Backend(None)
    _card_curve_ready(monkeypatch, backend)

    curve = rwkv_scheduler.rwkv_card_info_curve(
        object(), SimpleNamespace(id=42), elapsed_days=2.5
    )

    assert curve is not None
    # one call: the drawn points, then the time since the last review
    assert backend.calls == [(42, (*grid, 2.5))]
    assert curve.elapsed_days == grid and len(curve.recall) == len(grid)
    assert curve.current_recall == pytest.approx(0.975)
    # without the elapsed time there is no recall now
    assert (
        rwkv_scheduler.rwkv_card_info_curve(
            object(), SimpleNamespace(id=42)
        ).current_recall
        is None
    )


@pytest.mark.parametrize("curve_preset", [True, False])
def test_rwkv_card_info_curve_is_none_without_a_curve(
    monkeypatch: pytest.MonkeyPatch, curve_preset: bool
) -> None:
    backend = _CardCurveBackend(None)
    _card_curve_ready(monkeypatch, backend, curve_preset=curve_preset)

    assert rwkv_scheduler.rwkv_card_info_curve(object(), SimpleNamespace(id=42)) is None
    # a card of another algorithm never asks RWKV
    assert bool(backend.calls) == curve_preset
    # RWKV answered: the card simply has no curve, so card info does not ask
    # again (spec ui.card-info-curve-messages)
    result = rwkv_scheduler.rwkv_card_info_curve_result(
        object(), SimpleNamespace(id=42)
    )
    assert result.curve is None and not result.pending


def test_rwkv_card_info_curve_result_is_pending_while_rwkv_is_not_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.card-info-curve-messages"""
    from contextlib import contextmanager

    backend = _CardCurveBackend((tuple([1.0]), 3.25))
    _card_curve_ready(monkeypatch, backend)

    # 1. the state is still loading
    monkeypatch.setattr(
        rwkv_scheduler,
        "_prepare_reviewer_backend_for_card_info",
        lambda reviewer: False,
    )
    result = rwkv_scheduler.rwkv_card_info_curve_result(
        object(), SimpleNamespace(id=42)
    )
    assert result.curve is None and result.pending

    # 2. the state is there but carries no token yet
    _card_curve_ready(monkeypatch, backend)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_capture_reviewer_backend_prediction_state_token",
        lambda reviewer, expected_backend: None,
    )
    result = rwkv_scheduler.rwkv_card_info_curve_result(
        object(), SimpleNamespace(id=42)
    )
    assert result.curve is None and result.pending

    # 3. another thread holds the state
    _card_curve_ready(monkeypatch, backend)

    @contextmanager
    def busy(**_kwargs: Any) -> Iterator[object]:
        yield None

    monkeypatch.setattr(rwkv_scheduler, "_try_reviewer_backend_prediction_access", busy)
    result = rwkv_scheduler.rwkv_card_info_curve_result(
        object(), SimpleNamespace(id=42)
    )
    assert result.curve is None and result.pending
    assert not backend.calls


def _stats_reuse_scaffold(
    days_elapsed: int = 42,
) -> tuple[Any, SimpleNamespace]:
    """A collection and an RWKV backend for the score-reuse tests
    (spec ui.stats-rwkv-scores-kept)."""

    class Backend:
        def __init__(self) -> None:
            self.predicted_card_ids: list[int] = []

        def predict_review(
            self,
            *,
            reviewer: object,
            card: object,
        ) -> RwkvReviewPrediction:
            self.predicted_card_ids.append(card.id)
            return RwkvReviewPrediction(retrievability=0.75)

        def review_answered(self, *, reviewer: object, card: object, ease: int) -> None:
            raise AssertionError("unexpected answer update")

    class Decks:
        def config_dict_for_deck_id(self, deck_id: int) -> dict[str, object]:
            assert deck_id == 100
            return {"id": 1000, "rwkvReviewEnabled": True}

    class Scheduler:
        def __init__(self) -> None:
            self.days_elapsed = days_elapsed

        def _timing_today(self) -> SimpleNamespace:
            return SimpleNamespace(
                days_elapsed=self.days_elapsed,
                next_day_at=(self.days_elapsed + 1) * 86_400,
            )

    class DB:
        def all(self, sql: str, *args: object) -> list[tuple[object, ...]]:
            assert args == ()
            if "from revlog" in sql:
                return []
            return [(1, 10, 100, 0, 2, 2, 50, 0, 4, 2500, 5, 1, "")]

    class Collection:
        def __init__(self, rpc: _RwkvQueueScoreRpc) -> None:
            self._backend = rpc
            self.db = DB()
            self.decks = Decks()
            self.sched = Scheduler()

        def find_cards(self, search: str, order: bool = False) -> list[int]:
            return [1]

    backend = Backend()
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=Collection(_RwkvQueueScoreRpc())))
    return backend, reviewer


def test_prepare_stats_retrievability_scores_reuses_published_scores() -> None:
    backend, reviewer = _stats_reuse_scaffold()
    previous_backend = set_reviewer_backend(backend)
    rwkv_scheduler.forget_rwkv_stats_scores()
    try:
        first = prepare_stats_retrievability_scores(reviewer, "rated:7")
        second = prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)
        rwkv_scheduler.forget_rwkv_stats_scores()

    assert first == rwkv_scheduler.RwkvStatsPreparationStatus.READY
    assert second == rwkv_scheduler.RwkvStatsPreparationStatus.READY
    # the second request is the Stats page switching mode or period: it must
    # not score the search again
    assert backend.predicted_card_ids == [1]


def test_prepare_stats_retrievability_scores_scores_again_for_another_search() -> None:
    backend, reviewer = _stats_reuse_scaffold()
    previous_backend = set_reviewer_backend(backend)
    rwkv_scheduler.forget_rwkv_stats_scores()
    try:
        prepare_stats_retrievability_scores(reviewer, "rated:7")
        prepare_stats_retrievability_scores(reviewer, "deck:current")
        prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)
        rwkv_scheduler.forget_rwkv_stats_scores()

    assert backend.predicted_card_ids == [1, 1, 1]


def test_prepare_stats_retrievability_scores_reuse_ends_with_the_time_tolerance(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-r-freshness: a kept map stands
    only as long as the shortest time tolerance of its cards. The scaffold's
    collection has no review, so its cards get the longest, an hour."""
    backend, reviewer = _stats_reuse_scaffold()
    previous_backend = set_reviewer_backend(backend)
    rwkv_scheduler.forget_rwkv_stats_scores()
    clock = [1_000_000.0]
    monkeypatch.setattr(rwkv_scheduler.time, "time", lambda: clock[0])
    try:
        prepare_stats_retrievability_scores(reviewer, "rated:7")
        clock[0] += 30 * 60
        prepare_stats_retrievability_scores(reviewer, "rated:7")
        assert backend.predicted_card_ids == [1]
        clock[0] += 31 * 60
        prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)
        rwkv_scheduler.forget_rwkv_stats_scores()

    assert backend.predicted_card_ids == [1, 1]


def test_rwkv_scores_fresh_until_takes_the_shortest_tolerance_of_the_cards() -> None:
    """Pins spec/scheduling.md#sched.rwkv-r-freshness."""

    def inputs(*elapsed_seconds: int) -> list[tuple[int, Any]]:
        return [
            (
                index,
                replace(
                    _rwkv_review_input(card_id=index, note_id=index),
                    current_elapsed_seconds=elapsed,
                ),
            )
            for index, elapsed in enumerate(elapsed_seconds, start=1)
        ]

    fresh_until = rwkv_scheduler._rwkv_scores_fresh_until
    day = 86_400
    assert fresh_until(100.0, inputs(30 * day, 5 * 3600)) == 100.0 + 600
    assert fresh_until(100.0, inputs(30 * day, 30 * 60)) == 100.0 + 60
    # a card reviewed under ten minutes ago: the map is never reused
    assert fresh_until(100.0, inputs(30 * day, 5 * 60)) == 100.0
    assert fresh_until(100.0, inputs(30 * day, 3 * day)) == 100.0 + 3600


def test_prepare_stats_retrievability_scores_scores_again_after_a_new_day() -> None:
    backend, reviewer = _stats_reuse_scaffold()
    previous_backend = set_reviewer_backend(backend)
    rwkv_scheduler.forget_rwkv_stats_scores()
    try:
        prepare_stats_retrievability_scores(reviewer, "rated:7")
        reviewer.mw.col.sched.days_elapsed += 1
        prepare_stats_retrievability_scores(reviewer, "rated:7")
    finally:
        set_reviewer_backend(previous_backend)
        rwkv_scheduler.forget_rwkv_stats_scores()

    assert backend.predicted_card_ids == [1, 1]


def _stats_curve_input_build(count: int) -> Any:
    """An input build of `count` review-ready query inputs."""

    inputs = [
        (
            card_id,
            replace(
                _rwkv_review_input(card_id=card_id, note_id=card_id * 10),
                current_elapsed_days=7,
            ),
        )
        for card_id in range(1, count + 1)
    ]
    return rwkv_scheduler.RwkvReviewInputBatchBuild(
        inputs_by_batch_size={512: inputs},
        loaded_rows=count,
        parsed_cards=count,
        cards_with_state=count,
        disabled_config_cards=0,
        eligible_cards=count,
        deck_configs=1,
        preset_elapsed_ms=0.0,
        load_elapsed_ms=0.0,
        candidate_elapsed_ms=0.0,
    )


def _patch_stats_search_scaffold(
    monkeypatch: pytest.MonkeyPatch,
    input_build: Any,
) -> None:
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_input_batches_for_search",
        lambda **_kwargs: input_build,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_curve_enabled_input_build",
        lambda _reviewer, build: build,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_fresh_rwkv_review_queue_score_map",
        lambda _reviewer: {},
    )


def _patch_stored_curve_route(
    monkeypatch: pytest.MonkeyPatch,
    *,
    curve_retrievabilities: Callable[[int], list[float]],
    on_batch: Callable[[Sequence[tuple[int, RwkvReviewInput]]], None] | None = None,
) -> list[int]:
    """Stand in for the stored-curve lookup; returns the batch sizes the
    rating head was asked to score."""

    def curve_route(
        inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]],
        **_kwargs: Any,
    ) -> list[tuple[int, float]]:
        if on_batch is not None:
            on_batch(inputs_by_card_id)
        return list(
            zip(
                (card_id for card_id, _ in inputs_by_card_id),
                curve_retrievabilities(len(inputs_by_card_id)),
            )
        )

    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_stored_curve_retrievabilities_for_inputs", curve_route
    )
    rating_head_batches: list[int] = []

    def rating_head(
        inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]], **_kwargs: Any
    ) -> list[tuple[int, float]]:
        rating_head_batches.append(len(inputs_by_card_id))
        return [(card_id, 0.7) for card_id, _ in inputs_by_card_id]

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_review_scores_for_inputs", rating_head)
    return rating_head_batches


def _rwkv_curve_by_formula(weights: Sequence[float], elapsed_seconds: float) -> float:
    """rslib's `predict_curve`, written out apart from the code under test:
    128 decays 0.9 ** (t / s), the scales spread by linspace_exp."""

    elapsed_seconds = max(elapsed_seconds, 1.0)
    raw = 0.0
    for index, weight in enumerate(weights):
        s_space = 0.1 + (math.exp(18.5 * index / 127) - 1.0) * math.exp(22.0 - 18.5)
        raw += weight * 0.9 ** (elapsed_seconds / s_space)
    return 1e-5 + (1.0 - 2e-5) * raw


def _packed_rwkv_curves(curves: Mapping[int, Sequence[float]]) -> bytes:
    return b"".join(
        struct.pack("<I", len(weights)) + struct.pack(f"<{len(weights)}f", *weights)
        for weights in curves.values()
    )


def test_rwkv_curve_r_is_the_stored_curve_now(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.rwkv-curve-r-stored-curve: a card's RWKV-Curve R is
    the curve stored at its last answered review, at the time since that
    review; RWKV's shared (deck, preset, global) state moving on after that
    review does not move it; a card with no stored curve gets no value, and
    no other value stands in for it."""

    build = _stats_curve_input_build(3)
    # card 1: 7 days; card 2: 90 seconds, so the seconds (not the days) are
    # the elapsed time; card 3: RWKV stored no curve for it
    inputs = build.inputs_by_batch_size[512]
    inputs[1] = (
        2,
        replace(inputs[1][1], current_elapsed_days=0, current_elapsed_seconds=90),
    )
    _patch_stats_search_scaffold(monkeypatch, build)
    # float32 weights, exactly as RWKV stores them
    stored = {
        1: list(array("f", [0.0] * 60 + [0.5] + [0.0] * 19 + [0.5] + [0.0] * 47)),
        2: list(array("f", [0.25] * 4 + [0.0] * 124)),
    }
    query_pass_value = [0.61]

    def query_pass(*_args: Any, **_kwargs: Any) -> Any:
        # a fresh query of each card reads the current deck, preset and
        # global states: the value must not come from it
        raise AssertionError("RWKV-Curve's R must not come from a query pass")

    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_review_predictions_for_inputs", query_pass
    )
    rating_head_calls: list[int] = []

    def rating_head(
        inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]], **_kwargs: Any
    ) -> list[tuple[int, float]]:
        rating_head_calls.append(len(inputs_by_card_id))
        return [(card_id, query_pass_value[0]) for card_id, _ in inputs_by_card_id]

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_review_scores_for_inputs", rating_head)

    def card_curve_weights(card_ids: Sequence[int]) -> tuple[list[int], bytes]:
        held = {card_id: stored[card_id] for card_id in card_ids if card_id in stored}
        return list(held), _packed_rwkv_curves(held)

    backend = SimpleNamespace(
        cached_review_input_predictions=lambda _inputs: None,
        card_curve_weights=card_curve_weights,
    )
    previous_backend = set_reviewer_backend(backend)  # type: ignore[arg-type]
    try:
        first = rwkv_scheduler._rwkv_stats_graph_scores_for_search(
            reviewer=SimpleNamespace(),
            search="deck:current",
            prepare_curve_retrievability=True,
            prepare_instant_retrievability=False,
        )
        # other cards of the deck are answered: the shared states move on,
        # and a query pass would now give another value; cards 1 and 2 were
        # not answered, so their stored curves stay as they were
        query_pass_value[0] = 0.2
        second = rwkv_scheduler._rwkv_stats_graph_scores_for_search(
            reviewer=SimpleNamespace(),
            search="deck:current",
            prepare_curve_retrievability=True,
            prepare_instant_retrievability=False,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert first is not None and second is not None
    expected = {
        1: _rwkv_curve_by_formula(stored[1], 7 * 86_400),
        2: _rwkv_curve_by_formula(stored[2], 90),
    }
    assert dict(first.curve_scores) == pytest.approx(expected, rel=1e-12)
    assert first.curve_scores == second.curve_scores
    # card 3 has no stored curve: no value at all, not a stand-in
    assert 3 not in dict(first.curve_scores)
    # nothing asked for RWKV-Instant's rating head, so it did not run
    assert rating_head_calls == []
    assert first.scores == []


def test_rwkv_curve_r_publishes_cards_without_the_rating_head() -> None:
    """The map carries a card RWKV-Curve has a value for even when the rating
    head did not score it; the rating-head field stays absent."""

    calls: list[dict[str, Any]] = []
    backend = SimpleNamespace(
        set_rwkv_stats_graph_scores_raw=_recording_stats_scores(
            lambda **kwargs: calls.append(kwargs)
        )
    )
    rwkv_scheduler._set_rwkv_stats_graph_scores(
        SimpleNamespace(),
        "deck:current",
        [(2, 0.7)],
        curve_retrievabilities_by_card_id={1: 0.8, 2: 0.6},
        collection_backend=backend,
    )

    (call,) = calls
    by_card = {score.card_id: score for score in call["scores"]}
    assert set(by_card) == {1, 2}
    assert not by_card[1].HasField("retrievability")
    assert by_card[1].curve_retrievability == pytest.approx(0.8)
    assert by_card[2].retrievability == pytest.approx(0.7)
    assert by_card[2].curve_retrievability == pytest.approx(0.6)


def test_rwkv_curve_r_request_runs_the_rating_head_only_for_its_readers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A request for RWKV-Curve's R alone (the Stats graph, a Browser
    prop:rwkv-curve:r search) does not run RWKV-Instant's rating head; a
    request that also reads the head (prop:rwkv:r, a filtered deck ordered
    by retrievability) still gets it."""

    _patch_stats_search_scaffold(monkeypatch, _stats_curve_input_build(2))
    rating_head_batches = _patch_stored_curve_route(
        monkeypatch, curve_retrievabilities=lambda count: [0.6] * count
    )
    backend = SimpleNamespace(cached_review_input_predictions=lambda _inputs: None)
    previous_backend = set_reviewer_backend(backend)  # type: ignore[arg-type]
    try:
        curve_only = rwkv_scheduler._rwkv_stats_graph_scores_for_search(
            reviewer=SimpleNamespace(),
            search="deck:current",
            prepare_curve_retrievability=True,
            prepare_instant_retrievability=False,
        )
        assert rating_head_batches == []
        with_head = rwkv_scheduler._rwkv_stats_graph_scores_for_search(
            reviewer=SimpleNamespace(),
            search="deck:current",
            prepare_curve_retrievability=True,
            prepare_instant_retrievability=True,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert curve_only is not None and with_head is not None
    assert curve_only.scores == []
    assert curve_only.curve_scores == [(1, 0.6), (2, 0.6)]
    assert rating_head_batches == [2]
    assert with_head.scores == [(1, 0.7), (2, 0.7)]
    assert with_head.curve_scores == [(1, 0.6), (2, 0.6)]


def test_prepare_stats_scores_asks_for_the_rating_head_only_when_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[bool] = []

    def scorer(*, prepare_instant_retrievability: bool, **_kwargs: Any) -> None:
        seen.append(prepare_instant_retrievability)

    backend, reviewer = _stats_reuse_scaffold()
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_stats_graph_scores_for_search", scorer)
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_stats_graph_scores", lambda **_: [])
    previous_backend = set_reviewer_backend(backend)
    try:
        for search, curve in (
            ("deck:current", True),  # the Stats graph under RWKV-Curve
            ("prop:rwkv-curve:r<0.9", False),  # a Browser search
            ("prop:rwkv-curve:r<0.9 prop:rwkv:r>0.5", False),
            ("deck:current", False),  # RWKV-Instant's Stats graph
        ):
            rwkv_scheduler.forget_rwkv_stats_scores()
            prepare_stats_retrievability_scores(
                reviewer, search, prepare_curve_retrievability=curve
            )
    finally:
        set_reviewer_backend(previous_backend)
        rwkv_scheduler.forget_rwkv_stats_scores()

    assert seen == [False, False, True, True]


def test_stats_curve_due_reads_the_stored_curve_interval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.rwkv-curve-r-stored-curve: `is:rwkv-curve:due` takes
    the current interval of the curve stored at the card's last answered
    review, the reschedule's interval; it never runs a query pass. Without
    stored-curve intervals no card is curve due."""

    _patch_stats_search_scaffold(monkeypatch, _stats_curve_input_build(1))
    _patch_stored_curve_route(
        monkeypatch, curve_retrievabilities=lambda count: [0.55] * count
    )

    def query_pass(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the curve-due flags must not read a query curve")

    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_review_predictions_for_inputs", query_pass
    )
    stored_intervals: list[object] = [
        [RwkvReviewPrediction(curve_retrievability=0.55, current_interval=5)]
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_review_current_interval_predictions_for_inputs",
        lambda _inputs, **_kwargs: stored_intervals[0],
    )

    backend = SimpleNamespace(cached_review_input_predictions=lambda _inputs: None)
    previous_backend = set_reviewer_backend(backend)  # type: ignore[arg-type]
    try:
        result = rwkv_scheduler._rwkv_stats_graph_scores_for_search(
            reviewer=SimpleNamespace(),
            search="is:rwkv-curve:due",
            prepare_curve_due=True,
            prepare_curve_retrievability=True,
        )
        stored_intervals[0] = rwkv_scheduler._RESIDENT_INTERVALS_UNAVAILABLE
        unavailable = rwkv_scheduler._rwkv_stats_graph_scores_for_search(
            reviewer=SimpleNamespace(),
            search="is:rwkv-curve:due",
            prepare_curve_due=True,
            prepare_curve_retrievability=True,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert result is not None
    assert result.curve_due_card_ids == frozenset({1})
    assert result.curve_scores == [(1, 0.55)]
    assert unavailable is not None
    assert unavailable.curve_due_card_ids == frozenset()


def test_backend_resident_curve_retrievability_requires_runtime_support() -> None:
    runtime = _SharedReviewRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    review_input = _rwkv_review_input(card_id=1, note_id=10)

    # no runtime support -> None, so the caller falls back to the full path
    assert not backend.supports_resident_curve_retrievability
    assert (
        backend.predict_curve_retrievability_inputs_from_warm_up([review_input]) is None
    )

    def predict_curve_retrievability_many_from_warm_up(
        review_inputs: list[RwkvReviewInput],
    ) -> list[float | None]:
        assert review_inputs == [review_input, review_input]
        return [0.42, None]

    runtime.predict_curve_retrievability_many_from_warm_up = (  # type: ignore[attr-defined]
        predict_curve_retrievability_many_from_warm_up
    )
    assert backend.supports_resident_curve_retrievability
    assert backend.predict_curve_retrievability_inputs_from_warm_up(
        [review_input, review_input]
    ) == [0.42, None]
    assert backend.predict_curve_retrievability_inputs_from_warm_up([]) == []


def test_rust_runtime_curve_retrievability_keeps_none() -> None:
    from aqt.rwkv_srs_benchmark import _RustRwkvRuntime

    rows: list[tuple[object, ...]] = []

    def predict_curve_retrievability_many_from_warm_up(
        batch: list[tuple[object, ...]],
    ) -> list[float | None]:
        rows.extend(batch)
        return [0.42, None]

    runtime = _RustRwkvRuntime.__new__(_RustRwkvRuntime)
    runtime._process = SimpleNamespace(
        predict_curve_retrievability_many_from_warm_up=(
            predict_curve_retrievability_many_from_warm_up
        )
    )
    inputs = [
        _rwkv_review_input(card_id=1, note_id=10),
        _rwkv_review_input(card_id=2, note_id=20),
    ]

    outputs = runtime.predict_curve_retrievability_many_from_warm_up(inputs)

    assert len(rows) == 2 and rows[0][0] == 1 and rows[1][0] == 2
    assert outputs == [0.42, None]


def test_cancelled_stats_scoring_stops_at_the_next_batch_and_frees_the_lock(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.stats-scoring-cancelled"""

    _patch_stats_search_scaffold(monkeypatch, _stats_curve_input_build(6))
    monkeypatch.setattr(rwkv_scheduler, "_RWKV_REVIEW_RESCHEDULE_BATCH_SIZE", 2)
    scored_batches: list[int] = []

    def on_batch(inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]]) -> None:
        scored_batches.append(len(inputs_by_card_id))
        # the Stats window closes while the first batch runs
        rwkv_scheduler.cancel_stats_scoring()

    _patch_stored_curve_route(
        monkeypatch,
        curve_retrievabilities=lambda count: [0.6] * count,
        on_batch=on_batch,
    )

    backend = SimpleNamespace(cached_review_input_predictions=lambda _inputs: None)
    previous_backend = set_reviewer_backend(backend)  # type: ignore[arg-type]
    generation = rwkv_scheduler._rwkv_stats_scoring_generation_now()
    try:
        with pytest.raises(rwkv_scheduler._RwkvStatsScoringCancelled):
            rwkv_scheduler._rwkv_stats_graph_scores_for_search(
                reviewer=SimpleNamespace(),
                search="deck:current",
                prepare_curve_retrievability=True,
                cancel_generation=generation,
            )
    finally:
        set_reviewer_backend(previous_backend)

    # it stopped at the boundary after the first batch, not after all three
    assert scored_batches == [2]
    # the boundary is outside the RWKV lock, so the lock is free again
    assert rwkv_scheduler._reviewer_backend_execution_lock.acquire(blocking=False)
    rwkv_scheduler._reviewer_backend_execution_lock.release()


def test_stats_scoring_without_a_cancel_generation_is_never_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A Browser search or a filtered deck asks for the same scores; closing
    the Stats window must not stop their work."""

    _patch_stats_search_scaffold(monkeypatch, _stats_curve_input_build(4))
    monkeypatch.setattr(rwkv_scheduler, "_RWKV_REVIEW_RESCHEDULE_BATCH_SIZE", 2)
    scored_batches: list[int] = []

    def on_batch(inputs_by_card_id: Sequence[tuple[int, RwkvReviewInput]]) -> None:
        scored_batches.append(len(inputs_by_card_id))
        rwkv_scheduler.cancel_stats_scoring()

    _patch_stored_curve_route(
        monkeypatch,
        curve_retrievabilities=lambda count: [0.6] * count,
        on_batch=on_batch,
    )

    backend = SimpleNamespace(cached_review_input_predictions=lambda _inputs: None)
    previous_backend = set_reviewer_backend(backend)  # type: ignore[arg-type]
    try:
        result = rwkv_scheduler._rwkv_stats_graph_scores_for_search(
            reviewer=SimpleNamespace(),
            search="deck:current",
            prepare_curve_retrievability=True,
        )
    finally:
        set_reviewer_backend(previous_backend)

    assert scored_batches == [2, 2]
    assert result is not None and len(result.curve_scores) == 4


def _cancelling_stats_scorer(monkeypatch: pytest.MonkeyPatch) -> list[int | None]:
    """Make the search scoring stop the way a closed Stats window stops it."""

    seen: list[int | None] = []

    def scorer(*, cancel_generation: int | None = None, **_kwargs: Any) -> None:
        seen.append(cancel_generation)
        rwkv_scheduler.cancel_stats_scoring()
        rwkv_scheduler._raise_if_stats_scoring_cancelled(cancel_generation)
        raise AssertionError("the scoring should have stopped")

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_stats_graph_scores_for_search", scorer)
    return seen


def test_prepare_stats_retrievability_scores_stop_when_the_stats_window_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.stats-scoring-cancelled"""

    backend, reviewer = _stats_reuse_scaffold()
    seen = _cancelling_stats_scorer(monkeypatch)
    published: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_set_rwkv_stats_graph_scores",
        lambda *args, **kwargs: published.append(args),
    )
    previous_backend = set_reviewer_backend(backend)
    rwkv_scheduler.forget_rwkv_stats_scores()
    try:
        status = prepare_stats_retrievability_scores(
            reviewer,
            "deck:current",
            cancel_when_stats_closes=True,
        )
    finally:
        set_reviewer_backend(previous_backend)
        rwkv_scheduler.forget_rwkv_stats_scores()

    assert len(seen) == 1 and seen[0] is not None
    assert status == rwkv_scheduler.RwkvStatsPreparationStatus.FAILED
    # no half-published map, and the fallback scoring never ran either
    assert published == []
    assert backend.predicted_card_ids == []


def test_cancelled_stats_scoring_drops_the_kept_score_memo(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.stats-scoring-cancelled"""

    backend, reviewer = _stats_reuse_scaffold()
    previous_backend = set_reviewer_backend(backend)
    rwkv_scheduler.forget_rwkv_stats_scores()
    try:
        prepare_stats_retrievability_scores(reviewer, "rated:7")
        assert backend.predicted_card_ids == [1]
        with monkeypatch.context() as cancelled:
            _cancelling_stats_scorer(cancelled)
            assert (
                prepare_stats_retrievability_scores(
                    reviewer,
                    "deck:current",
                    cancel_when_stats_closes=True,
                )
                == rwkv_scheduler.RwkvStatsPreparationStatus.FAILED
            )
        # the memo is gone, so the next request scores again instead of
        # reusing a map the cancelled job never published
        assert (
            prepare_stats_retrievability_scores(reviewer, "rated:7")
            == rwkv_scheduler.RwkvStatsPreparationStatus.READY
        )
    finally:
        set_reviewer_backend(previous_backend)
        rwkv_scheduler.forget_rwkv_stats_scores()

    assert backend.predicted_card_ids == [1, 1]


def test_stats_scoring_after_a_cancel_runs_to_the_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/ui.md#ui.stats-scoring-cancelled"""

    backend, reviewer = _stats_reuse_scaffold()
    previous_backend = set_reviewer_backend(backend)
    rwkv_scheduler.forget_rwkv_stats_scores()
    try:
        with monkeypatch.context() as cancelled:
            _cancelling_stats_scorer(cancelled)
            prepare_stats_retrievability_scores(
                reviewer,
                "deck:current",
                cancel_when_stats_closes=True,
            )
        # the window opens again: the new request starts from the new
        # generation, so the earlier cancel does not stop it
        status = prepare_stats_retrievability_scores(
            reviewer,
            "deck:current",
            cancel_when_stats_closes=True,
        )
    finally:
        set_reviewer_backend(previous_backend)
        rwkv_scheduler.forget_rwkv_stats_scores()

    assert status == rwkv_scheduler.RwkvStatsPreparationStatus.READY
    assert backend.predicted_card_ids == [1]


class _StartupTaskman:
    """Records which of the two paths the start-up work took: a progress
    window, or the background with no window at all."""

    def __init__(self) -> None:
        self.windows: list[dict[str, object]] = []
        self.background_runs = 0
        self.background_uses_collection: list[bool] = []

    def run_on_main(self, callback: Callable[[], None]) -> None:
        callback()

    def with_progress(
        self,
        task: Callable[[], object],
        on_done: Callable[[Future[object]], None],
        **kwargs: object,
    ) -> None:
        self.windows.append(kwargs)
        self._run(task, on_done)

    def run_in_background(
        self,
        task: Callable[[], object],
        on_done: Callable[[Future[object]], None],
        *,
        uses_collection: bool = True,
    ) -> None:
        self.background_runs += 1
        self.background_uses_collection.append(uses_collection)
        self._run(task, on_done)

    def _run(
        self,
        task: Callable[[], object],
        on_done: Callable[[Future[object]], None],
    ) -> None:
        future: Future[object] = Future()
        try:
            future.set_result(task())
        except Exception as exc:
            future.set_exception(exc)
        on_done(future)


# Pins spec/scheduling.md#sched.rwkv-startup-no-window: opening a profile
# opens no progress window and leaves the main window alone.
def test_the_startup_restore_opens_no_window(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    taskman = _StartupTaskman()
    progress_updates: list[object] = []
    profile = tmp_path / "converted"
    _state_store_at_schema(
        profile, rwkv_scheduler._RWKV_STATE_CACHE_STORE_SCHEMA_VERSION
    )
    mw = SimpleNamespace(
        taskman=taskman,
        progress=SimpleNamespace(
            update=lambda **kwargs: progress_updates.append(kwargs)
        ),
        pm=SimpleNamespace(profileFolder=lambda: str(profile)),
    )
    reported: list[object] = []

    def load(_mw: object, *, progress: object = None) -> bool:
        reported.append(progress)
        return True

    monkeypatch.setattr(rwkv_scheduler, "load_rwkv_state_cache", load)

    rwkv_scheduler.load_rwkv_state_cache_with_progress(mw)

    assert taskman.windows == []
    assert taskman.background_runs == 1
    # and off the one collection worker, so a click does not queue behind the
    # restore (report B-011); the collection-use count is kept by hand instead
    assert taskman.background_uses_collection == [False]
    # nothing reports to a window that is not there
    assert reported == [None]
    assert progress_updates == []
    assert rwkv_scheduler.rwkv_state_cache_loading(mw) is False


# Pins spec/scheduling.md#sched.rwkv-startup-no-window and
# #sched.rwkv-state-cache-startup-build: the build start-up runs by itself
# gets no window either, while a build a button starts keeps one.
def test_the_startup_build_opens_no_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # a quiet build runs in the background; a build a button starts still
    # opens its window
    taskman = _StartupTaskman()
    mw = SimpleNamespace(taskman=taskman)
    monkeypatch.setattr(
        rwkv_scheduler,
        "warm_up_rwkv_state",
        lambda _mw, **_kwargs: False,
    )
    monkeypatch.setattr("aqt.utils.tooltip", lambda *args, **kwargs: None)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_finish_rwkv_state_cache_operation",
        lambda _mw, **_kwargs: None,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_tr",
        lambda: SimpleNamespace(
            qt_misc_review_history_reading=lambda: "Reading",
            qt_misc_review_history_title=lambda: "Getting Ready",
            qt_misc_review_history_failed=lambda: "failed",
            qt_misc_review_history_ready=lambda: "ready",
        ),
    )

    rwkv_scheduler.build_rwkv_state_cache_with_progress(mw, quiet=True)
    assert (taskman.windows, taskman.background_runs) == ([], 1)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(mw)
    assert (len(taskman.windows), taskman.background_runs) == (1, 1)

    # and start-up asks for the quiet one
    quiet_flags: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "build_rwkv_state_cache_with_progress",
        lambda _mw, **kwargs: quiet_flags.append(kwargs.get("quiet")),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "configure_reviewer_backend_from_environment",
        lambda: True,
    )
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_resident_state_ready", lambda _mw: False)
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_startup_build_started", False)

    rwkv_scheduler._start_rwkv_state_cache_build(mw)

    assert quiet_flags == [True]


# Pins spec/scheduling.md#sched.rwkv-startup-no-window: card info is built
# once when it opens, so its "being computed" message would stay until the
# user picked another card.
def test_open_card_info_is_drawn_again_when_the_rwkv_state_is_ready() -> None:
    from aqt.browser.card_info import CardInfoDialog

    class _OpenCardInfo(CardInfoDialog):
        def __init__(self) -> None:  # no Qt dialog, no webview
            self.redraws = 0
            self.web = object()
            self._card_id = 7

        def isVisible(self) -> bool:
            return True

        def redraw(self) -> None:
            self.redraws += 1

    class _ClosedCardInfo(_OpenCardInfo):
        def isVisible(self) -> bool:
            return False

    opened = _OpenCardInfo()
    closed = _ClosedCardInfo()
    other = SimpleNamespace(isVisible=lambda: True)
    mw = SimpleNamespace(
        app=SimpleNamespace(topLevelWidgets=lambda: [other, opened, closed])
    )

    rwkv_scheduler._redraw_open_card_info(mw)

    assert (opened.redraws, closed.redraws) == (1, 0)


def _state_store_at_schema(profile_folder: Path, version: int) -> None:
    cache_dir = profile_folder / rwkv_scheduler._RWKV_STATE_CACHE_DIR
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_STORE_FILE
    connection = sqlite3.connect(path)
    try:
        connection.execute(f"pragma user_version = {version}")
        connection.commit()
    finally:
        connection.close()


def _startup_window(
    monkeypatch: pytest.MonkeyPatch,
    profile_folder: Path,
) -> dict[str, object] | None:
    """The kwargs of the progress window the start-up opened, or None where
    it opened none."""
    taskman = _StartupTaskman()
    mw = SimpleNamespace(
        taskman=taskman,
        progress=SimpleNamespace(update=lambda **_kwargs: None),
        pm=SimpleNamespace(profileFolder=lambda: str(profile_folder)),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "load_rwkv_state_cache",
        lambda _mw, *, progress=None: True,
    )
    rwkv_scheduler.load_rwkv_state_cache_with_progress(mw)
    assert len(taskman.windows) + taskman.background_runs == 1
    return taskman.windows[0] if taskman.windows else None


# Pins spec/scheduling.md#sched.rwkv-lazy-state-upgrade-window
def test_only_the_one_time_upgrade_gets_the_one_time_words(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from aqt.utils import tr

    # a store in the old format: the start-up converts it once, and says so
    old = tmp_path / "old"
    _state_store_at_schema(old, 4)
    assert rwkv_scheduler.rwkv_state_cache_store_needs_upgrade(
        SimpleNamespace(pm=SimpleNamespace(profileFolder=lambda: str(old)))
    )
    window = _startup_window(monkeypatch, old)
    assert window is not None
    assert window["title"] == tr.qt_misc_rwkv_state_upgrade_title()
    assert "reorganising" in cast(str, window["label"])
    assert window["label"] == tr.qt_misc_rwkv_state_upgrade_label()

    # a store already converted: no window at all (spec
    # sched.rwkv-startup-no-window). The two paths shared one string until
    # the lazy load arrived, so a later change could give the ordinary
    # start-up a window again without anyone noticing.
    converted = tmp_path / "new"
    _state_store_at_schema(converted, 5)
    assert not rwkv_scheduler.rwkv_state_cache_store_needs_upgrade(
        SimpleNamespace(pm=SimpleNamespace(profileFolder=lambda: str(converted)))
    )
    assert _startup_window(monkeypatch, converted) is None

    # and a profile with no store at all is not an upgrade either
    empty = tmp_path / "empty"
    empty.mkdir()
    assert not rwkv_scheduler.rwkv_state_cache_store_needs_upgrade(
        SimpleNamespace(pm=SimpleNamespace(profileFolder=lambda: str(empty)))
    )


class _CurveCacheRuntime(_CacheRuntime):
    """A runtime that reports RWKV-Curve's value for a past review.

    Its query answers carry `curve_retrievability`, and a card's FIRST query
    carries none, as the model has no stored curve before a card's first
    answer.
    """

    def __init__(self) -> None:
        super().__init__()
        self.queried_cards: list[int] = []

    def review(
        self,
        *,
        review_input: RwkvReviewInput,
        card_state: object | None,
        note_state: object | None,
        deck_state: object | None,
        preset_state: object | None,
        global_state: object | None,
    ) -> RwkvReviewTransition:
        if review_input.ease is None:
            card_id = review_input.identity.card_id
            seen = card_id in self.queried_cards
            self.queried_cards.append(card_id)
            return RwkvReviewTransition(
                prediction=RwkvReviewPrediction(
                    retrievability=0.45,
                    curve_retrievability=0.62 if seen else None,
                )
            )
        return super().review(
            review_input=review_input,
            card_state=card_state,
            note_state=note_state,
            deck_state=deck_state,
            preset_state=preset_state,
            global_state=global_state,
        )


def test_rwkv_calibration_recompute_records_the_curve_of_every_review(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    backend = RwkvStatefulReviewerBackend(_CurveCacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler.warm_up_rwkv_state(reviewer.mw) is True

    reviewer.mw.col.review_prediction_rows.clear()
    assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True

    # the card's first review has no stored curve before it, so it gets no
    # row; the second review gets RWKV-Curve's own value, under RWKV-Curve's
    # own algorithm id (spec ui.stats-model-metrics)
    assert reviewer.mw.col.review_prediction_rows == [
        (
            int(rwkv_scheduler._RWKV_CURVE_ALGORITHM),
            second_review,
            pytest.approx(0.62),
            "rwkv_curve_calibration_recompute",
            rwkv_scheduler._RWKV_RETRIEVABILITY_SAMPLE_ROLE_FINAL_FIT,
        )
    ]


# Pins spec/ui.md#ui.stats-model-metrics: building the RWKV state cache
# writes RWKV-Curve's per-review rows beside RWKV-Instant's, so a collection
# whose state was built has both series without a separate pass.
def test_the_state_cache_build_records_rwkv_curve_rows_too(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CurveCacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    assert (
        rwkv_scheduler.warm_up_rwkv_state(reviewer.mw, record_retrievability_cache=True)
        is True
    )

    assert reviewer.mw.col.review_prediction_rows == [
        (
            int(rwkv_scheduler._RWKV_CURVE_ALGORITHM),
            second_review,
            pytest.approx(0.62),
            "rwkv_curve_state_cache_build",
            rwkv_scheduler._RWKV_RETRIEVABILITY_SAMPLE_ROLE_FINAL_FIT,
        )
    ]
    assert [row[0] for row in reviewer.mw.col.rwkv_retrievability_rows] == [
        first_review,
        second_review,
    ]


class _TaggedCurveCacheRuntime(_CurveCacheRuntime):
    def curve_source_tag(self) -> tuple[int, int]:
        return 1, 1


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: a full recording
# pass remembers what it recorded with, so the next start-up finds the
# recordings current and runs no pass.
def test_a_full_recording_pass_marks_the_recordings_current(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = [
        ((40 * 86_400 + 100) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((41 * 86_400 + 3_700) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test", "sha256": "abc"},
    )
    set_reviewer_backend(RwkvStatefulReviewerBackend(_TaggedCurveCacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler.warm_up_rwkv_state(reviewer.mw) is True
    marker = tmp_path / "rwkv-state-cache" / "recordings.json"
    assert not marker.exists()

    assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True

    saved = json.loads(marker.read_text(encoding="utf-8"))
    tag = rwkv_scheduler._rwkv_recordings_tag(reviewer.mw)
    assert tag is not None
    assert all(saved[key] == value for key, value in tag.items())
    assert (saved["model"], saved["format"], saved["kernel"]) == ("abc", 1, 1)
    # and how much it recorded, so that "the rows are still there" is a count
    # rather than the question whether one row exists (spec
    # sched.rwkv-recordings-automatic)
    assert (saved["reviews"], saved["lastReviewId"]) == (len(rows), rows[-1][0])


class _BulkRecordingRuntime(_TaggedCurveCacheRuntime):
    """A runtime whose bulk replay reports all three per-review recordings:
    RWKV-Instant's value, RWKV-Curve's value and the curve source."""

    def warm_up_reviews(
        self,
        reviews: Sequence[RwkvReviewInput],
        *,
        review_ids: Sequence[int] | None = None,
        prediction_recorder: Callable[[int, float], None] | None = None,
        curve_recorder: Callable[[int, float], None] | None = None,
        curve_source_recorder: Callable[[RwkvCurveSources], None] | None = None,
        progress: object = None,
        return_snapshot: bool = True,
    ) -> RwkvBackendCacheSnapshot:
        del progress, return_snapshot
        seen: set[int] = set()
        states: dict[int, bytes] = {}
        answered_ids: list[int] = []
        for index, review_input in enumerate(reviews):
            if review_input.ease is None or review_ids is None:
                continue
            card_id = review_input.identity.card_id
            review_id = review_ids[index]
            if prediction_recorder is not None:
                prediction_recorder(review_id, 0.45)
            if curve_recorder is not None and card_id in seen:
                curve_recorder(review_id, 0.62)
            seen.add(card_id)
            answered_ids.append(review_id)
            self.reviewed.append((card_id, review_input.ease))
            states[card_id] = f"card-{card_id}".encode()
        if curve_source_recorder is not None and answered_ids:
            curve_source_recorder(
                RwkvCurveSources(
                    review_ids=answered_ids,
                    sources=b"ab" * len(answered_ids),
                    width=2,
                    format=1,
                    kernel=1,
                )
            )
        return RwkvBackendCacheSnapshot(
            card_states=states,
            note_states={},
            deck_states={},
            preset_states={},
            global_state=None,
            runtime_state=None,
        )


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: a state-cache
# build that replays the whole history with every recorder is the
# recording pass too, so no automatic pass is due right after it.
def test_a_full_recording_build_leaves_no_recording_pass_due(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    rows = [
        ((40 * 86_400 + 100) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((41 * 86_400 + 3_700) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test", "sha256": "abc"},
    )
    set_reviewer_backend(RwkvStatefulReviewerBackend(_BulkRecordingRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    saved_sources: list[scheduler_pb2.RwkvCurveSources] = []
    reviewer.mw.col._backend.set_rwkv_curve_sources = saved_sources.append
    marker = tmp_path / "rwkv-state-cache" / "recordings.json"

    # a build that records nothing per review is not the recording pass
    assert rwkv_scheduler.warm_up_rwkv_state(reviewer.mw) is True
    assert not marker.exists()

    assert (
        rwkv_scheduler.warm_up_rwkv_state(
            reviewer.mw, force_rebuild=True, record_retrievability_cache=True
        )
        is True
    )
    recorded_with = json.loads(marker.read_text(encoding="utf-8"))
    build_tag = rwkv_scheduler._rwkv_recordings_tag(reviewer.mw)
    assert build_tag is not None
    assert all(recorded_with[key] == value for key, value in build_tag.items())
    assert recorded_with["reviews"] == len(rows)
    col = reviewer.mw.col
    assert col.rwkv_retrievability_rows and col.review_prediction_rows
    assert [list(batch.revlog_ids) for batch in saved_sources][-1] == [
        row[0] for row in rows
    ]
    passes: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler, "recompute_rwkv_calibration_data_in_background", passes.append
    )
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_recordings_pass_started", False)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_config_state",
        lambda reviewer: SimpleNamespace(review_enabled=True),
    )
    monkeypatch.setattr(
        rwkv_scheduler, "rwkv_recordings_current", lambda mw: marker.exists()
    )
    rwkv_scheduler.start_rwkv_recordings_pass_if_needed(reviewer.mw)
    assert passes == []


def _recordings_mw(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, *, rows_present: bool = True
) -> tuple[SimpleNamespace, list[object]]:
    """A profile whose RWKV state is ready, with the recording pass watched."""
    monkeypatch.setattr(
        rwkv_scheduler, "configure_reviewer_backend_from_environment", lambda: True
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"sha256": "abc"}
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_reviewer_backend",
        SimpleNamespace(curve_source_tag=lambda: (1, 1)),
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_replay_semantics_key", lambda reviewer, **_: "replay"
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_config_state",
        lambda reviewer: SimpleNamespace(review_enabled=True),
    )
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_recordings_pass_started", False)
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_recordings_known_current", False)
    passes: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "recompute_rwkv_calibration_data_in_background",
        passes.append,
    )
    # the idle wait's timer, fired by the test with mw.fire_timer()
    timers: list[Callable[[], None]] = []

    def timer(
        ms: int, fn: Callable[[], None], repeat: bool, **kwargs: object
    ) -> object:
        timers.append(fn)
        return SimpleNamespace()

    counted = (1, 1, 1) if rows_present else (0, 0, 0)
    mw = SimpleNamespace(
        col=SimpleNamespace(
            db=SimpleNamespace(
                scalar=lambda sql, *args: int(rows_present),
                all=lambda sql, *args: [counted],
            )
        ),
        pm=SimpleNamespace(profileFolder=lambda: str(tmp_path)),
        state="deckBrowser",
        progress=SimpleNamespace(timer=timer),
        app=SimpleNamespace(last_input_at=time.monotonic() - 600),
        fire_timer=lambda: timers.pop()(),
        timers=timers,
    )
    return mw, passes


def _recordings_marker(mw: object, **fields: object) -> None:
    """Writes the marker a finished pass leaves, with `fields` overriding it."""
    tag = rwkv_scheduler._rwkv_recordings_tag(mw)
    assert tag is not None
    rows = fields.get("rows", (1, 1, 1))
    assert isinstance(rows, tuple)
    rwkv_scheduler._write_rwkv_recordings_marker(
        mw,
        dict(
            tag,
            **{
                key: value
                for key, value in fields.items()
                if key in tag and value is not None
            },
        ),
        reviews=int(fields.get("reviews", 1)),  # type: ignore[arg-type]
        last_review_id=int(fields.get("last_review_id", 1)),  # type: ignore[arg-type]
        rows=rows,
    )


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: a screen that
# reads the rows starts the pass, and the rows decide whether it is needed.
@pytest.mark.parametrize(
    "case", ["never_recorded", "other_model", "rows_gone", "current"]
)
def test_a_screen_that_reads_the_rows_starts_the_recording_pass(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    mw, passes = _recordings_mw(monkeypatch, tmp_path, rows_present=case != "rows_gone")
    if case != "never_recorded":
        _recordings_marker(mw, model="old" if case == "other_model" else None)

    expected: list[object] = [] if case == "current" else [mw]
    counts: list[object] = []
    inner = rwkv_scheduler._rwkv_recorded_row_counts
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_recorded_row_counts",
        lambda *args: counts.append(args) or inner(*args),
    )
    rwkv_scheduler.start_rwkv_recordings_pass_if_needed(mw)
    assert passes == expected
    # and only one pass at a time, however often a screen asks
    rwkv_scheduler.start_rwkv_recordings_pass_if_needed(mw)
    assert passes == expected
    # Counting the rows takes about 200 ms on a large cache, so it happens
    # at most once: a marker that is missing or another model's is answered
    # without counting at all, and an answer of "they are the running
    # model's" is remembered rather than asked for again.
    assert len(counts) == (1 if case in ("current", "rows_gone") else 0)


# The Stats page asks from two request threads at once. The second waits for
# the first's answer instead of counting the rows again.
def test_two_screens_asking_at_once_count_the_rows_once(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import threading

    mw, passes = _recordings_mw(monkeypatch, tmp_path, rows_present=True)
    _recordings_marker(mw, model=None)
    counting = threading.Event()
    release = threading.Event()
    counts: list[object] = []
    inner = rwkv_scheduler._rwkv_recorded_row_counts

    def slow_count(*args: object) -> object:
        counts.append(args)
        counting.set()
        assert release.wait(5)
        return inner(*args)

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_recorded_row_counts", slow_count)
    first = threading.Thread(
        target=rwkv_scheduler.start_rwkv_recordings_pass_if_needed, args=(mw,)
    )
    second = threading.Thread(
        target=rwkv_scheduler.start_rwkv_recordings_pass_if_needed, args=(mw,)
    )
    first.start()
    assert counting.wait(5)
    # the second asks while the first is still counting
    second.start()
    second.join(0.2)
    assert second.is_alive(), "the second did not wait for the first"
    release.set()
    first.join(5)
    second.join(5)
    assert len(counts) == 1
    assert passes == []


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: nothing starts the
# pass at profile open. Start-up is never the moment for minutes of work, and
# nothing about reviewing needs these rows.
def test_nothing_starts_the_recording_pass_at_profile_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mw, passes = _recordings_mw(monkeypatch, tmp_path, rows_present=False)
    monkeypatch.setattr(
        rwkv_scheduler, "_read_rwkv_state_cache_metadata", lambda reviewer: None
    )

    rwkv_scheduler.start_rwkv_maintenance_if_needed(mw)
    assert passes == []
    # not on a timer either: there is no timer to fire
    assert mw.timers == []

    # the Stats page is what starts it
    rwkv_scheduler.start_rwkv_recordings_pass_if_needed(mw)
    assert passes == [mw]


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: the rows of one
# review do not stand for the whole history. Andrew's collection held 38
# curve sources, every one written by an answer in the reviewer, next to
# 656,402 reviews.
def test_rows_of_one_review_do_not_make_the_recordings_current(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    asked: list[str] = []

    def all_rows(sql: str, *args: object) -> list[tuple[int, int, int]]:
        asked.append(sql)
        # one row of each kind is on disk, as one answered card leaves
        return [(1, 1, 1)]

    mw, passes = _recordings_mw(monkeypatch, tmp_path)
    mw.col.db.all = all_rows
    # what a finished pass over 656,402 reviews would have written
    _recordings_marker(
        mw, reviews=656_402, last_review_id=99, rows=(656_402, 600_000, 656_402)
    )

    # 1 row of each kind is not the whole history
    assert rwkv_scheduler.rwkv_recordings_current(mw) is False
    assert asked and "count(" in asked[0], (
        "the test counts rows rather than asking whether one exists"
    )

    # and a pass that really did record one review of each kind is current
    _recordings_marker(mw, reviews=1, last_review_id=99, rows=(1, 1, 1))
    assert rwkv_scheduler.rwkv_recordings_current(mw) is True
    del passes


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic
def test_the_recording_pass_waits_until_no_card_is_being_reviewed(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mw, passes = _recordings_mw(monkeypatch, tmp_path, rows_present=False)
    mw.state = "review"

    rwkv_scheduler.start_rwkv_recordings_pass_if_needed(mw)
    assert passes == []

    # the card is answered and the review screen closes
    mw.state = "deckBrowser"
    rwkv_scheduler.start_rwkv_recordings_pass_if_needed(mw)
    assert passes == [mw]


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic
def test_nothing_starts_while_the_main_window_is_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mw, passes = _recordings_mw(monkeypatch, tmp_path, rows_present=False)
    # a sync, or the profile closing
    mw.isEnabled = lambda: False
    rwkv_scheduler.start_rwkv_recordings_pass_if_needed(mw)
    assert passes == []
    mw.isEnabled = lambda: True
    rwkv_scheduler.start_rwkv_recordings_pass_if_needed(mw)
    assert passes == [mw]


def test_rwkv_calibration_recompute_refuses_a_backend_that_cannot_record_the_curve(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    class _BackendWithoutCurveRecorder:
        """A backend whose warm-up predates RWKV-Curve's recorder."""

        def __init__(self) -> None:
            self.replays: list[int] = []

        def cache_snapshot(self) -> RwkvBackendCacheSnapshot:
            return RwkvBackendCacheSnapshot(
                card_states={},
                note_states={},
                deck_states={},
                preset_states={},
                global_state=None,
                runtime_state=None,
            )

        def restore_cache_snapshot(
            self, snapshot: RwkvBackendCacheSnapshot
        ) -> None: ...

        def reset_cache_snapshot(self) -> None: ...

        def warm_up(
            self,
            reviews: Sequence[RwkvReviewInput],
            *,
            review_ids: Sequence[int] | None = None,
            prediction_recorder: Any = None,
            progress: Any = None,
            snapshot_after_reviews: Sequence[int] = (),
            snapshot_recorder: Any = None,
        ) -> None:
            self.replays.append(len(reviews))

    backend = _BackendWithoutCurveRecorder()
    set_reviewer_backend(cast(Any, backend))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    with pytest.raises(rwkv_scheduler.RwkvCurveRecordingUnavailable):
        rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw)

    # it refuses BEFORE the replay: the old guard skipped the recorder and
    # then walked the whole history for minutes, writing nothing
    assert backend.replays == []
    assert reviewer.mw.col.review_prediction_rows == []


def test_bulk_warm_up_is_handed_the_curve_recorder() -> None:
    recorded: list[tuple[int, float]] = []
    curve_recorded: list[tuple[int, float]] = []

    class _BulkCurveRuntime:
        def __init__(self) -> None:
            self.curve_recorders: list[Any] = []

        def warm_up_reviews(
            self,
            reviews: Sequence[RwkvReviewInput],
            *,
            review_ids: Sequence[int] | None,
            prediction_recorder: Any,
            curve_recorder: Any = None,
            progress: Any = None,
        ) -> RwkvBackendCacheSnapshot:
            self.curve_recorders.append(curve_recorder)
            assert review_ids is not None
            prediction_recorder(review_ids[0], 0.31)
            if curve_recorder is not None:
                curve_recorder(review_ids[0], 0.57)
            return RwkvBackendCacheSnapshot(
                card_states={1: b"card-1"},
                note_states={10: b"note-10"},
                deck_states={100: b"deck-100"},
                preset_states={1000: b"preset-1000"},
                global_state=b"global",
                runtime_state=b"runtime",
            )

        def review(self, **kwargs: object) -> RwkvReviewTransition:
            raise AssertionError("bulk warm-up should replace per-review replay")

    runtime = _BulkCurveRuntime()
    backend = RwkvStatefulReviewerBackend(runtime)
    backend.warm_up(
        [_rwkv_review_input(card_id=1, note_id=10)],
        review_ids=[41],
        prediction_recorder=lambda review_id, value: recorded.append(
            (review_id, value)
        ),
        curve_recorder=lambda review_id, value: curve_recorded.append(
            (review_id, value)
        ),
    )

    assert recorded == [(41, 0.31)]
    assert curve_recorded == [(41, 0.57)]
    assert runtime.curve_recorders and runtime.curve_recorders[0] is not None


def test_bulk_warm_up_without_a_curve_recorder_keyword_says_so() -> None:
    class _BulkRuntimeWithoutCurve:
        def __init__(self) -> None:
            self.replays = 0

        def warm_up_reviews(
            self,
            reviews: Sequence[RwkvReviewInput],
            *,
            review_ids: Sequence[int] | None,
            prediction_recorder: Any,
            progress: Any = None,
        ) -> RwkvBackendCacheSnapshot:
            self.replays += 1
            raise AssertionError("the bulk warm-up must not run")

        def review(self, **kwargs: object) -> RwkvReviewTransition:
            raise AssertionError("bulk warm-up should replace per-review replay")

    runtime = _BulkRuntimeWithoutCurve()
    backend = RwkvStatefulReviewerBackend(runtime)

    with pytest.raises(rwkv_scheduler.RwkvCurveRecordingUnavailable):
        backend.warm_up(
            [_rwkv_review_input(card_id=1, note_id=10)],
            review_ids=[41],
            prediction_recorder=lambda review_id, value: None,
            curve_recorder=lambda review_id, value: None,
        )

    assert runtime.replays == 0


def test_a_query_with_no_prediction_is_skipped_not_reported() -> None:
    """A runtime with nothing to say about a review is not a runtime that
    cannot report curves. RWKV-Instant's recorder skips such a row, so
    RWKV-Curve's does too, and the loud error stays for the real case: a
    prediction that has no curve field at all."""

    curve_recorded: list[tuple[int, float]] = []

    class _SilentQueryRuntime(_CacheRuntime):
        def review(
            self,
            *,
            review_input: RwkvReviewInput,
            card_state: object | None,
            note_state: object | None,
            deck_state: object | None,
            preset_state: object | None,
            global_state: object | None,
        ) -> RwkvReviewTransition:
            if review_input.ease is None:
                return RwkvReviewTransition()
            return super().review(
                review_input=review_input,
                card_state=card_state,
                note_state=note_state,
                deck_state=deck_state,
                preset_state=preset_state,
                global_state=global_state,
            )

    backend = RwkvStatefulReviewerBackend(_SilentQueryRuntime())
    backend.warm_up(
        [_rwkv_answered_review_input(card_id=1, note_id=10, ease=3)],
        review_ids=[41],
        prediction_recorder=lambda review_id, value: None,
        curve_recorder=lambda review_id, value: curve_recorded.append(
            (review_id, value)
        ),
    )
    assert curve_recorded == []

    # but a prediction object with no curve field at all still says so
    class _NoCurveFieldRuntime(_CacheRuntime):
        def review(
            self,
            *,
            review_input: RwkvReviewInput,
            card_state: object | None,
            note_state: object | None,
            deck_state: object | None,
            preset_state: object | None,
            global_state: object | None,
        ) -> RwkvReviewTransition:
            if review_input.ease is None:
                return RwkvReviewTransition(
                    prediction=cast(Any, SimpleNamespace(retrievability=0.45))
                )
            return super().review(
                review_input=review_input,
                card_state=card_state,
                note_state=note_state,
                deck_state=deck_state,
                preset_state=preset_state,
                global_state=global_state,
            )

    backend = RwkvStatefulReviewerBackend(_NoCurveFieldRuntime())
    with pytest.raises(rwkv_scheduler.RwkvCurveRecordingUnavailable):
        backend.warm_up(
            [_rwkv_answered_review_input(card_id=1, note_id=10, ease=3)],
            review_ids=[41],
            prediction_recorder=lambda review_id, value: None,
            curve_recorder=lambda review_id, value: None,
        )


def _rwkv_answered_review_input(
    *, card_id: int, note_id: int, ease: int
) -> RwkvReviewInput:
    return replace(
        _rwkv_review_input(card_id=card_id, note_id=note_id),
        is_query=False,
        ease=ease,
        duration_millis=1234,
    )


def _plain(label: object) -> str:
    """A progress label without Fluent's invisible direction marks."""
    from anki.lang import without_unicode_isolation

    return without_unicode_isolation(str(label))


def _tr() -> Any:
    from aqt.utils import tr

    return tr


# Pins spec/scheduling.md#sched.filtered-deck-one-algorithm
def test_filtered_deck_prepares_rwkv_scores_for_relative_overdueness() -> None:
    # under RWKV the order reads the deck's own RWKV scores, so the build
    # must prepare them for it as for the retrievability orders
    assert (
        FilteredDeckConfig.SearchTerm.RELATIVE_OVERDUENESS
        in rwkv_scheduler._FILTERED_DECK_RETRIEVABILITY_ORDERS
    )


# Pins spec/scheduling.md#sched.rwkv-recordings-progress: a stopped pass goes
# on where it stopped. Measured on Andrew's 656,402 reviews, one snapshot of
# the RWKV state is 3.3 GB, so the pass cannot store where it was; it stores
# how far its rows reach and replays the prefix again with nothing recorded.
def test_a_stopped_pass_goes_on_where_it_stopped(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mw = _resume_mw(monkeypatch, tmp_path)
    review_ids = [100, 200, 300, 400, 500]
    _write_resume_point(mw, reviews=3, last_review_id=300, rows=(3, 2, 3))

    point = rwkv_scheduler.rwkv_recordings_resume_point(mw, review_ids)
    assert point is not None
    assert (point.reviews, point.rows) == (3, (3, 2, 3))


# Pins spec/scheduling.md#sched.rwkv-recordings-progress: a pass writes its
# first step before it reads the resume point, so that write must carry the
# point forward. Dropping it destroyed the work the pass was about to carry
# on from, and every run then started over.
def test_a_starting_pass_keeps_the_resume_point_it_has_not_read_yet(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    mw = _resume_mw(monkeypatch, tmp_path)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_collection_config_state",
        lambda reviewer: SimpleNamespace(review_enabled=True),
    )
    monkeypatch.setattr(
        rwkv_scheduler, "recompute_rwkv_calibration_data", lambda mw, **kwargs: False
    )
    monkeypatch.setattr(rwkv_scheduler, "_run_on_main", lambda mw, fn: fn())
    _write_resume_point(mw, reviews=3, last_review_id=300, rows=(3, 2, 3))

    rwkv_scheduler.recompute_rwkv_calibration_data_in_background(mw)
    for _ in range(200):
        if not rwkv_scheduler.rwkv_recordings_pass_running():
            break
        time.sleep(0.01)

    kept = rwkv_scheduler.rwkv_recordings_progress(mw)
    assert kept is not None
    assert (kept["reviews"], kept["lastReviewId"]) == (3, 300)
    assert rwkv_scheduler.rwkv_recordings_resume_point(mw, [100, 200, 300, 400]) == (
        rwkv_scheduler.RwkvRecordingsResumePoint(reviews=3, rows=(3, 2, 3))
    )


# Pins spec/scheduling.md#sched.rwkv-recordings-progress: correctness first.
@pytest.mark.parametrize(
    "case", ["other_model", "history_changed", "too_few_reviews", "rows_gone"]
)
def test_a_resume_point_that_no_longer_matches_starts_the_pass_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    mw = _resume_mw(
        monkeypatch,
        tmp_path,
        # the rows of one kind were deleted under the pass
        counted=(3, 1, 3) if case == "rows_gone" else (3, 2, 3),
    )
    review_ids = [100, 200, 300, 400, 500]
    if case == "history_changed":
        # a review inside the prefix was deleted, so the one at the resume
        # point is another review
        review_ids = [100, 300, 400, 500]
    if case == "too_few_reviews":
        review_ids = [100, 200]
    _write_resume_point(
        mw,
        reviews=3,
        last_review_id=300,
        rows=(3, 2, 3),
        model="another" if case == "other_model" else None,
    )

    assert rwkv_scheduler.rwkv_recordings_resume_point(mw, review_ids) is None


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: no step of the
# read is long. Every part of the query, and every block of the preparation
# that follows it, ends a step. Before this the preparation was one step:
# 11.9 s on 656,402 reviews, next to 0.3 s for a query part.
def test_every_step_of_the_history_read_is_bounded(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    rows = [
        ((40 * 86_400 + 100 + index) * 1000, index, 10, 100, 2, 1234, 1, 3, 2500)
        for index in range(1, 200)
    ]
    monkeypatch.setattr(
        rwkv_scheduler, "RECORDINGS_PASS_PREPARE_STEP_ROWS", 16, raising=True
    )
    # 199 cards in 64 ranges would leave few rows per range; the step count
    # below is sized for 16
    monkeypatch.setattr(rwkv_scheduler, "HISTORY_QUERY_PARTS", 16, raising=True)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    steps: list[int] = []

    history = rwkv_scheduler._historical_rwkv_review_inputs(
        reviewer,
        between_steps=lambda: steps.append(len(steps)),
    )

    assert len(history.reviews) == len(rows)
    # the 16 parts of the query, and then the preparation in blocks: far
    # more steps than the query alone would give
    assert len(steps) > rwkv_scheduler.HISTORY_QUERY_PARTS * 3, len(steps)

    # and a caller that passes nothing still gets the same reviews
    quiet = rwkv_scheduler._historical_rwkv_review_inputs(reviewer)
    assert [review.identity.card_id for review in quiet.reviews] == [
        review.identity.card_id for review in history.reviews
    ]
    assert quiet.review_ids == history.review_ids
    assert quiet.history_hash == history.history_hash


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: a pass that cannot
# save the curve sources refuses, as one that cannot record RWKV-Curve's
# values does. A silently dropped recorder let the pass walk the whole
# history writing no source, and card info then drew one segment for a card
# with years of reviews.
def test_a_pass_that_cannot_record_curve_sources_refuses() -> None:
    class _NoSources:
        resident_warm_up_state = True

        def warm_up_reviews(
            self,
            reviews: Sequence[RwkvReviewInput],
            *,
            review_ids: Sequence[int] | None = None,
            prediction_recorder: object = None,
            curve_recorder: object = None,
            progress: object = None,
            return_snapshot: bool = True,
        ) -> None:
            # a runtime that takes no curve_source_recorder: it would replay
            # the whole history and save no source at all
            raise AssertionError("the replay must not start")

    backend = RwkvStatefulReviewerBackend(_NoSources())
    with pytest.raises(rwkv_scheduler.RwkvCurveRecordingUnavailable):
        backend.warm_up(
            [],
            review_ids=[],
            curve_recorder=lambda review_id, value: None,
            curve_source_recorder=lambda sources: None,
        )


def _resume_mw(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    counted: tuple[int, int, int] = (3, 2, 3),
) -> SimpleNamespace:
    """A profile whose cache holds `counted` rows of the three kinds."""
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"sha256": "abc"}
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_reviewer_backend",
        SimpleNamespace(curve_source_tag=lambda: (1, 1)),
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_replay_semantics_key", lambda reviewer, **_: "replay"
    )
    return SimpleNamespace(
        col=SimpleNamespace(db=SimpleNamespace(all=lambda sql, *args: [counted])),
        pm=SimpleNamespace(profileFolder=lambda: str(tmp_path)),
    )


def _write_resume_point(
    mw: object,
    *,
    reviews: int,
    last_review_id: int,
    rows: tuple[int, int, int],
    model: str | None = None,
) -> None:
    tag = rwkv_scheduler._rwkv_recordings_tag(mw)
    assert tag is not None
    rwkv_scheduler._write_rwkv_recordings_progress(
        mw,
        state="stopped",
        batches=7,
        reviews=reviews,
        lastReviewId=last_review_id,
        rows=list(rows),
        tag=dict(tag, model=model) if model else tag,
    )


# Pins spec/scheduling.md#sched.rwkv-recordings-progress
def test_the_pass_leaves_a_record_of_what_it_did(tmp_path: Path) -> None:
    mw = SimpleNamespace(pm=SimpleNamespace(profileFolder=lambda: str(tmp_path)))

    # nothing has run yet
    assert rwkv_scheduler.rwkv_recordings_progress(mw) is None

    rwkv_scheduler._write_rwkv_recordings_progress(mw, state="started", batches=0)
    started = rwkv_scheduler.rwkv_recordings_progress(mw)
    assert started is not None
    assert started["state"] == "started"
    assert isinstance(started["at"], int)

    # each step replaces the last, so the file says where the pass is now
    rwkv_scheduler._write_rwkv_recordings_progress(mw, state="running", batches=7)
    running = rwkv_scheduler.rwkv_recordings_progress(mw)
    assert running is not None
    assert (running["state"], running["batches"]) == ("running", 7)

    # and how it ended, whichever way it ended
    rwkv_scheduler._write_rwkv_recordings_progress(
        mw, state="stopped_for_review", batches=7, seconds=12.5
    )
    stopped = rwkv_scheduler.rwkv_recordings_progress(mw)
    assert stopped is not None
    assert stopped["state"] == "stopped_for_review"
    assert stopped["seconds"] == 12.5


# Pins spec/scheduling.md#sched.rwkv-recordings-progress: the record a screen
# reads is a whole record.
def test_the_record_and_the_marker_are_replaced_never_truncated(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """`Path.write_text` empties the file before it writes it, and a screen
    reads this file while the pass writes it. Measured on this machine: with
    a plain write, 12,313 of 13,675 reads during a write could not be parsed;
    with a replace, 5 of 43,570. A reader that could not parse the record
    gets None, and a pass that reads None of its own resume point starts the
    whole history over."""
    mw = SimpleNamespace(pm=SimpleNamespace(profileFolder=lambda: str(tmp_path)))
    written: list[tuple[Path, bytes]] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_atomic_write",
        lambda path, data: written.append((path, data)),
    )

    rwkv_scheduler._write_rwkv_recordings_progress(
        mw, state="running", batches=7, reviews=3, lastReviewId=300
    )
    assert len(written) == 1
    record = json.loads(written[0][1].decode("utf-8"))
    assert (record["state"], record["batches"], record["reviews"]) == ("running", 7, 3)
    assert written[0][0] == rwkv_scheduler._rwkv_recordings_progress_path(mw)

    rwkv_scheduler._write_rwkv_recordings_marker(
        mw, {"model": "a-model"}, reviews=3, last_review_id=300, rows=(3, 2, 3)
    )
    assert len(written) == 2
    marker = json.loads(written[1][1].decode("utf-8"))
    assert (marker["model"], marker["lastReviewId"], marker["rows"]) == (
        "a-model",
        300,
        [3, 2, 3],
    )
    assert written[1][0] == rwkv_scheduler._rwkv_recordings_marker_path(mw)

    # neither file was touched, because both writes went through the replace
    assert not list(tmp_path.rglob("*.json"))


# Pins spec/scheduling.md#sched.rwkv-recordings-progress: a record that cannot
# be written or read never fails the pass.
def test_an_unreadable_record_is_not_an_error(tmp_path: Path) -> None:
    mw = SimpleNamespace(pm=SimpleNamespace(profileFolder=lambda: str(tmp_path)))
    rwkv_scheduler._write_rwkv_recordings_progress(mw, state="started")
    path = rwkv_scheduler._rwkv_recordings_progress_path(mw)
    assert path is not None
    path.write_text("not json at all", encoding="utf-8")
    assert rwkv_scheduler.rwkv_recordings_progress(mw) is None

    # a window with no profile folder has nowhere to write, and says so
    nowhere = SimpleNamespace(pm=None)
    assert rwkv_scheduler._rwkv_recordings_progress_path(nowhere) is None
    rwkv_scheduler._write_rwkv_recordings_progress(nowhere, state="started")
    assert rwkv_scheduler.rwkv_recordings_progress(nowhere) is None


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: a card on the
# screen stops the pass. While the pass runs it owns the replayed state, so a
# prediction cannot be served from it and the reviewer shows "Getting this
# card ready..." for as long as the pass lasts. Reviewing wins.
def test_a_card_on_the_screen_stops_the_pass() -> None:
    assert rwkv_scheduler._reviewer_is_showing_a_card(SimpleNamespace(state="review"))
    for elsewhere in ("deckBrowser", "overview", "browse", None):
        assert not rwkv_scheduler._reviewer_is_showing_a_card(
            SimpleNamespace(state=elsewhere)
        )
    # a window without the attribute at all is not the reviewer
    assert not rwkv_scheduler._reviewer_is_showing_a_card(SimpleNamespace())


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: the rest between
# two batches is SHORT and BOUNDED, so the pass goes on while the user works.
# It used to wait for ten seconds of quiet, which every key press restarted:
# measured, the pass replayed 0 of 656,402 reviews in five minutes of use.
def test_the_pass_rests_a_bounded_time_between_batches() -> None:
    mw = SimpleNamespace(app=SimpleNamespace(last_input_at=0.0))
    batch = 0.2

    def rest(since_input: float | None) -> float:
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(
                rwkv_scheduler,
                "_seconds_since_input",
                lambda _mw: since_input,
            )
            return rwkv_scheduler.recordings_pass_rest_seconds(mw, batch)

    # the user is typing: the pass rests a multiple of the batch it just did,
    # and then goes on. It never waits for the user to stop.
    assert rest(0.0) == batch * rwkv_scheduler.RECORDINGS_PASS_REST_RATIO
    assert rest(0.5) == batch * rwkv_scheduler.RECORDINGS_PASS_REST_RATIO
    # the user has left it alone: only long enough to hand a waiting click
    # the backend first
    assert rest(rwkv_scheduler.RECORDINGS_PASS_ACTIVE_SECS) == (
        rwkv_scheduler.RECORDINGS_PASS_MIN_REST_SECS
    )
    assert rest(None) == rwkv_scheduler.RECORDINGS_PASS_MIN_REST_SECS
    # and however long a batch took, the rest has a ceiling
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(rwkv_scheduler, "_seconds_since_input", lambda _mw: 0.0)
        assert rwkv_scheduler.recordings_pass_rest_seconds(mw, 600.0) == (
            rwkv_scheduler.RECORDINGS_PASS_MAX_REST_SECS
        )


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: while it rests, the
# pass hands the RWKV backend back, so a click waits for one batch at most
# (measured: a click waited more than 30 s for it, the pass's whole length,
# before this).
def test_the_pass_hands_the_backend_back_while_it_rests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend", SimpleNamespace())
    lock = rwkv_scheduler._reviewer_backend_execution_lock
    lock.acquire()
    try:
        with rwkv_scheduler._reviewer_backend_handed_back():
            # another thread can take the backend now
            taken = threading.Thread(target=_take_the_backend_lock)
            taken.start()
            taken.join(timeout=5.0)
            assert not taken.is_alive(), "the pass did not hand the backend back"
            # and a prediction made in that moment reads no half-replayed
            # state: it is refused and falls back
            assert rwkv_scheduler._reviewer_backend_resting.is_set()
            with rwkv_scheduler._try_reviewer_backend_prediction_access() as backend:
                assert backend is None
    finally:
        lock.release()
    assert not rwkv_scheduler._reviewer_backend_resting.is_set()
    # outside the rest the same access is granted
    with rwkv_scheduler._try_reviewer_backend_prediction_access() as backend:
        assert backend is not None


def _take_the_backend_lock() -> None:
    rwkv_scheduler._reviewer_backend_execution_lock.acquire()
    rwkv_scheduler._reviewer_backend_execution_lock.release()


def _the_backend_is_free() -> bool:
    """Whether another thread could take the RWKV backend right now."""
    taken: list[bool] = []

    def take() -> None:
        lock = rwkv_scheduler._reviewer_backend_execution_lock
        got = lock.acquire(blocking=False)
        if got:
            lock.release()
        taken.append(got)

    thread = threading.Thread(target=take)
    thread.start()
    thread.join()
    return taken[0]


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: the pass reads the
# review history BEFORE it claims the RWKV backend. Reading it under the
# claim held the backend for the whole read, which is seconds of collection
# work on a large collection: measured, one click waited 9.9 s for it.
def test_the_pass_reads_the_history_before_it_claims_the_backend(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    free: dict[str, bool] = {}

    class _WatchingRuntime(_CurveCacheRuntime):
        def review(self, **kwargs: Any) -> RwkvReviewTransition:
            free.setdefault("replay", _the_backend_is_free())
            return super().review(**kwargs)

    backend = RwkvStatefulReviewerBackend(_WatchingRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)

    original_history = rwkv_scheduler._historical_rwkv_review_inputs

    def reading_the_history(*args: Any, **kwargs: Any) -> Any:
        free.setdefault("history", _the_backend_is_free())
        return original_history(*args, **kwargs)

    monkeypatch.setattr(
        rwkv_scheduler,
        "_historical_rwkv_review_inputs",
        reading_the_history,
    )

    assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True

    # free while the history is read, claimed while the replay runs
    assert free == {"history": True, "replay": False}


def _a_prediction_can_be_served() -> bool:
    """Whether ANOTHER thread could be served an RWKV prediction right now.

    Another thread, because the lock is reentrant and the pass's own thread
    inherits its claim: asked there, a shared-runtime pass would look free.
    """
    served: list[bool] = []

    def ask() -> None:
        with rwkv_scheduler._try_reviewer_backend_prediction_access() as backend:
            served.append(backend is not None)

    thread = threading.Thread(target=ask)
    thread.start()
    thread.join()
    return served[0]


class _WatchingCurveRuntime(_CurveCacheRuntime):
    """Records, at every review it replays, whether another thread could be
    served a prediction right then."""

    def __init__(self, served: list[bool]) -> None:
        super().__init__()
        self._served = served
        self.replayed = 0
        self.released = False

    def review(self, **kwargs: Any) -> RwkvReviewTransition:
        self.replayed += 1
        self._served.append(_a_prediction_can_be_served())
        return super().review(**kwargs)

    def release(self) -> None:
        self.released = True


class _TwinRuntimeBackend(RwkvStatefulReviewerBackend):
    """A backend that can load a second runtime, as the embedded one can."""

    def __init__(self, runtime_factory: Callable[[], Any]) -> None:
        super().__init__(runtime_factory())
        self._runtime_factory = runtime_factory
        self.loaded: list[_TwinRuntimeBackend] = []
        self.released = 0

    def new_runtime(self) -> _TwinRuntimeBackend:
        twin = _TwinRuntimeBackend(self._runtime_factory)
        self.loaded.append(twin)
        return twin

    def release_runtime(self) -> None:
        self.released += 1
        super().release_runtime()


def _a_recording_pass(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    served: list[bool],
    *,
    own_runtime: bool,
) -> tuple[Any, SimpleNamespace]:
    """A collection of two reviews, and the backend the pass will use."""
    first_review = (40 * 86_400 + 100) * 1000
    second_review = (41 * 86_400 + 3_700) * 1000
    rows = [
        (first_review, 1, 10, 100, 2, 1234, 1, 3, 2500),
        (second_review, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )

    def runtime_factory() -> _WatchingCurveRuntime:
        return _WatchingCurveRuntime(served)

    backend: Any
    if own_runtime:
        backend = _TwinRuntimeBackend(runtime_factory)
    else:
        # no `new_runtime`: the pass falls back to the shared runtime
        backend = RwkvStatefulReviewerBackend(runtime_factory())
    set_reviewer_backend(backend)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler.warm_up_rwkv_state(reviewer.mw) is True
    reviewer.mw.col.review_prediction_rows.clear()
    # the warm-up above is the reviewer's own, not the pass's
    served.clear()
    backend._runtime.replayed = 0
    return backend, reviewer


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: the pass replays
# into a model runtime of its OWN, and releases it when it is done. It used
# to replay into the shared one, which is why it had to claim it, rest
# against it and stop for a card on the screen.
def test_the_pass_replays_in_a_runtime_of_its_own(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    served: list[bool] = []
    shared, reviewer = _a_recording_pass(
        monkeypatch, tmp_path, served, own_runtime=True
    )

    assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True

    # exactly one runtime loaded for the pass
    assert len(shared.loaded) == 1
    own = shared.loaded[0]
    # and the replay ran in it, not in the shared one
    assert own._runtime.replayed > 0
    assert shared._runtime.replayed == 0


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: a prediction asked
# for WHILE the pass runs is served. That is the whole point of the pass
# having a runtime of its own; before it, the answer was no for the pass's
# whole length.
def test_a_prediction_is_served_while_the_pass_runs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    served: list[bool] = []
    _shared, reviewer = _a_recording_pass(
        monkeypatch, tmp_path, served, own_runtime=True
    )

    assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True

    assert served, "the pass replayed nothing"
    assert all(served), "a prediction was refused while the pass replayed"
    # and nothing was left set behind the pass
    assert not rwkv_scheduler._reviewer_backend_resting.is_set()
    assert _a_prediction_can_be_served()


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: the pass releases
# its own runtime as soon as it is done, so neither the weights nor the state
# it replayed stay in memory behind it. It releases it when the pass fails
# too.
def test_the_pass_releases_its_own_runtime(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    served: list[bool] = []
    shared, reviewer = _a_recording_pass(
        monkeypatch, tmp_path, served, own_runtime=True
    )

    assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True

    own = shared.loaded[0]
    assert own.released == 1
    assert own._runtime.released is True
    # the shared runtime is left alone
    assert shared.released == 0
    assert shared._runtime.released is False

    # a pass that fails releases it too
    def failing_step(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("the fold roles could not be read")

    shared.loaded.clear()
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(
            rwkv_scheduler,
            "_rwkv_calibration_fold_role_maps",
            failing_step,
        )
        assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is False
    assert len(shared.loaded) == 1
    assert shared.loaded[0].released == 1


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: the runtime the
# pass loads is the SAME model as the reviewer's - the same weights file and
# the same settings - so the rows it records are the rows the shared runtime
# would have recorded.
def test_its_own_runtime_is_the_same_model(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from aqt import rwkv_srs_benchmark

    loaded: list[dict[str, Any]] = []

    class _FakeRustRuntime:
        resident_warm_up_state = True

        def __init__(self, **kwargs: Any) -> None:
            loaded.append(kwargs)

    monkeypatch.setattr(rwkv_srs_benchmark, "_RustRwkvRuntime", _FakeRustRuntime)
    model = tmp_path / "model.safetensors"
    backend = rwkv_srs_benchmark.EmbeddedRwkvReviewerBackend(
        model_path=model,
        target_retention=0.87,
        max_interval_days=1234,
    )

    second = backend.new_runtime()

    assert isinstance(second, rwkv_srs_benchmark.EmbeddedRwkvReviewerBackend)
    assert second is not backend
    assert loaded[1] == loaded[0]
    assert loaded[0] == {
        "model_path": model,
        "target_retention": 0.87,
        "max_interval_days": 1234,
    }


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: the rows the pass
# records are the same rows either way. A runtime of its own changes who
# replays, never what is written.
def test_the_pass_records_the_same_rows_in_either_runtime(
    tmp_path: Path,
) -> None:
    rows: dict[bool, list[tuple[Any, ...]]] = {}
    for own_runtime in (False, True):
        with pytest.MonkeyPatch.context() as patch:
            folder = tmp_path / ("own" if own_runtime else "shared")
            folder.mkdir()
            _backend, reviewer = _a_recording_pass(
                patch, folder, [], own_runtime=own_runtime
            )
            assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True
            rows[own_runtime] = list(reviewer.mw.col.review_prediction_rows)

    assert rows[True] == rows[False]
    assert rows[True], "the pass recorded nothing at all"


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic, the LIMITATION: a
# backend that cannot load a second runtime falls back to the shared one,
# claimed and restored as before. A prediction asked for then is refused, and
# a card on the screen really does have to stop the pass.
def test_a_backend_that_cannot_load_a_second_runtime_falls_back(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    served: list[bool] = []
    backend, reviewer = _a_recording_pass(
        monkeypatch, tmp_path, served, own_runtime=False
    )
    assert not hasattr(backend, "new_runtime")

    assert rwkv_scheduler.recompute_rwkv_calibration_data(reviewer.mw) is True

    assert served, "the pass replayed nothing"
    assert not any(served), "the shared-runtime pass served a prediction"
    # and the shared runtime is the one that replayed
    assert backend._runtime.replayed > 0
    # the claim is given back at the end
    assert _a_prediction_can_be_served()


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic
def test_the_pass_runs_in_the_background_without_a_progress_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows: list[object] = []
    ran: list[object] = []

    def pass_body(mw: object, **_kwargs: object) -> bool:
        ran.append(mw)
        assert rwkv_scheduler.rwkv_recordings_pass_running() is True
        return True

    monkeypatch.setattr(rwkv_scheduler, "recompute_rwkv_calibration_data", pass_body)
    mw = _recording_pass_mw(windows)

    rwkv_scheduler.recompute_rwkv_calibration_data_in_background(mw)
    _join_the_recording_pass()

    assert windows == [], "the pass must not open a progress window"
    assert ran == [mw]

    with pytest.MonkeyPatch.context() as patch:
        shown: list[str] = []
        patch.setattr("aqt.utils.tooltip", lambda msg, **kw: shown.append(msg))
        # the translations need a collection, which this test has not
        patch.setattr(
            rwkv_scheduler,
            "_tr",
            lambda: SimpleNamespace(qt_misc_stats_data_ready=lambda: "ready"),
        )
        for callback in mw.taskman.on_main:
            callback()
    assert shown == ["ready"]
    assert rwkv_scheduler.rwkv_recordings_pass_running() is False


def _recording_pass_mw(windows: list[object]) -> SimpleNamespace:
    """An `mw` whose collection worker fails the test if the pass takes it."""
    taskman = SimpleNamespace(
        run_in_background=lambda *args, **kwargs: pytest.fail(
            "the recording pass must not take the collection worker"
        ),
        with_progress=lambda *args, **kwargs: windows.append(args),
        on_main=[],
    )
    taskman.run_on_main = taskman.on_main.append
    return SimpleNamespace(
        col=SimpleNamespace(),
        taskman=taskman,
        progress=SimpleNamespace(timer=lambda *a, **k: None),
    )


def _join_the_recording_pass() -> None:
    for thread in threading.enumerate():
        if thread.name == "rwkv-recordings-pass":
            thread.join(timeout=10.0)
            assert not thread.is_alive()


# Pins spec/scheduling.md#sched.rwkv-recordings-automatic: there is ONE
# collection worker, and answering a card, clicking a deck, the deck list,
# the Browser and the Stats all go through it. A pass that walks the whole
# history on that worker put every one of them behind it for tens of
# minutes (measured: a small collection operation waited 80.4 s behind a
# 20,000-review pass).
def test_the_recording_pass_leaves_the_collection_worker_free(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows: list[object] = []
    threads: list[str] = []

    def pass_body(_mw: object, **_kwargs: object) -> bool:
        threads.append(threading.current_thread().name)
        return False

    monkeypatch.setattr(rwkv_scheduler, "recompute_rwkv_calibration_data", pass_body)
    mw = _recording_pass_mw(windows)

    # `_recording_pass_mw` fails the test from inside `run_in_background`
    rwkv_scheduler.recompute_rwkv_calibration_data_in_background(mw)
    _join_the_recording_pass()

    assert threads == ["rwkv-recordings-pass"]
    assert rwkv_scheduler.rwkv_recordings_pass_running() is False


# The pass stops by itself once the profile it started in has closed, so it
# never walks a collection that is being torn down. Both of its own hooks
# say so: the one that reports progress and the one it rests in. The rest
# used to be a wait for the user with no such check, and a pass that was
# waiting in it never noticed the profile closing at all.
def test_the_recording_pass_stops_when_the_profile_closes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    windows: list[object] = []
    mw = _recording_pass_mw(windows)
    rested: list[float] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "recordings_pass_rest_seconds",
        lambda _mw, batch: rested.append(batch) or 0.0,
    )

    def pass_body(
        _mw: object,
        *,
        progress: object = None,
        between_batches: object = None,
        **_kwargs: object,
    ) -> bool:
        assert callable(progress)
        assert callable(between_batches)
        progress("still open", None, None)
        between_batches()
        mw.col = None  # the profile closes under the pass
        with pytest.raises(rwkv_scheduler._ReviewerBackendWarmupInvalidated):
            progress("closed", None, None)
        with pytest.raises(rwkv_scheduler._ReviewerBackendWarmupInvalidated):
            between_batches()
        return False

    monkeypatch.setattr(rwkv_scheduler, "recompute_rwkv_calibration_data", pass_body)

    rwkv_scheduler.recompute_rwkv_calibration_data_in_background(mw)
    _join_the_recording_pass()

    assert len(rested) == 1


def _state_cache_read_harness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    metadata: dict[str, object],
) -> tuple[list[tuple[int, ...]], list[str], object]:
    """The state-cache read with its two cheap validations watched.

    Returns the ignored-id tuples the Rust fingerprint was asked for, the
    names of the paths that ran, and the object the fingerprint hands back.
    """
    fingerprint_calls: list[tuple[int, ...]] = []
    paths: list[str] = []
    restored = cast(Any, object())

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_binary_location",
        lambda _reviewer: (tmp_path, metadata),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_metadata_compatible",
        lambda *_args, **_kwargs: True,
    )
    # a sync always changes the collection, so this marker never matches
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_collection_unchanged",
        lambda *_args, **_kwargs: False,
    )

    def fingerprint(
        _reviewer: object,
        *,
        backend: object,
        cache_dir: Path,
        metadata: dict[str, object],
        ignored_review_ids: tuple[int, ...],
    ) -> object:
        fingerprint_calls.append(ignored_review_ids)
        paths.append("fingerprint")
        return restored

    monkeypatch.setattr(
        rwkv_scheduler, "_read_rwkv_state_cache_from_rust_fingerprint", fingerprint
    )

    def whole_history(*_args: object, **_kwargs: object) -> object:
        paths.append("whole history")
        raise _StopTheWholeHistoryRead()

    monkeypatch.setattr(rwkv_scheduler, "_historical_rwkv_review_inputs", whole_history)
    return fingerprint_calls, paths, restored


class _StopTheWholeHistoryRead(Exception):
    """Raised instead of reading every review, so the test can see it happen."""


def test_a_sync_of_recent_reviews_validates_the_cache_without_reading_it_all(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A recent synchronized review changes no ignored id, so the cheap
    validation speaks for the read.

    A review newer than `_RWKV_STATE_CACHE_CHECKPOINT_MAX_AGE_MILLIS` is
    dropped from the ignored set again, so the set the read works with is the
    set the cache already holds. Reading all 656k reviews to learn that cost
    Andrew about 30 seconds behind a window after every sync (B-012).
    """
    last_review_id = 2_000_000_000_000
    metadata: dict[str, object] = {
        "lastReviewId": last_review_id,
        "reviewCount": 2,
        "historyHash": "b" * 64,
        "replayKey": "replay-key",
    }
    fingerprint_calls, paths, restored = _state_cache_read_harness(
        monkeypatch, tmp_path, metadata
    )

    stored = rwkv_scheduler._read_rwkv_state_cache_binary(
        SimpleNamespace(),
        backend=cast(Any, object()),
        additional_ignored_review_ids=(last_review_id - 3 * 86_400_000,),
    )

    assert stored is restored
    assert paths == ["fingerprint"]
    # the cache's own ignored ids, and nothing added
    assert fingerprint_calls == [()]


def test_a_sync_of_old_reviews_still_reads_the_whole_history(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The other half of the rule above: a review old enough to be ignored
    does change the set, and then only the whole history can say what the
    history now is."""
    last_review_id = 2_000_000_000_000
    metadata: dict[str, object] = {
        "lastReviewId": last_review_id,
        "reviewCount": 2,
        "historyHash": "b" * 64,
        "replayKey": "replay-key",
    }
    _fingerprint_calls, paths, _restored = _state_cache_read_harness(
        monkeypatch, tmp_path, metadata
    )

    # nine days old, past the eight-day cutoff
    old_review_id = last_review_id - 9 * 86_400_000
    assert (
        rwkv_scheduler._read_rwkv_state_cache_binary(
            SimpleNamespace(),
            backend=cast(Any, object()),
            additional_ignored_review_ids=(old_review_id,),
        )
        is None
    )
    assert paths == ["whole history"]


# Andrew, 2026-09-21 (report B-011): "the first click on a deck has a MASSIVE
# delay, like 1-3 seconds." Measured at 2314 ms on a 656,402-review collection.
# The task manager has ONE collection worker and runs one task at a time, so
# the start-up restore held it with the click's own work queued behind it.
def test_the_startup_load_stays_off_the_collection_worker_but_still_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[dict[str, object]] = []
    users = [0]
    users_while_running: list[int] = []
    users_at_done: list[int] = []

    class Taskman:
        def collection_use_started(self) -> None:
            users[0] += 1

        def collection_use_finished(self, *_args: object) -> None:
            users[0] -= 1

        def run_in_background(
            self,
            task: Callable[[], object],
            on_done: Callable[[Future[object]], None],
            *,
            uses_collection: bool = True,
        ) -> None:
            calls.append({"uses_collection": uses_collection})
            future: Future[Any] = Future()
            future.set_result(task())
            on_done(future)

    def task() -> str:
        # a periodic backup asks `collection_busy()`, which reads this count
        # (spec ui.periodic-backup-waits)
        users_while_running.append(users[0])
        return "done"

    def on_done(future: Future[object]) -> None:
        users_at_done.append(users[0])
        assert future.result() == "done"

    mw = SimpleNamespace(taskman=Taskman())
    rwkv_scheduler._run_in_background(mw, task, on_done)

    # off the one collection worker, so a click does not queue behind it
    assert calls == [{"uses_collection": False}]
    # and still counted as collection use while it runs
    assert users_while_running == [1]
    assert users_at_done == [0]
    assert users[0] == 0


def test_a_startup_load_that_cannot_start_leaves_no_collection_user_behind() -> None:
    users = [0]

    class Taskman:
        def collection_use_started(self) -> None:
            users[0] += 1

        def collection_use_finished(self, *_args: object) -> None:
            users[0] -= 1

        def run_in_background(self, *_args: object, **_kwargs: object) -> None:
            raise RuntimeError("no worker")

    mw = SimpleNamespace(taskman=Taskman())
    with pytest.raises(RuntimeError):
        rwkv_scheduler._run_in_background(mw, lambda: None, lambda _f: None)
    # otherwise a periodic backup would wait for work that never started
    assert users[0] == 0


# Andrew, 2026-09-22 (report B-014): switching the two-button mode during a
# review showed "Getting this card ready..." over the answer buttons for about
# ten seconds. `main.py` routes every config, deck, deck-config and notetype
# change to fsrs_preset_resolution_did_change, so saving Preferences arrived as
# a reason to throw the resident RWKV state away and build it again.
def test_a_config_change_the_replay_cannot_see_keeps_the_resident_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity(replay_key="canonical-replay")
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity
    generation_before = rwkv_scheduler._reviewer_backend_warmup_generations.get(
        warmup_key, 0
    )

    # the collection still replays exactly as the resident state was built
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda *_args, **_kwargs: "canonical-replay",
    )

    try:
        rwkv_scheduler.fsrs_preset_resolution_did_change(reviewer.mw)

        # kept, so the next card is predicted at once instead of after a
        # rebuild
        assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is (
            resident_identity
        )
        assert (
            rwkv_scheduler._reviewer_backend_warmup_generations.get(warmup_key, 0)
            == generation_before
        )
    finally:
        # this is the one test here that leaves resident state behind on
        # purpose, and the dicts are module-level: a later test would find a
        # warmed-up state that its own collection never built
        rwkv_scheduler._reviewer_backend_warmup_states.pop(warmup_key, None)


def test_a_config_change_the_replay_cannot_see_keeps_a_state_that_took_answers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """B-014 again, after an answer: the answer leaves the state's identity
    unknown, not the replay key it was built under, so Preferences saved in
    the middle of a review keep the state then too."""
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend_resident_replay_keys", {})
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity(replay_key="canonical-replay")
    assert rwkv_scheduler._publish_reviewer_backend_state(
        warmup_key, resident_identity, expected_generation=0
    )
    rwkv_scheduler._mark_reviewer_backend_identity_unknown(
        reviewer, reason="review answered"
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda *_args, **_kwargs: "canonical-replay",
    )

    try:
        rwkv_scheduler.fsrs_preset_resolution_did_change(reviewer.mw)

        assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    finally:
        rwkv_scheduler._reviewer_backend_warmup_states.pop(warmup_key, None)


def test_a_change_that_alters_the_replay_still_discards_the_resident_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The other half: moving a deck to another preset changes the replay, and
    the state built under the old one must go."""
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    resident_identity = _rwkv_resident_identity(replay_key="canonical-replay")
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = resident_identity

    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda *_args, **_kwargs: "the-presets-moved",
    )

    rwkv_scheduler.fsrs_preset_resolution_did_change(reviewer.mw)

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1


def test_a_replay_key_that_cannot_be_read_discards_the_resident_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Unreadable semantics are treated as changed semantics: a slow rebuild
    is a cost, a stale state is a wrong interval."""
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(replay_key="canonical-replay")
    )

    def explode(*_args: object, **_kwargs: object) -> str:
        raise RuntimeError("no deck configs")

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_replay_semantics_key", explode)

    rwkv_scheduler.fsrs_preset_resolution_did_change(reviewer.mw)

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states


# Soak session 2, 2026-09-30 (report B-048): a Preferences save that changed
# any setting ("Show fuzz delta") made the next card wait 1.5-4.7 s on "Getting
# this card ready...". The save reports `study_queues`, so `main.py` sends it
# to study_queues_did_change, which threw the resident RWKV state away; the
# keep of B-014 above sits in the branch for changes that leave the study
# queues alone, which a real save never reaches.
#
# The tests below pin spec/scheduling.md#sched.rwkv-curve-buttons-wait ("A
# collection change the replay does not depend on ...") and
# #sched.rwkv-replay-day-boundary.


def _scheduler_day(*, day_starts_at: int, days_elapsed: int = 42) -> SimpleNamespace:
    """The scheduler's day on a machine in UTC whose day starts at the hour
    `day_starts_at` ("Next day starts at")."""
    return SimpleNamespace(
        now=days_elapsed * 86_400 + day_starts_at * 3_600 + 100,
        days_elapsed=days_elapsed,
        next_day_at=(days_elapsed + 1) * 86_400 + day_starts_at * 3_600,
    )


def _resident_rwkv_state(
    monkeypatch: pytest.MonkeyPatch,
    *,
    took_answers: bool = False,
    open_reviewer: bool = True,
) -> tuple[SimpleNamespace, tuple[int, int]]:
    """A collection whose RWKV state is resident, built while the day started
    at 4, under the replay semantics the collection still has."""
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_reviewer()
    reviewer.mw.col.db = SimpleNamespace()
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    if open_reviewer:
        # the Study screen is open; the save comes from the Preferences window
        reviewer.mw.reviewer = SimpleNamespace(mw=reviewer.mw)
    monkeypatch.setattr(rwkv_scheduler, "_reviewer_backend_resident_replay_keys", {})
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda *_args, **_kwargs: "canonical-replay",
    )
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    identity = replace(
        _rwkv_resident_identity(replay_key="canonical-replay"),
        replay_days=rwkv_scheduler._rwkv_replay_days(reviewer),
    )
    assert identity.replay_days == (4 * 3_600, -1)
    assert rwkv_scheduler._publish_reviewer_backend_state(
        warmup_key, identity, expected_generation=0
    )
    if took_answers:
        rwkv_scheduler._mark_reviewer_backend_identity_unknown(
            reviewer, reason="review answered"
        )
    return reviewer, warmup_key


def _preferences_saved(reviewer: SimpleNamespace) -> None:
    """What `main.on_operation_did_execute` does with the changes of a
    Preferences save (rslib/src/ops.rs: the config changed, and the operation
    is UpdatePreferences, so `study_queues` is set)."""
    rwkv_scheduler.study_queues_did_change(
        reviewer.mw,
        None,
        collection_pb2.OpChanges(config=True, mtime=True, study_queues=True),
    )


@pytest.mark.parametrize("open_reviewer", [True, False], ids=["reviewer", "deck-list"])
@pytest.mark.parametrize("took_answers", [False, True], ids=["fresh", "after-answers"])
def test_a_preferences_save_the_replay_cannot_see_keeps_the_resident_state(
    monkeypatch: pytest.MonkeyPatch,
    open_reviewer: bool,
    took_answers: bool,
) -> None:
    reviewer, warmup_key = _resident_rwkv_state(
        monkeypatch, took_answers=took_answers, open_reviewer=open_reviewer
    )
    generation_before = rwkv_scheduler._reviewer_backend_warmup_generations.get(
        warmup_key, 0
    )
    invalidations_before = rwkv_scheduler._reviewer_backend_invalidation_count
    rwkv_scheduler._rwkv_review_queue_score_maps[100] = {1: 0.25}

    _preferences_saved(reviewer)

    # kept: the next card is predicted at once
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert (
        rwkv_scheduler._reviewer_backend_warmup_generations.get(warmup_key, 0)
        == generation_before
    )
    assert rwkv_scheduler._reviewer_backend_invalidation_count == invalidations_before
    # the queue work is still thrown away, as after any study-queue change
    assert rwkv_scheduler._rwkv_study_queue_generation == 1
    assert rwkv_scheduler._rwkv_review_queue_score_maps == {}


def test_a_preferences_save_during_an_exact_rebuild_keeps_the_state_and_the_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A state that waits for its exact rebuild (after a delete) is kept too,
    and no invalidation is counted: the rebuild that runs is still of the
    collection's history, so it goes on instead of starting again."""
    reviewer, warmup_key = _resident_rwkv_state(monkeypatch)
    rwkv_scheduler._mark_reviewer_backend_identity_unknown(
        reviewer, reason="cards deleted or moved; exact rebuild pending"
    )
    rwkv_scheduler.request_exact_rwkv_rebuild(reviewer.mw, forced=True)
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    invalidations_before = rwkv_scheduler._reviewer_backend_invalidation_count
    rebuild_generation_before = rwkv_scheduler._rwkv_exact_rebuild_generation

    _preferences_saved(reviewer)

    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_invalidation_count == invalidations_before
    assert rwkv_scheduler._rwkv_exact_rebuild_generation == rebuild_generation_before
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()


@pytest.mark.parametrize(
    "day_starts_at", [5, 9], ids=["one-hour-later", "five-hours-later"]
)
@pytest.mark.parametrize("took_answers", [False, True], ids=["fresh", "after-answers"])
def test_a_moved_day_boundary_keeps_the_resident_state_and_asks_for_the_exact_rebuild(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
    day_starts_at: int,
    took_answers: bool,
) -> None:
    """The day starts at another hour (a Preferences save of "Next day starts
    at", a daylight-saving change, another timezone): some reviews are
    reviews of another day now, so the state built under 4 is not the state a
    build gives. It stays in use as an approximation, with an unknown
    identity, and the forced exact rebuild is asked for; the next card does
    not wait for a build of the whole history. The replay semantics key is
    the same."""
    reviewer, warmup_key = _resident_rwkv_state(monkeypatch, took_answers=took_answers)
    invalidations_before = rwkv_scheduler._reviewer_backend_invalidation_count
    rebuild_generation_before = rwkv_scheduler._rwkv_exact_rebuild_generation
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(
        day_starts_at=day_starts_at
    )

    _preferences_saved(reviewer)

    # kept, not thrown away
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_invalidation_count == invalidations_before
    # not the collection's history any more: nothing saves it
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
    # the exact rebuild always follows
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == [reviewer.mw]
    # the request does not say that the history moved: a rebuild that runs
    # already finds the moved boundary at its swap
    assert rwkv_scheduler._rwkv_exact_rebuild_generation == rebuild_generation_before
    assert rwkv_scheduler._reviewer_backend_resident_replay_days[warmup_key] == (
        day_starts_at * 3_600,
        -1,
    )

    # the move is dealt with once: another save of another setting keeps the
    # state as any save does, and does not start the running rebuild again
    rebuild_generation = rwkv_scheduler._rwkv_exact_rebuild_generation
    state_generation = rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key]
    _preferences_saved(reviewer)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._rwkv_exact_rebuild_generation == rebuild_generation
    assert (
        rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key]
        == state_generation
    )
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_a_moved_day_boundary_keeps_the_state_in_every_keep(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """One rule for every keep that asks whether the replay semantics still
    match (a setting changed with or without the study queues, the FSRS-7
    optimization's refresh, the reopen after a full upload): a moved day
    boundary keeps the state and asks for the exact rebuild."""

    def a_setting_changed(reviewer: SimpleNamespace) -> bool:
        rwkv_scheduler.fsrs_preset_resolution_did_change(reviewer.mw)
        return True

    keeps_in: list[Callable[[SimpleNamespace], object]] = [
        rwkv_scheduler._replay_semantics_still_match_resident_state,
        lambda reviewer: rwkv_scheduler.keep_rwkv_state_through_fsrs_optimization(
            reviewer.mw
        ),
        rwkv_scheduler._resident_state_survives_reopen,
        a_setting_changed,
    ]
    for keeps in keeps_in:
        rwkv_scheduler._reset_rwkv_exact_rebuild()
        reviewer, warmup_key = _resident_rwkv_state(monkeypatch)
        reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=5)

        assert keeps(reviewer)

        assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
        assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
        assert rwkv_scheduler.rwkv_exact_rebuild_pending()
        assert reviewer.mw in no_exact_rebuild_thread
        rwkv_scheduler.drop_unused_rwkv_state_keep(reviewer.mw)


def test_a_day_boundary_move_in_a_session_marks_the_stored_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """The stored cache gets the mark of a history change, so a close before
    the exact rebuild's swap makes the next start keep the stored state the
    same way. The kept state is not saved and does not move the stored
    marker. The save of the exact state takes the mark off."""
    rows: list[tuple[int, ...]] = [
        ((40 * 86_400 + 4 * 3_600 + 1_800) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
    ]
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"m": "t"})
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_collection_modified", lambda _r: 12345)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    key = rwkv_scheduler._RWKV_STATE_CACHE_HISTORY_CHANGED_KEY
    before = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert before is not None and key not in before

    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=5)
    _preferences_saved(reviewer)

    assert rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer) == {
        **before,
        key: True,
    }
    assert no_exact_rebuild_thread == [reviewer.mw]

    # the exact state saved again, as the exact rebuild's swap does
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer, force_rebuild=True)
    after = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert after is not None and key not in after
    assert after["collectionDays"] == [5 * 3_600, -1]


def test_a_day_that_cannot_be_read_discards_the_resident_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer, warmup_key = _resident_rwkv_state(monkeypatch)

    def explode() -> SimpleNamespace:
        raise RuntimeError("no scheduler")

    reviewer.mw.col.sched._timing_today = explode

    _preferences_saved(reviewer)

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states


def test_a_new_day_does_not_move_the_day_boundary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The day boundary is the same on every day: a state built yesterday is
    kept by a Preferences save today."""
    reviewer, warmup_key = _resident_rwkv_state(monkeypatch)
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(
        day_starts_at=4, days_elapsed=43
    )

    _preferences_saved(reviewer)

    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states


@pytest.mark.parametrize(
    "changes",
    [
        # a reschedule, an import, a bury from another window: cards changed
        collection_pb2.OpChanges(card=True, config=True, study_queues=True),
        # a deck moved or removed
        collection_pb2.OpChanges(deck=True, config=True, study_queues=True),
        # a preset changed (the deck-options save that nothing reconciled)
        collection_pb2.OpChanges(deck_config=True, config=True, study_queues=True),
        collection_pb2.OpChanges(note=True, config=True, study_queues=True),
        collection_pb2.OpChanges(notetype=True, config=True, study_queues=True),
        # legacy code called reset(): everything counts as changed
        collection_pb2.OpChanges(
            card=True,
            note=True,
            deck=True,
            tag=True,
            notetype=True,
            config=True,
            deck_config=True,
            study_queues=True,
        ),
        # nothing said about what changed
        None,
    ],
    ids=["cards", "decks", "presets", "notes", "notetypes", "reset", "unknown"],
)
def test_a_study_queue_change_that_can_change_replay_rows_still_discards_the_state(
    monkeypatch: pytest.MonkeyPatch,
    changes: collection_pb2.OpChanges | None,
) -> None:
    """The keep is for operations that wrote settings only. One that changed
    cards, notes, decks or presets can change the rows the replay reads with
    the replay semantics key and the day boundary unchanged."""
    reviewer, warmup_key = _resident_rwkv_state(monkeypatch)

    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1


def test_a_settings_save_that_changes_the_replay_semantics_discards_the_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reviewer, warmup_key = _resident_rwkv_state(monkeypatch)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_replay_semantics_key",
        lambda *_args, **_kwargs: "the-settings-the-replay-reads-changed",
    )

    _preferences_saved(reviewer)

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states


def test_a_preferences_save_while_the_state_loads_discards_the_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No state is resident while a restore or build runs, so nothing says
    what that work read: it is thrown away, as before."""
    reviewer, warmup_key = _resident_rwkv_state(monkeypatch)
    rwkv_scheduler._reviewer_backend_warmup_pending_generations[warmup_key] = 0

    _preferences_saved(reviewer)

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_warmup_generations[warmup_key] == 1


# Pins spec/scheduling.md#sched.rwkv-replay-day-boundary
def test_the_replay_day_boundary_decides_the_day_of_every_review() -> None:
    """Two scheduler days with the same boundary give every review the same
    day; with another boundary some review gets another day."""

    def days_of(timing: SimpleNamespace) -> list[int]:
        # a review every 37 minutes over the last 50 days
        return [
            rwkv_scheduler._historical_review_day_offset(
                review_secs * 1000,
                days_elapsed=timing.days_elapsed,
                next_day_at=timing.next_day_at,
            )
            for review_secs in range(
                timing.next_day_at - 50 * 86_400, timing.next_day_at - 86_400, 37 * 60
            )
        ]

    def shifted(timing: SimpleNamespace, days: int) -> SimpleNamespace:
        return SimpleNamespace(
            days_elapsed=timing.days_elapsed + days,
            next_day_at=timing.next_day_at + days * 86_400,
        )

    boundary = rwkv_scheduler._rwkv_replay_days_of_timing
    at_4 = _scheduler_day(day_starts_at=4, days_elapsed=2_124)
    # tomorrow, and in a month: the same boundary, the same days
    for later in (1, 30):
        assert boundary(shifted(at_4, later)) == boundary(at_4)
    assert days_of(at_4) == [
        rwkv_scheduler._historical_review_day_offset(
            review_secs * 1000,
            days_elapsed=at_4.days_elapsed + 30,
            next_day_at=at_4.next_day_at + 30 * 86_400,
        )
        for review_secs in range(
            at_4.next_day_at - 50 * 86_400, at_4.next_day_at - 86_400, 37 * 60
        )
    ]
    # another hour, another timezone (the boundary an hour earlier), another
    # creation day (every review one day later): other days
    for other in (
        _scheduler_day(day_starts_at=9, days_elapsed=2_124),
        SimpleNamespace(
            days_elapsed=at_4.days_elapsed, next_day_at=at_4.next_day_at - 3_600
        ),
        SimpleNamespace(
            days_elapsed=at_4.days_elapsed + 1, next_day_at=at_4.next_day_at
        ),
    ):
        assert boundary(other) != boundary(at_4)
        assert [
            rwkv_scheduler._historical_review_day_offset(
                review_secs * 1000,
                days_elapsed=other.days_elapsed,
                next_day_at=other.next_day_at,
            )
            for review_secs in range(
                at_4.next_day_at - 50 * 86_400, at_4.next_day_at - 86_400, 37 * 60
            )
        ] != days_of(at_4)
    # a scheduler day that cannot be read has no boundary
    assert boundary(None) is None
    assert boundary(SimpleNamespace(days_elapsed=1, next_day_at=None)) is None


def _review_days(runtime: _CacheRuntime) -> list[int | None]:
    return [review_input.day_offset for review_input in runtime.answered_inputs]


# Pins spec/scheduling.md#sched.rwkv-replay-day-boundary
@pytest.mark.parametrize(
    "day_starts_at", [5, 9], ids=["one-hour-later", "five-hours-later"]
)
def test_a_start_after_a_moved_day_boundary_keeps_the_stored_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
    day_starts_at: int,
) -> None:
    """The day boundary moved while Clanki was closed (a daylight-saving
    change, travel, a synced "Next day starts at"), and reviews changed day.
    The start restores the stored state and keeps it as after a history
    change: the first card does not wait for a build of the whole history
    (199 s on 868,000 reviews). The stored cache gets the mark, the exact
    rebuild is asked for, and a second start before its swap keeps the stored
    state again. The exact state, once saved, is the one a build from
    nothing gives under the new boundary."""
    # 04:30 on day 40 (day 40 under 4, day 39 under 5 and 9), 06:00 on day
    # 41 (day 41 under 4 and 5, day 40 under 9), 12:00 on day 41
    rows: list[tuple[int, ...]] = [
        ((40 * 86_400 + 4 * 3_600 + 1_800) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((41 * 86_400 + 6 * 3_600) * 1000, 2, 20, 100, 3, 1234, 1, 3, 2500),
        ((41 * 86_400 + 12 * 3_600) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"m": "t"})
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_collection_modified", lambda _r: 12345)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    built = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(built))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert _review_days(built) == [40, 41, 41]
    saved = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert saved is not None
    key = rwkv_scheduler._RWKV_STATE_CACHE_HISTORY_CHANGED_KEY

    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(
        day_starts_at=day_starts_at
    )
    whole_builds: list[object] = []
    real_warm_up = rwkv_scheduler._warm_up_rwkv_reviews

    def counted_warm_up(*args: Any, **kwargs: Any) -> Any:
        whole_builds.append(kwargs.get("review_ids"))
        return real_warm_up(*args, **kwargs)

    for start in ("the first start", "a second start before the swap"):
        rwkv_scheduler._reset_rwkv_exact_rebuild()
        no_exact_rebuild_thread.clear()
        kept = _CacheRuntime()
        set_reviewer_backend(RwkvStatefulReviewerBackend(kept))
        monkeypatch.setattr(rwkv_scheduler, "_warm_up_rwkv_reviews", counted_warm_up)

        assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer), start

        # the stored state, no review replayed, no build
        assert kept.restored_cache_states == [b"runtime-cache"], start
        assert kept.reviewed == [], start
        assert whole_builds == [], start
        assert rwkv_scheduler._reviewer_backend_ready_for_review(reviewer), start
        # kept: identity unknown, marked, never saved, exact rebuild asked for
        warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
        assert warmup_key is not None
        assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
        assert rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer) == {
            **saved,
            key: True,
        }, start
        assert rwkv_scheduler.rwkv_exact_rebuild_pending(), start
        assert no_exact_rebuild_thread == [reviewer.mw], start
        monkeypatch.setattr(rwkv_scheduler, "_warm_up_rwkv_reviews", real_warm_up)

    # the exact state saved, as the exact rebuild's swap does: it is the
    # cold build of the new boundary, and the mark is gone
    exact = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(exact))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer, force_rebuild=True)
    assert _review_days(exact) == ([39, 41, 41] if day_starts_at == 5 else [39, 40, 41])
    after = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert after is not None and key not in after
    assert after["collectionDays"] == [day_starts_at * 3_600, -1]
    # and the start after that restores it as the collection's
    restored = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored))
    no_exact_rebuild_thread.clear()
    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer)
    assert restored.reviewed == []
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is not None
    assert no_exact_rebuild_thread == []


# Pins spec/scheduling.md#sched.rwkv-replay-day-boundary
def test_a_kept_boundary_path_that_fails_leaves_no_history_mark(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """The mark of a history change goes on only once the kept state has
    passed its checks. A mark left by a failed keep would block the idle-save
    rollback and the exact checks of the next start, while no state was kept
    to justify it."""
    # 04:30 on day 40, 06:00 and 12:00 on day 41
    rows: list[tuple[int, ...]] = [
        ((40 * 86_400 + 4 * 3_600 + 1_800) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((41 * 86_400 + 6 * 3_600) * 1000, 2, 20, 100, 3, 1234, 1, 3, 2500),
        ((41 * 86_400 + 12 * 3_600) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"m": "t"})
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_collection_modified", lambda _r: 12345)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    saved = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert saved is not None
    key = rwkv_scheduler._RWKV_STATE_CACHE_HISTORY_CHANGED_KEY

    # the boundary moves only: the state is kept, and the mark goes on
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=5)

    def keep() -> object:
        return rwkv_scheduler._read_rwkv_state_cache_saved_under_another_day_boundary(
            reviewer,
            backend=rwkv_scheduler._reviewer_backend,
            cache_dir=rwkv_scheduler._rwkv_state_cache_dir(reviewer),
            metadata=saved,
            ignored_review_ids=(),
            dynamic_preset_replay_enabled=(
                rwkv_scheduler._rwkv_dynamic_preset_replay_enabled_for_collection(
                    reviewer
                )
            ),
            collection_marker=rwkv_scheduler._rwkv_collection_marker(reviewer.mw.col),
        )

    assert keep() is not None
    marked = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert marked is not None and marked[key] is True
    # put the stored cache back to what the failed attempt will see
    assert rwkv_scheduler._write_rwkv_state_cache_metadata_if_unchanged(
        reviewer, marked, saved
    )

    # and now a review before the saved state's last one is gone: the kept
    # path's count check fails, and no mark is left behind
    rows.pop(0)

    assert keep() is None
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None and key not in metadata


# Pins spec/scheduling.md#sched.rwkv-replay-day-boundary
def test_a_moved_day_boundary_that_moves_no_review_restores_the_exact_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """The boundary moved by an hour and no review was made in that hour of
    any day: every review has the day it had. When the history check can say
    so, the stored state is restored as the collection's: no mark and no
    rebuild."""
    rows: list[tuple[int, ...]] = [
        ((40 * 86_400 + 12 * 3_600) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
    ]
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"m": "t"})
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_collection_modified", lambda _r: 12345)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    saved = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert saved is not None

    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=5)
    # the fingerprint of the history under the new boundary is the stored one
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_historical_review_fingerprint",
        lambda *_args, **_kwargs: SimpleNamespace(
            history_is_valid=True,
            history_prefix_is_valid=True,
            queried_review_count=1,
        ),
    )
    restored = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored))

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer)

    assert restored.reviewed == []
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is not None
    assert no_exact_rebuild_thread == []
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert rwkv_scheduler._RWKV_STATE_CACHE_HISTORY_CHANGED_KEY not in metadata
    # the restore checked the history under the new boundary and records it
    assert metadata["collectionDays"] == [5 * 3_600, -1]


# Pins spec/scheduling.md#sched.rwkv-replay-day-boundary
def test_a_moved_day_boundary_rebuilds_the_stored_state_as_a_cold_build_does(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The stored cache's marker said "the same collection" after a change of
    the day boundary that left the modification time as it was (a timezone
    change, a config write the scheduler reads on the next day): the state
    built under the old boundary was restored as it was. With the boundary in
    the marker the history is checked, and the state is built again."""
    # 03:00 and 06:00 on day 40, 06:00 on day 41
    rows: list[tuple[int, ...]] = [
        ((40 * 86_400 + 3 * 3_600) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((40 * 86_400 + 6 * 3_600) * 1000, 2, 20, 100, 3, 1234, 1, 3, 2500),
        ((41 * 86_400 + 6 * 3_600) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"m": "t"})
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_collection_modified", lambda _r: 12345)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)

    built = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(built))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert _review_days(built) == [39, 40, 41]
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["collectionDays"] == [4 * 3_600, -1]
    # the built state knows its boundary
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._reviewer_backend_resident_replay_days[warmup_key] == (
        4 * 3_600,
        -1,
    )

    # nothing changed: the stored state is restored, nothing is replayed
    restored = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert restored.reviewed == []

    # the day starts at 9 now; the modification time, the review log and the
    # cards are the same
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=9)
    after_the_change = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(after_the_change))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    cold = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(cold))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer, force_rebuild=True)

    # the reviews at 06:00 are reviews of the day before now
    assert _review_days(cold) == [39, 39, 40]
    assert _review_days(after_the_change) == _review_days(cold)
    assert after_the_change.answered_inputs == cold.answered_inputs
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["collectionDays"] == [9 * 3_600, -1]

    # and back to 4: built again, as a cold build under 4
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    back = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(back))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert _review_days(back) == [39, 40, 41]


# Pins spec/scheduling.md#sched.rwkv-replay-day-boundary
def test_a_stored_cache_without_the_day_boundary_is_still_restored(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The stored cache of a Clanki from before the marker had the day
    boundary: the first start after the update restores it as before (no
    build of the whole history). That restore checked nothing about the
    boundary, so it writes none; the next save, which reads the history under
    the boundary, records it."""
    rows: list[tuple[int, ...]] = [
        ((40 * 86_400 + 3 * 3_600) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((40 * 86_400 + 6 * 3_600) * 1000, 2, 20, 100, 3, 1234, 1, 3, 2500),
    ]
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"m": "t"})
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_collection_modified", lambda _r: 12345)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    # the cache as the old Clanki wrote it
    meta_path = (
        tmp_path / "rwkv-state-cache" / rwkv_scheduler._RWKV_STATE_CACHE_META_FILE
    )
    old = json.loads(meta_path.read_text(encoding="utf8"))
    assert old.pop("collectionDays") == [4 * 3_600, -1]
    assert old["collectionMod"] == 12345
    meta_path.write_text(json.dumps(old), encoding="utf8")

    history_reads: list[object] = []
    real_inputs = rwkv_scheduler._historical_rwkv_review_inputs

    def counted_inputs(*args: Any, **kwargs: Any) -> Any:
        history_reads.append(kwargs.get("after_review_id"))
        return real_inputs(*args, **kwargs)

    monkeypatch.setattr(
        rwkv_scheduler, "_historical_rwkv_review_inputs", counted_inputs
    )
    restored = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True

    # restored from the file: no review replayed, the history not read
    assert restored.reviewed == []
    assert history_reads == []
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    assert rwkv_scheduler._reviewer_backend_resident_replay_days[warmup_key] == (
        4 * 3_600,
        -1,
    )
    # the restore wrote nothing
    assert json.loads(meta_path.read_text(encoding="utf8")) == old

    # a review later, the restore replays it and saves: the boundary is there
    rows.append(((41 * 86_400 + 6 * 3_600) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400))
    after_a_review = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(after_a_review))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    assert after_a_review.reviewed == [(1, 3)]
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["collectionDays"] == [4 * 3_600, -1]
    assert metadata["reviewCount"] == 3


# Pins spec/scheduling.md#sched.rwkv-replay-day-boundary
def test_the_stored_marker_does_not_follow_the_collection_over_a_moved_day_boundary(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """After a change the replay does not read, the stored marker moves to
    the collection's new modification time. Not when the day boundary moved:
    the next start would take the stored state for the collection's."""
    collection_mod = 2
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_collection_modified", lambda _reviewer: collection_mod
    )
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=[])
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    identity = _rwkv_resident_identity()
    cache_dir = tmp_path / "rwkv-state-cache"
    cache_dir.mkdir()

    def store(days: list[int] | None) -> None:
        metadata: dict[str, object] = {
            "version": rwkv_scheduler._RWKV_STATE_CACHE_VERSION,
            "lastReviewId": identity.last_review_id,
            "reviewCount": identity.review_count,
            "historyHash": identity.history_hash,
            "replayKey": identity.replay_key,
            "collectionMod": 1,
            "collectionContent": [0, 0, 0, 2, 0, 0],
        }
        if days is not None:
            metadata["collectionDays"] = days
        rwkv_scheduler._atomic_write(
            cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_META_FILE,
            json.dumps(metadata).encode("utf8"),
        )

    def stored() -> dict[str, object]:
        metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
        assert metadata is not None
        return metadata

    store([4 * 3_600, -1])
    rwkv_scheduler._refresh_rwkv_state_cache_collection_mod(reviewer, identity)
    assert stored()["collectionMod"] == collection_mod

    store([4 * 3_600, -1])
    reviewer.mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=9)
    rwkv_scheduler._refresh_rwkv_state_cache_collection_mod(reviewer, identity)
    assert stored()["collectionMod"] == 1
    assert stored()["collectionDays"] == [4 * 3_600, -1]
    # a sync that brought nothing does not carry it over either
    rwkv_scheduler.carry_rwkv_state_cache_marker_through_sync(
        reviewer.mw, before=1, after=collection_mod
    )
    assert stored()["collectionMod"] == 1

    # a cache from before the marker had the boundary: moved as before. No
    # boundary is written: nothing here read the history under one
    store(None)
    rwkv_scheduler._refresh_rwkv_state_cache_collection_mod(reviewer, identity)
    assert stored()["collectionMod"] == collection_mod
    assert "collectionDays" not in stored()


# Pins spec/ui.md#ui.card-info-one-algorithm: RWKV-Curve's R in card info and
# AnkiConnect counts from the review whose curve RWKV stored, the card's
# newest review that the replay reads: not a newer preview (a Filtered row
# with no ease factor), not a review the resident state was built without,
# and not a Rescheduled row.
def test_rwkv_curve_last_replayed_review_skips_previews_and_ignored_reviews(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = sqlite3.connect(":memory:")
    db.execute(
        "create table revlog (id integer, cid integer, ease integer, "
        "type integer, factor integer)"
    )
    db.executemany(
        "insert into revlog values (?, ?, ?, ?, ?)",
        [
            (1_000, 7, 3, 1, 2500),  # the replayed review
            (2_000, 7, 3, 3, 0),  # a preview
            (3_000, 7, 3, 1, 2500),  # a review the resident state ignores
            (4_000, 7, 0, 5, 0),  # Set Due Date
            (5_000, 8, 3, 1, 2500),  # another card
        ],
    )

    class DB:
        def scalar(self, sql: str, *args: object) -> object:
            row = db.execute(sql, args).fetchone()
            return row[0] if row else None

    reviewer = SimpleNamespace(mw=SimpleNamespace(col=SimpleNamespace(db=DB())))
    monkeypatch.setattr(
        rwkv_scheduler, "_resident_ignored_review_ids", lambda _reviewer: (3_000,)
    )
    card = SimpleNamespace(id=7)

    assert rwkv_scheduler.rwkv_curve_last_replayed_review_id(reviewer, card) == 1_000
    monkeypatch.setattr(
        rwkv_scheduler, "_resident_ignored_review_ids", lambda _reviewer: ()
    )
    assert rwkv_scheduler.rwkv_curve_last_replayed_review_id(reviewer, card) == 3_000
    assert (
        rwkv_scheduler.rwkv_curve_last_replayed_review_id(
            reviewer, SimpleNamespace(id=9)
        )
        is None
    )


# Pins spec/scheduling.md#sched.rwkv-live-learning-start-fresh: a live answer that
# starts a card's history again (its first answer after Forget) starts the
# card fresh, as a rebuild does: no card state from its earlier reviews, and
# the runtime forgets the card's own counters and curve first. Other answers
# continue the card's state.
def test_live_learning_start_starts_the_card_fresh() -> None:
    class Runtime:
        def __init__(self) -> None:
            self.card_states: list[object | None] = []
            self.forgotten: list[int] = []

        def forget_card(self, card_id: int) -> bool:
            self.forgotten.append(card_id)
            return True

        def review(
            self,
            *,
            review_input: RwkvReviewInput,
            card_state: object | None,
            note_state: object | None,
            deck_state: object | None,
            preset_state: object | None,
            global_state: object | None,
        ) -> RwkvReviewTransition:
            del note_state, deck_state, preset_state, global_state
            self.card_states.append(card_state)
            return RwkvReviewTransition(
                card_state=f"card-{len(self.card_states)}".encode()
            )

    runtime = Runtime()
    backend = RwkvStatefulReviewerBackend(runtime)
    review = replace(
        _rwkv_review_input(card_id=1, note_id=10),
        is_query=False,
        ease=3,
        card_type=int(RwkvReviewState.REVIEW),
    )
    learn_start = replace(review, card_type=int(RwkvReviewState.LEARN_START))

    backend.review_input_answered(review)
    backend.review_input_answered(review)
    assert runtime.card_states == [None, b"card-1"]
    assert runtime.forgotten == []
    assert not backend.stale_since_forget

    # Forget made the card new; its next answer is a learning start
    backend.review_input_answered(learn_start)
    assert runtime.card_states[-1] is None
    assert runtime.forgotten == [1]
    # the shared states still hold the card's earlier reviews until a rebuild
    assert backend.stale_since_forget

    backend.review_input_answered(review)
    assert runtime.card_states[-1] == b"card-3"

    # the state cache keeps the mark; a replay from nothing clears it
    set_reviewer_backend(backend)
    history = _rwkv_checkpoint_test_history(2)
    metadata = rwkv_scheduler._rwkv_state_cache_metadata(
        _rwkv_reviewer(),
        history,
        snapshot_review_id=history.last_review_id,
        base_metadata={},
    )
    assert metadata["staleSinceForget"] is True
    backend.reset_cache_snapshot()
    assert not backend.stale_since_forget
    metadata = rwkv_scheduler._rwkv_state_cache_metadata(
        _rwkv_reviewer(),
        history,
        snapshot_review_id=history.last_review_id,
        base_metadata={"staleSinceForget": True},
    )
    assert "staleSinceForget" not in metadata


# Pins spec/scheduling.md#sched.rwkv-review-order: before the study queue
# is built, the reviewer hands it the stored RWKV-Curve curves of the cards
# the queue names (those without a held curve for their last review), with
# the review times the queue named; never an R value.
def test_rwkv_curve_queue_gets_the_stored_curves_of_the_cards_it_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contextlib import contextmanager

    calls: list[tuple[str, dict[str, object]]] = []

    class CollectionBackend:
        def rwkv_review_queue_curve_cards(self, **kwargs: object) -> object:
            calls.append(("cards", kwargs))
            return SimpleNamespace(card_ids=[11, 12], last_review_secs=[100, 200])

        def set_rwkv_review_queue_curves(self, **kwargs: object) -> None:
            calls.append(("set", kwargs))

    class RwkvBackend:
        def card_curve_weights(self, card_ids: list[int]) -> tuple[list[int], bytes]:
            calls.append(("read", {"card_ids": card_ids}))
            # card 12 has no stored curve
            return [11], b"curve-11"

    reviewer = SimpleNamespace(
        mw=SimpleNamespace(col=SimpleNamespace(_backend=CollectionBackend()))
    )
    token = SimpleNamespace(
        backend=object(),
        backend_assignment_generation=3,
        resident_state_key=(1, 2),
        resident_state_generation=4,
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_capture_reviewer_backend_prediction_state_token",
        lambda _reviewer: token,
    )

    @contextmanager
    def access(**_kwargs: object) -> Iterator[object]:
        yield RwkvBackend()

    monkeypatch.setattr(
        rwkv_scheduler, "_try_reviewer_backend_prediction_access", access
    )

    rwkv_scheduler.prepare_rwkv_curve_queue_curves(reviewer, 5)

    state = rwkv_scheduler._rwkv_queue_curve_state(cast(Any, token))
    assert calls == [
        ("cards", {"deck_id": 5, "state": state}),
        ("read", {"card_ids": [11, 12]}),
        (
            "set",
            {
                "state": state,
                "card_ids": [11, 12],
                "last_review_secs": [100, 200],
                "curve_card_ids": [11],
                "curves": b"curve-11",
            },
        ),
    ]

    # RWKV not ready: nothing is asked or handed over
    calls.clear()
    monkeypatch.setattr(
        rwkv_scheduler,
        "_capture_reviewer_backend_prediction_state_token",
        lambda _reviewer: None,
    )
    rwkv_scheduler.prepare_rwkv_curve_queue_curves(reviewer, 5)
    assert calls == []


# Pins spec/scheduling.md#sched.rwkv-review-order: the RWKV state the
# queue's curves belong to changes with a build of the whole state, not with
# an answer, so the queue is not built again after every answer.
def test_rwkv_queue_curve_state_changes_with_a_build_not_an_answer() -> None:
    class Runtime:
        def review(self, **kwargs: object) -> RwkvReviewTransition:
            return RwkvReviewTransition(card_state=b"card")

    backend = RwkvStatefulReviewerBackend(cast(Any, Runtime()))

    def state() -> int:
        token = SimpleNamespace(
            backend=backend,
            backend_assignment_generation=1,
            resident_state_key=(1, 2),
            resident_state_generation=0,
        )
        return rwkv_scheduler._rwkv_queue_curve_state(cast(Any, token))

    before = state()
    backend.review_input_answered(
        replace(
            _rwkv_review_input(card_id=1, note_id=10),
            is_query=False,
            ease=3,
            card_type=int(RwkvReviewState.REVIEW),
        )
    )
    assert state() == before
    backend.reset_cache_snapshot()
    assert state() != before


@pytest.mark.parametrize(
    ("rwkv_curve", "order", "expected"),
    [
        (True, "REVIEW_CARD_ORDER_RETRIEVABILITY_ASCENDING", True),
        (True, "REVIEW_CARD_ORDER_RELATIVE_OVERDUENESS", True),
        # read as descending retrievability under RWKV
        (True, "REVIEW_CARD_ORDER_EASE_ASCENDING", True),
        (True, "REVIEW_CARD_ORDER_DAY", False),
        (False, "REVIEW_CARD_ORDER_RETRIEVABILITY_ASCENDING", False),
    ],
)
def test_rwkv_curve_queue_curves_only_for_its_retrievability_orders(
    rwkv_curve: bool, order: str, expected: bool
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-review-order: only an RWKV-Curve
    preset whose order ranks by retrievability reads the curves."""
    config: dict[str, object] = {
        "rwkvReviewEnabled": rwkv_curve,
        "reviewOrder": getattr(deck_config_pb2.DeckConfig.Config, order),
    }
    assert rwkv_scheduler._rwkv_curve_queue_uses_curves(config) is expected


# Pins spec/scheduling.md#sched.rwkv-review-order through the backend: the
# collection names the due cards without a held curve, takes their curves,
# and the queue's retrievability order follows the curves now.
def test_rwkv_curve_queue_ranks_by_the_curves_handed_over(tmp_path: Path) -> None:
    from anki.collection import Collection as AnkiCollection

    col = AnkiCollection(str(tmp_path / "collection.anki2"))
    try:
        deck_id = col.decks.id("RWKV")
        conf = col.decks.config_dict_for_deck_id(deck_id)
        conf["rwkvReviewEnabled"] = True
        conf["reviewOrder"] = (
            deck_config_pb2.DeckConfig.Config.REVIEW_CARD_ORDER_RETRIEVABILITY_ASCENDING
        )
        col.decks.update_config(conf)
        col.decks.select(deck_id)
        today = col.sched.today
        card_ids = []
        notetype = col.models.all()[0]
        for _ in range(3):
            note = col.new_note(notetype)
            note.fields[0] = "front"
            col.add_note(note, deck_id)
            card = note.cards()[0]
            card.type = card.queue = 2
            card.due = today
            card.ivl = 10
            card.last_review_time = int(time.time()) - 10 * 86_400
            col.update_card(card, skip_undo_entry=True)
            card_ids.append(card.id)
        backend = col._backend

        wanted = backend.rwkv_review_queue_curve_cards(deck_id=deck_id, state=7)
        assert sorted(wanted.card_ids) == sorted(card_ids)

        def basis_curve(basis: int) -> bytes:
            weights = [0.0] * basis + [1.0]
            return struct.pack(f"<I{len(weights)}f", len(weights), *weights)

        # the first card has no stored curve; the third decays fastest
        backend.set_rwkv_review_queue_curves(
            state=7,
            card_ids=list(wanted.card_ids),
            last_review_secs=list(wanted.last_review_secs),
            curve_card_ids=[card_ids[1], card_ids[2]],
            curves=basis_curve(100) + basis_curve(70),
        )
        assert not backend.rwkv_review_queue_curve_cards(
            deck_id=deck_id, state=7
        ).card_ids

        queued = col.sched.get_queued_cards(fetch_limit=3)
        assert [entry.card.id for entry in queued.cards] == [
            card_ids[2],
            card_ids[1],
            card_ids[0],
        ]
    finally:
        col.close()


# Pins spec database.dbproxy-read-only: the RWKV history read of one card
# (`with eligible as ...`, run after a new card's first answer and at Grade
# Now) is a read, so it leaves "Undo Answer Card" and the study queue.
def test_the_rwkv_history_read_keeps_undo_answer_card(tmp_path: Path) -> None:
    from anki.cards import CardId
    from anki.collection import Collection as AnkiCollection
    from anki.scheduler.v3 import CardAnswer
    from anki.scheduler.v3 import Scheduler as V3Scheduler

    col = AnkiCollection(str(tmp_path / "history-read.anki2"))
    try:
        for front in ("one", "two"):
            # the stock notetype, not its name: another test may have changed
            # the language its name and fields are created in
            note = col.new_note(col.models.current())
            note.fields[0] = front
            col.add_note(note, DeckId(1))
        sched = col.sched
        assert isinstance(sched, V3Scheduler)
        top = sched.get_queued_cards().cards[0]
        card = col.get_card(CardId(top.card.id))
        card.start_timer()
        sched.answer_card(
            sched.build_answer(card=card, states=top.states, rating=CardAnswer.GOOD)
        )
        undo = col.undo_status().undo
        assert undo

        reviewer = SimpleNamespace(mw=SimpleNamespace(col=col))
        rows = rwkv_scheduler._rwkv_card_history_rows(reviewer, [card.id])

        assert [row[0] for row in rows] == col.db.list(
            "select id from revlog where cid = ?", card.id
        )
        assert col.undo_status().undo == undo
    finally:
        col.close(downgrade=False)


# Pins spec/ui.md#ui.close-stops-rwkv-work


class _ClosingCol:
    """A collection that records the rows written to it."""

    def __init__(self) -> None:
        self.stored: list[int] = []
        self._backend = SimpleNamespace(
            set_rwkv_review_retrievability_cache_rows=lambda source, rows: (
                self.stored.extend(row.revlog_id for row in rows)
            )
        )


def test_a_writer_drops_its_rows_once_the_close_begins() -> None:
    col = _ClosingCol()
    writer = rwkv_scheduler._RwkvReviewRetrievabilityCacheWriter(
        SimpleNamespace(mw=SimpleNamespace(col=col))
    )
    writer.record_many([(1, 0.5), (2, 0.5)])
    writer.flush()
    assert col.stored == [1, 2]

    assert rwkv_scheduler.stop_background_work_for_close(col, timeout=0)
    writer.record_many([(3, 0.5)])
    # the rows of the unfinished batch are dropped, and the pass stops
    with pytest.raises(rwkv_scheduler._CollectionClosing):
        writer.flush()
    assert col.stored == [1, 2]
    # dropped rows are not counted as saved, so no resume point covers them
    assert writer.written == 2


def test_the_close_waits_for_the_recording_pass_to_stop(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    col = _ClosingCol()
    mw = SimpleNamespace(
        col=col,
        pm=SimpleNamespace(profileFolder=lambda: str(tmp_path)),
        state="deckBrowser",
    )
    monkeypatch.setattr(rwkv_scheduler, "_run_on_main", lambda mw, fn: None)
    monkeypatch.setattr(
        rwkv_scheduler, "recordings_pass_rest_seconds", lambda mw, seconds: 0.0
    )
    failures: list[str] = []
    monkeypatch.setattr(
        rwkv_scheduler.logger,
        "exception",
        lambda message, *args: failures.append(message),
    )
    batches: list[int] = []
    running = threading.Event()

    def recompute(mw: object, *, between_batches: Callable[[], None], **_: Any) -> bool:
        writer = rwkv_scheduler._RwkvReviewRetrievabilityCacheWriter(
            SimpleNamespace(mw=mw)
        )
        # batches of rows, each saved, until the close stops the pass
        for review_id in range(1, 10_000):
            writer.record_many([(review_id, 0.5)])
            writer.flush()
            batches.append(review_id)
            running.set()
            time.sleep(0.005)
            between_batches()
        return True

    monkeypatch.setattr(rwkv_scheduler, "recompute_rwkv_calibration_data", recompute)

    rwkv_scheduler.recompute_rwkv_calibration_data_in_background(mw)
    assert running.wait(5)
    # the close marks the collection while mw.col still points at it
    assert rwkv_scheduler.stop_background_work_for_close(col, timeout=5)

    # the pass has ended, and no row reached the collection after the close
    # began
    assert not rwkv_scheduler.rwkv_recordings_pass_running()
    assert rwkv_scheduler._background_passes == 0
    written = list(col.stored)
    time.sleep(0.05)
    assert col.stored == written
    assert written == batches[: len(written)]
    # a pass the close stopped did not fail
    assert failures == []


def test_the_close_waits_for_background_rwkv_work() -> None:
    col = _ClosingCol()
    release = threading.Event()
    done: list[str] = []

    class Taskman:
        def run_in_background(
            self, task: Callable[[], object], on_done: Callable, uses_collection: bool
        ) -> None:
            def run() -> None:
                future: Future[object] = Future()
                future.set_result(task())
                on_done(future)

            threading.Thread(target=run, daemon=True).start()

    def task() -> str:
        release.wait(5)
        done.append("task")
        return "ok"

    rwkv_scheduler._run_in_background(
        SimpleNamespace(taskman=Taskman()), task, lambda future: None
    )
    # still running: a close that cannot wait says so
    assert not rwkv_scheduler.stop_background_work_for_close(col, timeout=0.05)
    release.set()
    assert rwkv_scheduler.stop_background_work_for_close(col, timeout=5)
    assert done == ["task"]
    assert rwkv_scheduler._background_passes == 0


def test_a_build_stopped_by_the_close_refreshes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    refreshed: list[str] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_redraw_open_card_info",
        lambda mw: refreshed.append("card info"),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_active_rwkv_count_view",
        lambda mw: refreshed.append("deck list") or True,
    )
    mw = SimpleNamespace(col=None)

    rwkv_scheduler._finish_rwkv_state_cache_operation(
        mw, ready=False, prewarm_reason="state cache build"
    )

    assert refreshed == []


class _DeletionDB:
    """A collection with one reviewed card (1, note 10, deck 100) and a second
    one (2, note 20, deck 100); `deleted` and `moved` change it."""

    def __init__(self) -> None:
        self.deleted: set[int] = set()
        self.moved: dict[int, int] = {}
        self.reviewed: tuple[int, ...] = (1, 2)

    def _cards(self, card_ids: list[int]) -> list[tuple[int, int, int]]:
        rows = {1: (1, 10, 100), 2: (2, 20, 100)}
        return [
            (card_id, rows[card_id][1], self.moved.get(card_id, rows[card_id][2]))
            for card_id in card_ids
            if card_id in rows and card_id not in self.deleted
        ]

    @staticmethod
    def _ids(sql: str) -> list[int]:
        return [int(value) for value in re.findall(r"\d+", sql.rpartition(" in ")[2])]

    def list(self, sql: str, *args: object) -> list[int]:
        if "select distinct cid" in sql:
            # the review log keeps the reviews of a deleted card
            asked = self._ids(sql.partition("where cid in")[2].partition("and")[0])
            return [card_id for card_id in self.reviewed if card_id in asked]
        assert "select id from cards where id in" in sql
        return [row[0] for row in self._cards(self._ids(sql))]

    def all(self, sql: str, *args: object) -> list[tuple[int, int, int]]:
        assert "select id, nid" in sql
        return self._cards(self._ids(sql.rpartition("where id in")[2]))

    def scalar(self, sql: str, *args: object) -> int:
        assert sql == "select mod from col"
        return 123


def _deletion_reviewer(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[SimpleNamespace, _DeletionDB, tuple[int, int], _UndoCounter]:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.reviewer = reviewer
    db = _DeletionDB()
    reviewer.mw.col.db = db
    reviewer.mw.col.get_config = lambda _key: None
    counter = _UndoCounter(reviewer)
    counter.set(4)
    monkeypatch.setattr("aqt.mw", reviewer.mw)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_resolved_fsrs_preset_ids",
        lambda _reviewer, card_ids: {card_id: "preset" for card_id in card_ids},
    )
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity()
    )
    return reviewer, db, warmup_key, counter


def test_a_card_deletion_keeps_the_resident_state_and_starts_the_exact_rebuild(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: deleting a card
    with reviews keeps the resident state, so the next card's intervals are
    ready at once, and starts the exact rebuild. Before, the state was thrown
    away and the stored cache could not restore it (B-034)."""
    reviewer, db, warmup_key, counter = _deletion_reviewer(monkeypatch)
    refreshed_markers: list[object] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_rwkv_state_cache_collection_mod",
        lambda _reviewer, identity: refreshed_markers.append(identity),
    )
    changes = collection_pb2.OpChanges(card=True, note=True, study_queues=True)

    def delete() -> collection_pb2.OpChanges:
        db.deleted.add(1)
        counter.set(5)
        return changes

    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col, delete, card_ids=[1]
    )
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)

    # the state stays, and still predicts
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_ready_for_review(reviewer)
    # it no longer matches the history, so it never marks the stored cache
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
    assert refreshed_markers == []
    assert set(rwkv_scheduler._rwkv_exact_rebuild_divergent_cards) == {1}
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == [reviewer.mw]


def test_a_mutation_that_changes_the_review_log_still_discards_the_state(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a
    mutation that also changes the review log throws the state away as
    before."""
    reviewer, db, warmup_key, counter = _deletion_reviewer(monkeypatch)

    def delete() -> collection_pb2.OpChanges:
        db.deleted.add(1)
        db.reviewed = (2,)
        counter.set(5)
        return collection_pb2.OpChanges(card=True, study_queues=True)

    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col, delete, card_ids=[1, 2]
    )

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == []


def test_moving_a_reviewed_card_keeps_the_resident_state_and_starts_the_rebuild(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a move
    of a card with reviews to another deck changes the deck (and maybe the
    preset) every past review went through. The state stays, so the next
    card's intervals are ready at once; the rebuild starts; moving the card
    back before the swap leaves nothing to rebuild."""
    reviewer, db, warmup_key, counter = _deletion_reviewer(monkeypatch)
    changes = collection_pb2.OpChanges(card=True, study_queues=True)

    def move_to(deck_id: int) -> Callable[[], collection_pb2.OpChanges]:
        def move() -> collection_pb2.OpChanges:
            db.moved[2] = deck_id
            counter.set(counter.value + 1)
            return changes

        return move

    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col, move_to(200), card_ids=[2]
    )
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)

    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_ready_for_review(reviewer)
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
    resident = rwkv_scheduler._rwkv_exact_rebuild_divergent_cards[2]
    assert resident is not None and resident.deck_id == 100
    assert no_exact_rebuild_thread == [reviewer.mw]

    # a second move keeps what the state has; a move back ends the difference
    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col, move_to(300), card_ids=[2]
    )
    assert rwkv_scheduler._rwkv_exact_rebuild_divergent_cards[2] == resident
    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col, move_to(100), card_ids=[2]
    )
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states


def _routing_col(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[SimpleNamespace, dict[int, int], tuple[int, int], _UndoCounter, list[int]]:
    """A collection whose deck 100 uses preset `routing[100]`."""
    reviewer, _db, warmup_key, counter = _deletion_reviewer(monkeypatch)
    routing = {100: 1}
    last_review = [5000]
    reviewer.mw.col.decks.all_names_and_ids = lambda: [
        SimpleNamespace(id=deck_id) for deck_id in routing
    ]
    reviewer.mw.col.decks.config_dict_for_deck_id = lambda deck_id: {
        "id": routing.get(deck_id, 1)
    }
    reviewer.mw.col.db.scalar = lambda sql, *args: (
        last_review[0] if sql == "select max(id) from revlog" else 123
    )
    return reviewer, routing, warmup_key, counter, last_review


def test_a_deck_given_another_preset_keeps_the_resident_state(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a
    deck-options save that gives a deck another preset changes the preset
    every past review of its cards went through. The state stays, answer
    buttons are ready at once, and the rebuild starts; an undo back to the
    old preset before the swap leaves nothing to rebuild."""
    reviewer, routing, warmup_key, counter, _last = _routing_col(monkeypatch)
    changes = collection_pb2.OpChanges(deck_config=True, study_queues=True)

    def give_preset(preset_id: int) -> collection_pb2.OpChanges:
        routing[100] = preset_id
        counter.set(counter.value + 1)
        return changes

    rwkv_scheduler.run_routing_mutation_keeping_rwkv_state(
        reviewer.mw.col, lambda: give_preset(2)
    )
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)

    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert rwkv_scheduler._reviewer_backend_ready_for_review(reviewer)
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == [reviewer.mw]

    routing[100] = 1
    assert record_collection_undo(_undo_result(counter=5, next_counter=6)) == []
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()

    routing[100] = 2
    assert record_collection_redo(_undo_result(counter=6, next_counter=7)) == []
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_a_save_that_keeps_the_preset_routing_keeps_an_exact_state(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a
    deck-options save that leaves every deck on its preset changes nothing
    the replay reads: the state stays exact and no rebuild starts."""
    reviewer, _routing, warmup_key, counter, _last = _routing_col(monkeypatch)
    changes = collection_pb2.OpChanges(deck_config=True, study_queues=True)

    def save() -> collection_pb2.OpChanges:
        counter.set(counter.value + 1)
        return changes

    rwkv_scheduler.run_routing_mutation_keeping_rwkv_state(reviewer.mw.col, save)
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)

    identity = rwkv_scheduler._reviewer_backend_warmup_states[warmup_key]
    assert identity == _rwkv_resident_identity()
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == []


def test_a_routing_change_that_also_adds_reviews_still_discards_the_state(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a preset
    change that also writes to the review log throws the state away as
    before."""
    reviewer, routing, warmup_key, _counter, last = _routing_col(monkeypatch)
    changes = collection_pb2.OpChanges(deck_config=True, study_queues=True)

    def change() -> collection_pb2.OpChanges:
        routing[100] = 2
        last[0] = 6000
        return changes

    rwkv_scheduler.run_routing_mutation_keeping_rwkv_state(reviewer.mw.col, change)
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == []


def test_the_move_and_preset_operations_keep_the_rwkv_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: the
    Browser's Change Deck, the deck-options save, a deck's own preset, and
    AnkiConnect's changeDeck and setDeckConfigId run through the wrappers
    that keep the state."""
    from aqt import ankiconnect
    from aqt.operations import card as card_ops
    from aqt.operations import deck as deck_ops

    calls: list[str] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "run_collection_mutation_preserving_rwkv_state",
        lambda col, mutation, **kwargs: (
            calls.append(f"cards {sorted(kwargs.get('card_ids', ()))}") or mutation()
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "run_routing_mutation_keeping_rwkv_state",
        lambda col, mutation, **kwargs: calls.append("routing") or mutation(),
    )
    col = SimpleNamespace(
        set_deck=lambda card_ids, deck_id: "moved",
        decks=SimpleNamespace(
            update_deck_configs=lambda input: "saved",
            update_dict=lambda deck: "saved",
        ),
    )

    for op in (
        card_ops.set_card_deck(parent=cast(Any, None), card_ids=[1, 2], deck_id=3),
        deck_ops.update_deck_configs(parent=cast(Any, None), input=cast(Any, None)),
        deck_ops.update_deck_dict(parent=cast(Any, None), deck=cast(Any, {})),
    ):
        op._op(cast(Any, col))
    assert calls == ["cards [1, 2]", "routing", "routing"]

    assert ankiconnect.AnkiConnect.changeDeck.preserve({"cards": [4]}) == {
        "card_ids": (4,)
    }
    assert ankiconnect.AnkiConnect.setDeckConfigId.preserve({}) == {"routing": True}


class _DeckChangeCol:
    """A collection of `_deletion_reviewer` whose decks come and go: deck 100
    (preset 1) holds the reviewed cards, `routing` is every deck and its
    preset, `cards` the number of cards, `cards_by_deck` the cards whose
    `did` is a deck, `reviewed_decks` the home decks of the cards with a
    review-log row, `children` each deck's child decks, and `filtered` the
    filtered decks, which return their cards instead of deleting them."""

    def __init__(
        self,
        reviewer: SimpleNamespace,
        counter: _UndoCounter,
        tmp_path: Path,
    ) -> None:
        self.reviewer = reviewer
        self.counter = counter
        self.routing: dict[int, int] = {100: 1}
        self.cards = 2
        self.cards_by_deck = {100: 2}
        self.reviewed_decks = {100}
        # the decks the reviewed cards sit in, which differ from their home
        # decks for a card in a filtered deck
        self.reviewed_dids = {100}
        self.children: dict[int, list[int]] = {}
        self.filtered: set[int] = set()
        col = reviewer.mw.col
        col.decks.all_names_and_ids = lambda: [
            SimpleNamespace(id=deck_id) for deck_id in self.routing
        ]
        col.decks.config_dict_for_deck_id = lambda deck_id: {
            "id": self.routing.get(deck_id, 1)
        }
        col.decks.add_normal_deck_with_name = lambda _name: self.add(200)
        col.decks.remove = self.remove
        col.decks.deck_and_child_ids = self.deck_and_child_ids
        col.decks.is_filtered = lambda deck_id: deck_id in self.filtered
        col.db.scalar = self.scalar
        self.configs: list[dict[str, object]] = []
        col.decks.all_config = lambda: list(self.configs)
        reviewer.mw.pm = SimpleNamespace(profileFolder=lambda: str(tmp_path))
        self.cache_dir = tmp_path / rwkv_scheduler._RWKV_STATE_CACHE_DIR
        self.cache_dir.mkdir()

    def scalar(self, sql: str, *args: object) -> object:
        if sql == "select max(id) from revlog":
            return 5000
        if sql == "select count() from cards":
            return self.cards
        if "exists (select 1 from revlog" in sql:
            asked = {
                int(value)
                for value in re.findall(
                    r"\d+", sql.split(" in ", maxsplit=1)[1].split(" and ", 1)[0]
                )
            }
            # the home-deck query, and the raw `did` one it replaced
            row_decks = (
                self.reviewed_decks if "case when c.odid" in sql else self.reviewed_dids
            )
            return 1 if asked & row_decks else None
        return 123

    def deck_and_child_ids(self, deck_id: int) -> list[int]:
        ids = [deck_id]
        pending = [deck_id]
        while pending:
            for child in self.children.get(pending.pop(), ()):
                ids.append(child)
                pending.append(child)
        return ids

    def key(self) -> str:
        return rwkv_scheduler._rwkv_replay_semantics_key(
            self.reviewer,
            first_review_elapsed_source=(
                rwkv_scheduler.RwkvFirstReviewElapsedSource.DECK_CONFIG
            ),
        )

    def changes(self) -> collection_pb2.OpChanges:
        return collection_pb2.OpChanges(deck=True, study_queues=True)

    def add(self, deck_id: int) -> collection_pb2.OpChangesWithId:
        self.routing[deck_id] = 1
        self.counter.set(self.counter.value + 1)
        return collection_pb2.OpChangesWithId(id=deck_id, changes=self.changes())

    def remove(self, deck_ids: Sequence[int]) -> collection_pb2.OpChangesWithCount:
        """`rslib/src/decks/remove.rs`: the child decks go with the deck, a
        normal deck's cards (and the cards that home in it) are deleted, and
        a filtered deck's cards go home instead."""
        for deck_id in deck_ids:
            for gone in self.deck_and_child_ids(deck_id):
                del self.routing[gone]
                gone_cards = self.cards_by_deck.pop(gone, 0)
                if gone in self.filtered:
                    # the cards go home: nothing is deleted and no review-log
                    # row is orphaned
                    continue
                self.cards -= gone_cards
                self.reviewed_decks.discard(gone)
                self.reviewed_dids.discard(gone)
        self.counter.set(self.counter.value + 1)
        return collection_pb2.OpChangesWithCount(count=0, changes=self.changes())

    def store_metadata(self, replay_key: str, **extra: object) -> None:
        (self.cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_META_FILE).write_text(
            json.dumps(
                {
                    "version": rwkv_scheduler._RWKV_STATE_CACHE_VERSION,
                    "storage": rwkv_scheduler._RWKV_STATE_CACHE_STORE_KIND,
                    "storeGeneration": "g1",
                    "replayKey": replay_key,
                    **extra,
                }
            ),
            encoding="utf8",
        )

    def metadata(self) -> dict[str, object]:
        metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(self.reviewer)
        assert metadata is not None
        return metadata


def _deck_change_col(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[_DeckChangeCol, tuple[int, int]]:
    reviewer, _db, warmup_key, counter = _deletion_reviewer(monkeypatch)
    col = _DeckChangeCol(reviewer, counter, tmp_path)
    key = col.key()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(replay_key=key)
    )
    col.store_metadata(key)
    return col, warmup_key


def _run_deck_op(op: Any, col: _DeckChangeCol) -> None:
    result = op._op(cast(Any, col.reviewer.mw.col))
    rwkv_scheduler.study_queues_did_change(col.reviewer.mw, None, result.changes)


def _a_setting_changes(col: _DeckChangeCol) -> None:
    rwkv_scheduler.study_queues_did_change(
        col.reviewer.mw, None, collection_pb2.OpChanges(config=True, study_queues=True)
    )


def test_adding_an_empty_deck_moves_the_rwkv_replay_key_with_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks: a
    new deck enters the replay key, but no replayed row goes through it, so
    the resident state and the stored cache take the new key. Before, both
    kept the old one: the next settings change threw the state away (a
    128 s wait for the next card) and the next start built it again."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    old_key = col.key()

    _run_deck_op(deck_ops.add_deck(parent=cast(Any, None), name="new"), col)

    new_key = col.key()
    assert new_key != old_key
    identity = rwkv_scheduler._reviewer_backend_warmup_states[warmup_key]
    assert identity == _rwkv_resident_identity(replay_key=new_key)
    metadata = col.metadata()
    assert metadata["replayKey"] == new_key
    assert rwkv_scheduler._rwkv_replay_key_aliases(metadata) == {old_key: new_key}
    # a stored segment written under the old key reads as the new key
    segment = replace(_rwkv_canonical_history(), replay_key=old_key)
    assert (
        rwkv_scheduler._rwkv_segment_under_current_key(segment, metadata).replay_key
        == new_key
    )

    _a_setting_changes(col)
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] == identity
    assert no_exact_rebuild_thread == []


def test_a_state_that_took_answers_takes_the_new_replay_key_too(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks: a
    state whose identity live answers made unknown keeps the key it was
    built under beside it; that key moves too."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    rwkv_scheduler._reviewer_backend_resident_replay_keys[warmup_key] = col.key()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = None

    _run_deck_op(deck_ops.add_deck(parent=cast(Any, None), name="new"), col)

    assert rwkv_scheduler._resident_state_replay_key(col.reviewer) == col.key()
    _a_setting_changes(col)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert no_exact_rebuild_thread == []


def test_deleting_an_empty_deck_keeps_the_rwkv_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks:
    deleting a deck that has no cards keeps the state under the new key.
    Before, the state was thrown away and the next card waited for a whole
    rebuild (108 s)."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    col.routing[300] = 2
    col.cards_by_deck[300] = 0
    key_with_deck = col.key()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(replay_key=key_with_deck)
    )
    col.store_metadata(key_with_deck)

    _run_deck_op(
        deck_ops.remove_decks(
            parent=cast(Any, None), deck_ids=[DeckId(300)], deck_name="empty"
        ),
        col,
    )

    assert rwkv_scheduler._reviewer_backend_warmup_states[
        warmup_key
    ] == _rwkv_resident_identity(replay_key=col.key())
    assert col.metadata()["replayKey"] == col.key()
    assert no_exact_rebuild_thread == []


def test_deleting_a_deck_with_unreviewed_cards_keeps_the_rwkv_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks:
    deleting a deck with unreviewed cards adds no replay rows, so the state
    follows the replay key instead of waiting for a full rebuild."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    col.routing[300] = 2
    col.cards_by_deck[300] = 2
    key_with_deck = col.key()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(replay_key=key_with_deck)
    )
    col.store_metadata(key_with_deck)

    _run_deck_op(
        deck_ops.remove_decks(
            parent=cast(Any, None), deck_ids=[DeckId(300)], deck_name="unreviewed"
        ),
        col,
    )

    assert rwkv_scheduler._reviewer_backend_warmup_states[
        warmup_key
    ] == _rwkv_resident_identity(replay_key=col.key())
    assert col.metadata()["replayKey"] == col.key()
    assert no_exact_rebuild_thread == []


def test_deleting_a_deck_with_reviewed_cards_still_discards_the_rwkv_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks: a
    delete that takes reviewed cards with it changes the replay, so the
    state is thrown away as before, and the stored cache keeps its key."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    col.cards_by_deck[100] = 2
    old_key = col.key()

    _run_deck_op(
        deck_ops.remove_decks(
            parent=cast(Any, None), deck_ids=[DeckId(100)], deck_name="reviewed"
        ),
        col,
    )

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert col.metadata()["replayKey"] == old_key
    assert no_exact_rebuild_thread == []


def test_deleting_a_deck_deletes_the_reviewed_cards_that_home_in_it(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks:
    deleting a deck deletes the cards that home in it, wherever they sit, so
    a reviewed card in a filtered deck still throws the state away. Before,
    the delete looked only at the cards in the deck itself, missed that one,
    and kept a state whose replay had lost a row."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    col.routing[400] = 1
    col.filtered.add(400)
    col.cards_by_deck[400] = 1
    # deck 100's reviewed card sits in the filtered deck 400
    col.reviewed_dids = {400}
    key_with_deck = col.key()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(replay_key=key_with_deck)
    )
    col.store_metadata(key_with_deck)

    _run_deck_op(
        deck_ops.remove_decks(
            parent=cast(Any, None), deck_ids=[DeckId(100)], deck_name="reviewed"
        ),
        col,
    )

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert col.metadata()["replayKey"] == key_with_deck
    assert no_exact_rebuild_thread == []


def test_deleting_a_parent_deck_deletes_the_reviewed_cards_of_its_child(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks:
    the delete takes the child decks with it, so a reviewed card in a child
    throws the state away. Before, only the selected deck ids were looked
    at, the child's card was missed, and the state stayed."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    col.routing[500] = 1
    col.routing[501] = 2
    col.children[500] = [501]
    col.cards_by_deck[501] = 2
    col.reviewed_decks = {501}
    col.reviewed_dids = {501}
    key_with_decks = col.key()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(replay_key=key_with_decks)
    )
    col.store_metadata(key_with_decks)

    _run_deck_op(
        deck_ops.remove_decks(
            parent=cast(Any, None), deck_ids=[DeckId(500)], deck_name="parent"
        ),
        col,
    )

    assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
    assert col.metadata()["replayKey"] == key_with_decks
    assert no_exact_rebuild_thread == []


def test_deleting_a_filtered_deck_keeps_the_rwkv_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks:
    deleting a filtered deck returns its cards home and deletes none, so the
    state stays under the new key. Before, its reviewed cards counted as
    deleted and the state was thrown away for nothing, against the empty
    delete this change is meant to keep."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    col.routing[400] = 1
    col.filtered.add(400)
    col.cards_by_deck[400] = 3
    # its reviewed card homes in deck 100
    col.reviewed_dids = {400}
    key_with_deck = col.key()
    rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] = (
        _rwkv_resident_identity(replay_key=key_with_deck)
    )
    col.store_metadata(key_with_deck)

    _run_deck_op(
        deck_ops.remove_decks(
            parent=cast(Any, None), deck_ids=[DeckId(400)], deck_name="filtered"
        ),
        col,
    )

    assert rwkv_scheduler._reviewer_backend_warmup_states[
        warmup_key
    ] == _rwkv_resident_identity(replay_key=col.key())
    assert col.metadata()["replayKey"] == col.key()
    assert no_exact_rebuild_thread == []


def test_a_new_deck_that_holds_reviewed_cards_keeps_the_old_replay_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks:
    when a reviewed card's home deck is among the changed decks, the key
    does not move: the rows through that deck may change."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    old_key = col.key()
    col.reviewed_decks.add(200)

    deck_ops.add_deck(parent=cast(Any, None), name="new")._op(
        cast(Any, col.reviewer.mw.col)
    )

    identity = rwkv_scheduler._reviewer_backend_warmup_states[warmup_key]
    assert identity is not None and identity.replay_key == old_key
    assert col.metadata()["replayKey"] == old_key


def test_a_deck_change_that_moves_another_part_of_the_key_keeps_the_old_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks:
    the key moves with the deck only when the preset routing is all that
    changed in it."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    old_key = col.key()
    add = col.add

    def add_with_a_preset(deck_id: int) -> collection_pb2.OpChangesWithId:
        col.configs.append({"id": 7})
        return add(deck_id)

    monkeypatch.setattr(col, "add", add_with_a_preset)

    deck_ops.add_deck(parent=cast(Any, None), name="new")._op(
        cast(Any, col.reviewer.mw.col)
    )

    identity = rwkv_scheduler._reviewer_backend_warmup_states[warmup_key]
    assert identity is not None and identity.replay_key == old_key
    assert col.metadata()["replayKey"] == old_key


def test_a_stored_cache_with_a_history_change_keeps_its_replay_key(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks: a
    stored cache that holds a history change is not the resident state, so
    it keeps its key; the resident state still takes the new one."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    old_key = col.key()
    col.store_metadata(
        old_key, **{rwkv_scheduler._RWKV_STATE_CACHE_HISTORY_CHANGED_KEY: True}
    )

    deck_ops.add_deck(parent=cast(Any, None), name="new")._op(
        cast(Any, col.reviewer.mw.col)
    )

    identity = rwkv_scheduler._reviewer_backend_warmup_states[warmup_key]
    assert identity is not None and identity.replay_key == col.key() != old_key
    assert col.metadata()["replayKey"] == old_key


def test_the_stored_state_reads_under_the_key_its_segment_stands_for(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks: a
    segment written under the old key restores as the state of the new one,
    so the start after a new empty deck restores instead of building."""
    history = replace(_rwkv_checkpoint_test_history(3), replay_key="new")
    cache_dir = tmp_path / "rwkv-state-cache"
    cache_dir.mkdir()
    (cache_dir / rwkv_scheduler._RWKV_STATE_CACHE_DELTAS_FILE).write_bytes(
        rwkv_scheduler._rwkv_empty_deltas_log()
    )
    metadata: dict[str, object] = {
        "storage": rwkv_scheduler._RWKV_STATE_CACHE_STORE_KIND,
        "storeGeneration": "generation",
        "snapshotSegmentId": 2,
        "snapshotReviewId": history.last_review_id,
        "snapshotHistoryHash": history.history_hash,
        "lastReviewId": history.last_review_id,
        "reviewCount": history.review_count,
        "historyHash": history.history_hash,
        "replayKey": "new",
        rwkv_scheduler._RWKV_STATE_CACHE_REPLAY_KEY_ALIASES_KEY: {
            "storeGeneration": "generation",
            "keys": {"old": "new"},
        },
    }
    monkeypatch.setattr(
        rwkv_scheduler,
        "_read_rwkv_state_cache_store_segment_history",
        lambda _path, _generation, _segment_id: replace(
            history, reviews=[], review_ids=[], replay_key="old"
        ),
    )
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_state_cache_store_segment_chain",
        lambda _path, _generation, _segment_id: [2],
    )

    def read() -> object:
        return rwkv_scheduler._read_unchanged_rwkv_state_cache_store(
            backend=cast(
                Any,
                SimpleNamespace(restore_state_cache_checkpoint=lambda *_args: None),
            ),
            cache_dir=cache_dir,
            metadata=metadata,
        )

    stored = read()
    assert isinstance(stored, rwkv_scheduler.RwkvStoredStateCache)
    assert stored.history.replay_key == "new"

    # without the alias, the old segment is no state of the new key
    del metadata[rwkv_scheduler._RWKV_STATE_CACHE_REPLAY_KEY_ALIASES_KEY]
    assert read() is None


def test_undo_and_redo_of_an_empty_deck_move_the_replay_key_back_and_forth(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks: the
    undo of the new deck takes the key back to the one before, the redo to
    the new one again, for the resident state and the stored cache."""
    from aqt.operations import deck as deck_ops

    col, warmup_key = _deck_change_col(monkeypatch, tmp_path)
    old_key = col.key()
    _run_deck_op(deck_ops.add_deck(parent=cast(Any, None), name="new"), col)
    new_key = col.key()

    del col.routing[200]
    assert record_collection_undo(_undo_result(counter=5, next_counter=6)) == []
    rwkv_scheduler.study_queues_did_change(col.reviewer.mw, None, col.changes())
    identity = rwkv_scheduler._reviewer_backend_warmup_states[warmup_key]
    assert identity is not None and identity.replay_key == old_key
    assert col.metadata()["replayKey"] == old_key
    assert rwkv_scheduler._rwkv_replay_key_aliases(col.metadata()) == {new_key: old_key}
    _a_setting_changes(col)
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] == identity

    col.routing[200] = 1
    assert record_collection_redo(_undo_result(counter=6, next_counter=7)) == []
    identity = rwkv_scheduler._reviewer_backend_warmup_states[warmup_key]
    assert identity is not None and identity.replay_key == new_key
    assert col.metadata()["replayKey"] == new_key


def test_replay_key_aliases_hold_for_their_store_generation_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks: the
    aliases name the segments of one store; a save into a new store drops
    them, and a save under a key that has an alias drops that alias (the
    segment written under it stands for itself)."""
    aliases = {
        rwkv_scheduler._RWKV_STATE_CACHE_REPLAY_KEY_ALIASES_KEY: {
            "storeGeneration": "g1",
            "keys": {"old": "new", "older": "new"},
        }
    }
    history = replace(_rwkv_canonical_history(), replay_key="old")
    reviewer = SimpleNamespace(mw=SimpleNamespace(col=None))
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_state_cache_metadata_base", lambda _reviewer: {}
    )

    def save(generation: str) -> dict[str, object]:
        return rwkv_scheduler._rwkv_state_cache_metadata(
            reviewer,
            history,
            snapshot_review_id=history.last_review_id,
            base_metadata={**aliases, "storeGeneration": "g1"},
            state_store_generation=generation,
            snapshot_segment_id=1,
        )

    same_store = save("g1")
    assert rwkv_scheduler._rwkv_replay_key_aliases(same_store) == {"older": "new"}
    new_store = save("g2")
    assert rwkv_scheduler._rwkv_replay_key_aliases(new_store) == {}
    assert rwkv_scheduler._RWKV_STATE_CACHE_REPLAY_KEY_ALIASES_KEY not in new_store


def test_the_operations_that_add_or_remove_decks_move_the_replay_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-key-follows-empty-decks: a
    new deck, a deleted deck, a new filtered deck and Custom Study run
    through the wrapper that moves the key; a delete keeps the state only
    when no reviewed card goes with it."""
    from aqt.operations import deck as deck_ops
    from aqt.operations import scheduling as scheduling_ops

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "run_collection_mutation_preserving_rwkv_state",
        lambda col, mutation, **kwargs: calls.append(kwargs) or mutation(),
    )
    monkeypatch.setattr(
        scheduling_ops,
        "_prepare_filtered_deck_retrievability_scores",
        lambda _col, _config: None,
    )
    col = SimpleNamespace(
        decks=SimpleNamespace(
            add_normal_deck_with_name=lambda name: "added",
            remove=lambda deck_ids: "removed",
        ),
        sched=SimpleNamespace(
            add_or_update_filtered_deck=lambda deck: "filtered",
            custom_study=lambda request: "custom",
        ),
    )

    for op in (
        deck_ops.add_deck(parent=cast(Any, None), name="new"),
        deck_ops.remove_decks(
            parent=cast(Any, None), deck_ids=[DeckId(1)], deck_name="x"
        ),
        scheduling_ops.add_or_update_filtered_deck(
            parent=cast(Any, None), deck=cast(Any, SimpleNamespace(config=None))
        ),
        scheduling_ops.custom_study(parent=cast(Any, None), request=cast(Any, None)),
    ):
        op._op(cast(Any, col))
    assert [call.get("changes_decks") for call in calls] == [True] * 4
    assert [call.get("keep_only_when_replay_unchanged", False) for call in calls] == [
        False,
        True,
        False,
        False,
    ]


def test_undo_of_a_deletion_before_the_rebuild_needs_no_rebuild(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: an undo of the
    delete brings the history back to the one the kept state has, so the
    rebuild is no longer needed; a redo needs it again. The state stays
    through both."""
    reviewer, db, warmup_key, counter = _deletion_reviewer(monkeypatch)
    changes = collection_pb2.OpChanges(card=True, note=True, study_queues=True)

    def delete() -> collection_pb2.OpChanges:
        db.deleted.add(1)
        counter.set(5)
        return changes

    rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        reviewer.mw.col, delete, card_ids=[1]
    )
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()

    db.deleted.clear()
    assert record_collection_undo(_undo_result(counter=5, next_counter=6)) == []
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()

    db.deleted.add(1)
    assert record_collection_redo(_undo_result(counter=6, next_counter=7)) == []
    rwkv_scheduler.study_queues_did_change(reviewer.mw, None, changes)
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert set(rwkv_scheduler._rwkv_exact_rebuild_divergent_cards) == {1}


class _RebuildRuntime:
    """A model runtime the exact rebuild replays into."""

    def __init__(self, log: list[object]) -> None:
        self.log = log
        self.warm_ups: list[tuple[list[object], dict[str, object]]] = []
        self.released = False
        self.during_replay: Callable[[], None] | None = None

    def new_runtime(self) -> _RebuildRuntime:
        own = _RebuildRuntime(self.log)
        self.log.append(("new runtime", own))
        return own

    def warm_up(self, reviews: list[object], **kwargs: object) -> None:
        self.warm_ups.append((list(reviews), kwargs))
        if self.during_replay is not None:
            self.during_replay()
        progress = kwargs.get("progress")
        if callable(progress):
            progress(RwkvWarmUpProgress(processed_reviews=1, total_reviews=1))

    def release_runtime(self) -> None:
        self.released = True


def _rebuild_mw(
    monkeypatch: pytest.MonkeyPatch,
) -> tuple[SimpleNamespace, _RebuildRuntime, list[object]]:
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    mw = reviewer.mw
    mw.col.db = SimpleNamespace(scalar=lambda sql: 123)
    mw.col.undo_status = lambda: SimpleNamespace(last_step=9)
    log: list[object] = []

    def run_in_background(
        task: Callable[[], object],
        on_done: object,
        uses_collection: bool = True,
    ) -> None:
        log.append(("collection worker", uses_collection))
        task()

    mw.taskman = SimpleNamespace(
        run_on_main=lambda callback: callback(),
        run_in_background=run_in_background,
    )
    mw.reviewer = SimpleNamespace(
        mw=mw, rwkv_curve_state_ready=lambda: log.append("buttons ask again")
    )
    monkeypatch.setattr("aqt.mw", mw)
    history = rwkv_scheduler.RwkvHistoricalReviewInputs(
        reviews=cast(Any, ["r1", "r2"]),
        review_ids=[1000, 2000],
        previous_review_id_by_card={1: 2000},
        previous_interval_days_by_card={},
        review_count_by_card={1: 2},
        last_review_id=2000,
        review_count=2,
        history_hash="a" * 64,
        replay_key="canonical-replay",
    )
    tail = replace(
        history,
        reviews=cast(Any, ["r3"]),
        review_ids=[3000],
        last_review_id=3000,
        review_count=3,
        history_hash="b" * 64,
    )

    def history_inputs(_reviewer: object, **kwargs: object) -> object:
        if kwargs.get("after_review_id") is not None:
            assert kwargs["after_review_id"] == 2000
            assert kwargs["previous_history_hash"] == "a" * 64
            log.append("tail read")
            return tail
        log.append("whole history read")
        between = kwargs.get("between_steps")
        assert callable(between), "the whole-history read runs in short steps"
        between()
        return history

    monkeypatch.setattr(
        rwkv_scheduler, "_historical_rwkv_review_inputs", history_inputs
    )
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_state_cache_dir", lambda _r: None)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_save_reviewer_backend_cache",
        lambda _r, saved, **kwargs: log.append(("saved", saved.last_review_id)),
    )
    monkeypatch.setattr(rwkv_scheduler, "_RWKV_EXACT_REBUILD_REST_SECS", 0.0)
    backend = _RebuildRuntime(log)
    set_reviewer_backend(cast(Any, backend))
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    rwkv_scheduler._reviewer_backend_warmup_states[key] = None
    return mw, backend, log


def test_the_exact_rebuild_replays_into_its_own_runtime_and_swaps_it_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: the rebuild
    reads the whole history in short steps, replays it into a runtime of its
    own while the kept state serves the reviewer, and on the collection
    worker replays the answers given meanwhile, swaps the runtime in, saves
    the stored cache and releases the old runtime. Waiting answer buttons ask
    again."""
    mw, old, log = _rebuild_mw(monkeypatch)
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation

    assert rwkv_scheduler._rebuild_exact_rwkv_state(mw, mw.col, generation)

    own = rwkv_scheduler._reviewer_backend
    assert isinstance(own, _RebuildRuntime) and own is not old
    assert old.warm_ups == [], "the kept state was never replayed into"
    assert old.released
    assert [reviews for reviews, _kwargs in own.warm_ups] == [["r1", "r2"], ["r3"]]
    assert own.warm_ups[0][1]["review_ids"] == [1000, 2000]
    assert ("collection worker", True) in log
    assert log.index("tail read") > log.index("whole history read")
    assert ("saved", 2000) in log
    assert "buttons ask again" in log
    key = rwkv_scheduler._reviewer_backend_warmup_key(SimpleNamespace(mw=mw))
    assert key is not None
    identity = rwkv_scheduler._reviewer_backend_warmup_states[key]
    assert identity is not None
    assert (
        identity.last_review_id,
        identity.review_count,
        identity.history_hash,
    ) == (3000, 3, "b" * 64)
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()


@pytest.mark.parametrize("change", ["state thrown away", "another delete"])
def test_the_exact_rebuild_starts_again_when_the_history_moves(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a change the
    rebuild did not read (a state thrown away, another delete) stops it; its
    runtime is released and the kept state stays in use."""
    mw, old, log = _rebuild_mw(monkeypatch)
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation
    replayed: list[_RebuildRuntime] = []

    def new_runtime() -> _RebuildRuntime:
        own = _RebuildRuntime(log)

        def move() -> None:
            if change == "state thrown away":
                rwkv_scheduler._invalidate_reviewer_backend_state(
                    SimpleNamespace(mw=mw), reason="test"
                )
            else:
                rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)

        own.during_replay = move
        replayed.append(own)
        return own

    old.new_runtime = new_runtime  # type: ignore[method-assign]

    with pytest.raises(rwkv_scheduler._RwkvExactRebuildStale):
        rwkv_scheduler._rebuild_exact_rwkv_state(mw, mw.col, generation)

    assert rwkv_scheduler._reviewer_backend is old
    assert not old.released
    assert replayed and replayed[0].released
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_the_exact_rebuild_starts_again_when_the_day_boundary_moves(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-day-boundary: the rebuild
    replayed the reviews with the day numbers of the boundary it read. When
    the collection has another boundary at the swap, the rebuilt runtime is
    not the collection's state: it is released, and the rebuild starts again."""
    mw, old, log = _rebuild_mw(monkeypatch)
    mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation
    replayed: list[_RebuildRuntime] = []

    def new_runtime() -> _RebuildRuntime:
        own = _RebuildRuntime(log)

        def move() -> None:
            mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=9)

        own.during_replay = move
        replayed.append(own)
        return own

    old.new_runtime = new_runtime  # type: ignore[method-assign]

    with pytest.raises(rwkv_scheduler._RwkvExactRebuildStale):
        rwkv_scheduler._rebuild_exact_rwkv_state(mw, mw.col, generation)

    assert rwkv_scheduler._reviewer_backend is old
    assert not old.released
    assert replayed and replayed[0].released
    assert "tail read" not in log
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_the_exact_rebuild_records_the_day_boundary_of_its_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-replay-day-boundary: the state the
    rebuild swaps in knows the day boundary it was built under, so a later
    change of "Next day starts at" discards it and another setting does not."""
    mw, _old, _log = _rebuild_mw(monkeypatch)
    mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=4)
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation

    assert rwkv_scheduler._rebuild_exact_rwkv_state(mw, mw.col, generation)

    reviewer = SimpleNamespace(mw=mw)
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    assert rwkv_scheduler._reviewer_backend_resident_replay_days[key] == (
        4 * 3_600,
        -1,
    )
    assert not rwkv_scheduler._resident_day_boundary_moved(reviewer)
    mw.col.sched._timing_today = lambda: _scheduler_day(day_starts_at=9)
    assert rwkv_scheduler._resident_day_boundary_moved(reviewer)


@pytest.mark.parametrize("redo", [False, True])
def test_an_answer_undone_during_the_exact_rebuild_starts_it_again(
    monkeypatch: pytest.MonkeyPatch,
    redo: bool,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: an answer
    the rebuild has already read, undone (or redone) before the swap, is a
    change the rebuild did not read. The kept state rolls the answer back;
    the rebuilt runtime must not swap in with it, or the card's state would
    keep a review the collection no longer has."""
    mw, old, log = _rebuild_mw(monkeypatch)
    rolled_back: list[tuple[int, int | None]] = []

    def answer_undone(counter: int, next_counter: int | None) -> int:
        rolled_back.append((counter, next_counter))
        return 1

    setattr(old, "answer_redone" if redo else "answer_undone", answer_undone)
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation
    replayed: list[_RebuildRuntime] = []

    def new_runtime() -> _RebuildRuntime:
        own = _RebuildRuntime(log)

        def undo() -> None:
            # the user undoes the answer to card 1 (review 2000), which the
            # whole-history read already holds
            changes = _undo_result(counter=9, next_counter=10)
            if redo:
                rwkv_scheduler.record_collection_redo(changes)
            else:
                rwkv_scheduler.record_collection_undo(changes)

        own.during_replay = undo
        replayed.append(own)
        return own

    old.new_runtime = new_runtime  # type: ignore[method-assign]

    with pytest.raises(rwkv_scheduler._RwkvExactRebuildStale):
        rwkv_scheduler._rebuild_exact_rwkv_state(mw, mw.col, generation)

    assert rolled_back == [(9, 10)]
    assert rwkv_scheduler._reviewer_backend is old
    assert replayed and replayed[0].released
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_a_cold_state_the_stored_cache_cannot_restore_gets_the_exact_rebuild(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: when the
    answer buttons wait for a state that the stored cache failed to restore,
    the exact rebuild builds it, instead of the buttons waiting until Clanki
    restarts."""
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.col.db = SimpleNamespace(scalar=lambda sql: 123)
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    monkeypatch.setattr(
        rwkv_scheduler, "_prepare_reviewer_backend_for_review", lambda _r: False
    )

    # the stored cache was not tried yet: no rebuild
    assert not rwkv_scheduler.prepare_reviewer_backend_for_answer_buttons(reviewer)
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()

    rwkv_scheduler._reviewer_backend_cold_fallback_generations[key] = 0
    assert not rwkv_scheduler.prepare_reviewer_backend_for_answer_buttons(reviewer)
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == [reviewer.mw]


def test_waiting_answer_buttons_do_not_start_a_running_rebuild_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: the
    waiting answer buttons ask for the rebuild of a cold state about once a
    second. A rebuild that already runs reads the same history, so a repeat
    request does not start it again, and it swaps in. Before, each request
    started it again after its history read, and it never finished while the
    buttons waited."""
    mw, old, log = _rebuild_mw(monkeypatch)
    reviewer = SimpleNamespace(mw=mw)
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    # the state is cold, and the stored cache already failed to restore it
    rwkv_scheduler._reviewer_backend_warmup_states.pop(key, None)
    rwkv_scheduler._reviewer_backend_cold_fallback_generations[key] = (
        rwkv_scheduler._reviewer_backend_warmup_generations.get(key, 0)
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_prepare_reviewer_backend_for_review", lambda _r: False
    )
    assert not rwkv_scheduler.prepare_reviewer_backend_for_answer_buttons(reviewer)
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation
    asked: list[bool] = []

    def new_runtime() -> _RebuildRuntime:
        own = _RebuildRuntime(log)

        def buttons_ask_again() -> None:
            asked.append(
                rwkv_scheduler.prepare_reviewer_backend_for_answer_buttons(reviewer)
            )

        own.during_replay = buttons_ask_again
        return own

    old.new_runtime = new_runtime  # type: ignore[method-assign]

    assert rwkv_scheduler._rebuild_exact_rwkv_state(mw, mw.col, generation)

    # once during the replay, once during the replay of the answers given
    # meanwhile, at the swap
    assert asked == [False, False]
    assert rwkv_scheduler._reviewer_backend is not old
    assert old.released
    assert "buttons ask again" in log
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_a_build_whose_state_was_thrown_away_does_not_hold_back_the_rebuild(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-curve-buttons-wait: a build that
    still runs after its state was thrown away (a bury and its undo during
    the start-up build) cannot make the state ready. The waiting answer
    buttons ask for the exact rebuild at once. Before, they waited for that
    build to end. It can end after the buttons stop waiting (60 s), and then
    nothing asked for the rebuild, so the buttons never came."""
    reviewer = _rwkv_reviewer(rpc=_RwkvQueueScoreRpc())
    reviewer.mw.col.db = SimpleNamespace(scalar=lambda sql: 123)
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert key is not None
    monkeypatch.setattr(
        rwkv_scheduler, "_prepare_reviewer_backend_for_review", lambda _r: False
    )
    # the start-up build runs: the state it builds is still to come
    rwkv_scheduler._reviewer_backend_warmup_pending_generations[key] = (
        rwkv_scheduler._reviewer_backend_warmup_generations.get(key, 0)
    )
    assert not rwkv_scheduler.prepare_reviewer_backend_for_answer_buttons(reviewer)
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == []

    # a bury throws the state away while the build runs
    rwkv_scheduler._invalidate_reviewer_backend_state(reviewer, reason="test")
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation
    assert not rwkv_scheduler.prepare_reviewer_backend_for_answer_buttons(reviewer)
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == [reviewer.mw]
    # the request carries no history change
    assert rwkv_scheduler._rwkv_exact_rebuild_generation == generation


def test_the_exact_rebuild_waits_for_a_start_up_build_however_long_it_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: while a
    start-up restore or build owns the stored cache, the rebuild waits for
    it to end and then runs. Before, each try while it ran counted as a
    failure, and the rebuild gave up after six: with a build that ran for
    more than about 155 s, the waiting answer buttons never came."""
    monkeypatch.setattr(
        rwkv_scheduler, "_run_exact_rwkv_rebuilds", _REAL_RUN_EXACT_REBUILDS
    )
    monkeypatch.setattr(rwkv_scheduler, "_RWKV_EXACT_REBUILD_RETRY_SECS", 0.0001)
    monkeypatch.setattr(
        rwkv_scheduler, "_RWKV_EXACT_REBUILD_LOADING_POLL_SECS", 0.0001, raising=False
    )
    mw = SimpleNamespace(col=SimpleNamespace())
    checks: list[bool] = []

    def loading(_mw: object) -> bool:
        checks.append(True)
        # the build runs for longer than the tries the rebuild used to allow
        return len(checks) <= 20

    monkeypatch.setattr(rwkv_scheduler, "rwkv_state_cache_loading", loading)
    rebuilt = threading.Event()

    def rebuild(mw_: object, col: object, generation: int) -> bool:
        # as the real one: nothing to do while that build owns the cache
        if rwkv_scheduler.rwkv_state_cache_loading(mw_):
            return False
        with rwkv_scheduler._rwkv_exact_rebuild_lock:
            rwkv_scheduler._clear_rwkv_exact_rebuild_wants_locked()
        rebuilt.set()
        return True

    monkeypatch.setattr(rwkv_scheduler, "_rebuild_exact_rwkv_state", rebuild)

    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True, history_moved=False)

    assert rebuilt.wait(timeout=5), f"loading checks: {len(checks)}"
    thread = rwkv_scheduler._rwkv_exact_rebuild_thread
    if thread is not None:
        thread.join(timeout=5)
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_waiting_answer_buttons_ask_again_when_the_start_up_state_is_ready(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-curve-buttons-wait: answer buttons
    that wait for the state the start-up restore or build makes, or that
    stopped waiting after 60 s, ask again as soon as it is in place. Before,
    only the exact rebuild told them: after a start-up build longer than the
    wait, the buttons stayed hidden until the user pressed "Try again"."""
    monkeypatch.setattr(rwkv_scheduler, "_redraw_open_card_info", lambda _mw: None)
    monkeypatch.setattr(
        rwkv_scheduler, "start_rwkv_maintenance_if_needed", lambda _mw: None
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_refresh_active_rwkv_count_view", lambda _mw: True
    )
    asked: list[str] = []
    mw = SimpleNamespace(
        col=SimpleNamespace(),
        reviewer=SimpleNamespace(
            rwkv_curve_state_ready=lambda: asked.append("buttons ask again")
        ),
    )

    # a build that ended without a state gives the buttons nothing to show
    rwkv_scheduler._finish_rwkv_state_cache_operation(
        mw, ready=False, prewarm_reason="state cache build"
    )
    assert asked == []

    rwkv_scheduler._finish_rwkv_state_cache_operation(
        mw, ready=True, prewarm_reason="state cache build"
    )
    assert asked == ["buttons ask again"]


def test_an_undo_of_an_answer_from_before_the_swap_asks_for_another_rebuild(
    monkeypatch: pytest.MonkeyPatch,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: the rebuilt
    runtime has no rollback for an answer given before it swapped in, so an
    undo of one keeps the state and asks for another rebuild."""
    reviewer, _db, warmup_key, _counter = _deletion_reviewer(monkeypatch)
    rwkv_scheduler._rwkv_exact_rebuild_swap_undo_counter = 9

    # an answer given after the swap is not this case
    assert record_collection_undo(_undo_result(counter=10, next_counter=11)) == []
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()

    assert record_collection_undo(_undo_result(counter=8, next_counter=11)) == []
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert warmup_key in rwkv_scheduler._reviewer_backend_warmup_states
    assert no_exact_rebuild_thread == [reviewer.mw]


def test_a_state_published_from_the_current_history_ends_the_rebuild(
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a restore or
    build that publishes a state of the history as it is now leaves no
    rebuild due."""
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    mw = SimpleNamespace(col=SimpleNamespace(db=SimpleNamespace()))
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    key = (id(backend), id(mw.col))

    assert rwkv_scheduler._publish_reviewer_backend_state(
        key, _rwkv_resident_identity(), expected_generation=0
    )

    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_a_request_while_the_rebuild_thread_ends_starts_another(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a
    history change that comes while the rebuild thread is ending, after it
    found nothing more to rebuild, starts a new rebuild. The ending thread
    does not take the request with it."""
    monkeypatch.setattr(
        rwkv_scheduler, "_run_exact_rwkv_rebuilds", _REAL_RUN_EXACT_REBUILDS
    )
    mw = SimpleNamespace(col=SimpleNamespace())
    rebuilds: list[str] = []
    all_done = threading.Event()

    def rebuild(mw_: object, col: object, generation: int) -> bool:
        rebuilds.append(threading.current_thread().name)
        # the swap: the resident state is the history as it is now
        with rwkv_scheduler._rwkv_exact_rebuild_lock:
            rwkv_scheduler._clear_rwkv_exact_rebuild_wants_locked()
        if len(rebuilds) == 2:
            all_done.set()
        return True

    monkeypatch.setattr(rwkv_scheduler, "_rebuild_exact_rwkv_state", rebuild)
    finished = rwkv_scheduler._background_pass_finished
    requested_while_ending: list[bool] = []

    def pass_finished() -> None:
        # the first thread is still alive here: another card is deleted now
        if not requested_while_ending:
            requested_while_ending.append(True)
            rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
        finished()

    monkeypatch.setattr(rwkv_scheduler, "_background_pass_finished", pass_finished)

    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)

    assert all_done.wait(timeout=5), f"rebuilds: {rebuilds}"
    assert requested_while_ending == [True]
    thread = rwkv_scheduler._rwkv_exact_rebuild_thread
    if thread is not None:
        thread.join(timeout=5)
    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()


def test_a_thread_that_gives_up_for_a_closed_collection_leaves_no_claim(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a
    thread that stops for the close gives up its claim when it decides to
    stop, not when it has finished exiting, so a full sync's reopen — which
    clears the closing mark and asks for the rebuild — starts a new one
    instead of taking the ending thread for a working rebuild."""
    col = SimpleNamespace()
    mw = SimpleNamespace(col=col)
    monkeypatch.setattr(rwkv_scheduler, "_collection_is_closing", lambda _col: True)
    monkeypatch.setattr(
        rwkv_scheduler, "_rwkv_exact_rebuild_thread", threading.current_thread()
    )
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_exact_rebuild_thread_col", col)
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_exact_rebuild_forced", True)

    rwkv_scheduler._run_exact_rwkv_rebuilds_until_done(mw)

    assert rwkv_scheduler._rwkv_exact_rebuild_thread is None
    assert rwkv_scheduler._rwkv_exact_rebuild_thread_col is None


def test_the_close_stops_the_exact_rebuild(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pins spec/ui.md#ui.close-stops-rwkv-work and
    spec/scheduling.md#sched.rwkv-history-change-keeps-state: the exact rebuild is a
    background pass the close waits for, and it stops at its next check."""
    monkeypatch.setattr(
        rwkv_scheduler, "_run_exact_rwkv_rebuilds", _REAL_RUN_EXACT_REBUILDS
    )
    col = _ClosingCol()
    setattr(col, "db", SimpleNamespace(scalar=lambda sql: 123))
    # the user is at work, so the rebuild waits for a pause before it reads
    app = SimpleNamespace(last_input_at=time.monotonic() + 3600)
    mw = SimpleNamespace(col=col, app=app)
    backend = RwkvStatefulReviewerBackend(_CacheRuntime())
    set_reviewer_backend(backend)
    passes_before = rwkv_scheduler._background_passes

    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    thread = rwkv_scheduler._rwkv_exact_rebuild_thread
    assert thread is not None
    deadline = time.monotonic() + 5
    while rwkv_scheduler._background_passes == passes_before:
        assert time.monotonic() < deadline, "the rebuild never counted as a pass"
        time.sleep(0.01)

    assert rwkv_scheduler.stop_background_work_for_close(col, timeout=5)
    thread.join(timeout=5)
    assert not thread.is_alive()
    assert rwkv_scheduler._background_passes == passes_before
    assert rwkv_scheduler._reviewer_backend is backend


@pytest.fixture
def full_sync_state() -> Iterator[None]:
    """A test of the full sync leaves no full sync running behind it."""
    yield
    rwkv_scheduler._full_sync_operation = None


def test_a_full_sync_stops_the_recording_pass_and_the_writers(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, full_sync_state: None
) -> None:
    """Pins spec/sync.md#sync.full-sync-stops-background-passes: a full sync
    keeps mw.col and puts another collection under it. The recording pass
    stops before the sync takes the collection, no row of the old history
    reaches the collection after the sync began, and the writers write
    again once the collection has reopened."""
    col = _ClosingCol()
    mw = SimpleNamespace(
        col=col,
        pm=SimpleNamespace(profileFolder=lambda: str(tmp_path)),
        state="deckBrowser",
    )
    monkeypatch.setattr(rwkv_scheduler, "_run_on_main", lambda mw, fn: None)
    monkeypatch.setattr(
        rwkv_scheduler, "recordings_pass_rest_seconds", lambda mw, seconds: 0.0
    )
    failures: list[str] = []
    monkeypatch.setattr(
        rwkv_scheduler.logger,
        "exception",
        lambda message, *args: failures.append(message),
    )
    running = threading.Event()

    def recompute(mw: object, *, between_batches: Callable[[], None], **_: Any) -> bool:
        writer = rwkv_scheduler._RwkvReviewRetrievabilityCacheWriter(
            SimpleNamespace(mw=mw)
        )
        for review_id in range(1, 10_000):
            writer.record_many([(review_id, 0.5)])
            writer.flush()
            running.set()
            time.sleep(0.005)
            between_batches()
        return True

    monkeypatch.setattr(rwkv_scheduler, "recompute_rwkv_calibration_data", recompute)

    rwkv_scheduler.recompute_rwkv_calibration_data_in_background(mw)
    assert running.wait(5)
    rwkv_scheduler.begin_full_sync(mw)
    assert rwkv_scheduler.wait_for_background_work_before_full_sync(col, timeout=5)

    assert not rwkv_scheduler.rwkv_recordings_pass_running()
    written = list(col.stored)
    time.sleep(0.05)
    assert col.stored == written
    assert failures == []

    # the collection has reopened: a writer writes again
    rwkv_scheduler.full_sync_reopened(mw)
    writer = rwkv_scheduler._RwkvReviewRetrievabilityCacheWriter(SimpleNamespace(mw=mw))
    writer.record_many([(99_999, 0.5)])
    writer.flush()
    assert col.stored[-1] == 99_999


def test_a_pass_that_outlived_the_full_sync_wait_still_stops(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, full_sync_state: None
) -> None:
    """Pins spec/sync.md#sync.full-sync-stops-background-passes: a recording
    pass stuck in one long call when the full sync stopped waiting for it
    does not go on in the collection the sync brought: it stops at its next
    check, even though the collection is open again by then."""
    col = _ClosingCol()
    mw = SimpleNamespace(
        col=col,
        pm=SimpleNamespace(profileFolder=lambda: str(tmp_path)),
        state="deckBrowser",
    )
    monkeypatch.setattr(rwkv_scheduler, "_run_on_main", lambda mw, fn: None)
    monkeypatch.setattr(
        rwkv_scheduler, "recordings_pass_rest_seconds", lambda mw, seconds: 0.0
    )
    in_long_call = threading.Event()
    release = threading.Event()
    batches_after: list[int] = []

    def recompute(mw: object, *, between_batches: Callable[[], None], **_: Any) -> bool:
        in_long_call.set()
        release.wait(5)
        for batch in range(3):
            between_batches()
            batches_after.append(batch)
        return True

    monkeypatch.setattr(rwkv_scheduler, "recompute_rwkv_calibration_data", recompute)
    rwkv_scheduler.recompute_rwkv_calibration_data_in_background(mw)
    assert in_long_call.wait(5)

    rwkv_scheduler.begin_full_sync(mw)
    assert not rwkv_scheduler.wait_for_background_work_before_full_sync(
        col, timeout=0.05
    )
    rwkv_scheduler.full_sync_reopened(mw)
    release.set()
    deadline = time.monotonic() + 5
    while rwkv_scheduler.rwkv_recordings_pass_running():
        assert time.monotonic() < deadline
        time.sleep(0.01)

    assert batches_after == []


def test_a_build_that_a_full_sync_stopped_reports_nothing(
    monkeypatch: pytest.MonkeyPatch, full_sync_state: None
) -> None:
    """Pins spec/sync.md#sync.full-sync-stops-background-passes: the
    start-up build that a full sync stops did not fail. It says nothing, and
    it leaves the loading flag to the full sync, so the FSRS-7 pass does not
    start while the collection is being replaced."""
    shown: list[str] = []
    monkeypatch.setattr(
        "aqt.utils.tooltip", lambda *args, **kwargs: shown.append("tooltip")
    )
    monkeypatch.setattr(
        "aqt.utils.show_warning", lambda *args, **kwargs: shown.append("warning")
    )
    drawn: list[bool] = []
    monkeypatch.setattr(
        rwkv_scheduler,
        "_refresh_active_rwkv_count_view",
        lambda mw: drawn.append(True) or True,
    )
    mw = SimpleNamespace(col=SimpleNamespace())

    def build(mw_: object, **_: Any) -> bool:
        # the user presses Sync while the build replays; the full sync
        # stops it
        rwkv_scheduler.begin_full_sync(mw)
        return False

    monkeypatch.setattr(rwkv_scheduler, "warm_up_rwkv_state", build)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(mw, quiet=True)

    assert shown == []
    assert drawn == []
    assert rwkv_scheduler.rwkv_state_cache_loading(mw)

    rwkv_scheduler.full_sync_reopened(mw)
    asked: list[object] = []
    monkeypatch.setattr("aqt.fsrs_predictions.ensure_ready", asked.append)
    rwkv_scheduler.full_sync_finished(mw)
    assert not rwkv_scheduler.rwkv_state_cache_loading(mw)
    # the FSRS-7 pass is asked for again
    assert asked == [mw]


def test_a_build_superseded_by_the_post_sync_refresh_leaves_it_the_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/sync.md#sync.full-sync-stops-background-passes: a sync that
    changed the collection starts the post-sync refresh while the start-up
    build still runs. The build then ends without a state; it says nothing,
    and it does not clear the loading flag that the refresh holds. Only the
    refresh clears it."""
    shown: list[str] = []
    monkeypatch.setattr(
        "aqt.utils.tooltip", lambda *args, **kwargs: shown.append("tooltip")
    )
    mw = SimpleNamespace(col=SimpleNamespace())
    refresh: list[int] = []

    def build(mw_: object, **_: Any) -> bool:
        # the refresh takes the flag while the build replays
        refresh.append(rwkv_scheduler._set_rwkv_state_cache_loading(mw, True))
        return False

    monkeypatch.setattr(rwkv_scheduler, "warm_up_rwkv_state", build)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(mw, quiet=True)

    assert shown == []
    assert rwkv_scheduler.rwkv_state_cache_loading(mw)
    rwkv_scheduler._set_rwkv_state_cache_loading(mw, False, operation=refresh[0])
    assert not rwkv_scheduler.rwkv_state_cache_loading(mw)


def test_a_build_that_fails_by_itself_still_says_so(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The rule above is for a build that newer work took over. A build that
    fails with nothing newer running still says that the review history
    could not be read."""
    shown: list[str] = []
    monkeypatch.setattr(
        "aqt.utils.tooltip", lambda *args, **kwargs: shown.append("tooltip")
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_refresh_active_rwkv_count_view", lambda mw: True
    )
    mw = SimpleNamespace(col=SimpleNamespace())
    monkeypatch.setattr(rwkv_scheduler, "warm_up_rwkv_state", lambda mw, **_: False)

    rwkv_scheduler.build_rwkv_state_cache_with_progress(mw, quiet=True)

    assert shown == ["tooltip"]
    assert not rwkv_scheduler.rwkv_state_cache_loading(mw)


def test_a_full_sync_drops_the_rebuild_the_old_collection_wanted(
    no_exact_rebuild_thread: list[object], full_sync_state: None
) -> None:
    """Pins spec/sync.md#sync.full-sync-stops-background-passes: the exact
    rebuild's wants and history-change undo entries describe the collection
    the full sync replaced; they go, as at a profile open."""
    mw = SimpleNamespace(col=SimpleNamespace())
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation

    rwkv_scheduler.begin_full_sync(mw)
    rwkv_scheduler.full_sync_reopened(mw)

    assert not rwkv_scheduler.rwkv_exact_rebuild_pending()
    # a rebuild still running reads that its history moved, and stops
    assert rwkv_scheduler._rwkv_exact_rebuild_generation != generation


def test_the_rebuild_thread_of_a_closed_profile_takes_no_new_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Pins spec/sync.md#sync.full-sync-stops-background-passes: the close
    waits at most 10 seconds for the exact rebuild. A rebuild thread of the
    old profile still alive after that does not take the first rebuild
    request of the next profile, which it would drop when it sees its own
    collection gone; a new thread starts for the new collection."""
    release = threading.Event()
    ran_for: list[object] = []

    def run(mw: object) -> None:
        ran_for.append(getattr(mw, "col", None))
        if len(ran_for) == 1:
            # stuck in one long call of the old profile
            release.wait(5)
        with rwkv_scheduler._rwkv_exact_rebuild_lock:
            rwkv_scheduler._rwkv_exact_rebuild_thread_ends_locked()

    monkeypatch.setattr(rwkv_scheduler, "_run_exact_rwkv_rebuilds", run)
    old, new = SimpleNamespace(), SimpleNamespace()
    mw = SimpleNamespace(col=old)
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    old_thread = rwkv_scheduler._rwkv_exact_rebuild_thread
    assert old_thread is not None
    deadline = time.monotonic() + 5
    while not ran_for:
        assert time.monotonic() < deadline
        time.sleep(0.01)

    # the profile switch: the old thread is still in its call
    mw.col = new
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    deadline = time.monotonic() + 2
    while len(ran_for) < 2 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert ran_for == [old, new]
    assert old_thread.is_alive()
    release.set()
    old_thread.join(timeout=5)


def _saved_state_then_rerouted(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    marked: bool,
) -> tuple[SimpleNamespace, list[tuple[int, ...]], dict[str, int]]:
    """A saved RWKV state of two reviewed cards, then a change of the note
    stream every past review of card 1 went through (as a delete or a move
    changes the routing), and an answer after the save. `marked`: the stored
    cache says a change that keeps the resident state came after it was
    saved, as `_keep_resident_state_after_history_change` writes it."""
    review_ids = {
        "first": (40 * 86_400 + 100) * 1000,
        "second": (41 * 86_400 + 3_700) * 1000,
        "later": (42 * 86_400 + 100) * 1000,
    }
    rows: list[tuple[int, ...]] = [
        (review_ids["first"], 1, 10, 100, 3, 1234, 1, 3, 2500),
        (review_ids["second"], 2, 20, 100, 3, 2345, 1, 4, 2400),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    if marked:
        # as the in-session change writes it
        # (`_mark_rwkv_state_cache_history_changed`)
        metadata_path = tmp_path / "rwkv-state-cache" / "state-v1.meta.json"
        metadata = json.loads(metadata_path.read_text(encoding="utf8"))
        metadata["historyChangedSinceSaved"] = True
        metadata_path.write_text(json.dumps(metadata), encoding="utf8")
    rows[:] = [
        (row[0], row[1], 11 if row[1] == 1 else row[2], *row[3:]) for row in rows
    ]
    rows.append((review_ids["later"], 2, 20, 100, 3, 1234, 1, 5, 2500))
    return reviewer, rows, review_ids


@pytest.mark.parametrize("marked", [True, False])
def test_a_state_saved_before_a_history_change_is_kept_at_the_next_open(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
    marked: bool,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: the
    profile closed after a delete or a move of a card with reviews, before the
    exact rebuild saved the new state. The next open restores the stored
    state, which is the state before the change, keeps it the way the
    in-session change did, and starts the exact rebuild: the first card's
    answer buttons do not wait for a build of the whole history. Before
    (B-042), the restore found the stored history changed and the first card
    showed "Getting this card ready..." for the whole build (175 s on
    Andrew's collection). A stored cache that says nothing of such a change
    is restored only when it is exact, as before."""
    reviewer, _rows, review_ids = _saved_state_then_rerouted(
        monkeypatch, tmp_path, marked=marked
    )
    restored_runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(restored_runtime))
    warmup_key = rwkv_scheduler._reviewer_backend_warmup_key(reviewer)
    assert warmup_key is not None

    ready = rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer)

    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    if not marked:
        assert ready is False
        assert warmup_key not in rwkv_scheduler._reviewer_backend_warmup_states
        assert no_exact_rebuild_thread == []
        return
    assert ready is True
    # the stored state, then only the answer given after it was saved
    assert restored_runtime.restored_cache_states == [b"runtime-cache"]
    assert restored_runtime.reviewed == [(2, 3)]
    assert rwkv_scheduler._reviewer_backend_ready_for_review(reviewer)
    # it is not the collection's history: nothing saves it or marks the
    # stored cache as current, and the exact rebuild starts
    assert rwkv_scheduler._reviewer_backend_warmup_states[warmup_key] is None
    assert metadata["lastReviewId"] == review_ids["second"]
    assert metadata["historyChangedSinceSaved"] is True
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()
    assert no_exact_rebuild_thread == [reviewer.mw]


@pytest.mark.parametrize("reviews_changed", [False, True])
def test_a_marked_stored_state_is_read_before_the_exact_checks(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
    reviews_changed: bool,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: with
    the mark, the restore tries the kept state before the exact checks (the
    history fingerprint and the checkpoint recovery), which took 15-28 s on
    a large collection while the first card waited. When the kept state's
    own checks fail (a review gone from before its last review), the whole
    sequence of exact checks runs as before."""
    reviewer, rows, _review_ids = _saved_state_then_rerouted(
        monkeypatch, tmp_path, marked=True
    )
    if reviews_changed:
        del rows[0]
    exact_checks: list[str] = []
    fingerprint = rwkv_scheduler._read_rwkv_state_cache_from_rust_fingerprint
    for_history = rwkv_scheduler._read_rwkv_state_cache_binary_for_history

    def spy_fingerprint(*args: Any, **kwargs: Any) -> Any:
        exact_checks.append("fingerprint")
        return fingerprint(*args, **kwargs)

    def spy_for_history(*args: Any, **kwargs: Any) -> Any:
        exact_checks.append("checkpoints")
        return for_history(*args, **kwargs)

    monkeypatch.setattr(
        rwkv_scheduler, "_read_rwkv_state_cache_from_rust_fingerprint", spy_fingerprint
    )
    monkeypatch.setattr(
        rwkv_scheduler, "_read_rwkv_state_cache_binary_for_history", spy_for_history
    )
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))

    ready = rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer)

    if reviews_changed:
        assert ready is False
        assert exact_checks == ["fingerprint", "checkpoints"]
        assert no_exact_rebuild_thread == []
    else:
        assert ready is True
        assert exact_checks == []
        assert no_exact_rebuild_thread == [reviewer.mw]


def test_a_state_saved_before_a_history_change_is_not_kept_when_reviews_changed(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: the
    stored state is kept only while the review log up to its last review has
    the same reviews; a review gone from before it is a change of the
    history itself, and the state is built from the whole history as
    before."""
    reviewer, rows, _review_ids = _saved_state_then_rerouted(
        monkeypatch, tmp_path, marked=True
    )
    del rows[0]
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))

    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is False
    assert no_exact_rebuild_thread == []


def test_a_history_change_that_keeps_the_state_marks_the_stored_cache(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a
    history change that keeps the resident state says so in the stored cache,
    and the next save of an exact state leaves it out again."""
    rows: list[tuple[int, ...]] = [
        ((40 * 86_400 + 100) * 1000, 1, 10, 100, 3, 1234, 1, 3, 2500),
    ]
    monkeypatch.setattr(
        rwkv_scheduler,
        "_rwkv_model_cache_key",
        lambda: {"model": "test"},
    )
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    key = rwkv_scheduler._RWKV_STATE_CACHE_HISTORY_CHANGED_KEY
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None and key not in metadata

    rwkv_scheduler._keep_resident_state_after_history_change(
        reviewer,
        mutation_context=None,
        previous_undo_counter=None,
        before={},
        after={},
        replay_key_before=None,
        replay_key_after=None,
        reason="cards deleted or moved",
    )

    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None and metadata[key] is True
    # an exact state saved again, as the exact rebuild's swap does
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer, force_rebuild=True)
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None and key not in metadata


def test_a_state_kept_at_open_is_never_saved_and_a_second_open_keeps_it_again(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: only
    the exact rebuild's save takes the mark off. A state kept at an open is
    never saved and never marks the stored cache as current, so a second
    close before the swap leaves the same marked stored state, and the open
    after it keeps that state again, replays from it and starts the exact
    rebuild again."""
    reviewer, _rows, review_ids = _saved_state_then_rerouted(
        monkeypatch, tmp_path, marked=True
    )
    metadata_path = tmp_path / "rwkv-state-cache" / "state-v1.meta.json"
    for _open in range(2):
        runtime = _CacheRuntime()
        set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
        assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is True
        assert runtime.reviewed == [(2, 3)]
        assert rwkv_scheduler._rwkv_ready_state_cache_history_identity(reviewer) is None
        # what the swap and the start-up paths call to mark the cache current
        stored = metadata_path.read_bytes()
        rwkv_scheduler._refresh_ready_rwkv_state_cache_collection_mod(reviewer)
        assert metadata_path.read_bytes() == stored
        metadata = json.loads(stored)
        assert metadata["lastReviewId"] == review_ids["second"]
        assert metadata["historyChangedSinceSaved"] is True
        assert rwkv_scheduler._rwkv_exact_rebuild_forced is True
    assert no_exact_rebuild_thread == [reviewer.mw, reviewer.mw]


def test_changes_after_a_kept_state_add_up_and_keep_the_rebuild_due(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a
    second delete or move while the stored cache has the mark keeps the mark,
    also after an open that kept the stored state; undoing the second change
    leaves the rebuild due, because the rebuild replays the whole history as
    it is now, not the difference of one change."""
    reviewer, _rows, _review_ids = _saved_state_then_rerouted(
        monkeypatch, tmp_path, marked=True
    )
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is True
    before = {5: cast(Any, "deck 100")}
    after = {5: cast(Any, "deck 200")}

    rwkv_scheduler._keep_resident_state_after_history_change(
        reviewer,
        mutation_context=None,
        previous_undo_counter=None,
        before=before,
        after=after,
        replay_key_before=None,
        replay_key_after=None,
        reason="cards deleted or moved",
    )
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None and metadata["historyChangedSinceSaved"] is True
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()

    # the second change undone: its difference is gone, the first is not
    rwkv_scheduler._note_rwkv_history_change(
        before=after,
        after=before,
        card_ids=[5],
        replay_key_before=None,
        replay_key_after=None,
    )
    assert not rwkv_scheduler._rwkv_exact_rebuild_divergent_cards
    assert rwkv_scheduler.rwkv_exact_rebuild_pending()


@pytest.mark.parametrize("case", ["marked", "not marked", "marked, at close"])
def test_the_refresh_after_a_sync_keeps_a_state_saved_before_a_history_change(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    no_exact_rebuild_thread: list[object],
    case: str,
) -> None:
    """Pins spec/scheduling.md#sched.rwkv-history-change-keeps-state: a sync
    that brought changes leaves the mark on the stored cache. The refresh
    after it keeps the stored state saved before a delete or a move, checked
    against the history the sync left; it replays the reviews after that
    state, the synced one and the local one in the order they were made,
    and asks for the exact rebuild. The mark stays until that rebuild saves.
    Without the mark, the refresh builds the state from the whole history,
    as before. So does the refresh of the sync at close, after which the
    state goes: it saves an exact state for the next open, which takes the
    mark off."""
    reviewer, rows, review_ids = _saved_state_then_rerouted(
        monkeypatch, tmp_path, marked=case != "not marked"
    )
    # a review of card 1 made on another device, before the local answer
    synced_id = review_ids["later"] - 1000
    rows.append((synced_id, 1, 11, 100, 4, 1234, 1, 4, 2500))
    rows.sort()
    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    _attach_progress_taskman(reviewer.mw)
    done: list[str] = []

    rwkv_scheduler.refresh_rwkv_state_after_sync(
        reviewer.mw,
        lambda: done.append("done"),
        remote_review_ids=[synced_id],
        keep_after_history_change=case != "marked, at close",
    )

    assert done == ["done"]
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    if case == "marked":
        assert runtime.reviewed == [(1, 4), (2, 3)]
        assert metadata["historyChangedSinceSaved"] is True
        assert metadata["lastReviewId"] == review_ids["second"]
        assert rwkv_scheduler._rwkv_ready_state_cache_history_identity(reviewer) is None
        assert rwkv_scheduler.rwkv_exact_rebuild_pending()
        assert no_exact_rebuild_thread == [reviewer.mw]
    else:
        assert runtime.reviewed == [(1, 3), (2, 3), (1, 4), (2, 3)]
        assert "historyChangedSinceSaved" not in metadata
        assert metadata["lastReviewId"] == review_ids["later"]
        assert not rwkv_scheduler.rwkv_exact_rebuild_pending()
        assert no_exact_rebuild_thread == []


class _IdleSaveCollection:
    """What the idle save and the start-up restore see of the collection
    between two starts: its modification time (the fake DB builds the
    collection marker from it, the rows and the cards marker), and the Rust
    history fingerprint, computed from the same rows the fake DB answers with
    (whole history, prefix check)."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.mod = 100
        self.fingerprints: list[object] = []
        self.during_fingerprint: Callable[[], None] | None = None
        monkeypatch.setattr(
            rwkv_scheduler, "_rwkv_model_cache_key", lambda: {"model": "test"}
        )
        monkeypatch.setattr(
            rwkv_scheduler, "_rwkv_collection_modified", lambda _reviewer: self.mod
        )
        monkeypatch.setattr(
            rwkv_scheduler, "_rwkv_historical_review_fingerprint", self.fingerprint
        )

    def change(self) -> None:
        self.mod += 100

    def fingerprint(
        self,
        reviewer: object,
        *,
        ignored_review_ids: Sequence[int] = (),
        expected_identity: rwkv_scheduler._RwkvHistoryPrefixIdentity | None = None,
    ) -> rwkv_scheduler._RwkvHistoricalReviewFingerprint:
        assert expected_identity is not None
        self.fingerprints.append(expected_identity)
        if self.during_fingerprint is not None:
            self.during_fingerprint()
        current = rwkv_scheduler._historical_rwkv_review_inputs(
            reviewer, ignored_review_ids=frozenset(ignored_review_ids)
        )
        identity = rwkv_scheduler._RwkvHistoryPrefixIdentity(
            last_review_id=current.last_review_id,
            review_count=current.review_count,
            history_hash=current.history_hash,
        )
        prefix = rwkv_scheduler._rwkv_history_prefix_identities(
            current, [expected_identity.last_review_id]
        ).get(expected_identity.last_review_id)
        return rwkv_scheduler._RwkvHistoricalReviewFingerprint(
            identity=identity,
            active_ignored_review_ids=(),
            queried_review_count=current.review_count,
            history_is_valid=identity == expected_identity,
            history_prefix_is_valid=prefix == expected_identity,
        )


def _idle_save_rows() -> list[tuple[int, ...]]:
    day = 86_400
    return [
        ((40 * day + 100) * 1000, 1, 10, 100, 2, 1234, 1, 3, 2500),
        ((40 * day + 200) * 1000, 2, 20, 100, 3, 1234, 1, 3, 2500),
        ((41 * day + 3_700) * 1000, 1, 10, 100, 3, 2345, 2, 5, 2400),
    ]


def _session_rows() -> list[tuple[int, ...]]:
    day = 86_400
    return [
        ((42 * day + 100) * 1000, 2, 20, 100, 3, 3456, 1, 4, 2500),
        ((42 * day + 200) * 1000, 1, 10, 100, 1, 4567, 2, 1, 2200),
    ]


def _idle_save(
    reviewer: SimpleNamespace,
) -> tuple[str, rwkv_scheduler._RwkvIdleSaveChain]:
    reviewer.mw.app = SimpleNamespace(last_input_at=None)
    chain = rwkv_scheduler._RwkvIdleSaveChain(col=reviewer.mw.col)
    return rwkv_scheduler._save_rwkv_state_cache_tail(reviewer.mw, chain), chain


def _restart(
    reviewer: SimpleNamespace,
) -> tuple[_CacheRuntime, rwkv_scheduler.RwkvResidentStateIdentity | None]:
    runtime = _CacheRuntime()
    set_reviewer_backend(RwkvStatefulReviewerBackend(runtime))
    assert rwkv_scheduler._prepare_reviewer_backend_from_cache(reviewer) is True
    return runtime, rwkv_scheduler._rwkv_ready_state_cache_history_identity(reviewer)


def test_the_idle_save_lets_the_next_start_skip_the_history_fingerprint(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A start-up after a session used to run the history fingerprint (1.3-1.6
    s on 868k reviews in Andrew's log) and read the new reviews while the
    first card could wait. The idle save does both while the user is away and
    records the collection marker, so the next start restores the stored
    state as it is. The restored state is the one the old start built: the
    same reviews replayed with the same inputs, each saving its curve source
    (review ids given) as the old read of the new reviews did."""
    collection = _IdleSaveCollection(monkeypatch)
    rows = _idle_save_rows()
    new_flow = _rwkv_cache_reviewer(profile_folder=tmp_path / "new", rows=rows)
    old_flow = _rwkv_cache_reviewer(profile_folder=tmp_path / "old", rows=rows)
    for reviewer in (new_flow, old_flow):
        set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
        assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    saved_last_review_id = rows[-1][0]

    # the session: two answers, then the user leaves Clanki alone
    rows.extend(_session_rows())
    collection.change()
    outcome, chain = _idle_save(new_flow)

    assert outcome.startswith("saved: new_reviews=2 ")
    assert chain.settled_marker is not None
    assert chain.settled_marker.mod == collection.mod
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(new_flow)
    assert metadata is not None
    assert metadata["collectionMod"] == collection.mod
    assert metadata["lastReviewId"] == rows[-1][0]
    assert metadata["reviewCount"] == 5
    assert metadata["unrecordedAfterReviewId"] == saved_last_review_id
    # a second look at the same collection does nothing
    assert rwkv_scheduler._save_rwkv_state_cache_tail(new_flow.mw, chain) == (
        "nothing new"
    )

    replays: list[tuple[str, list[int] | None]] = []
    real_warm_up = rwkv_scheduler._warm_up_rwkv_reviews
    real_cache_replay = rwkv_scheduler._replay_rwkv_cache_reviews

    def warm_up(*args: Any, **kwargs: Any) -> object:
        replays.append(("recorded", list(kwargs["review_ids"])))
        return real_warm_up(*args, **kwargs)

    def cache_replay(*args: Any, **kwargs: Any) -> None:
        replays.append(("cache", None))
        real_cache_replay(*args, **kwargs)

    monkeypatch.setattr(rwkv_scheduler, "_warm_up_rwkv_reviews", warm_up)
    monkeypatch.setattr(rwkv_scheduler, "_replay_rwkv_cache_reviews", cache_replay)

    collection.fingerprints.clear()
    new_runtime, new_identity = _restart(new_flow)
    assert collection.fingerprints == []
    new_replays = list(replays)

    replays.clear()
    old_runtime, old_identity = _restart(old_flow)
    assert len(collection.fingerprints) == 1

    new_ids = [row[0] for row in _session_rows()]
    assert new_replays == [("recorded", new_ids)]
    assert replays == [("recorded", new_ids)]
    assert new_runtime.answered_inputs == old_runtime.answered_inputs
    assert len(new_runtime.answered_inputs) == 2
    assert new_identity is not None
    assert new_identity == old_identity
    new_metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(new_flow)
    old_metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(old_flow)
    assert new_metadata is not None and old_metadata is not None
    assert "unrecordedAfterReviewId" not in new_metadata
    for key in ("lastReviewId", "reviewCount", "historyHash", "replayKey"):
        assert new_metadata[key] == old_metadata[key]
    assert new_metadata["collectionMod"] == collection.mod

    # and the start after that replays those reviews as stored deltas
    replays.clear()
    collection.fingerprints.clear()
    _restart(new_flow)
    assert collection.fingerprints == []
    assert replays == [("cache", None)]


def test_an_undo_after_the_idle_save_leaves_the_next_start_exact(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An undo takes the review out and sets the modification time back to
    what it was before the answer, which is not the marker the idle save
    recorded. The stored history then ends with a review the collection no
    longer has. The next start goes back to the stored cache as it was before
    the idle save (the deltas log cut back, the metadata naming its history
    then), checks that and reads the reviews after it: what the start would
    have done without the idle save, and never a read of the whole history."""
    collection = _IdleSaveCollection(monkeypatch)
    rows = _idle_save_rows()
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    deltas_before_session = _stored_cache_files(reviewer)["deltas-v1.log"]
    rows.append(_session_rows()[0])
    collection.change()
    mod_after_first_answer = collection.mod
    rows.append(_session_rows()[1])
    collection.change()
    assert _idle_save(reviewer)[0].startswith("saved: new_reviews=2 ")

    rows.pop()
    collection.mod = mod_after_first_answer
    whole_reads: list[object] = []
    real_read = rwkv_scheduler._historical_rwkv_review_inputs

    def read(*args: Any, **kwargs: Any) -> object:
        if kwargs.get("after_review_id") is None:
            whole_reads.append(kwargs)
        return real_read(*args, **kwargs)

    monkeypatch.setattr(rwkv_scheduler, "_historical_rwkv_review_inputs", read)
    collection.fingerprints.clear()
    runtime, identity = _restart(reviewer)

    # the stored history, then the one before the idle save
    assert len(collection.fingerprints) == 2
    # only the fingerprint stand-in read the whole history
    assert len(whole_reads) == 2
    current = real_read(reviewer)
    assert identity is not None
    assert (identity.last_review_id, identity.review_count, identity.history_hash) == (
        current.last_review_id,
        current.review_count,
        current.history_hash,
    )
    assert [review.identity.card_id for review in runtime.answered_inputs] == [2]
    files = _stored_cache_files(reviewer)
    # the undone review is gone from the log; the one left follows the base
    assert files["deltas-v1.log"].startswith(deltas_before_session)
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["lastReviewId"] == current.last_review_id
    assert "idleSaveBase" not in metadata
    assert "unrecordedAfterReviewId" not in metadata
    # and a start after that one restores it as it is
    collection.fingerprints.clear()
    _restart(reviewer)
    assert collection.fingerprints == []


def test_the_idle_save_after_an_undo_goes_back_to_its_base(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """An undo during the session of a review an earlier idle save appended:
    the next idle save goes back to the stored cache as it was before that
    save and appends the reviews after it, so the next start restores without
    the history check."""
    collection, reviewer, rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    deltas_before_session = _stored_cache_files(reviewer)["deltas-v1.log"]
    assert _idle_save(reviewer)[0].startswith("saved: new_reviews=2 ")
    first = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert first is not None
    base = first["idleSaveBase"]
    deltas_after_first_save = _stored_cache_files(reviewer)["deltas-v1.log"]

    rows.pop()
    collection.change()
    outcome, _chain = _idle_save(reviewer)

    assert outcome.startswith("saved: new_reviews=1 rolled_back=True ")
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["idleSaveBase"] == base
    assert metadata["collectionMod"] == collection.mod
    assert metadata["lastReviewId"] == rows[-1][0]
    assert metadata["reviewCount"] == 4
    deltas = _stored_cache_files(reviewer)["deltas-v1.log"]
    # cut back to the base, then the one review left
    assert deltas.startswith(deltas_before_session)
    assert len(deltas_before_session) < len(deltas) < len(deltas_after_first_save)

    collection.fingerprints.clear()
    runtime, identity = _restart(reviewer)
    assert collection.fingerprints == []
    assert identity is not None
    assert identity.review_count == 4
    assert [review.identity.card_id for review in runtime.answered_inputs] == [2]


def _saved_idle_reviewer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> tuple[_IdleSaveCollection, SimpleNamespace, list[tuple[int, ...]]]:
    collection = _IdleSaveCollection(monkeypatch)
    rows = _idle_save_rows()
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    rows.extend(_session_rows())
    collection.change()
    return collection, reviewer, rows


def _stored_cache_files(reviewer: SimpleNamespace) -> dict[str, bytes]:
    cache_dir = rwkv_scheduler._rwkv_state_cache_dir(reviewer)
    assert cache_dir is not None
    return {
        path.name: path.read_bytes() for path in cache_dir.iterdir() if path.is_file()
    }


def test_the_idle_save_leaves_a_cache_saved_before_a_history_change(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A delete or a move marks the stored cache (spec
    sched.rwkv-history-change-keeps-state): the next start keeps it as it is
    and the exact rebuild saves the new state. The idle save neither reads
    the history for it nor writes."""
    collection, reviewer, _rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    rwkv_scheduler._mark_rwkv_state_cache_history_changed(reviewer)
    before = _stored_cache_files(reviewer)

    outcome, chain = _idle_save(reviewer)

    assert outcome == "the stored cache predates a history change"
    assert collection.fingerprints == []
    assert _stored_cache_files(reviewer) == before
    assert chain.settled_marker is not None
    assert chain.settled_marker.mod == collection.mod


def test_the_idle_save_writes_nothing_when_the_stored_state_is_not_the_start(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A review before the stored state's last one changed (a sync brought an
    older review, Check Database fixed one): the next start must see it, so
    nothing is written."""
    _collection, reviewer, rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    rows[0] = (*rows[0][:4], 1, *rows[0][5:])
    before = _stored_cache_files(reviewer)

    outcome, _chain = _idle_save(reviewer)

    assert outcome == "the stored state is not the start of the history"
    assert _stored_cache_files(reviewer) == before


def test_the_idle_save_writes_nothing_after_a_write_during_its_reads(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A change of the review log or the cards while it reads, also a raw
    one that leaves the modification time as it was (AnkiConnect changeDeck):
    the reads may not all see one collection, so it writes nothing, and it
    waits a while before it tries again (another pass may be writing). An
    undo and its redo need the user, and a key press stops the save."""
    collection, reviewer, _rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    before = _stored_cache_files(reviewer)

    def write() -> None:
        reviewer.mw.col.cards_marker[1] += 1

    collection.during_fingerprint = write
    outcome, chain = _idle_save(reviewer)

    assert outcome == "the collection changed during the reads"
    assert _stored_cache_files(reviewer) == before
    assert chain.settled_marker is None
    assert chain.not_before > time.monotonic() + 25
    # interrupted again: it waits twice as long
    chain.not_before = 0.0
    assert (
        rwkv_scheduler._save_rwkv_state_cache_tail(reviewer.mw, chain)
        == "the collection changed during the reads"
    )
    assert chain.not_before > time.monotonic() + 55
    assert chain.interrupted == 2
    # a save that finishes starts the waits again from the shortest
    collection.during_fingerprint = None
    chain.not_before = 0.0
    assert rwkv_scheduler._save_rwkv_state_cache_tail(reviewer.mw, chain).startswith(
        "saved: new_reviews=2 "
    )
    assert chain.interrupted == 0


def test_the_idle_save_never_overwrites_a_change_made_while_it_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A history-change mark written while the save read (the exact rebuild's
    save or a restore's append the same way) stays: the save writes only
    over the metadata it validated."""
    collection, reviewer, _rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    collection.during_fingerprint = lambda: (
        rwkv_scheduler._mark_rwkv_state_cache_history_changed(reviewer)
    )
    marked: dict[str, bytes] = {}

    real_append = rwkv_scheduler._append_rwkv_state_cache_deltas

    def append(*args: Any, **kwargs: Any) -> bool:
        marked.update(_stored_cache_files(reviewer))
        return real_append(*args, **kwargs)

    monkeypatch.setattr(rwkv_scheduler, "_append_rwkv_state_cache_deltas", append)
    outcome, _chain = _idle_save(reviewer)

    assert outcome == "the stored cache changed"
    assert _stored_cache_files(reviewer) == marked
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata[rwkv_scheduler._RWKV_STATE_CACHE_HISTORY_CHANGED_KEY] is True


@pytest.mark.parametrize("stop", ["close", "key press"])
@pytest.mark.parametrize("when", ["before", "during"])
def test_the_idle_save_stops_for_the_close_and_for_the_user(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    stop: str,
    when: str,
) -> None:
    """The close does not wait for the idle save: once the close has begun
    it writes nothing. A key press stops it too; it tries again at the next
    idle moment."""
    collection, reviewer, _rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    before = _stored_cache_files(reviewer)
    reviewer.mw.app = SimpleNamespace(last_input_at=None)
    closing = {"yes": False}
    monkeypatch.setattr(
        rwkv_scheduler, "_collection_is_closing", lambda _col: closing["yes"]
    )

    def event() -> None:
        if stop == "close":
            closing["yes"] = True
        else:
            reviewer.mw.app.last_input_at = time.monotonic()

    if when == "before":
        event()
    else:
        collection.during_fingerprint = event
    chain = rwkv_scheduler._RwkvIdleSaveChain(col=reviewer.mw.col)
    outcome = rwkv_scheduler._save_rwkv_state_cache_tail(reviewer.mw, chain)

    assert outcome == (
        "the collection closed" if stop == "close" else "the user came back"
    )
    assert chain.settled_marker is None
    assert _stored_cache_files(reviewer) == before


def test_the_idle_save_only_marks_a_collection_with_no_new_review(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A note edited and nothing answered: the history is the stored one, so
    only the marker is recorded and nothing is appended."""
    collection = _IdleSaveCollection(monkeypatch)
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=_idle_save_rows())
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    collection.change()
    deltas_before = _stored_cache_files(reviewer)["deltas-v1.log"]

    outcome, _chain = _idle_save(reviewer)

    assert outcome.startswith("saved: new_reviews=0 ")
    assert _stored_cache_files(reviewer)["deltas-v1.log"] == deltas_before
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert metadata["collectionMod"] == collection.mod
    assert "unrecordedAfterReviewId" not in metadata


def test_the_idle_save_waits_for_the_user_and_for_other_rwkv_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mw = SimpleNamespace(
        col=object(),
        state="deckBrowser",
        app=SimpleNamespace(last_input_at=time.monotonic() - 60),
        isEnabled=lambda: True,
    )
    chain = rwkv_scheduler._RwkvIdleSaveChain(col=mw.col)
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is True

    mw.state = "review"
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is False
    mw.state = "overview"
    mw.app.last_input_at = time.monotonic()
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is False
    mw.app.last_input_at = time.monotonic() - 60
    mw.isEnabled = lambda: False
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is False
    mw.isEnabled = lambda: True
    chain.running = True
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is False
    chain.running = False
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_recordings_pass_running", True)
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is False
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_recordings_pass_running", False)
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_exact_rebuild_forced", True)
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is False
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_exact_rebuild_forced", False)
    mw._rwkv_state_cache_loading = True
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is False
    mw._rwkv_state_cache_loading = False
    assert rwkv_scheduler._rwkv_idle_save_due(mw, chain) is True


def test_a_sync_that_brought_nothing_carries_a_current_marker_along(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The sync on close uploads the session's answers and changes the
    collection's modification time. The idle save made the stored cache
    current before it, so the marker moves to the time the sync ended with,
    and the next start restores without the history check. A marker that was
    not current when the sync began, or a cache saved before a history
    change, stays as it is."""
    collection, reviewer, rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    assert _idle_save(reviewer)[0].startswith("saved: new_reviews=2 ")
    saved_mod = collection.mod

    def marker() -> object:
        metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
        assert metadata is not None
        return metadata["collectionMod"]

    # a marker that was already behind when the sync began
    rwkv_scheduler.carry_rwkv_state_cache_marker_through_sync(
        reviewer.mw, before=saved_mod - 1, after=saved_mod + 50
    )
    assert marker() == saved_mod

    # a raw write before the sync (AnkiConnect insertReviews): the review
    # log is not what the stored marker says, whatever the times say
    rows.append(((43 * 86_400 + 5) * 1000, 2, 20, 100, 3, 1234, 1, 4, 2500))
    rwkv_scheduler.carry_rwkv_state_cache_marker_through_sync(
        reviewer.mw, before=saved_mod, after=saved_mod + 50
    )
    assert marker() == saved_mod
    rows.pop()

    # the sync began where the idle save left the collection
    rwkv_scheduler.carry_rwkv_state_cache_marker_through_sync(
        reviewer.mw, before=saved_mod, after=saved_mod + 50
    )
    assert marker() == saved_mod + 50

    # a cache saved before a delete or a move is never made current
    rwkv_scheduler._mark_rwkv_state_cache_history_changed(reviewer)
    rwkv_scheduler.carry_rwkv_state_cache_marker_through_sync(
        reviewer.mw, before=saved_mod + 50, after=saved_mod + 90
    )
    assert marker() == saved_mod + 50


@pytest.mark.parametrize("raw_write", ["insertReviews", "changeDeck"])
def test_a_raw_write_after_the_idle_save_is_not_taken_for_an_unchanged_collection(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raw_write: str,
) -> None:
    """A write through col.db outside a transaction leaves the collection's
    modification time as it was: AnkiConnect's insertReviews adds reviews,
    its changeDeck moves cards. The stored marker also names the review log
    and the cards, so the next start does not take the stored history as the
    collection's: it checks the history, and the restored state has the new
    review."""
    collection, reviewer, rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    assert _idle_save(reviewer)[0].startswith("saved: new_reviews=2 ")
    if raw_write == "insertReviews":
        rows.append(((43 * 86_400 + 5) * 1000, 2, 20, 100, 3, 1234, 1, 4, 2500))
    else:
        reviewer.mw.col.cards_marker[1] += 1

    collection.fingerprints.clear()
    runtime, identity = _restart(reviewer)

    assert len(collection.fingerprints) == 1
    current = rwkv_scheduler._historical_rwkv_review_inputs(reviewer)
    assert identity is not None
    assert (identity.last_review_id, identity.review_count) == (
        current.last_review_id,
        current.review_count,
    )
    if raw_write == "insertReviews":
        assert identity.review_count == 6
        assert [review.identity.card_id for review in runtime.answered_inputs][-1] == 2


def test_the_idle_save_waits_after_every_stop_that_other_writes_caused(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A stop because something wrote waits before the next try, also when
    the history check itself said no (the ~1 s check ran every 5 s while an
    FSRS-7 pass wrote for minutes), and when the marker could not be read."""
    collection, reviewer, rows = _saved_idle_reviewer(monkeypatch, tmp_path)
    # the stored state is no start of the history, and something writes
    # while the check runs
    rows[0] = (*rows[0][:4], 1, *rows[0][5:])
    collection.during_fingerprint = lambda: reviewer.mw.col.cards_marker.__setitem__(
        1, reviewer.mw.col.cards_marker[1] + 1
    )
    outcome, chain = _idle_save(reviewer)
    assert outcome == "the collection changed during the fingerprint"
    assert chain.not_before > time.monotonic() + 25
    assert chain.settled_marker is None

    monkeypatch.setattr(rwkv_scheduler, "_rwkv_collection_marker", lambda _col: None)
    chain = rwkv_scheduler._RwkvIdleSaveChain(col=reviewer.mw.col)
    assert (
        rwkv_scheduler._save_rwkv_state_cache_tail(reviewer.mw, chain)
        == "no collection marker"
    )
    assert chain.not_before > time.monotonic() + 25


def test_a_restore_records_the_marker_it_read_before_it_checked_the_history(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Every save records the marker read before its history read, and only
    when the collection is still the same after it: a change in between is
    never named by a marker whose history does not have it. Here a raw deck
    move during the restore's history check: no marker, and the next start
    checks the history again."""
    collection, reviewer, _rows = _saved_idle_reviewer(monkeypatch, tmp_path)

    def move() -> None:
        reviewer.mw.col.cards_marker[1] += 1
        collection.during_fingerprint = None

    collection.during_fingerprint = move
    _restart(reviewer)
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert "collectionContent" not in metadata
    assert "collectionMod" not in metadata

    # without a change, the restore records the marker it read
    collection.fingerprints.clear()
    _restart(reviewer)
    assert len(collection.fingerprints) == 1
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert rwkv_scheduler._rwkv_metadata_collection_marker(
        metadata
    ) == rwkv_scheduler._rwkv_collection_marker(reviewer.mw.col)
    collection.fingerprints.clear()
    _restart(reviewer)
    assert collection.fingerprints == []


def test_the_build_records_the_marker_of_its_history_read(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The start-up build (and the exact rebuild, the same way) records the
    marker read around its history read, never the one of the moment it
    saves: an answer given while it read is in no marker."""
    collection = _IdleSaveCollection(monkeypatch)
    rows = _idle_save_rows()
    reviewer = _rwkv_cache_reviewer(profile_folder=tmp_path, rows=rows)
    real_read = rwkv_scheduler._historical_rwkv_review_inputs
    answer_during_read = {"yes": True}

    def read(*args: Any, **kwargs: Any) -> object:
        history = real_read(*args, **kwargs)
        if answer_during_read["yes"]:
            answer_during_read["yes"] = False
            rows.append(_session_rows()[0])
            collection.change()
        return history

    monkeypatch.setattr(rwkv_scheduler, "_historical_rwkv_review_inputs", read)
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer) is True
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert "collectionMod" not in metadata
    assert "collectionContent" not in metadata

    # nothing during the read: the marker of the read
    rows.pop()
    set_reviewer_backend(RwkvStatefulReviewerBackend(_CacheRuntime()))
    assert rwkv_scheduler._warm_up_reviewer_backend(reviewer, force_rebuild=True)
    metadata = rwkv_scheduler._read_rwkv_state_cache_metadata(reviewer)
    assert metadata is not None
    assert rwkv_scheduler._rwkv_metadata_collection_marker(
        metadata
    ) == rwkv_scheduler._rwkv_collection_marker(reviewer.mw.col)


@pytest.mark.parametrize(
    "change", ["answer during the replay", "write during the read"]
)
def test_the_exact_rebuild_records_the_marker_of_its_history_read(
    monkeypatch: pytest.MonkeyPatch,
    change: str,
) -> None:
    """The exact rebuild saves the history it read, not the answers given
    while it replayed (the swap replays those into the runtime only). So its
    save records the marker read around that read, never the marker of the
    moment it saves, which already counts the answers: the next start would
    take a stored history without them for the collection's. A change during
    the read itself leaves no marker at all."""
    mw, _old, log = _rebuild_mw(monkeypatch)
    read_marker = rwkv_scheduler._RwkvCollectionMarker(100, (2, 2000, 3000, 1, 0, 0))
    later_marker = rwkv_scheduler._RwkvCollectionMarker(200, (3, 3000, 6000, 1, 0, 0))
    reads = {"n": 0}

    def marker(_col: object) -> rwkv_scheduler._RwkvCollectionMarker:
        reads["n"] += 1
        if change == "write during the read":
            # before the read, then after it
            return read_marker if reads["n"] == 1 else later_marker
        return later_marker if "tail read" in log else read_marker

    saved: list[object] = []
    monkeypatch.setattr(rwkv_scheduler, "_rwkv_collection_marker", marker)
    monkeypatch.setattr(
        rwkv_scheduler,
        "_save_reviewer_backend_cache",
        lambda _r, history, **kwargs: saved.append(
            (history.last_review_id, kwargs.get("collection_marker"))
        ),
    )
    rwkv_scheduler.request_exact_rwkv_rebuild(mw, forced=True)
    generation = rwkv_scheduler._rwkv_exact_rebuild_generation

    assert rwkv_scheduler._rebuild_exact_rwkv_state(mw, mw.col, generation)

    # the tail (review 3000) was replayed at the swap; the save is the read
    assert "tail read" in log
    if change == "answer during the replay":
        assert saved == [(2000, read_marker)]
    else:
        assert saved == [(2000, None)]
