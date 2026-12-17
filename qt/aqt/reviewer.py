# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import html
import json
import logging
import random
import re
import time
from collections.abc import Callable, Generator, Sequence
from concurrent.futures import Future
from dataclasses import dataclass
from enum import Enum, auto
from functools import partial
from typing import Any, Literal, Match, cast

import aqt
import aqt.browser
import aqt.operations
import aqt.rwkv_scheduler
import aqt.ui_split
import aqt.usage_stats
from anki.cards import Card, CardId
from anki.collection import Config, OpChanges, OpChangesWithCount
from anki.errors import NotFoundError
from anki.lang import with_collapsed_whitespace
from anki.scheduler.base import ScheduleCardsAsNew
from anki.scheduler.v3 import (
    CardAnswer,
    QueuedCards,
    SchedulingContext,
    SchedulingStates,
    SetSchedulingStatesRequest,
)
from anki.scheduler.v3 import Scheduler as V3Scheduler
from anki.tags import MARKED_TAG
from anki.types import assert_exhaustive
from anki.utils import is_mac
from aqt import AnkiQt, gui_hooks
from aqt.browser.card_info import PreviousReviewerCardInfo, ReviewerCardInfo
from aqt.deckoptions import confirm_deck_then_display_options
from aqt.errors import show_exception
from aqt.operations.card import set_card_flag
from aqt.operations.note import remove_notes
from aqt.operations.scheduling import (
    answer_card,
    bury_cards,
    bury_notes,
    forget_cards,
    set_due_date_dialog,
    suspend_cards,
    suspend_note,
)
from aqt.operations.tag import add_tags_to_notes, remove_tags_from_notes
from aqt.page_reveal import page_reveal
from aqt.profiles import VideoDriver
from aqt.qt import *
from aqt.sound import av_player, play_clicked_audio, record_audio
from aqt.theme import theme_manager
from aqt.toolbar import BottomBar
from aqt.utils import (
    askUserDialog,
    downArrow,
    qtMenuShortcutWorkaround,
    show_warning,
    tooltip,
    tr,
)

logger = logging.getLogger(__name__)
UNDO_RESTORED_CARD_ANSWER_UNBLOCK_DELAY_MS = 100
# first wait before asking RWKV-Curve again for a card's intervals; doubles
# up to a second
RWKV_INTERVALS_FIRST_RETRY_MS = 50
RWKV_INTERVALS_MAX_RETRY_MS = 1000
# after this long the reviewer stops waiting for RWKV-Curve and says so
RWKV_INTERVALS_WAIT_TIMEOUT_SECS = 60.0


class RefreshNeeded(Enum):
    NOTE_TEXT = auto()
    QUEUES = auto()
    FLAG = auto()


class ReviewerBottomBar:
    def __init__(self, reviewer: Reviewer) -> None:
        self.reviewer = reviewer


def replay_audio(card: Card, question_side: bool) -> None:
    if question_side:
        av_player.play_tags(card.question_av_tags())
    else:
        tags = card.answer_av_tags()
        if card.replay_question_audio_on_answer_side():
            tags = card.question_av_tags() + tags
        av_player.play_tags(tags)


@dataclass
class V3CardInfo:
    """Stores the top of the card queue for the v3 scheduler.

    This includes current and potential next states of the displayed card,
    which may be mutated by a user's custom scheduling.
    """

    queued_cards: QueuedCards
    states: SchedulingStates
    context: SchedulingContext

    @staticmethod
    def from_queue(queued_cards: QueuedCards) -> V3CardInfo:
        top_card = queued_cards.cards[0]
        states = top_card.states
        states.current.custom_data = top_card.card.custom_data
        return V3CardInfo(
            queued_cards=queued_cards, states=states, context=top_card.context
        )

    @staticmethod
    def from_queue_without_states(queued_cards: QueuedCards) -> V3CardInfo:
        top_card = queued_cards.cards[0]
        return V3CardInfo(
            queued_cards=queued_cards,
            states=SchedulingStates(),
            context=top_card.context,
        )

    def top_card(self) -> QueuedCards.QueuedCard:
        return self.queued_cards.cards[0]

    def counts(self) -> tuple[int, list[int]]:
        "Returns (idx, counts)."
        counts = [
            self.queued_cards.new_count,
            self.queued_cards.learning_count,
            self.queued_cards.review_count,
        ]
        card = self.top_card()
        if card.queue == QueuedCards.NEW:
            idx = 0
        elif card.queue == QueuedCards.LEARNING:
            idx = 1
        else:
            idx = 2
        return idx, counts

    @staticmethod
    def rating_from_ease(ease: int) -> CardAnswer.Rating.V:
        if ease == 1:
            return CardAnswer.AGAIN
        elif ease == 2:
            return CardAnswer.HARD
        elif ease == 3:
            return CardAnswer.GOOD
        else:
            return CardAnswer.EASY


_RwkvQueueRefreshCounts = tuple[int, int, int] | None
_RwkvQueueRefreshFinisher = Callable[
    [bool | None, _RwkvQueueRefreshCounts],
    None,
]


@dataclass
class _RwkvQueueRefreshRequest:
    queued_at: float | None
    answered_card_id: CardId | None
    reason: str
    wait_for_backend: bool
    refresh_remaining_counts: bool
    count_card_id: CardId | None
    count_generation: int | None
    finishers: list[_RwkvQueueRefreshFinisher]

    def coalesce(self, newer: _RwkvQueueRefreshRequest) -> None:
        self.queued_at = newer.queued_at
        self.answered_card_id = newer.answered_card_id
        self.reason = newer.reason
        self.wait_for_backend = self.wait_for_backend or newer.wait_for_backend
        self.refresh_remaining_counts = (
            self.refresh_remaining_counts or newer.refresh_remaining_counts
        )
        self.count_card_id = newer.count_card_id
        self.count_generation = newer.count_generation
        self.finishers.extend(newer.finishers)


class AnswerAction(Enum):
    BURY_CARD = 0
    ANSWER_AGAIN = 1
    ANSWER_GOOD = 2
    ANSWER_HARD = 3
    SHOW_REMINDER = 4


class QuestionAction(Enum):
    SHOW_ANSWER = 0
    SHOW_REMINDER = 1


