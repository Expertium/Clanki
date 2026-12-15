// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { DeckConfigsForUpdate_SchedulingAlgorithm as SchedulingAlgorithm } from "@generated/anki/deck_config_pb";
import type { CardStatsResponse } from "@generated/anki/stats_pb";
import * as tr2 from "@generated/ftl";
import { DAY, timeSpan, TimespanUnit, Timestamp } from "@tslib/time";

function dateString(timestamp: bigint): string {
    return new Timestamp(Number(timestamp)).dateString();
}

export interface StatsRow {
    label: string;
    value: string | number | bigint;
}

// The row that carries an RWKV-Instant card's R (rwkv_scheduler.py
// RWKV_CARD_INFO_R_LABEL); it shows as the card's Retrievability.
const rwkvRLabel = "RWKV computed R";

function percent(value: number): string {
    return `${(value * 100).toFixed(0)}%`;
}

function stabilityRow(days: number): StatsRow {
    const stability = timeSpan(days * 86400, false, false);
    const value = days > 31
        ? `${stability} (${timeSpan(days * 86400, false, false, TimespanUnit.Days)})`
        : stability;
    return { label: tr2.cardStatsFsrsStability(), value };
}

/**
 * Stability, difficulty and one retrievability, from the collection's
 * algorithm only (spec ui.card-info-one-algorithm): FSRS-7 shows all three;
 * RWKV-Curve its curve's S90 (no row while RWKV has no curve,
 * ui.card-info-rwkv-curve) and its curve's R now; RWKV-Instant only RWKV's
 * R. RWKV has no difficulty and RWKV-Instant no stability.
 */
function memoryStateRows(stats: CardStatsResponse, rwkvR: string | undefined): StatsRow[] {
    const retrievability = (value: string): StatsRow => ({
        label: tr2.cardStatsFsrsRetrievability(),
        value,
    });
    switch (stats.schedulingAlgorithm) {
        case SchedulingAlgorithm.RWKV_CURVE: {
            const curve = stats.rwkvCurve;
            const rows = curve?.s90 !== undefined ? [stabilityRow(curve.s90)] : [];
            rows.push(
                retrievability(
                    curve?.currentRecall !== undefined
                        ? percent(curve.currentRecall)
                        : tr2.cardStatsCalculating(),
                ),
            );
            return rows;
        }
        case SchedulingAlgorithm.RWKV_INSTANT:
            return [retrievability(rwkvR ?? tr2.cardStatsCalculating())];
        default: {
            const state = stats.memoryState!;
            const rows = [
                stabilityRow(state.stability),
                {
                    label: tr2.cardStatsFsrsDifficulty(),
                    value: percent((state.difficulty - 1.0) / 9.0),
                },
            ];
            if (stats.fsrsRetrievability != null) {
                rows.push(retrievability(percent(stats.fsrsRetrievability)));
            }
            return rows;
        }
    }
}

/**
 * RWKV-Instant has no forgetting curve of its own, so card info draws none
 * rather than FSRS-7's (spec ui.card-info-one-algorithm). The curve's
 * tooltip names retrievability, so Simple mode draws none either (spec
 * ui.retrievability-advanced-only).
 */
export function showsForgettingCurve(stats: CardStatsResponse): boolean {
    return stats.advancedUi
        && stats.memoryState != null
        && stats.schedulingAlgorithm !== SchedulingAlgorithm.RWKV_INSTANT;
}

export function rowsFromStats(stats: CardStatsResponse): StatsRow[] {
    const statsRows: StatsRow[] = [];
    // an RWKV-Instant card's R; it shows as the card's retrievability
    const rwkvRRow = stats.extraRows.find((row) => row.label === rwkvRLabel);

    const addDate = (label: string, timestamp: bigint | null | undefined): void => {
        if (timestamp != null) {
            statsRows.push({ label, value: dateString(timestamp) });
        }
    };
    addDate(tr2.cardStatsAdded(), stats.added);
    addDate(tr2.cardStatsFirstReview(), stats.firstReview);
    addDate(tr2.cardStatsLatestReview(), stats.latestReview);
    addDate(tr2.statisticsDueDate(), stats.dueDate);

    if (stats.duePosition != null) {
        statsRows.push({
            label: tr2.cardStatsNewCardPosition(),
            value: stats.duePosition,
        });
    }

    if (stats.interval) {
        statsRows.push({
            label: tr2.cardStatsInterval(),
            value: timeSpan(stats.interval * DAY),
        });
    }
    if (!stats.memoryState) {
        // Prevent showing ease when FSRS is enabled but no memory state exists.
        if (stats.ease && stats.desiredRetention === undefined) {
            statsRows.push({ label: tr2.cardStatsEase(), value: `${stats.ease / 10}%` });
        }
    } else if (stats.advancedUi) {
        // Simple mode shows no difficulty, stability or retrievability
        statsRows.push(...memoryStateRows(stats, rwkvRRow?.value));
    }

    statsRows.push({ label: tr2.cardStatsReviewCount(), value: stats.reviews });
    statsRows.push({ label: tr2.cardStatsLapseCount(), value: stats.lapses });

    if (stats.totalSecs) {
        statsRows.push({
            label: tr2.cardStatsAverageTime(),
            value: timeSpan(stats.averageSecs),
        });
        statsRows.push({
            label: tr2.cardStatsTotalTime(),
            value: timeSpan(stats.totalSecs),
        });
    }

    statsRows.push({ label: tr2.cardStatsCardTemplate(), value: stats.cardType });
    statsRows.push({ label: tr2.cardStatsNoteType(), value: stats.notetype });
    const deck = stats.originalDeck
        ? `${stats.deck} (${stats.originalDeck})`
        : stats.deck;
    statsRows.push({ label: tr2.cardStatsDeckName(), value: deck });
    statsRows.push({ label: tr2.cardStatsPreset(), value: stats.preset });

    for (const row of stats.extraRows) {
        if (row !== rwkvRRow) {
            statsRows.push(row);
        }
    }

    statsRows.push({ label: tr2.cardStatsCardId(), value: stats.cardId });
    statsRows.push({ label: tr2.cardStatsNoteId(), value: stats.noteId });

    if (stats.customData) {
        let value = stats.customData;
        try {
            value = Object.entries(JSON.parse(stats.customData))
                .map(([k, v]) => `${k}=${v}`)
                .join(" ");
        } catch {
            // keep the raw text when it is not JSON
        }
        statsRows.push({ label: tr2.cardStatsCustomData(), value });
    }

    return statsRows;
}
