// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import {
    DeckConfig_Config_AnswerAction as AnswerAction,
    DeckConfig_Config_LeechAction as LeechAction,
    DeckConfig_Config_NewCardGatherPriority as GatherOrder,
    DeckConfig_Config_NewCardInsertOrder as InsertOrder,
    DeckConfig_Config_NewCardSortOrder as SortOrder,
    DeckConfig_Config_QuestionAction as QuestionAction,
    DeckConfig_Config_ReviewCardOrder as ReviewCardOrder,
    DeckConfig_Config_ReviewMix as ReviewMix,
} from "@generated/anki/deck_config_pb";
import * as tr from "@generated/ftl";
import { withoutDifficultyOrdersUnderRwkv, withoutRetrievabilityNewGatherOrders } from "./review-order";

import type { Choice } from "$lib/components/EnumSelector.svelte";

function choice<Value>(label: string, value: Value): Choice<Value> {
    return { label, value };
}

export function newGatherPriorityChoices(): Choice<GatherOrder>[] {
    return withoutRetrievabilityNewGatherOrders([
        choice(tr.deckConfigNewGatherPriorityDeck(), GatherOrder.DECK),
        choice(tr.deckConfigNewGatherPriorityDeckThenRandomNotes(), GatherOrder.DECK_THEN_RANDOM_NOTES),
        choice(tr.deckConfigNewGatherPriorityPositionLowestFirst(), GatherOrder.LOWEST_POSITION),
        choice(tr.deckConfigNewGatherPriorityPositionHighestFirst(), GatherOrder.HIGHEST_POSITION),
        choice(tr.deckConfigNewGatherPriorityAscendingRetrievability(), GatherOrder.ASCENDING_RETRIEVABILITY),
        choice(tr.deckConfigNewGatherPriorityDescendingRetrievability(), GatherOrder.DESCENDING_RETRIEVABILITY),
        choice(tr.deckConfigNewGatherPriorityRandomNotes(), GatherOrder.RANDOM_NOTES),
        choice(tr.deckConfigNewGatherPriorityRandomCards(), GatherOrder.RANDOM_CARDS),
    ]);
}

export function newSortOrderChoices(): Choice<SortOrder>[] {
    return [
        choice(tr.deckConfigSortOrderTemplateThenGather(), SortOrder.TEMPLATE),
        choice(tr.deckConfigSortOrderGather(), SortOrder.NO_SORT),
        choice(tr.deckConfigSortOrderCardTemplateThenRandom(), SortOrder.TEMPLATE_THEN_RANDOM),
        choice(tr.deckConfigSortOrderRandomNoteThenTemplate(), SortOrder.RANDOM_NOTE_THEN_TEMPLATE),
        choice(tr.deckConfigSortOrderRandom(), SortOrder.RANDOM_CARD),
    ];
}

export function reviewOrderChoices(fsrs: boolean, rwkv = false): Choice<ReviewCardOrder>[] {
    // no difficulty orders under RWKV (spec
    // deck-options.no-difficulty-order-under-rwkv)
    return withoutDifficultyOrdersUnderRwkv(
        [
            choice(tr.deckConfigSortOrderDueDateThenRandom(), ReviewCardOrder.DAY),
            choice(tr.deckConfigSortOrderDueDateThenDeck(), ReviewCardOrder.DAY_THEN_DECK),
            choice(tr.deckConfigSortOrderDeckThenDueDate(), ReviewCardOrder.DECK_THEN_DAY),
            choice(tr.deckConfigSortOrderAscendingIntervals(), ReviewCardOrder.INTERVALS_ASCENDING),
            choice(tr.deckConfigSortOrderDescendingIntervals(), ReviewCardOrder.INTERVALS_DESCENDING),
            ...difficultyOrders(fsrs),
            ...retrievabilityOrders(fsrs),
            choice(tr.decksRelativeOverdueness(), ReviewCardOrder.RELATIVE_OVERDUENESS),
            choice(tr.deckConfigSortOrderRandom(), ReviewCardOrder.RANDOM),
            choice(tr.decksOrderAdded(), ReviewCardOrder.ADDED),
            choice(tr.decksLatestAddedFirst(), ReviewCardOrder.REVERSE_ADDED),
        ],
        rwkv,
    );
}

export function reviewMixChoices(): Choice<ReviewMix>[] {
    return [
        choice(tr.deckConfigReviewMixMixWithReviews(), ReviewMix.MIX_WITH_REVIEWS),
        choice(tr.deckConfigReviewMixShowAfterReviews(), ReviewMix.AFTER_REVIEWS),
        choice(tr.deckConfigReviewMixShowBeforeReviews(), ReviewMix.BEFORE_REVIEWS),
    ];
}

export function leechChoices(): Choice<LeechAction>[] {
    return [
        choice(tr.actionsSuspendCard(), LeechAction.SUSPEND),
        choice(tr.schedulingTagOnly(), LeechAction.TAG_ONLY),
    ];
}

export function newInsertOrderChoices(): Choice<InsertOrder>[] {
    return [
        choice(tr.deckConfigNewInsertionOrderSequential(), InsertOrder.DUE),
        choice(tr.deckConfigNewInsertionOrderRandom(), InsertOrder.RANDOM),
    ];
}

export function answerChoices(): Choice<AnswerAction>[] {
    return [
        choice(tr.studyingBuryCard(), AnswerAction.BURY_CARD),
        choice(tr.deckConfigAnswerAgain(), AnswerAction.ANSWER_AGAIN),
        choice(tr.deckConfigAnswerGood(), AnswerAction.ANSWER_GOOD),
        choice(tr.deckConfigAnswerHard(), AnswerAction.ANSWER_HARD),
        choice(tr.deckConfigShowReminder(), AnswerAction.SHOW_REMINDER),
    ];
}

export function questionActionChoices(): Choice<QuestionAction>[] {
    return [
        choice(tr.deckConfigQuestionActionShowAnswer(), QuestionAction.SHOW_ANSWER),
        choice(tr.deckConfigQuestionActionShowReminder(), QuestionAction.SHOW_REMINDER),
    ];
}

function difficultyOrders(fsrs: boolean): Choice<ReviewCardOrder>[] {
    if (fsrs) {
        return [
            choice(tr.deckConfigSortOrderAscendingDifficulty(), ReviewCardOrder.EASE_DESCENDING),
            choice(tr.deckConfigSortOrderDescendingDifficulty(), ReviewCardOrder.EASE_ASCENDING),
        ];
    }
    return [
        choice(tr.deckConfigSortOrderAscendingEase(), ReviewCardOrder.EASE_ASCENDING),
        choice(tr.deckConfigSortOrderDescendingEase(), ReviewCardOrder.EASE_DESCENDING),
    ];
}

function retrievabilityOrders(fsrs: boolean): Choice<ReviewCardOrder>[] {
    if (!fsrs) {
        return [];
    }
    return [
        choice(tr.deckConfigSortOrderRetrievabilityAscending(), ReviewCardOrder.RETRIEVABILITY_ASCENDING),
        choice(tr.deckConfigSortOrderRetrievabilityDescending(), ReviewCardOrder.RETRIEVABILITY_DESCENDING),
    ];
}