class Reviewer:
    _usage_question_started_at: float | None = None
    _usage_question_target_id: int | None = None
    _usage_show_answer_started_at: float | None = None
    _usage_show_answer_target_id: int | None = None
    _usage_answer_started_at: float | None = None
    _usage_answer_target_id: int | None = None

    def __init__(self, mw: AnkiQt) -> None:
        self.mw = mw
        self.web = mw.web
        self.card: Card | None = None
        self.previous_card: Card | None = None
        self._answeredIds: list[CardId] = []
        self._recordedAudio: str | None = None
        self._combining: bool = True
        self.typeCorrect: str | None = None  # web init happens before this is set
        self.state: Literal["question", "answer", "transition"] | None = None
        self._refresh_needed: RefreshNeeded | None = None
        self._v3: V3CardInfo | None = None
        self._desired_retention_override: float | None = None
        self._qa_update_id = 0
        self._question_update_id: int | None = None
        self._question_rendered = False
        self._answer_update_id: int | None = None
        self._answer_rendered = False
        self._review_actions_blocked = False
        self._review_actions_block_id = 0
        self._qa_transition_active = False
        self._review_answer_actions_blocked = False
        self._review_answer_actions_block_id = 0
        self._review_card_generation = 0
        self._rwkv_remaining_count_override: (
            tuple[int, tuple[int, int, int] | None] | None
        ) = None
        self._rwkv_undo_restored_card_active = False
        self._rwkv_intervals_retry_ms = 0
        self._rwkv_intervals_wait_started: float | None = None
        self._rwkv_intervals_retry_pending = False
        self._rwkv_intervals_prepare_in_flight = False
        self._state_mutation_key = str(random.randint(0, 2**64 - 1))
        self._scheduling_states_pending = False
        self.bottom = BottomBar(mw, mw.bottomWeb)
        self._card_info = ReviewerCardInfo(self.mw)
        self._previous_card_info = PreviousReviewerCardInfo(self.mw)
        self._states_mutated = True
        self._state_mutation_js = None
        self._reps: int | None = None
        self._answer_button_update_id: int | None = None
        self._show_question_timer: QTimer | None = None
        self._show_answer_timer: QTimer | None = None
        self.auto_advance_enabled = False
        gui_hooks.av_player_did_end_playing.append(self._on_av_player_did_end_playing)

    def show(self) -> None:
        if self.mw.col.sched_ver() == 1 or not self.mw.col.v3_scheduler():
            self.mw.moveToState("deckBrowser")
            show_warning(tr.scheduling_update_required().replace("V2", "v3"))
            return
        self.set_review_actions_blocked(False)
        self._set_review_answer_actions_blocked(False)
        # the first card's pages may be drawn after work in the background;
        # the toolbar waits for them (spec ui.toolbar-switch-one-frame)
        page_reveal().expect(self.web)
        page_reveal().expect(self.bottom.web)
        self.mw.setStateShortcuts(self._shortcutKeys())  # type: ignore
        self.web.set_bridge_command(self._linkHandler, self)
        self.bottom.web.set_bridge_command(self._linkHandler, ReviewerBottomBar(self))
        aqt.rwkv_scheduler.configure_reviewer_backend_from_environment()
        self._reps = None
        self._refresh_needed = RefreshNeeded.QUEUES
        self.refresh_if_needed()

    # this is only used by add-ons
    def lastCard(self) -> Card | None:
        if self._answeredIds:
            if not self.card or self._answeredIds[-1] != self.card.id:
                try:
                    return self.mw.col.get_card(self._answeredIds[-1])
                except TypeError:
                    # id was deleted
                    return None
        return None

    def cleanup(self) -> None:
        gui_hooks.reviewer_will_end()
        if (
            self._answeredIds
            and aqt.rwkv_scheduler.reviewer_queue_order_exit_refresh_needed(self)
        ):
            self._prepare_rwkv_queue_order_on_exit()
        self._cancel_qa_transition()
        self.card = None
        self.auto_advance_enabled = False
        self._question_update_id = None
        self._question_rendered = False
        self._answer_update_id = None
        self._answer_rendered = False
        self._usage_question_started_at = None
        self._usage_question_target_id = None
        self._usage_show_answer_started_at = None
        self._usage_show_answer_target_id = None
        self._usage_answer_started_at = None
        self._usage_answer_target_id = None
        self.set_review_actions_blocked(False)
        self._set_review_answer_actions_blocked(False)

    def refresh_if_needed(self) -> None:
        if self._refresh_needed is RefreshNeeded.QUEUES:
            if getattr(
                self, "_undo_refresh_pending", False
            ) or aqt.rwkv_scheduler.reviewer_has_undo_card_ids(self):
                self._undo_refresh_pending = False
                self.nextCard()
                self.mw.fade_in_webview()
                self._refresh_needed = None
            else:
                undo_restored_card = self._current_card_is_rwkv_undo_restored()
                current_card_was_deleted = bool(
                    self.card is not None
                    and undo_restored_card
                    and self._current_card_was_deleted()
                )

                if undo_restored_card and not current_card_was_deleted:
                    logger.debug(
                        "ignored study queue refresh while RWKV undo-restored card is active: card_id=%s",
                        self.card.id if self.card else None,
                    )
                    self._refresh_needed = None
                elif aqt.rwkv_scheduler.reviewer_queue_order_enabled(self):
                    if self.card is not None and not current_card_was_deleted:
                        current_card_was_deleted = self._current_card_was_deleted()
                    if current_card_was_deleted:
                        self._begin_deleted_card_transition()
                    self._refresh_needed = None
                    self._prepare_rwkv_queue_order_then_next_card(
                        fade_after=True,
                        show_next_card=True,
                    )
                else:
                    aqt.rwkv_scheduler.prepare_reviewer_queue_order(self)
                    self.nextCard()
                    self.mw.fade_in_webview()
                    self._refresh_needed = None
        elif self._refresh_needed is RefreshNeeded.NOTE_TEXT:
            self._redraw_current_card()
            self.mw.fade_in_webview()
            self._refresh_needed = None
        elif self._refresh_needed is RefreshNeeded.FLAG:
            self.card.load()
            self._update_flag_icon()
            # for when modified in browser
            self.mw.fade_in_webview()
            self._refresh_needed = None
        elif self._refresh_needed:
            assert_exhaustive(self._refresh_needed)

    def op_executed(
        self, changes: OpChanges, handler: object | None, focused: bool
    ) -> bool:
        if handler is not self:
            if changes.study_queues:
                self._refresh_needed = RefreshNeeded.QUEUES
            elif changes.note_text:
                self._refresh_needed = RefreshNeeded.NOTE_TEXT
            elif changes.card:
                self._refresh_needed = RefreshNeeded.FLAG

        should_refresh = focused or (
            self._refresh_needed is RefreshNeeded.QUEUES
            and (
                getattr(self, "_undo_refresh_pending", False)
                or aqt.rwkv_scheduler.reviewer_has_undo_card_ids(self)
                or self._current_card_is_rwkv_undo_restored()
            )
        )
        if should_refresh and self._refresh_needed:
            self.refresh_if_needed()

        return bool(self._refresh_needed)

    def _current_card_is_rwkv_undo_restored(self) -> bool:
        return bool(
            self.card is not None
            and getattr(
                self,
                "_rwkv_undo_restored_card_active",
                False,
            )
        )

    def _current_card_was_deleted(self) -> bool:
        assert self.card is not None
        try:
            self.card.load()
        except NotFoundError:
            aqt.rwkv_scheduler.defer_reviewer_backend_cache_restore(
                self,
                reason="reviewer card deleted",
            )
            logger.debug(
                "advancing past deleted reviewer card: card_id=%s",
                self.card.id,
            )
            return True
        return False

    def _begin_deleted_card_transition(self) -> None:
        assert self.card is not None
        self.state = "transition"
        self._clear_auto_advance_timers()
        self._begin_qa_transition()
        update_context = self._next_qa_update_context("transition")
        self.web.eval(f"_clearQAForTransition({json.dumps(update_context)});")

    def _redraw_current_card(self) -> None:
        self.card.load()
        if self.state == "answer":
            self._showAnswer()
        else:
            self._showQuestion()

    def _next_qa_update_context(self, kind: str) -> str:
        assert self.card is not None
        self._qa_update_id += 1
        return f"{kind}:{self._qa_update_id}:{self.card.id}"

    def _begin_qa_transition(self) -> None:
        if getattr(self, "_qa_transition_active", False):
            return
        self._qa_transition_active = True
        self._set_qa_interaction_enabled(False)
        self._set_bottom_transition_active(True)

    # The web view runs a script queued while a page loads on the page that
    # comes next, so leaving the Study screen early ran these on the overview
    # or congrats page, which has no such function (a ReferenceError in the
    # console): an optional call does nothing there.
    def _set_qa_interaction_enabled(self, enabled: bool) -> None:
        web = getattr(self, "web", None)
        if callable(eval_js := getattr(web, "eval", None)):
            eval_js(f"globalThis._setQAInteractionEnabled?.({json.dumps(enabled)});")

    def _set_bottom_transition_active(self, active: bool) -> None:
        bottom = getattr(self, "bottom", None)
        bottom_web = getattr(bottom, "web", None)
        if callable(eval_js := getattr(bottom_web, "eval", None)):
            eval_js(f"globalThis.setReviewerTransitionActive?.({json.dumps(active)});")

    def _repaint_web(self) -> None:
        self.web.update()
        if callable(repaint := getattr(self.web, "repaint", None)):
            repaint()

    def _finish_qa_transition(self) -> None:
        self._repaint_web()
        self._set_bottom_transition_active(False)
        self._qa_transition_active = False

    def _cancel_qa_transition(self) -> None:
        self._set_qa_interaction_enabled(True)
        self._set_bottom_transition_active(False)
        self._qa_transition_active = False

    def set_review_actions_blocked(self, blocked: bool) -> None:
        self._review_actions_block_id = getattr(self, "_review_actions_block_id", 0) + 1
        self._review_actions_blocked = blocked

    def begin_undo(self) -> None:
        self._undo_operation_pending = True
        self._clear_auto_advance_timers()
        self.set_review_actions_blocked(True)
        self._set_qa_interaction_enabled(False)
        self._set_bottom_transition_active(True)

    def finish_undo(self, changes: OpChanges | None) -> None:
        self._undo_operation_pending = False
        self._undo_refresh_pending = bool(
            changes and changes.study_queues and self.mw.state == "review"
        )
        self.set_review_actions_blocked(self._undo_refresh_pending)
        if self._undo_refresh_pending:
            self._begin_qa_transition()
        elif not getattr(self, "_qa_transition_active", False):
            self._set_qa_interaction_enabled(True)
            self._set_bottom_transition_active(False)

    def _review_actions_are_blocked(self) -> bool:
        return (
            getattr(self, "_undo_operation_pending", False)
            or getattr(self, "_undo_refresh_pending", False)
            or getattr(self, "_review_actions_blocked", False)
            or getattr(self, "_qa_transition_active", False)
        )

    def _set_review_answer_actions_blocked(self, blocked: bool) -> None:
        self._review_answer_actions_block_id = (
            getattr(self, "_review_answer_actions_block_id", 0) + 1
        )
        self._review_answer_actions_blocked = blocked

    def _answer_actions_are_blocked(self) -> bool:
        return self._review_actions_are_blocked() or getattr(
            self, "_review_answer_actions_blocked", False
        )

    def _block_answer_actions_after_undo_redraw(self) -> None:
        self._set_review_answer_actions_blocked(True)
        block_id = getattr(self, "_review_answer_actions_block_id", 0)

        def unblock_if_current() -> None:
            if getattr(self, "_review_answer_actions_block_id", 0) == block_id:
                self._set_review_answer_actions_blocked(False)

        self.mw.progress.single_shot(
            UNDO_RESTORED_CARD_ANSWER_UNBLOCK_DELAY_MS, unblock_if_current
        )

    # Fetching a card
    ##########################################################################

    def nextCard(self) -> None:
        start = time.monotonic()
        self._review_card_generation = getattr(self, "_review_card_generation", 0) + 1
        count_override = getattr(self, "_rwkv_remaining_count_override", None)
        if (
            count_override is not None
            and count_override[0] != self._review_card_generation
        ):
            self._rwkv_remaining_count_override = None
        self.previous_card = self.card
        self.card = None
        self._v3 = None
        self._scheduling_states_pending = False
        self._desired_retention_override = None
        self._question_update_id = None
        self._question_rendered = False
        self._answer_update_id = None
        self._answer_rendered = False
        self._rwkv_intervals_retry_ms = 0
        self._rwkv_intervals_wait_started = None
        self._rwkv_intervals_retry_pending = False
        self._rwkv_undo_restored_card_active = False
        restored_undo_card = self._get_rwkv_undo_restored_card()
        if not restored_undo_card:
            self._get_next_v3_card()

        self._previous_card_info.set_card(self.previous_card)
        self._card_info.set_card(self.card)

        if not self.card:
            self._cancel_qa_transition()
            self.set_review_actions_blocked(False)
            self._set_review_answer_actions_blocked(False)
            self.mw.moveToState("overview")
            return

        if self._reps is None:
            self._initWeb()

        self._showQuestion()
        self.set_review_actions_blocked(False)
        if restored_undo_card:
            self._block_answer_actions_after_undo_redraw()
        else:
            self._set_review_answer_actions_blocked(False)
        logger.debug(
            "reviewer nextCard displayed question: previous_card_id=%s card_id=%s elapsed_ms=%.1f",
            self.previous_card.id if self.previous_card else None,
            self.card.id if self.card else None,
            (time.monotonic() - start) * 1000,
        )

    def _get_next_v3_card(self) -> None:
        start = time.monotonic()
        assert isinstance(self.mw.col.sched, V3Scheduler)
        queue_hook_count = gui_hooks.reviewer_will_compute_desired_retention.count()
        queue_start = time.monotonic()
        if queue_hook_count > 0:
            output = self.mw.col.sched.get_queued_cards_without_states()
        else:
            output = self.mw.col.sched.get_queued_cards()
        queue_elapsed_ms = (time.monotonic() - queue_start) * 1000
        if not output.cards:
            logger.debug(
                "reviewer fetched no queued cards: desired_retention_hooks=%s elapsed_ms=%.1f",
                queue_hook_count,
                (time.monotonic() - start) * 1000,
            )
            return
        init_hook_count = gui_hooks.reviewer_will_compute_desired_retention.count()
        self._v3 = (
            V3CardInfo.from_queue_without_states(output)
            if init_hook_count > 0
            else V3CardInfo.from_queue(output)
        )
        self._scheduling_states_pending = init_hook_count > 0
        self.card = Card(self.mw.col, backend_card=self._v3.top_card().card)
        fill_hook_count = gui_hooks.reviewer_will_compute_desired_retention.count()
        desired_retention_elapsed_ms = 0.0
        scheduling_states_elapsed_ms = 0.0
        if fill_hook_count > 0:
            desired_retention_start = time.monotonic()
            self._desired_retention_override = (
                gui_hooks.reviewer_will_compute_desired_retention(None, self, self.card)
            )
            desired_retention_elapsed_ms = (
                time.monotonic() - desired_retention_start
            ) * 1000
            scheduling_states_start = time.monotonic()
            self._v3.states = self.mw.col.sched.get_scheduling_states(
                self.card.id,
                desired_retention_override=self._desired_retention_override,
            )
            scheduling_states_elapsed_ms = (
                time.monotonic() - scheduling_states_start
            ) * 1000
            self._v3.states.current.custom_data = self.card.custom_data
            self._scheduling_states_pending = False
        else:
            self._scheduling_states_pending = False
        logger.debug(
            "reviewer fetched queued card: card_id=%s desired_retention_hooks=(queue:%s init:%s fill:%s) "
            "queue_elapsed_ms=%.1f desired_retention_elapsed_ms=%.1f scheduling_states_elapsed_ms=%.1f "
            "elapsed_ms=%.1f",
            self.card.id,
            queue_hook_count,
            init_hook_count,
            fill_hook_count,
            queue_elapsed_ms,
            desired_retention_elapsed_ms,
            scheduling_states_elapsed_ms,
            (time.monotonic() - start) * 1000,
        )
        if self._v3.states.current.WhichOneof("kind") is None:
            logger.warning(
                "reviewer fetched queued card with empty scheduling states: "
                "card_id=%s card_type=%s queue=%s due=%s interval=%s reps=%s lapses=%s "
                "desired_retention_hooks=(queue:%s init:%s fill:%s) update_state_hooks=%s "
                "desired_retention_override=%s states=%r",
                self.card.id,
                self.card.type,
                self.card.queue,
                self.card.due,
                self.card.ivl,
                self.card.reps,
                self.card.lapses,
                queue_hook_count,
                init_hook_count,
                fill_hook_count,
                gui_hooks.reviewer_will_update_scheduling_states.count(),
                self._desired_retention_override,
                self._v3.states,
            )
        self.card.start_timer()

    def _get_rwkv_undo_restored_card(self) -> bool:
        while card_id := aqt.rwkv_scheduler.pop_reviewer_undo_card_id(self):
            try:
                sched = cast(V3Scheduler, self.mw.col.sched)
                sched.rebuild_queued_cards_preserving_current_card(CardId(card_id))
                self._get_next_v3_card()
            except Exception:
                logger.exception(
                    "failed to rebuild queue for RWKV undo-restored card: card_id=%s",
                    card_id,
                )
                self.card = None
                self._v3 = None
                continue

            if self.card is None or self.card.id != card_id:
                logger.warning(
                    "rebuilt queue did not restore expected RWKV undone card: "
                    "expected_card_id=%s actual_card_id=%s",
                    card_id,
                    self.card.id if self.card else None,
                )
                self.card = None
                self._v3 = None
                continue

            self._rwkv_undo_restored_card_active = True
            logger.debug(
                "reviewer restored RWKV undone card on rebuilt queue: "
                "card_id=%s counts=(new:%s learning:%s review:%s)",
                card_id,
                self._v3.queued_cards.new_count,
                self._v3.queued_cards.learning_count,
                self._v3.queued_cards.review_count,
            )
            return True

        return False

    def get_scheduling_states(self) -> SchedulingStates:
        return self._v3.states

    def get_scheduling_context(self) -> SchedulingContext:
        return self._v3.context

    def set_scheduling_states(self, request: SetSchedulingStatesRequest) -> None:
        if request.key != self._state_mutation_key:
            logger.warning(
                "ignored custom scheduling state mutation with stale key for card %s",
                self.card.id if self.card else None,
            )
            return

        if request.states.current.WhichOneof("kind") is None:
            logger.warning(
                "custom scheduling state mutation provided empty states for card %s: %r",
                self.card.id if self.card else None,
                request.states,
            )
        if request.states.current != self._v3.states.current:
            logger.warning(
                "custom scheduling state mutation changed current state for card %s: %r -> %r",
                self.card.id if self.card else None,
                self._v3.states.current,
                request.states.current,
            )
        self._v3.states = request.states

    def _scheduling_states_are_populated(self) -> bool:
        return (
            self._v3 is not None
            and self._v3.states.current.WhichOneof("kind") is not None
        )

    def _populate_scheduling_states(self, reason: str) -> bool:
        if self.card is None or self._v3 is None:
            return False

        start = time.monotonic()
        try:
            sched = cast(V3Scheduler, self.mw.col.sched)
            states = sched.get_scheduling_states(
                self.card.id,
                desired_retention_override=self._desired_retention_override,
            )
        except Exception:
            logger.exception(
                "failed to populate scheduling states for card %s before %s",
                self.card.id,
                reason,
            )
            return False

        states.current.custom_data = self.card.custom_data
        self._v3.states = states
        self._scheduling_states_pending = False
        logger.warning(
            "populated empty reviewer scheduling states for card %s before %s elapsed_ms=%.1f",
            self.card.id,
            reason,
            (time.monotonic() - start) * 1000,
        )
        return True

    def _ensure_scheduling_states_ready(self, reason: str) -> bool:
        if self._scheduling_states_are_populated():
            return True
        if self._scheduling_states_pending:
            return False
        return self._populate_scheduling_states(reason)

    def _run_state_mutation_hook(self) -> None:
        def on_eval(result: Any) -> None:
            if result is None:
                # eval failed, usually a syntax error
                self._states_mutated = True

        if js := self._state_mutation_js:
            self._states_mutated = False
            self.web.evalWithCallback(
                RUN_STATE_MUTATION.format(key=self._state_mutation_key, js=js),
                on_eval,
            )

    # Audio
    ##########################################################################

    def replayAudio(self) -> None:
        aqt.usage_stats.record_event("review.replay_audio")
        if self.state == "question":
            replay_audio(self.card, True)
        elif self.state == "answer":
            replay_audio(self.card, False)
        gui_hooks.audio_will_replay(self.web, self.card, self.state == "question")

    def _on_av_player_did_end_playing(self, *args) -> None:
        def task() -> None:
            if av_player.queue_is_empty():
                if (
                    self._show_question_timer
                    and self._show_question_timer.remainingTime() <= 0
                ):
                    self._on_show_question_timeout()
                elif (
                    self._show_answer_timer
                    and self._show_answer_timer.remainingTime() <= 0
                ):
                    self._on_show_answer_timeout()

        # Allow time for audio queue to update
        self.mw.taskman.run_on_main(lambda: self.mw.progress.single_shot(100, task))

    # Initializing the webview
    ##########################################################################

    def revHtml(self) -> str:
        extra = self.mw.col.conf.get("reviewExtra", "")
        fade = ""
        if self.mw.pm.video_driver() == VideoDriver.Software:
            fade = "<script>qFade=0;</script>"
        return f"""
<div id="_mark" hidden>&#x2605;</div>
<div id="_flag" hidden>&#x2691;</div>
{fade}
<div id="qa" dir="auto"></div>
{extra}
"""

    def _initWeb(self) -> None:
        self._reps = 0
        # The page and the bottom bar appear together with the first card,
        # its buttons included (spec review.first-card-one-frame): the page
        # is shown when its first card is in (qaHeld), not when its DOM is
        # done.
        self.web.stdHtml(
            self.revHtml(),
            css=["css/reviewer.css"],
            js=[
                "js/reviewer.js",
            ],
            context=self,
            held=True,
        )
        page_reveal().wait_for_signal(self.web)
        # block default drag & drop behavior while allowing drop events to be received by JS handlers
        self.web.allow_drops = True
        self.web.eval("_blockDefaultDragDropBehavior();")
        # show answer / ease buttons
        self.bottom.web.stdHtml(
            self._bottomHTML(),
            css=["css/toolbar-bottom.css", "css/reviewer-bottom.css"],
            js=["js/vendor/jquery.min.js", "js/reviewer-bottom.js"],
            context=ReviewerBottomBar(self),
            held=True,
        )

    # Showing the question
    ##########################################################################

    def _mungeQA(self, buf: str) -> str:
        return self.typeAnsFilter(self.mw.prepare_card_text_for_display(buf))

    def _showQuestion(self) -> None:
        start = time.monotonic()
        self._usage_question_started_at = start
        self._begin_qa_transition()
        self._reps += 1
        self.state = "question"
        self.typedAnswer: str | None = None
        self._question_rendered = False
        self._answer_update_id = None
        self._answer_rendered = False
        c = self.card
        # grab the question and play audio
        q = c.question()
        # play audio?
        if c.autoplay():
            self.web.setPlaybackRequiresGesture(False)
            sounds = c.question_av_tags()
        else:
            self.web.setPlaybackRequiresGesture(True)
            sounds = []
        gui_hooks.reviewer_will_play_question_sounds(c, sounds)
        gui_hooks.av_player_will_play_tags(sounds, self.state, self)
        av_player.play_tags(sounds)
        # render & update bottom
        q = self._mungeQA(q)
        q = gui_hooks.card_will_show(q, c, "reviewQuestion")
        self._run_state_mutation_hook()

        bodyclass = theme_manager.body_classes_for_card_ord(c.ord)
        a = self.mw.col.media.escape_media_filenames(c.answer())
        update_context = self._next_qa_update_context("question")
        self._question_update_id = self._qa_update_id
        self._usage_question_target_id = self._question_update_id
        if self._usage_answer_started_at is not None:
            self._usage_answer_target_id = self._question_update_id

        self.web.eval(
            f"_showQuestion({json.dumps(q)}, {json.dumps(a)}, "
            f"{json.dumps(bodyclass)}, {json.dumps(update_context)});"
        )
        logger.debug(
            "reviewer handed question to webview: card_id=%s update_context=%s elapsed_ms=%.1f",
            c.id,
            update_context,
            (time.monotonic() - start) * 1000,
        )
        self._update_flag_icon()
        self._update_mark_icon()

    def _current_question_is_rendered(self, update_id: int | None = None) -> bool:
        if self.state != "question" or self.card is None:
            return False
        if not getattr(self, "_question_rendered", False):
            return False
        if update_id is not None and update_id != getattr(
            self, "_question_update_id", None
        ):
            return False
        return True

    def _on_question_rendered(self, update_id: int, card_id: CardId) -> None:
        if self.state != "question" or self.card is None or self.card.id != card_id:
            return
        if self._question_update_id != update_id:
            self._question_rendered = False
            logger.debug(
                "ignored stale question render: current_update_id=%s rendered_update_id=%s card_id=%s",
                self._question_update_id,
                update_id,
                self.card.id,
            )
            return

        self._question_rendered = True
        self._finish_qa_transition()
        self._record_question_shown_timing(update_id)
        # a first card already got it before it was shown (_on_qa_held)
        if getattr(self, "_answer_button_update_id", None) != update_id:
            self._showAnswerButton()
        self.mw.web.setFocus()
        gui_hooks.reviewer_did_show_question(self.card)
        self._auto_advance_to_answer_if_enabled()
        self._run_after_question_shown_callbacks()

    def _record_question_shown_timing(self, update_id: int) -> None:
        if (
            self._usage_question_started_at is not None
            and self._usage_question_target_id == update_id
        ):
            started = self._usage_question_started_at
            self._usage_question_started_at = None
            self._usage_question_target_id = None
            aqt.usage_stats.record_elapsed("review.question", started)
        if (
            self._usage_answer_started_at is not None
            and self._usage_answer_target_id == update_id
        ):
            started = self._usage_answer_started_at
            self._usage_answer_started_at = None
            self._usage_answer_target_id = None
            aqt.usage_stats.record_elapsed("review.answer", started)
        study_started = getattr(self.mw, "_usage_study_started_at", None)
        if study_started is not None:
            self.mw._usage_study_started_at = None
            aqt.usage_stats.record_elapsed("study.start_to_card", study_started)

    def _auto_advance_timer(
        self, conf_key: str, timeout: Callable[[], None]
    ) -> QTimer | None:
        self._clear_auto_advance_timers()
        if not self.auto_advance_enabled:
            return None
        conf = self.mw.col.decks.config_dict_for_deck_id(self.card.current_deck_id())
        if not (seconds := conf[conf_key]):
            return None
        return self.mw.progress.timer(
            int(seconds * 1000),
            timeout,
            repeat=False,
            parent=self.mw,
        )

    def _auto_advance_timeout_config(self) -> dict | None:
        if self.card is None:
            return None
        conf = self.mw.col.decks.config_dict_for_deck_id(self.card.current_deck_id())
        if conf["waitForAudio"] and av_player.current_player:
            return None
        if (
            not self.auto_advance_enabled
            or not self.mw.app.focusWidget()
            or self.mw.app.focusWidget().window() != self.mw
        ):
            self.auto_advance_enabled = False
            return None
        return conf

    def _auto_advance_to_answer_if_enabled(self) -> None:
        self._show_answer_timer = self._auto_advance_timer(
            "secondsToShowQuestion", self._on_show_answer_timeout
        )

    def _on_show_answer_timeout(self) -> None:
        conf = self._auto_advance_timeout_config()
        if conf is None:
            return
        try:
            question_action = list(QuestionAction)[conf["questionAction"]]
        except IndexError:
            question_action = QuestionAction.SHOW_ANSWER

        if question_action == QuestionAction.SHOW_ANSWER:
            self._showAnswer()
        else:
            tooltip(tr.studying_question_time_elapsed())

    def autoplay(self, card: Card) -> bool:
        print("use card.autoplay() instead of reviewer.autoplay(card)")
        return card.autoplay()

    def _update_flag_icon(self) -> None:
        self.web.eval(f"_drawFlag({self.card.user_flag()});")

    def _update_mark_icon(self) -> None:
        self.web.eval(f"_drawMark({json.dumps(self.card.note().has_tag(MARKED_TAG))});")

    _drawMark = _update_mark_icon
    _drawFlag = _update_flag_icon

    # Showing the answer
    ##########################################################################

    def _showAnswer(self) -> None:
        if self.mw.state != "review":
            # showing resetRequired screen; ignore space
            return
        if self._review_actions_are_blocked():
            return
        if self.card is None or self._v3 is None:
            return
        if self.state == "question" and not self._current_question_is_rendered():
            logger.debug(
                "ignored show answer before current question rendered: card_id=%s update_id=%s",
                self.card.id,
                self._question_update_id,
            )
            return
        started = time.monotonic()
        self._usage_show_answer_started_at = started
        self._begin_qa_transition()
        aqt.usage_stats.record_event("review.show_answer")
        self.state = "answer"
        c = self.card
        a = c.answer()
        # play audio?
        sounds = c.answer_av_tags() if c.autoplay() else []
        gui_hooks.reviewer_will_play_answer_sounds(c, sounds)
        gui_hooks.av_player_will_play_tags(sounds, self.state, self)
        av_player.play_tags(sounds)
        a = self._mungeQA(a)
        a = gui_hooks.card_will_show(a, c, "reviewAnswer")
        self._answer_rendered = False
        update_context = self._next_qa_update_context("answer")
        self._answer_update_id = self._qa_update_id
        self._usage_show_answer_target_id = self._answer_update_id
        self.web.eval(
            f"_showAnswer({json.dumps(a)}, null, {json.dumps(update_context)});"
        )

    def _on_answer_rendered(self, update_id: int, card_id: CardId) -> None:
        if (
            self.state != "answer"
            or self.card is None
            or self.card.id != card_id
            or self._answer_update_id != update_id
        ):
            return
        self._answer_rendered = True
        self._finish_qa_transition()
        if (
            self._usage_show_answer_started_at is not None
            and self._usage_show_answer_target_id == update_id
        ):
            started = self._usage_show_answer_started_at
            self._usage_show_answer_started_at = None
            self._usage_show_answer_target_id = None
            aqt.usage_stats.record_elapsed("review.show_answer", started)
        self._showEaseButtons()
        self.mw.web.setFocus()
        gui_hooks.reviewer_did_show_answer(self.card)
        self._auto_advance_to_question_if_enabled()

    def _auto_advance_to_question_if_enabled(self) -> None:
        self._show_question_timer = self._auto_advance_timer(
            "secondsToShowAnswer", self._on_show_question_timeout
        )

    def _on_show_question_timeout(self) -> None:
        conf = self._auto_advance_timeout_config()
        if conf is None:
            return
        try:
            answer_action = list(AnswerAction)[conf["answerAction"]]
        except IndexError:
            answer_action = AnswerAction.BURY_CARD
        if answer_action == AnswerAction.ANSWER_AGAIN:
            self._answerCard(1)
        elif answer_action == AnswerAction.ANSWER_HARD:
            self._answerCard(2)
        elif answer_action == AnswerAction.ANSWER_GOOD:
            self._answerCard(3)
        elif answer_action == AnswerAction.SHOW_REMINDER:
            tooltip(tr.studying_answer_time_elapsed())
        else:
            self.bury_current_card()

    # Answering a card
    ############################################################

    def _update_undo_actions(self) -> None:
        if callable(fn := getattr(self.mw, "update_undo_actions", None)):
            fn()

    def _answerCard(self, ease: Literal[1, 2, 3, 4]) -> None:
        "Reschedule card and show next."
        start = time.monotonic()
        if self.mw.state != "review":
            # showing resetRequired screen; ignore key
            return
        if self._answer_actions_are_blocked():
            return
        if self.state != "answer" or not self._answer_rendered:
            return
        # no answer before RWKV-Curve's intervals (spec sched.rwkv-curve-buttons-wait)
        if aqt.rwkv_scheduler.answer_intervals_pending(self, self.card):
            return
        proceed, ease = gui_hooks.reviewer_will_answer_card(
            (True, ease), self, self.card
        )
        if not proceed:
            return

        answered_card = self.card
        sched = cast(V3Scheduler, self.mw.col.sched)
        if not self._ensure_scheduling_states_ready("answering"):
            logger.warning(
                "ignored answer while scheduling states are not ready for card %s",
                self.card.id if self.card else None,
            )
            return
        grade_event = {
            1: "review.grade_again",
            2: "review.grade_hard",
            3: "review.grade_good",
            4: "review.grade_easy",
        }[ease]
        aqt.usage_stats.record_event(grade_event)
        self._usage_answer_started_at = start
        build_start = time.monotonic()
        answer = sched.build_answer(
            card=self.card,
            states=self._v3.states,
            rating=self._v3.rating_from_ease(ease),
            desired_retention_override=self._desired_retention_override,
        )
        aqt.rwkv_scheduler.set_answer_rwkv_metadata(answer, self, self.card, ease)
        logger.debug(
            "reviewer built answer: card_id=%s ease=%s build_elapsed_ms=%.1f elapsed_ms=%.1f",
            self.card.id,
            ease,
            (time.monotonic() - build_start) * 1000,
            (time.monotonic() - start) * 1000,
        )

        def after_answer(changes: OpChanges) -> None:
            after_answer_start = time.monotonic()
            answered_card_id = self.card.id if self.card else None
            self._update_undo_actions()
            if gui_hooks.reviewer_did_answer_card.count() > 0:
                self.card.load()
            # v3 scheduler doesn't report this
            suspended = self.card is not None and self.card.queue < 0
            self._rwkv_undo_restored_card_active = False
            self._after_answering(ease)
            logger.debug(
                "reviewer answer operation finished: card_id=%s ease=%s operation_elapsed_ms=%.1f "
                "after_answer_elapsed_ms=%.1f",
                answered_card_id,
                ease,
                (time.monotonic() - start) * 1000,
                (time.monotonic() - after_answer_start) * 1000,
            )
            if sched.state_is_leech(answer.new_state):
                self.onLeech(suspended)

        self.state = "transition"
        self._begin_qa_transition()
        answer_card(
            parent=self.mw,
            answer=answer,
            after_answer=lambda: aqt.rwkv_scheduler.record_reviewer_answer(
                self,
                answered_card,
                ease,
            ),
        ).success(after_answer).run_in_background(initiator=self)

    def _refresh_intervening_reviews_if_needed(self) -> None:
        if aqt.rwkv_scheduler.reviewer_queue_order_needs_intervening_review_refresh(
            self
        ):
            aqt.rwkv_scheduler.update_reviewer_queue_intervening_reviews(
                self, self.card
            )

    def _after_answering(self, ease: Literal[1, 2, 3, 4]) -> None:
        gui_hooks.reviewer_did_answer_card(self, self.card, ease)
        self._answeredIds.append(self.card.id)
        if self.check_timebox():
            return

        rwkv_queue_order_enabled = aqt.rwkv_scheduler.reviewer_queue_order_enabled(self)
        rwkv_queue_order_refresh_due = (
            rwkv_queue_order_enabled
            and aqt.rwkv_scheduler.reviewer_queue_order_refresh_due(self)
        )
        rwkv_last_queued_card = (
            rwkv_queue_order_enabled and self._answered_card_was_last_queued_card()
        )
        rwkv_last_queued_review = (
            rwkv_queue_order_enabled
            and not rwkv_last_queued_card
            and self._answered_card_was_last_queued_review()
        )
        if (
            rwkv_queue_order_refresh_due
            or rwkv_last_queued_card
            or rwkv_last_queued_review
        ):
            queued_at = time.monotonic()
            answered_card_id = self.card.id
            refresh_before_next_card = (
                rwkv_queue_order_refresh_due
                and aqt.rwkv_scheduler.reviewer_queue_order_refresh_before_next_card(
                    self
                )
            )
            if (
                rwkv_last_queued_card
                or rwkv_last_queued_review
                or refresh_before_next_card
            ):
                self._prepare_rwkv_queue_order_then_next_card(
                    queued_at,
                    answered_card_id=answered_card_id,
                    show_next_card=True,
                )
            else:
                self._refresh_intervening_reviews_if_needed()
                self._rwkv_remaining_count_override = (
                    getattr(self, "_review_card_generation", 0) + 1,
                    None,
                )
                self._run_after_next_question_shown(
                    lambda: self._prepare_rwkv_queue_order_then_next_card(
                        queued_at,
                        answered_card_id=answered_card_id,
                        refresh_remaining_counts=True,
                    )
                )
                self.nextCard()
        elif rwkv_queue_order_enabled:
            self._refresh_intervening_reviews_if_needed()
            aqt.rwkv_scheduler.refresh_answered_card_queue_score(self, self.card)
            self.nextCard()
        else:
            aqt.rwkv_scheduler.prepare_reviewer_queue_order(self)
            self.nextCard()

    def _answered_card_was_last_queued_card(self) -> bool:
        v3 = getattr(self, "_v3", None)
        if v3 is None:
            return False

        queued_cards = v3.queued_cards
        queued_count = (
            queued_cards.new_count
            + queued_cards.learning_count
            + queued_cards.review_count
        )
        return queued_count <= 1

    def _answered_card_was_last_queued_review(self) -> bool:
        v3 = getattr(self, "_v3", None)
        if v3 is None or v3.queued_cards.review_count != 1:
            return False

        return v3.top_card().queue == QueuedCards.REVIEW

    def _prepare_rwkv_queue_order_then_next_card(
        self,
        queued_at: float | None = None,
        *,
        answered_card_id: CardId | None = None,
        fade_after: bool = False,
        show_next_card: bool = False,
        refresh_remaining_counts: bool = False,
    ) -> None:
        if not show_next_card:
            self._prepare_rwkv_queue_order_async(
                queued_at,
                answered_card_id=answered_card_id,
                refresh_remaining_counts=refresh_remaining_counts,
            )
            return

        if answered_card_id is None:
            answered_card_id = self.card.id if self.card else None
        initial_state = self.state
        initial_generation = getattr(self, "_review_card_generation", 0)

        def show_next(_installed: bool | None) -> None:
            if self._rwkv_queue_refresh_target_is_current(
                answered_card_id,
                initial_state,
                initial_generation,
            ):
                self.nextCard()
                if fade_after:
                    self.mw.fade_in_webview()
            elif (
                getattr(self, "_review_card_generation", 0) == initial_generation
                and self.state == "transition"
                and self.card is not None
                and self.card.id == answered_card_id
            ):
                self.nextCard()

        self._prepare_rwkv_queue_order_async(
            queued_at,
            answered_card_id=answered_card_id,
            on_finished=show_next,
            wait_for_backend=True,
        )

    def _prepare_rwkv_queue_order_async(
        self,
        queued_at: float | None = None,
        *,
        answered_card_id: CardId | None = None,
        reason: str = "review queue",
        on_finished: Callable[[bool | None], None] | None = None,
        wait_for_backend: bool = False,
        refresh_remaining_counts: bool = False,
    ) -> None:
        if answered_card_id is None:
            answered_card_id = self.card.id if self.card else None
        count_card_id = self.card.id if self.card is not None else None
        count_generation = (
            getattr(self, "_review_card_generation", 0)
            if count_card_id is not None
            else None
        )
        requested_at = time.monotonic()

        def finish_request(
            installed: bool | None,
            counts: _RwkvQueueRefreshCounts,
        ) -> None:
            logger.debug(
                "reviewer RWKV queue order async request finished: reason=%s "
                "answered_card_id=%s installed=%s elapsed_ms=%.1f",
                reason,
                answered_card_id,
                installed,
                (time.monotonic() - requested_at) * 1000,
            )
            if (
                refresh_remaining_counts
                and count_card_id is not None
                and count_generation is not None
            ):
                self._finish_rwkv_remaining_count_refresh(
                    card_id=count_card_id,
                    generation=count_generation,
                    counts=counts if installed else None,
                )
            if on_finished is not None:
                on_finished(installed)

        request = _RwkvQueueRefreshRequest(
            queued_at=queued_at,
            answered_card_id=answered_card_id,
            reason=reason,
            wait_for_backend=wait_for_backend,
            refresh_remaining_counts=refresh_remaining_counts,
            count_card_id=count_card_id,
            count_generation=count_generation,
            finishers=[finish_request],
        )
        if getattr(self, "_rwkv_queue_refresh_in_flight", False):
            pending = getattr(self, "_rwkv_queue_refresh_pending", None)
            if isinstance(pending, _RwkvQueueRefreshRequest):
                pending.coalesce(request)
            else:
                self._rwkv_queue_refresh_pending = request
            logger.debug(
                "reviewer RWKV queue order async refresh coalesced: reason=%s "
                "answered_card_id=%s",
                reason,
                answered_card_id,
            )
            return

        self._rwkv_queue_refresh_in_flight = True
        self._start_rwkv_queue_order_async(request)

    def _start_rwkv_queue_order_async(
        self,
        request: _RwkvQueueRefreshRequest,
    ) -> None:
        answered_card_id = request.answered_card_id
        reason = request.reason
        remaining_count_card_id = (
            request.count_card_id if request.refresh_remaining_counts else None
        )
        start = time.monotonic()
        finished = False
        stale_retry_available = request.wait_for_backend
        logger.debug(
            "reviewer RWKV queue order async refresh starting: reason=%s "
            "answered_card_id=%s waiters=%s main_delay_ms=%.1f",
            reason,
            answered_card_id,
            len(request.finishers),
            (
                (start - request.queued_at) * 1000
                if request.queued_at is not None
                else 0.0
            ),
        )

        def finish(
            *,
            installed: bool | None = None,
            counts: _RwkvQueueRefreshCounts = None,
        ) -> None:
            nonlocal finished
            if finished:
                return
            finished = True
            logger.debug(
                "reviewer RWKV queue order async refresh finished: reason=%s "
                "answered_card_id=%s installed=%s waiters=%s elapsed_ms=%.1f",
                reason,
                answered_card_id,
                installed,
                len(request.finishers),
                (time.monotonic() - start) * 1000,
            )

            self._update_undo_actions()

            for finisher in request.finishers:
                try:
                    finisher(installed, counts)
                except Exception:
                    logger.exception("RWKV queue refresh completion callback failed")

            pending = getattr(self, "_rwkv_queue_refresh_pending", None)
            if hasattr(self, "_rwkv_queue_refresh_pending"):
                del self._rwkv_queue_refresh_pending
            if isinstance(pending, _RwkvQueueRefreshRequest):
                self._start_rwkv_queue_order_async(pending)
            else:
                self._rwkv_queue_refresh_in_flight = False

        def build_work() -> aqt.rwkv_scheduler.RwkvReviewQueueOrderAsyncWork | None:
            build_start = time.monotonic()
            work = (
                aqt.rwkv_scheduler.prepare_reviewer_queue_order_async_work(self)
                if reason == "review queue"
                else aqt.rwkv_scheduler.prepare_reviewer_queue_order_async_work(
                    self,
                    reason=reason,
                )
            )
            logger.debug(
                "reviewer RWKV queue order async work prepared: "
                "reason=%s answered_card_id=%s work=%s elapsed_ms=%.1f",
                reason,
                answered_card_id,
                work is not None,
                (time.monotonic() - build_start) * 1000,
            )
            return work

        def build_done(
            future: Future[aqt.rwkv_scheduler.RwkvReviewQueueOrderAsyncWork | None],
        ) -> None:
            try:
                work = future.result()
            except Exception:
                logger.exception("RWKV review queue async work preparation failed")
                finish(installed=False)
                return
            if work is None:
                finish(installed=False)
                return

            def score() -> aqt.rwkv_scheduler.RwkvReviewQueueOrderAsyncResult:
                if request.wait_for_backend:
                    return aqt.rwkv_scheduler.score_reviewer_queue_order_async_work(
                        work,
                        wait_for_backend=True,
                    )
                return aqt.rwkv_scheduler.score_reviewer_queue_order_async_work(work)

            def score_done(
                score_future: Future[
                    aqt.rwkv_scheduler.RwkvReviewQueueOrderAsyncResult
                ],
            ) -> None:
                try:
                    result = score_future.result()
                except Exception:
                    logger.exception("RWKV review queue async scoring failed")
                    finish(installed=False)
                    return

                def install() -> tuple[bool, tuple[int, int, int] | None]:
                    installed = (
                        aqt.rwkv_scheduler.install_reviewer_queue_order_async_result(
                            self,
                            result,
                        )
                    )
                    if not installed or remaining_count_card_id is None:
                        return installed, None

                    try:
                        queued = cast(
                            V3Scheduler,
                            self.mw.col.sched,
                        ).rebuild_queued_cards_preserving_current_card(
                            remaining_count_card_id
                        )
                        counts = (
                            queued.new_count,
                            queued.learning_count,
                            queued.review_count,
                        )
                    except Exception:
                        logger.exception("RWKV reviewer remaining-count refresh failed")
                        counts = None
                    return installed, counts

                def install_done(
                    install_future: Future[tuple[bool, tuple[int, int, int] | None]],
                ) -> None:
                    nonlocal stale_retry_available
                    try:
                        installed, counts = install_future.result()
                    except Exception:
                        logger.exception("RWKV review queue async install failed")
                        finish(installed=False)
                        return
                    if not installed and stale_retry_available:
                        stale_retry_available = False
                        logger.debug(
                            "retrying required RWKV queue refresh after stale install: "
                            "reason=%s answered_card_id=%s",
                            reason,
                            answered_card_id,
                        )
                        start_build()
                        return
                    finish(
                        installed=installed,
                        counts=counts,
                    )

                self.mw.taskman.run_in_background(
                    install,
                    install_done,
                    uses_collection=True,
                )

            self.mw.taskman.run_in_background(
                score,
                score_done,
                uses_collection=False,
            )

        def start_build() -> None:
            self.mw.taskman.run_in_background(
                build_work,
                build_done,
                uses_collection=True,
            )

        start_build()

    def _finish_rwkv_remaining_count_refresh(
        self,
        *,
        card_id: CardId,
        generation: int,
        counts: tuple[int, int, int] | None,
    ) -> None:
        if generation != getattr(self, "_review_card_generation", 0):
            return
        if self.card is None or self.card.id != card_id:
            return

        self._rwkv_remaining_count_override = (
            (generation, counts) if counts is not None else None
        )
        if self.state != "question":
            return

        if counts is None:
            v3 = getattr(self, "_v3", None)
            if v3 is None:
                return
            queued = v3.queued_cards
            counts = (
                queued.new_count,
                queued.learning_count,
                queued.review_count,
            )
        self.bottom.web.eval(
            f"setRemainingCounts({counts[0]}, {counts[1]}, {counts[2]});"
        )

    def _run_after_next_question_shown(self, callback: Callable[[], None]) -> None:
        callbacks = getattr(self, "_rwkv_after_question_shown_callbacks", None)
        if not isinstance(callbacks, list):
            callbacks = []
            self._rwkv_after_question_shown_callbacks = callbacks
        callbacks.append(callback)

    def _run_after_question_shown_callbacks(self) -> None:
        callbacks = getattr(self, "_rwkv_after_question_shown_callbacks", None)
        if not isinstance(callbacks, list) or not callbacks:
            return

        self._rwkv_after_question_shown_callbacks = []
        for callback in callbacks:
            callback()

    def _rwkv_queue_refresh_target_is_current(
        self,
        card_id: CardId | None,
        state: Literal["question", "answer", "transition"] | None,
        generation: int | None = None,
    ) -> bool:
        if generation is not None and generation != getattr(
            self, "_review_card_generation", 0
        ):
            return False
        if self.state != state:
            return False
        if card_id is None:
            return self.card is None
        return self.card is not None and self.card.id == card_id

    def _prepare_rwkv_queue_order_on_exit(self) -> None:
        start = time.monotonic()
        answered_count = len(self._answeredIds)
        logger.debug(
            "reviewer RWKV queue order exit refresh starting: answered_count=%s",
            answered_count,
        )
        self._prepare_rwkv_queue_order_async(
            answered_card_id=self._answeredIds[-1],
            reason="review queue exit refresh",
        )
        logger.debug(
            "reviewer RWKV queue order exit refresh queued: "
            "answered_count=%s elapsed_ms=%.1f",
            answered_count,
            (time.monotonic() - start) * 1000,
        )

    # Handlers
    ############################################################

    def korean_shortcuts(
        self,
    ) -> Sequence[tuple[str, Callable] | tuple[Qt.Key, Callable]]:
        return [
            ("ㄷ", self.mw.onEditCurrent),
            ("ㅡ", self.showContextMenu),
            ("ㄱ", self.replayAudio),
            ("Ctrl+Alt+ㅜ", self.forget_current_card),
            # does not work
            # ("Ctrl+Alt+ㄷ", self.on_create_copy),
            # does not work
            # ("Ctrl+Shift+ㅇ", self.on_set_due),
            ("ㅍ", self.onReplayRecorded),
            ("Shift+ㅍ", self.onRecordVoice),
            ("ㅐ", self.onOptions),
            ("ㅑ", self.on_card_info),
            ("Ctrl+Alt+ㅑ", self.on_previous_card_info),
            ("ㅕ", self.mw.undo),
        ]

    def _shortcutKeys(
        self,
    ) -> Sequence[tuple[str, Callable] | tuple[Qt.Key, Callable]]:
        def generate_default_answer_keys() -> Generator[
            tuple[str, partial], None, None
        ]:
            for ease in aqt.mw.pm.default_answer_keys:
                key = aqt.mw.pm.get_answer_key(ease)
                if not key:
                    continue
                target = self._ease_for_answer_key(ease)
                if target is None:
                    continue
                answer_card_according_to_pressed_key = partial(self._answerCard, target)
                yield (key, answer_card_according_to_pressed_key)

        return [
            ("e", self.mw.onEditCurrent),
            (" ", self.onEnterKey),
            (Qt.Key.Key_Return, self.onEnterKey),
            (Qt.Key.Key_Enter, self.onEnterKey),
            ("m", self.showContextMenu),
            ("r", self.replayAudio),
            (Qt.Key.Key_F5, self.replayAudio),
            *(
                (f"Ctrl+{flag.index}", self.set_flag_func(flag.index))
                for flag in self.mw.flags.all()
            ),
            ("*", self.toggle_mark_on_current_note),
            ("=", self.bury_current_note),
            ("-", self.bury_current_card),
            ("!", self.suspend_current_note),
            ("@", self.suspend_current_card),
            ("Ctrl+Alt+N", self.forget_current_card),
            ("Ctrl+Alt+E", self.on_create_copy),
            ("Ctrl+Backspace" if is_mac else "Ctrl+Delete", self.delete_current_note),
            ("Ctrl+Shift+D", self.on_set_due),
            ("v", self.onReplayRecorded),
            ("Shift+v", self.onRecordVoice),
            ("o", self.onOptions),
            ("i", self.on_card_info),
            ("Ctrl+Alt+i", self.on_previous_card_info),
            *generate_default_answer_keys(),
            ("u", self.mw.undo),
            ("5", self.on_pause_audio),
            ("6", self.on_seek_backward),
            ("7", self.on_seek_forward),
            ("Shift+A", self.toggle_auto_advance),
            *self.korean_shortcuts(),
        ]

    def on_pause_audio(self) -> None:
        av_player.toggle_pause()
        gui_hooks.audio_did_pause_or_unpause(self.web)

    seek_secs = 5

    def on_seek_backward(self) -> None:
        av_player.seek_relative(-self.seek_secs)
        gui_hooks.audio_did_seek_relative(self.web, -self.seek_secs)

    def on_seek_forward(self) -> None:
        av_player.seek_relative(self.seek_secs)
        gui_hooks.audio_did_seek_relative(self.web, self.seek_secs)

    def onEnterKey(self) -> None:
        if self._review_actions_are_blocked():
            return
        if self.state == "question":
            self._getTypedAnswer()
        elif self.state == "answer" and aqt.mw.pm.spacebar_rates_card():
            self.bottom.web.evalWithCallback(
                "selectedAnswerButton()", self._onAnswerButton
            )

    def _onAnswerButton(self, val: str) -> None:
        # button selected?
        if val and val in "1234":
            val2: Literal[1, 2, 3, 4] = int(val)  # type: ignore
            self._answerCard(val2)
        else:
            self._answerCard(self._defaultEase())

    def _qa_bridge_context(
        self, url: str, command: str
    ) -> tuple[Literal["question", "answer"], int, CardId] | None:
        try:
            kind, update_id, card_id = url.removeprefix(f"{command}:").split(":")
            if kind not in ("question", "answer"):
                return None
            return cast(
                tuple[Literal["question", "answer"], int, CardId],
                (kind, int(update_id), CardId(int(card_id))),
            )
        except ValueError:
            return None

    def _qa_context_is_current(
        self,
        kind: Literal["question", "answer"],
        update_id: int,
        card_id: CardId,
    ) -> bool:
        if self.state != kind or self.card is None or self.card.id != card_id:
            return False
        current_update_id = (
            self._question_update_id if kind == "question" else self._answer_update_id
        )
        return current_update_id == update_id

    def _on_qa_paint_pending(
        self,
        kind: Literal["question", "answer"],
        update_id: int,
        card_id: CardId,
    ) -> None:
        if not self._qa_context_is_current(kind, update_id, card_id):
            return
        logger.warning(
            "reviewer paint is pending: card_id=%s side=%s update_id=%s",
            card_id,
            kind,
            update_id,
        )
        self._repaint_web()

    def _on_qa_held(
        self,
        kind: Literal["question", "answer"],
        update_id: int,
        card_id: CardId,
    ) -> None:
        """The first card of a new reviewer page is in, and the page waits,
        hidden, to be shown. The bottom bar gets its Show Answer button now,
        so that it appears in the same frame as the card; then both are shown
        (spec review.first-card-one-frame)."""
        if kind == "question" and self._qa_context_is_current(kind, update_id, card_id):
            self._showAnswerButton()
            self._answer_button_update_id = update_id
        page_reveal().mark_ready(self.web)

    def _on_qa_paint_retry(
        self,
        kind: Literal["question", "answer"],
        update_id: int,
        card_id: CardId,
    ) -> None:
        if not self._qa_context_is_current(kind, update_id, card_id):
            return
        logger.debug(
            "retrying reviewer paint: card_id=%s side=%s update_id=%s",
            card_id,
            kind,
            update_id,
        )
        self._repaint_web()

    def _linkHandler(self, url: str) -> None:
        if url == "ans":
            self._getTypedAnswer()
        elif url.startswith("ease"):
            val: Literal[1, 2, 3, 4] = int(url[4:])  # type: ignore
            self._answerCard(val)
        elif url == "edit":
            aqt.usage_stats.record_event("review.edit")
            self.mw.onEditCurrent()
        elif url == "more":
            self.showContextMenu()
        elif url.startswith("play:"):
            play_clicked_audio(url, self.card)
        elif url.startswith("updateToolbar"):
            self.mw.toolbarWeb.update_background_image()
        elif url == "repaintNeeded":
            # Ensure stale frames showing previous or corrupt content are not displayed (#3668)
            self.web.update()
        elif url == "statesMutated":
            self._states_mutated = True
        elif url == "rwkvCurveRetry":
            self._retry_rwkv_curve_intervals()
        elif url.startswith("qaPaintPending:"):
            if context := self._qa_bridge_context(url, "qaPaintPending"):
                self._on_qa_paint_pending(*context)
        elif url.startswith("qaPaintRetry:"):
            if context := self._qa_bridge_context(url, "qaPaintRetry"):
                self._on_qa_paint_retry(*context)
        elif url.startswith("qaHeld:"):
            if context := self._qa_bridge_context(url, "qaHeld"):
                self._on_qa_held(*context)
        elif url.startswith("qaPresented:"):
            if context := self._qa_bridge_context(url, "qaPresented"):
                kind, update_id, card_id = context
                if kind == "question":
                    self._on_question_rendered(update_id, card_id)
                else:
                    self._on_answer_rendered(update_id, card_id)
        else:
            print("unrecognized anki link:", url)

    # Type in the answer
    ##########################################################################

    typeAnsPat = r"\[\[type:(.+?)\]\]"

    def typeAnsFilter(self, buf: str) -> str:
        if self.state == "question":
            return self.typeAnsQuestionFilter(buf)
        else:
            return self.typeAnsAnswerFilter(buf)

    def typeAnsQuestionFilter(self, buf: str) -> str:
        self._combining = True
        self.typeCorrect = None
        clozeIdx = None
        m = re.search(self.typeAnsPat, buf)
        if not m:
            return buf
        fld = m.group(1)
        # if it's a cloze, extract data
        if fld.startswith("cloze:"):
            # get field and cloze position
            clozeIdx = self.card.ord + 1
            fld = fld.split(":")[1]
        if fld.startswith("nc:"):
            self._combining = False
            fld = fld.split(":")[1]
        # loop through fields for a match
        for f in self.card.note_type()["flds"]:
            if f["name"] == fld:
                self.typeCorrect = self.card.note()[f["name"]]
                if clozeIdx:
                    # narrow to cloze
                    self.typeCorrect = self._contentForCloze(self.typeCorrect, clozeIdx)
                self.typeFont = f["font"]
                self.typeSize = f["size"]
                break
        if not self.typeCorrect:
            if self.typeCorrect is None:
                if clozeIdx:
                    warn = tr.studying_please_run_toolsempty_cards()
                else:
                    warn = tr.studying_type_answer_unknown_field(val=fld)
                return re.sub(self.typeAnsPat, warn, buf)
            else:
                # empty field, remove type answer pattern
                return re.sub(self.typeAnsPat, "", buf)
        return re.sub(
            self.typeAnsPat,
            f"""
<center>
<input type=text id=typeans onkeypress="_typeAnsPress();"
   style="font-family: '{self.typeFont}'; font-size: {self.typeSize}px;">
</center>
""",
            buf,
        )

    def typeAnsAnswerFilter(self, buf: str) -> str:
        if not self.typeCorrect:
            return re.sub(self.typeAnsPat, "", buf)
        m = re.search(self.typeAnsPat, buf)
        type_pattern = m.group(1) if m else ""
        orig = buf
        origSize = len(buf)
        buf = buf.replace("<hr id=answer>", "")
        hadHR = len(buf) != origSize
        initial_expected = self.typeCorrect
        initial_provided = self.typedAnswer
        expected, provided = gui_hooks.reviewer_will_compare_answer(
            (initial_expected, initial_provided), type_pattern
        )

        output = self.mw.col.compare_answer(expected, provided, self._combining)
        output = gui_hooks.reviewer_will_render_compared_answer(
            output,
            initial_expected,
            initial_provided,
            type_pattern,
        )

        # and update the type answer area
        def repl(match: Match) -> str:
            # can't pass a string in directly, and can't use re.escape as it
            # escapes too much
            s = """
<div style="font-family: '{}'; font-size: {}px">{}</div>""".format(
                self.typeFont,
                self.typeSize,
                output,
            )
            if hadHR:
                # a hack to ensure the q/a separator falls before the answer
                # comparison when user is using {{FrontSide}}
                s = f"<hr id=answer>{s}"
            return s

        if hadHR and not re.search(self.typeAnsPat, buf):
            return orig

        return re.sub(self.typeAnsPat, repl, buf)

    def _contentForCloze(self, txt: str, idx: int) -> str | None:
        return self.mw.col.extract_cloze_for_typing(txt, idx) or None

    def _getTypedAnswer(self) -> None:
        if self._review_actions_are_blocked():
            return
        if not self._current_question_is_rendered():
            return
        if getattr(self, "typeCorrect", None):
            aqt.usage_stats.record_event("review.type_answer")
        card_id = self.card.id if self.card else None
        question_update_id = self._question_update_id
        self.web.evalWithCallback(
            "getTypedAnswer();",
            lambda val: self._onTypedAnswer(val, card_id, question_update_id),
        )

    def _onTypedAnswer(
        self,
        val: str | None,
        card_id: CardId | None = None,
        question_update_id: int | None = None,
    ) -> None:
        if self.state != "question" or self.card is None:
            return
        card_id = self.card.id if card_id is None else card_id
        if self.card.id != card_id:
            return
        if question_update_id is not None and not self._current_question_is_rendered(
            question_update_id
        ):
            return
        self.typedAnswer = val or ""
        self._showAnswer()

    # Bottom bar
    ##########################################################################

    def _bottomHTML(self) -> str:
        return """
<center id=outer>
<table id=innertable width=100%% cellspacing=0 cellpadding=0>
<tr>
<td align=start valign=top class=stat>
<button title="%(editkey)s" onclick="pycmd('edit');">%(edit)s<span id=timebox-summary class=stattxt></span></button></td>
<td align=center valign=top id=middle>
</td>
<td align=end valign=top class=stat>
<button title="%(morekey)s" onclick="pycmd('more');">
%(more)s %(downArrow)s
<span id=time class=stattxt></span>
</button>
</td>
</tr>
</table>
<div id=timebox-progress%(timebox_hidden)s><div></div></div>
</center>
<script>
time = %(time)d;
timerStopped = false;
timeboxElapsed = 0;
timeboxLimit = %(timebox_limit)d;
timeboxReps = 0;
</script>
""" % dict(
            edit=tr.studying_edit(),
            editkey=tr.actions_shortcut_key(val="E"),
            more=tr.studying_more(),
            morekey=tr.actions_shortcut_key(val="M"),
            downArrow=downArrow(),
            time=self.card.time_taken() // 1000,
            timebox_limit=self.mw.col.conf["timeLim"],
            timebox_hidden=" hidden" if not self.mw.col.conf["timeLim"] else "",
        )

    def _showAnswerButton(self) -> None:
        middle = """
<button title="{}" id="ansbut" onclick='pycmd("ans");'>{}<span class=stattxt>{}</span></button>""".format(
            tr.actions_shortcut_key(val=tr.studying_space()),
            tr.studying_show_answer(),
            self._remaining(),
        )
        # wrap it in a table so it has the same top margin as the ease buttons
        middle = (
            "<table cellpadding=0><tr><td class=stat2 align=center>%s</td></tr></table>"
            % middle
        )
        maxTime = self.card.time_limit() / 1000 if self.card.should_show_timer() else 0
        self.bottom.web.eval("showQuestion(%s,%d);" % (json.dumps(middle), maxTime))
        self.bottom.web.eval(
            "setTimeboxProgress(%d, %d, %d);"
            % (
                self._timebox_elapsed_secs(),
                self.mw.col.conf["timeLim"],
                self._timebox_reps(),
            )
        )

    def _timebox_elapsed_secs(self) -> int:
        if not self.mw.col.conf["timeLim"]:
            return 0
        start = getattr(self.mw.col, "_startTime", None)
        if start is None:
            return 0
        return max(0, int(time.time() - start))

    def _timebox_reps(self) -> int:
        if not self.mw.col.conf["timeLim"]:
            return 0
        reps = self.mw.col.sched.reps
        start_reps = getattr(self.mw.col, "_startReps", reps)
        return max(0, reps - start_reps)

    def _showEaseButtons(self) -> None:
        if not self._states_mutated or not self._ensure_scheduling_states_ready(
            "answer button rendering"
        ):
            self.mw.progress.single_shot(50, self._showEaseButtons)
            return
        middle = self._answerButtons()
        # showAnswer() leaves the on-screen timer running: the presets' "Stop
        # on-screen timer on answer" is not used (spec review.timer-keeps-running)
        if aqt.rwkv_scheduler.answer_intervals_pending(self, self.card):
            self._wait_for_rwkv_curve_intervals()
            return
        self._rwkv_intervals_retry_ms = 0
        self._rwkv_intervals_wait_started = None
        self.bottom.web.eval(f"showAnswer({json.dumps(middle)});")

    def _rwkv_curve_answer_notice(self, text: str, *, try_again: bool) -> None:
        """Draw a message in place of the answer buttons. RWKV-Curve's
        intervals are not there, and FSRS intervals never stand in (spec
        sched.rwkv-curve-buttons-wait)."""
        logger.debug("RWKV-Curve answer notice: %r try_again=%s", text, try_again)
        body = html.escape(text)
        if try_again:
            body += """<br><button onclick='pycmd("rwkvCurveRetry");'>%s</button>""" % (
                html.escape(tr.qt_misc_rwkv_curve_intervals_try_again())
            )
        notice = (
            "<table cellpadding=0><tr><td class=stat2 align=center>%s</td></tr></table>"
            % body
        )
        self.bottom.web.eval(f"showAnswer({json.dumps(notice)});")

    def _wait_for_rwkv_curve_intervals(self) -> None:
        """RWKV-Curve has not given this card's intervals yet: show a notice
        instead of the buttons, restore RWKV-Curve's state in the background
        and ask again, backing off to once a second. After
        RWKV_INTERVALS_WAIT_TIMEOUT_SECS the reviewer stops and says so.
        FSRS intervals never stand in (spec sched.rwkv-curve-buttons-wait)."""
        assert self.card is not None
        if not aqt.rwkv_scheduler.rwkv_model_available():
            # it would wait forever: say why instead (spec
            # sched.rwkv-no-model-error)
            self._rwkv_curve_answer_notice(
                tr.qt_misc_rwkv_model_not_found(), try_again=False
            )
            return
        if aqt.rwkv_scheduler.answer_intervals_unavailable(self, self.card):
            # RWKV-Curve answered and gave no interval for a button: asking
            # again gives the same answer, so do not wait at all
            self._rwkv_curve_answer_notice(
                tr.qt_misc_rwkv_curve_no_interval(), try_again=False
            )
            return
        now = time.monotonic()
        started = getattr(self, "_rwkv_intervals_wait_started", None)
        if started is None:
            started = now
            self._rwkv_intervals_wait_started = started
        delay = getattr(self, "_rwkv_intervals_retry_ms", 0)
        logger.debug(
            "RWKV-Curve buttons wait: card=%s waited=%.1fs delay=%sms "
            "retry_pending=%s prepare_in_flight=%s progress_levels=%s",
            self.card.id,
            now - started,
            delay,
            getattr(self, "_rwkv_intervals_retry_pending", False),
            getattr(self, "_rwkv_intervals_prepare_in_flight", False),
            getattr(self.mw.progress, "_levels", None),
        )
        if delay == 0:
            self._rwkv_curve_answer_notice(
                tr.qt_misc_rwkv_curve_intervals_pending(), try_again=False
            )
        if now - started >= RWKV_INTERVALS_WAIT_TIMEOUT_SECS:
            # stop instead of waiting for ever, and say what happened
            self._rwkv_curve_answer_notice(
                tr.qt_misc_rwkv_curve_intervals_timed_out(
                    seconds=int(RWKV_INTERVALS_WAIT_TIMEOUT_SECS)
                ),
                try_again=True,
            )
            return
        # asking again is not enough: restore the state too, because no other
        # review-time path restores it while the buttons wait
        self._prepare_rwkv_curve_state_async()
        delay = min(
            max(delay * 2, RWKV_INTERVALS_FIRST_RETRY_MS),
            RWKV_INTERVALS_MAX_RETRY_MS,
        )
        self._rwkv_intervals_retry_ms = delay
        if getattr(self, "_rwkv_intervals_retry_pending", False):
            return
        card_id = self.card.id
        update_id = self._answer_update_id

        def retry() -> None:
            self._rwkv_intervals_retry_pending = False
            current = self._rwkv_curve_wait_is_current(card_id, update_id)
            logger.debug(
                "RWKV-Curve buttons retry: card=%s current=%s state=%s "
                "shown_card=%s update_id=%s/%s",
                card_id,
                current,
                self.state,
                self.card.id if self.card else None,
                update_id,
                self._answer_update_id,
            )
            if current:
                self._showEaseButtons()

        self._rwkv_intervals_retry_pending = True
        self.mw.progress.single_shot(delay, retry)

    def _rwkv_curve_wait_is_current(self, card_id: int, update_id: int | None) -> bool:
        """True while the reviewer still shows the answer of the same showing
        of the same card: leaving the card cancels the wait."""
        return (
            self.state == "answer"
            and self.card is not None
            and self.card.id == card_id
            and self._answer_update_id == update_id
        )

    def _prepare_rwkv_curve_state_async(self) -> None:
        """Restore RWKV-Curve's resident state off the main thread while the
        answer buttons wait. One preparation runs at a time; leaving the card
        cancels its retry (spec sched.rwkv-curve-buttons-wait)."""
        assert self.card is not None
        if getattr(self, "_rwkv_intervals_prepare_in_flight", False):
            return
        card_id = self.card.id
        update_id = self._answer_update_id

        def prepare() -> bool:
            return aqt.rwkv_scheduler.prepare_reviewer_backend_for_answer_buttons(self)

        def prepared(future: Future[bool]) -> None:
            self._rwkv_intervals_prepare_in_flight = False
            try:
                ready = future.result()
            except Exception:
                logger.exception("RWKV-Curve state preparation failed")
                return
            logger.debug(
                "RWKV-Curve state preparation for card=%s: ready=%s", card_id, ready
            )
            # Only a ready state asks again at once. A preparation that did
            # not make the state ready leaves the next ask to the backed-off
            # retry: asking at once started the next preparation at once, and
            # a preparation that fails fast made that a busy loop on the main
            # thread (39,142 log lines in three minutes).
            if ready and self._rwkv_curve_wait_is_current(card_id, update_id):
                self._showEaseButtons()

        self._rwkv_intervals_prepare_in_flight = True
        self.mw.taskman.run_in_background(prepare, prepared, uses_collection=True)

    def rwkv_curve_state_ready(self) -> None:
        """RWKV-Curve's state was rebuilt in the background (spec
        sched.rwkv-history-change-keeps-state): answer buttons that wait for it, or
        that gave up waiting, ask again at once."""
        logger.debug(
            "RWKV-Curve state ready: reviewer state=%s card=%s",
            self.state,
            self.card.id if self.card else None,
        )
        if self.state != "answer" or self.card is None:
            return
        if not aqt.rwkv_scheduler.answer_intervals_pending(self, self.card):
            return
        self._rwkv_intervals_wait_started = None
        self._rwkv_intervals_retry_ms = 0
        self._showEaseButtons()

    def _retry_rwkv_curve_intervals(self) -> None:
        """The "Try again" button of the notice: wait for RWKV-Curve again
        without leaving the card (spec sched.rwkv-curve-buttons-wait)."""
        if self.state != "answer" or self.card is None:
            return
        self._rwkv_intervals_wait_started = None
        self._rwkv_intervals_retry_ms = 0
        self._showEaseButtons()

    def _remaining(self) -> str:
        if not self.mw.col.conf["dueCounts"]:
            return ""

        idx, counts_ = self._v3.counts()
        counts = cast(list[int | str], counts_)
        if self._v3.queued_cards.rwkv_scores_pending:
            # RWKV-Instant has not scored the deck yet (spec
            # sched.rwkv-instant-waits)
            counts[2] = "…"
        count_override = getattr(self, "_rwkv_remaining_count_override", None)
        if count_override is not None and count_override[0] == getattr(
            self, "_review_card_generation", 0
        ):
            if count_override[1] is None:
                counts[2] = "…"
            else:
                counts[:] = count_override[1]
        counts[idx] = f"<u>{counts[idx]}</u>"

        return f"""
<span class=new-count>{counts[0]}</span> +
<span class=learn-count>{counts[1]}</span> +
<span class=review-count>{counts[2]}</span>
"""

    def _defaultEase(self) -> Literal[2, 3]:
        return 3

    def _two_button_mode(self) -> bool:
        """Only Again and Good are offered (spec review.answer-buttons)."""
        return self.mw.col.get_config_bool(Config.Bool.TWO_BUTTON_MODE)

    def _ease_for_answer_key(self, ease: int) -> Literal[1, 2, 3, 4] | None:
        """Which ease an answer key (1-4) triggers; None when the key does nothing."""
        if self._two_button_mode():
            # only the keys of the two buttons on screen: 1 (Again) and 3 (Good)
            return cast(Literal[1, 3], ease) if ease in (1, 3) else None
        return cast(Literal[1, 2, 3, 4], ease)

    def _answerButtonList(self) -> tuple[tuple[int, str], ...]:
        button_count = self.mw.col.sched.answerButtons(self.card)
        if self._two_button_mode() and button_count == 4:
            buttons_tuple: tuple[tuple[int, str], ...] = (
                (1, tr.studying_again()),
                (3, tr.studying_good()),
            )
        elif button_count == 2:
            buttons_tuple = (
                (1, tr.studying_again()),
                (2, tr.studying_good()),
            )
        elif button_count == 3:
            buttons_tuple = (
                (1, tr.studying_again()),
                (2, tr.studying_good()),
                (3, tr.studying_easy()),
            )
        else:
            buttons_tuple = (
                (1, tr.studying_again()),
                (2, tr.studying_hard()),
                (3, tr.studying_good()),
                (4, tr.studying_easy()),
            )
        buttons_tuple = gui_hooks.reviewer_will_init_answer_buttons(
            buttons_tuple, self, self.card
        )
        return buttons_tuple

    def _answerButtons(self) -> str:
        default = self._defaultEase()

        assert isinstance(self.mw.col.sched, V3Scheduler)
        current_before_hooks = self._v3.states.current.SerializeToString()
        current_before_hooks_debug = repr(self._v3.states.current)
        self._v3.states = aqt.rwkv_scheduler.update_reviewer_scheduling_states(
            self._v3.states, self, self.card
        )
        self._v3.states = gui_hooks.reviewer_will_update_scheduling_states(
            self._v3.states, self, self.card
        )
        if self._v3.states.current.SerializeToString() != current_before_hooks:
            logger.warning(
                "reviewer_will_update_scheduling_states changed current state for card %s: %s -> %r",
                self.card.id,
                current_before_hooks_debug,
                self._v3.states.current,
            )
        labels = self.mw.col.sched.describe_next_states(self._v3.states)
        colored = self.mw.col.get_config_bool(Config.Bool.SHOW_COLORED_BUTTONS)
        # RWKV-Instant has no intervals (spec sched.rwkv-instant-no-intervals)
        intervals_hidden = aqt.rwkv_scheduler.answer_intervals_hidden(self, self.card)

        def but(i: int, label: str) -> str:
            extra = 'id="defease" ' if i == default else ""
            if colored:
                # upstream PR 4371: red border for Again, green for the rest
                button_class = "answerIncorrect" if i == 1 else "answerCorrect"
                extra += f'class="answerButton {button_class}" '
            due = "" if intervals_hidden else self._buttonTime(i, v3_labels=labels)
            shortcut_key = aqt.mw.pm.get_answer_key(i)
            key = tr.actions_shortcut_key(val=shortcut_key) if shortcut_key else ""
            return """
<td align=center><button %s title="%s" data-ease="%s" onclick='pycmd("ease%d");'>\
%s%s</button></td>""" % (
                extra,
                key,
                i,
                i,
                label,
                due,
            )

        buf = "<center><table cellpadding=0 cellspacing=0><tr>"
        for ease, label in self._answerButtonList():
            buf += but(ease, label)
        buf += "</tr></table>"
        return buf

    def _buttonTime(self, i: int, v3_labels: Sequence[str]) -> str:
        if self.mw.col.conf["estTimes"]:
            txt = v3_labels[i - 1]
            txt = re.sub(
                r" (\([+-]\d+d\))$",
                r' <span class="fuzz-delta">\1</span>',
                txt,
            )
            return f"""<span class="nobold">{txt}</span>"""
        else:
            return ""

    # Leeches
    ##########################################################################

    def onLeech(self, suspended: bool = False) -> None:
        # for now
        s = tr.studying_card_was_a_leech()
        if suspended:
            s += f" {tr.studying_it_has_been_suspended()}"
        tooltip(s)

    # Timebox
    ##########################################################################

    def check_timebox(self) -> bool:
        "True if answering should be aborted."
        elapsed = self.mw.col.timeboxReached()
        if elapsed:
            assert not isinstance(elapsed, bool)
            cards_val = elapsed[1]
            minutes_val = int(round(elapsed[0] / 60))
            message = with_collapsed_whitespace(
                tr.studying_card_studied_in_minute(
                    cards=cards_val, minutes=str(minutes_val)
                )
            )
            fin = tr.studying_finish()
            diag = askUserDialog(message, [tr.studying_continue(), fin])
            diag.setIcon(QMessageBox.Icon.Information)
            if diag.run() == fin:
                self.mw.moveToState("deckBrowser")
                return True
            self.mw.col.startTimebox()
            self.bottom.web.eval(
                "setTimeboxProgress(0, %d, 0);" % self.mw.col.conf["timeLim"]
            )
        return False

    # Context menu
    ##########################################################################

    # note the shortcuts listed here also need to be defined above
    def _contextMenu(self) -> list[Any]:
        currentFlag = self.card and self.card.user_flag()
        opts = [
            [
                tr.studying_flag_card(),
                [
                    [
                        flag.label,
                        f"Ctrl+{flag.index}",
                        self.set_flag_func(flag.index),
                        dict(checked=currentFlag == flag.index),
                    ]
                    for flag in self.mw.flags.all()
                ],
            ],
            [tr.studying_bury_card(), "-", self.bury_current_card],
            [
                tr.actions_with_ellipsis(action=tr.actions_forget_card()),
                "Ctrl+Alt+N",
                self.forget_current_card,
            ],
            [
                tr.actions_with_ellipsis(action=tr.actions_set_due_date()),
                "Ctrl+Shift+D",
                self.on_set_due,
            ],
            [tr.actions_suspend_card(), "@", self.suspend_current_card],
            [tr.actions_options(), "O", self.onOptions],
            [tr.actions_card_info(), "I", self.on_card_info],
            [tr.actions_previous_card_info(), "Ctrl+Alt+I", self.on_previous_card_info],
            None,
            [tr.studying_mark_note(), "*", self.toggle_mark_on_current_note],
            [tr.studying_bury_note(), "=", self.bury_current_note],
            [tr.studying_suspend_note(), "!", self.suspend_current_note],
            [
                tr.actions_with_ellipsis(action=tr.actions_create_copy()),
                "Ctrl+Alt+E",
                self.on_create_copy,
            ],
            [
                tr.studying_delete_note(),
                "Ctrl+Backspace" if is_mac else "Ctrl+Delete",
                self.delete_current_note,
            ],
            None,
            [tr.actions_replay_audio(), "R", self.replayAudio],
            [tr.studying_pause_audio(), "5", self.on_pause_audio],
            [tr.studying_audio_5s(), "6", self.on_seek_backward],
            [tr.studying_audio_and5s(), "7", self.on_seek_forward],
            [tr.studying_record_own_voice(), "Shift+V", self.onRecordVoice],
            [tr.studying_replay_own_voice(), "V", self.onReplayRecorded],
            [
                tr.actions_auto_advance(),
                "Shift+A",
                self.toggle_auto_advance,
                dict(checked=self.auto_advance_enabled),
            ],
        ]
        return self._menu_for_ui_split(opts)

    def _menu_for_ui_split(self, opts: list[Any]) -> list[Any]:
        """Keep the More menu items the split gives the current mode (spec
        ui.reviewer-simple-view, ui.split-configurable); their shortcuts keep
        working, since the reviewer binds them separately."""
        item_ids = {
            self.bury_current_card: "reviewer.bury_card",
            self.forget_current_card: "reviewer.reset_card",
            self.on_set_due: "reviewer.set_due_date",
            self.suspend_current_card: "reviewer.suspend_card",
            self.onOptions: "reviewer.options",
            self.on_card_info: "reviewer.card_info",
            self.on_previous_card_info: "reviewer.previous_card_info",
            self.toggle_mark_on_current_note: "reviewer.tag_note",
            self.bury_current_note: "reviewer.bury_note",
            self.suspend_current_note: "reviewer.suspend_note",
            self.on_create_copy: "reviewer.create_copy",
            self.delete_current_note: "reviewer.delete_note",
            self.replayAudio: "reviewer.replay_audio",
            self.on_pause_audio: "reviewer.pause_audio",
            self.on_seek_backward: "reviewer.audio_back",
            self.on_seek_forward: "reviewer.audio_forward",
            self.onRecordVoice: "reviewer.record_voice",
            self.onReplayRecorded: "reviewer.replay_voice",
            self.toggle_auto_advance: "reviewer.auto_advance",
        }
        shows = aqt.ui_split.visibility(self.mw)

        def kept(row: Any) -> bool:
            if row is None:
                return True
            # the only submenu is Flag Card; a row this code does not know
            # (an add-on's) is not ours to hide
            item_id = "reviewer.flag" if len(row) == 2 else item_ids.get(row[2])
            return item_id is None or shows(item_id)

        rows = [row for row in opts if kept(row)]
        # no separator at either end or twice in a row
        tidy: list[Any] = []
        for row in rows:
            if row is None and (not tidy or tidy[-1] is None):
                continue
            tidy.append(row)
        while tidy and tidy[-1] is None:
            tidy.pop()
        return tidy

    def showContextMenu(self) -> None:
        aqt.usage_stats.record_event("review.more")
        opts = self._contextMenu()
        m = QMenu(self.mw)
        self._addMenuItems(m, opts)

        gui_hooks.reviewer_will_show_context_menu(self, m)
        qtMenuShortcutWorkaround(m)
        m.popup(QCursor.pos())

    def _addMenuItems(self, m: QMenu, rows: Sequence) -> None:
        for row in rows:
            if not row:
                m.addSeparator()
                continue
            if len(row) == 2:
                subm = m.addMenu(row[0])
                self._addMenuItems(subm, row[1])
                qtMenuShortcutWorkaround(subm)
                continue
            if len(row) == 4:
                label, scut, func, opts = row
            else:
                label, scut, func = row
                opts = {}
            a = m.addAction(label)
            if scut:
                a.setShortcut(QKeySequence(scut))
            if opts.get("checked"):
                a.setCheckable(True)
                a.setChecked(True)
            qconnect(a.triggered, func)

    def onOptions(self) -> None:
        confirm_deck_then_display_options(self.card)

    def on_previous_card_info(self) -> None:
        aqt.usage_stats.record_event("review.previous_card_info")
        self._previous_card_info.show()

    def on_card_info(self) -> None:
        aqt.usage_stats.record_event("review.card_info")
        self._card_info.show()

    def set_flag_on_current_card(self, desired_flag: int) -> None:
        aqt.usage_stats.record_event("review.flag")
        # need to toggle off?
        flag = 0 if self.card.user_flag() == desired_flag else desired_flag

        set_card_flag(parent=self.mw, card_ids=[self.card.id], flag=flag).success(
            lambda _: None
        ).run_in_background()

    def set_flag_func(self, desired_flag: int) -> Callable:
        return lambda: self.set_flag_on_current_card(desired_flag)

    def toggle_mark_on_current_note(self) -> None:
        aqt.usage_stats.record_event("review.mark")

        def redraw_mark(out: OpChangesWithCount) -> None:
            # the tag change can finish after the card has left the screen
            # (a busy collection), and then there is no mark to redraw
            if self.card is None:
                return
            self.card.load()
            self._update_mark_icon()

        note = self.card.note()
        if note.has_tag(MARKED_TAG):
            remove_tags_from_notes(
                parent=self.mw, note_ids=[note.id], space_separated_tags=MARKED_TAG
            ).success(redraw_mark).run_in_background(initiator=self)
        else:
            add_tags_to_notes(
                parent=self.mw,
                note_ids=[note.id],
                space_separated_tags=MARKED_TAG,
            ).success(redraw_mark).run_in_background(initiator=self)

    def on_set_due(self) -> None:
        if self.mw.state != "review" or not self.card:
            return

        if op := set_due_date_dialog(
            parent=self.mw,
            card_ids=[self.card.id],
            config_key=Config.String.SET_DUE_REVIEWER,
        ):
            aqt.usage_stats.record_event("review.set_due")
            op.run_in_background()

    def suspend_current_note(self) -> None:
        aqt.usage_stats.record_event("review.suspend_note")
        gui_hooks.reviewer_will_suspend_note(self.card.nid)
        suspend_note(
            parent=self.mw,
            note_ids=[self.card.nid],
        ).success(lambda _: tooltip(tr.studying_note_suspended())).run_in_background()

    def suspend_current_card(self) -> None:
        aqt.usage_stats.record_event("review.suspend_card")
        gui_hooks.reviewer_will_suspend_card(self.card.id)
        suspend_cards(
            parent=self.mw,
            card_ids=[self.card.id],
        ).success(lambda _: tooltip(tr.studying_card_suspended())).run_in_background()

    def bury_current_note(self) -> None:
        aqt.usage_stats.record_event("review.bury_note")
        gui_hooks.reviewer_will_bury_note(self.card.nid)
        bury_notes(
            parent=self.mw,
            note_ids=[self.card.nid],
        ).success(self._on_bury_current_succeeded).run_in_background()

    def bury_current_card(self) -> None:
        aqt.usage_stats.record_event("review.bury_card")
        gui_hooks.reviewer_will_bury_card(self.card.id)
        bury_cards(
            parent=self.mw,
            card_ids=[self.card.id],
        ).success(self._on_bury_current_succeeded).run_in_background()

    def _on_bury_current_succeeded(self, result: OpChangesWithCount) -> None:
        # The operation hook runs after this callback. Allow its queue refresh to
        # advance past a card restored by RWKV-aware undo.
        self._rwkv_undo_restored_card_active = False
        tooltip(tr.studying_cards_buried(count=result.count))

    def forget_current_card(self) -> None:
        if op := forget_cards(
            parent=self.mw,
            card_ids=[self.card.id],
            context=ScheduleCardsAsNew.Context.REVIEWER,
        ):
            aqt.usage_stats.record_event("review.forget")
            op.run_in_background()

    def on_create_copy(self) -> None:
        if self.card:
            aqt.usage_stats.record_event("review.create_copy")
            self.mw._open_new_or_legacy_dialog("AddCards").set_note(
                self.card.note(), self.card.current_deck_id()
            )

    def delete_current_note(self) -> None:
        # need to check state because the shortcut is global to the main
        # window
        if self.mw.state != "review" or not self.card:
            return

        # A click in the reviewer: no "Processing..." window, however long
        # the delete waits for other work (spec ui.no-waiting-windows). Until
        # it is done, the card it deletes takes no answer and no other action.
        self.set_review_actions_blocked(True)
        block_id = self._review_actions_block_id

        def unblock() -> None:
            if getattr(self, "_review_actions_block_id", 0) == block_id:
                self.set_review_actions_blocked(False)

        def failed(exception: Exception) -> None:
            unblock()
            show_exception(parent=self.mw, exception=exception)

        remove_notes(
            parent=self.mw,
            note_ids=[self.card.nid],
            waiting_window=False,
            on_success=unblock,
        ).failure(failed).run_in_background()

    def onRecordVoice(self) -> None:
        def after_record(path: str) -> None:
            self._recordedAudio = path
            self.onReplayRecorded()

        record_audio(self.mw, self.mw, False, after_record)

    def onReplayRecorded(self) -> None:
        self._recordedAudio = gui_hooks.reviewer_will_replay_recording(
            self._recordedAudio
        )
        if not self._recordedAudio:
            tooltip(tr.studying_you_havent_recorded_your_voice_yet())
            return
        av_player.play_file(self._recordedAudio)

    def _clear_auto_advance_timers(self) -> None:
        if self._show_answer_timer:
            self._show_answer_timer.deleteLater()
            self._show_answer_timer = None
        if self._show_question_timer:
            self._show_question_timer.deleteLater()
            self._show_question_timer = None

    def toggle_auto_advance(self) -> None:
        self.auto_advance_enabled = not self.auto_advance_enabled
        if self.auto_advance_enabled:
            tooltip(tr.actions_auto_advance_activated())
        else:
            tooltip(tr.actions_auto_advance_deactivated())
        self.auto_advance_if_enabled()

    def auto_advance_if_enabled(self) -> None:
        if self.state == "question":
            self._auto_advance_to_answer_if_enabled()
        elif self.state == "answer":
            self._auto_advance_to_question_if_enabled()

    # legacy

    onBuryCard = bury_current_card
    onBuryNote = bury_current_note
    onSuspend = suspend_current_note
    onSuspendCard = suspend_current_card
    onDelete = delete_current_note
    onMark = toggle_mark_on_current_note
    setFlag = set_flag_on_current_card


# if the last element is a comment, then the RUN_STATE_MUTATION code
# breaks due to the comment wrongly commenting out python code.
# To prevent this we put the js code on a separate line
RUN_STATE_MUTATION = """
anki.mutateNextCardStates('{key}', async (states, customData, ctx) => {{
    {js}
    }}).finally(() => bridgeCommand('statesMutated'));
"""
