// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { CardId, FsrsMemoryState } from "@generated/anki/cards_pb";
import { DeckConfigsForUpdate_SchedulingAlgorithm as SchedulingAlgorithm } from "@generated/anki/deck_config_pb";
import {
    CardStatsResponse,
    CardStatsResponse_StatsRevlogEntry as RevlogEntry,
    FsrsCurveRecallRequest,
    FsrsCurveRecallResponse,
    RevlogEntry_ReviewKind as ReviewKind,
} from "@generated/anki/stats_pb";
import type { Page } from "@playwright/test";

import { expect, installClock, test } from "./fixtures";

function nowSecs(): number {
    return Math.floor(Date.now() / 1000);
}

function memoryState(stability = 10, difficulty = 5): FsrsMemoryState {
    return new FsrsMemoryState({ stability, difficulty });
}

function revlogEntry(
    time: bigint,
    overrides: Partial<ConstructorParameters<typeof RevlogEntry>[0]> = {},
): RevlogEntry {
    return new RevlogEntry({
        time,
        reviewKind: ReviewKind.REVIEW,
        buttonChosen: 3,
        interval: 86400n,
        ease: 2500,
        takenSecs: 5,
        memoryState: memoryState(),
        ...overrides,
    });
}

interface PopulatedTimes {
    latest: bigint;
    earlier: bigint;
}

function times(): PopulatedTimes {
    const latest = BigInt(nowSecs() - 3600);
    return { latest, earlier: latest - 86400n * 10n };
}

function populatedFsrsStats(
    overrides: Partial<ConstructorParameters<typeof CardStatsResponse>[0]> = {},
): CardStatsResponse {
    const { latest, earlier } = times();
    return new CardStatsResponse({
        cardId: 42n,
        noteId: 999n,
        deck: "Default",
        originalDeck: "Original Deck",
        added: BigInt(nowSecs() - 86400 * 30),
        firstReview: earlier,
        latestReview: latest,
        dueDate: BigInt(nowSecs() + 86400 * 3),
        duePosition: 4,
        interval: 5,
        ease: 2500,
        reviews: 12,
        lapses: 2,
        averageSecs: 12,
        totalSecs: 240,
        cardType: "Review",
        notetype: "Basic",
        preset: "Default",
        advancedUi: true,
        schedulingAlgorithm: SchedulingAlgorithm.FSRS7,
        memoryState: memoryState(10, 5),
        fsrsRetrievability: 0.9,
        revlog: [
            revlogEntry(latest, { buttonChosen: 3, interval: 86400n * 5n }),
            revlogEntry(earlier, {
                reviewKind: ReviewKind.LEARNING,
                buttonChosen: 1,
                interval: 86400n,
                ease: 0,
            }),
        ],
        fsrs7Curves: {
            elapsedDays: [0, 1, 7, 30],
            segments: [
                { reviewTime: latest, recall: [1, 0.9, 0.7, 0.5] },
                { reviewTime: earlier, recall: [1, 0.85, 0.6, 0.4] },
            ],
            params: [0.5, 0.25, 2],
        },
        ...overrides,
    });
}

function simpleStats(
    cid: bigint,
    deck: string,
    overrides: Partial<ConstructorParameters<typeof CardStatsResponse>[0]> = {},
): CardStatsResponse {
    return new CardStatsResponse({
        cardId: cid,
        noteId: cid + 1n,
        deck,
        added: BigInt(nowSecs() - 86400),
        interval: 1,
        ease: 2500,
        reviews: 0,
        lapses: 0,
        cardType: "New",
        notetype: "Basic",
        preset: "Default",
        advancedUi: true,
        ...overrides,
    });
}

function fsrsRecallReply(request: FsrsCurveRecallRequest): FsrsCurveRecallResponse {
    return new FsrsCurveRecallResponse({
        curves: request.curves.map((curve) => ({
            recall: curve.elapsedDays.map((_, i) => Math.max(0.1, 1 - i * 0.01)),
        })),
    });
}

async function cellValue(page: Page, label: string): Promise<string> {
    const escaped = label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    const row = page.locator("table.stats-table tr").filter({
        has: page.locator("th", { hasText: new RegExp(`^${escaped}$`) }),
    });
    await expect(row).toHaveCount(1);
    return ((await row.locator("td").textContent()) ?? "")
        .replace(/[\u2066-\u2069]/g, "")
        .trim();
}

test.describe("card-info states", () => {
    test("invalid card id shows placeholder without requesting card stats", async ({ page, rpc }) => {
        await page.goto("/card-info/not-a-number");

        await expect(page.locator(".card-info-placeholder")).toHaveText(
            "(No card to display.)",
        );
        expect(rpc.callsTo("cardStats")).toHaveLength(0);
        expect(rpc.unexpected).toEqual([]);
    });

    test("populated FSRS review card shows all rows, revlog and exact FSRS-7 curve", async ({ page, rpc }) => {
        rpc.reply("cardStats", populatedFsrsStats());
        rpc.on("fsrsCurveRecall", (body) => {
            const request = FsrsCurveRecallRequest.fromBinary(body);
            return fsrsRecallReply(request);
        });

        await page.goto("/card-info/42");

        const stats = page.locator("table.stats-table");
        await expect(stats).toHaveCount(1);
        // Date rows
        expect(await cellValue(page, "Added")).not.toBe("");
        expect(await cellValue(page, "First Review")).not.toBe("");
        expect(await cellValue(page, "Latest Review")).not.toBe("");
        expect(await cellValue(page, "Due")).not.toBe("");
        // Card rows
        expect(await cellValue(page, "Position")).toBe("4");
        expect(await cellValue(page, "Interval")).toBe("5 days");
        // FSRS memory state in Advanced mode
        expect(await cellValue(page, "Stability")).toContain("10 days");
        expect(await cellValue(page, "Difficulty")).toBe("44%");
        expect(await cellValue(page, "Retrievability")).toBe("90%");
        // Counters and timing
        expect(await cellValue(page, "Reviews")).toBe("12");
        expect(await cellValue(page, "Lapses")).toBe("2");
        expect(await cellValue(page, "Average Time")).not.toBe("");
        expect(await cellValue(page, "Total Time")).not.toBe("");
        // Identity rows
        expect(await cellValue(page, "Card Type")).toBe("Review");
        expect(await cellValue(page, "Note Type")).toBe("Basic");
        expect(await cellValue(page, "Deck")).toBe("Default (Original Deck)");
        expect(await cellValue(page, "Preset")).toBe("Default");
        expect(await cellValue(page, "Card ID")).toBe("42");
        expect(await cellValue(page, "Note ID")).toBe("999");

        // Revlog table renders both entries, with kind and rating classes
        const revlog = page.locator(".revlog-table");
        await expect(revlog).toHaveCount(1);
        await expect(revlog.locator(".column-content > div")).toHaveCount(12);
        await expect(revlog.locator(".revlog-review")).toHaveCount(1);
        await expect(revlog.locator(".revlog-learn")).toHaveCount(1);
        await expect(revlog.locator(".revlog-ease1")).toHaveCount(1);

        // Exact FSRS-7 recall request and curve drawing
        await expect.poll(() => rpc.callsTo("fsrsCurveRecall").length).toBe(1);
        const request = FsrsCurveRecallRequest.fromBinary(
            rpc.callsTo("fsrsCurveRecall")[0],
        );
        expect(request.params).toEqual([0.5, 0.25, 2]);
        expect(request.curves).toHaveLength(2);
        for (const curve of request.curves) {
            expect(curve.memoryState?.stability).toBeCloseTo(10);
            expect(curve.memoryState?.difficulty).toBeCloseTo(5);
            expect(curve.elapsedDays.length).toBeGreaterThan(1);
            expect(curve.elapsedDays[0]).toBeCloseTo(0);
        }

        const curve = page.locator(".forgetting-curve");
        await expect(curve).toHaveCount(1);
        await expect(curve.locator(".forgetting-curve-line").first()).toBeAttached();
        await expect(curve.locator(".no-data")).toHaveAttribute("opacity", "0");
    });

    test("FSRS-7 recall error falls back to joined curve points", async ({ page, rpc }) => {
        rpc.reply("cardStats", populatedFsrsStats());
        rpc.on("fsrsCurveRecall", () => ({ status: 500, text: "recall failed" }));

        await page.goto("/card-info/42");

        await expect(page.locator("table.stats-table")).toHaveCount(1);
        await expect(page.locator(".forgetting-curve")).toHaveCount(1);
        // The failure is caught and the joined points are drawn instead.
        await expect(
            page.locator(".forgetting-curve .forgetting-curve-line").first(),
        ).toBeAttached();
        await expect.poll(() => rpc.callsTo("fsrsCurveRecall").length).toBe(1);
    });

    test("new/SM-2 card has no memory rows, revlog or curve", async ({ page, rpc }) => {
        rpc.reply(
            "cardStats",
            new CardStatsResponse({
                cardId: 7n,
                noteId: 8n,
                deck: "Default",
                added: BigInt(nowSecs() - 86400),
                duePosition: 1,
                interval: 0,
                ease: 2500,
                reviews: 0,
                lapses: 0,
                cardType: "New",
                notetype: "Basic",
                preset: "Default",
                customData: "{\"foo\":1,\"bar\":\"baz\"}",
                advancedUi: true,
                schedulingAlgorithm: SchedulingAlgorithm.FSRS7,
            }),
        );

        await page.goto("/card-info/7");

        await expect(page.locator("table.stats-table")).toHaveCount(1);
        expect(await cellValue(page, "Position")).toBe("1");
        expect(await cellValue(page, "Ease")).toBe("250%");
        expect(await cellValue(page, "Reviews")).toBe("0");
        expect(await cellValue(page, "Lapses")).toBe("0");
        expect(await cellValue(page, "Card Type")).toBe("New");
        expect(await cellValue(page, "Custom Data")).toBe("foo=1 bar=baz");
        await expect(
            page.locator("table.stats-table th", { hasText: /^Ease$/ }),
        ).toHaveCount(1);
        await expect(
            page.locator("table.stats-table th", { hasText: /^Stability$/ }),
        ).toHaveCount(0);
        await expect(
            page.locator("table.stats-table th", { hasText: /^Difficulty$/ }),
        ).toHaveCount(0);
        await expect(
            page.locator("table.stats-table th", { hasText: /^Retrievability$/ }),
        ).toHaveCount(0);
        await expect(page.locator(".revlog-table")).toHaveCount(0);
        await expect(page.locator(".forgetting-curve")).toHaveCount(0);
        expect(rpc.callsTo("fsrsCurveRecall")).toHaveLength(0);
    });

    test("simple mode hides memory state rows and the forgetting curve", async ({ page, rpc }) => {
        rpc.reply(
            "cardStats",
            populatedFsrsStats({
                advancedUi: false,
                rwkvCurve: undefined,
                fsrs7Curves: undefined,
            }),
        );

        await page.goto("/card-info/42");

        await expect(page.locator("table.stats-table")).toHaveCount(1);
        expect(await cellValue(page, "Reviews")).toBe("12");
        await expect(
            page.locator("table.stats-table th", { hasText: /^Stability$/ }),
        ).toHaveCount(0);
        await expect(
            page.locator("table.stats-table th", { hasText: /^Difficulty$/ }),
        ).toHaveCount(0);
        await expect(
            page.locator("table.stats-table th", { hasText: /^Retrievability$/ }),
        ).toHaveCount(0);
        await expect(
            page.locator("table.stats-table th", { hasText: /^Ease$/ }),
        ).toHaveCount(0);
        await expect(page.locator(".forgetting-curve")).toHaveCount(0);
        expect(rpc.callsTo("fsrsCurveRecall")).toHaveLength(0);
    });

    test("RWKV curve pending shows Calculating and retries with the clock", async ({ page, rpc }) => {
        let calls = 0;
        const { latest, earlier } = times();
        rpc.on("cardStats", () => {
            calls += 1;
            if (calls === 1) {
                return new CardStatsResponse({
                    cardId: 42n,
                    noteId: 999n,
                    deck: "RWKV Deck",
                    added: BigInt(nowSecs() - 86400 * 30),
                    interval: 5,
                    ease: 2500,
                    reviews: 5,
                    lapses: 0,
                    cardType: "Review",
                    notetype: "Basic",
                    preset: "RWKV",
                    advancedUi: true,
                    schedulingAlgorithm: SchedulingAlgorithm.RWKV_CURVE,
                    memoryState: memoryState(8, 4),
                    revlog: [revlogEntry(latest)],
                    rwkvCurve: { pending: true },
                });
            }
            return new CardStatsResponse({
                cardId: 42n,
                noteId: 999n,
                deck: "RWKV Deck",
                added: BigInt(nowSecs() - 86400 * 30),
                interval: 5,
                ease: 2500,
                reviews: 5,
                lapses: 0,
                cardType: "Review",
                notetype: "Basic",
                preset: "RWKV",
                advancedUi: true,
                schedulingAlgorithm: SchedulingAlgorithm.RWKV_CURVE,
                memoryState: memoryState(8, 4),
                revlog: [revlogEntry(latest), revlogEntry(earlier)],
                rwkvCurve: {
                    elapsedDays: [0, 1, 7],
                    recall: [1, 0.9, 0.7],
                    s90: 12,
                    currentRecall: 0.85,
                    pending: false,
                    past: [{ reviewTime: earlier, recall: [1, 0.8, 0.5], s90: 9 }],
                },
            });
        });

        await installClock(page);
        await page.clock.pauseAt(Date.now() + 1000);
        await page.goto("/card-info/42");

        await expect(page.locator(".no-data text")).toHaveText("Calculating\u2026");
        expect(await cellValue(page, "Retrievability")).toBe("Calculating\u2026");
        await expect(page.locator(".forgetting-curve-line")).toHaveCount(0);

        await page.clock.fastForward(2000);
        await expect.poll(() => calls).toBe(2);
        await expect.poll(() => cellValue(page, "Stability")).toContain("12 days");

        await page.clock.fastForward(1000);
        // The second response is not pending, so the no-data overlay fades out.
        await expect(page.locator(".forgetting-curve .no-data")).toHaveAttribute(
            "opacity",
            "0",
        );
        expect(await cellValue(page, "Stability")).toContain("12 days");
        expect(await cellValue(page, "Retrievability")).toBe("85%");
        await expect(
            page.locator(".forgetting-curve .forgetting-curve-line").first(),
        ).toBeAttached();
    });

    test("populated RWKV curve shows points and toggles to FSRS-7 recall", async ({ page, rpc }) => {
        const { latest, earlier } = times();
        const entries = [revlogEntry(latest), revlogEntry(earlier)];
        rpc.reply(
            "cardStats",
            new CardStatsResponse({
                cardId: 42n,
                noteId: 999n,
                deck: "RWKV Deck",
                added: BigInt(nowSecs() - 86400 * 30),
                interval: 5,
                ease: 2500,
                reviews: 5,
                lapses: 0,
                cardType: "Review",
                notetype: "Basic",
                preset: "RWKV",
                advancedUi: true,
                schedulingAlgorithm: SchedulingAlgorithm.RWKV_CURVE,
                memoryState: memoryState(10, 5),
                revlog: entries,
                fsrs7Revlog: entries,
                fsrs7Curves: {
                    elapsedDays: [0, 1, 7],
                    segments: [
                        { reviewTime: latest, recall: [1, 0.9, 0.7] },
                        { reviewTime: earlier, recall: [1, 0.85, 0.6] },
                    ],
                    params: [0.5, 0.25],
                },
                rwkvCurve: {
                    elapsedDays: [0, 1, 7],
                    recall: [1, 0.9, 0.7],
                    s90: 14,
                    currentRecall: 0.86,
                    pending: false,
                    past: [{ reviewTime: earlier, recall: [1, 0.8, 0.5], s90: 9 }],
                },
            }),
        );
        rpc.on("fsrsCurveRecall", (body) => fsrsRecallReply(FsrsCurveRecallRequest.fromBinary(body)));

        await page.goto("/card-info/42");

        expect(await cellValue(page, "Stability")).toContain("14 days");
        expect(await cellValue(page, "Retrievability")).toBe("86%");
        const curve = page.locator(".forgetting-curve");
        await expect(curve.locator(".forgetting-curve-line").first()).toBeAttached();
        await expect(page.getByLabel("RWKV-Curve")).toBeVisible();
        await expect(page.getByLabel("FSRS-7")).toBeVisible();
        await expect(page.getByLabel("RWKV-Curve")).toBeChecked();
        expect(rpc.callsTo("fsrsCurveRecall")).toHaveLength(0);

        await page.getByLabel("FSRS-7").check();
        await expect.poll(() => rpc.callsTo("fsrsCurveRecall").length).toBe(1);
        const request = FsrsCurveRecallRequest.fromBinary(
            rpc.callsTo("fsrsCurveRecall")[0],
        );
        expect(request.params).toEqual([0.5, 0.25]);
        expect(request.curves).toHaveLength(2);
        await expect(curve.locator(".forgetting-curve-line").first()).toBeAttached();
    });

    test("?revlog=0 hides the review log but keeps the curve", async ({ page, rpc }) => {
        rpc.reply("cardStats", populatedFsrsStats());
        rpc.on("fsrsCurveRecall", (body) => fsrsRecallReply(FsrsCurveRecallRequest.fromBinary(body)));

        await page.goto("/card-info/42?revlog=0");

        await expect(page.locator("table.stats-table")).toHaveCount(1);
        await expect(page.locator(".revlog-table")).toHaveCount(0);
        await expect(page.locator(".forgetting-curve")).toHaveCount(1);
        await expect.poll(() => rpc.callsTo("fsrsCurveRecall").length).toBe(1);
        await expect(
            page.locator(".forgetting-curve .forgetting-curve-line").first(),
        ).toBeAttached();
    });

    test("?curve=0 on the comparison route hides both curves but keeps revlogs", async ({ page, rpc }) => {
        const stats = populatedFsrsStats();
        rpc.reply("cardStats", stats);

        await page.goto("/card-info/42/41?curve=0");

        await expect(page.locator("table.stats-table")).toHaveCount(2);
        await expect(page.locator(".revlog-table")).toHaveCount(2);
        await expect(page.locator(".forgetting-curve")).toHaveCount(0);
        expect(rpc.callsTo("fsrsCurveRecall")).toHaveLength(0);
    });

    test("previous-card route renders both current and previous card info", async ({ page, rpc }) => {
        const requested: bigint[] = [];
        rpc.on("cardStats", (body) => {
            const cid = CardId.fromBinary(body).cid;
            requested.push(cid);
            if (cid === 42n) {
                return simpleStats(42n, "CurrentDeck");
            }
            if (cid === 41n) {
                return simpleStats(41n, "PreviousDeck");
            }
            throw new Error(`unexpected card id ${cid}`);
        });

        await page.goto("/card-info/42/41");

        await expect(page.locator("center > h3")).toHaveText(["Current", "Previous"]);
        await expect(page.locator("table.stats-table")).toHaveCount(2);
        await expect(page.locator("table.stats-table").nth(0)).toContainText(
            "CurrentDeck",
        );
        await expect(page.locator("table.stats-table").nth(1)).toContainText(
            "PreviousDeck",
        );
        expect(requested.map(Number).sort((a, b) => a - b)).toEqual([41, 42]);
    });

    test("previous-card route skips invalid current or previous ids", async ({ page, rpc }) => {
        const requested: bigint[] = [];
        rpc.on("cardStats", (body) => {
            const cid = CardId.fromBinary(body).cid;
            requested.push(cid);
            return simpleStats(cid, `Deck${cid}`);
        });

        await page.goto("/card-info/bad/41");
        await expect(page.locator("center > h3")).toHaveText(["Previous"]);
        await expect(page.locator("table.stats-table")).toHaveCount(1);
        await expect(page.locator("table.stats-table")).toContainText("Deck41");
        expect(requested).toEqual([41n]);

        requested.length = 0;
        await page.goto("/card-info/42/bad");
        await expect(page.locator("center > h3")).toHaveText(["Current"]);
        await expect(page.locator("table.stats-table")).toHaveCount(1);
        await expect(page.locator("table.stats-table")).toContainText("Deck42");
        expect(requested).toEqual([42n]);
    });

    test("updateCard invalidates the same card and navigates to another", async ({ page, rpc }) => {
        let sameCardCalls = 0;
        rpc.on("cardStats", (body) => {
            const cid = CardId.fromBinary(body).cid;
            if (cid === 99n) {
                return simpleStats(99n, "NavigatedDeck");
            }
            sameCardCalls += 1;
            return simpleStats(
                cid,
                sameCardCalls === 1 ? "FirstDeck" : "RefreshedDeck",
            );
        });

        await page.goto("/card-info/42");

        await expect(page.locator("table.stats-table")).toContainText("FirstDeck");
        await page.evaluate(() =>
            (
                globalThis as unknown as {
                    anki: { updateCard(id: string): Promise<void> };
                }
            ).anki.updateCard("42")
        );
        await expect.poll(() => sameCardCalls).toBe(2);
        await expect(page.locator("table.stats-table")).toContainText("RefreshedDeck");

        await page.evaluate(() =>
            (
                globalThis as unknown as {
                    anki: { updateCard(id: string): Promise<void> };
                }
            ).anki.updateCard("99")
        );
        await expect(page).toHaveURL(/\/card-info\/99$/);
        await expect(page.locator("table.stats-table")).toContainText("NavigatedDeck");
    });

    test("updateCardInfos refreshes or navigates from the comparison route", async ({ page, rpc }) => {
        const requested: bigint[] = [];
        rpc.on("cardStats", (body) => {
            const cid = CardId.fromBinary(body).cid;
            requested.push(cid);
            if (cid === 99n) {
                return simpleStats(99n, "NavigatedDeck");
            }
            return simpleStats(cid, cid === 42n ? "CurrentDeck" : "PreviousDeck");
        });

        await page.goto("/card-info/42/41");
        await expect(page.locator("center > h3")).toHaveText(["Current", "Previous"]);
        expect(requested).toHaveLength(2);

        await page.evaluate(() =>
            (
                globalThis as unknown as {
                    anki: { updateCardInfos(id: string): Promise<void> };
                }
            ).anki.updateCardInfos("99")
        );

        await expect(page).toHaveURL(/\/card-info\/99$/);
        await expect(page.locator("center > h3")).toHaveCount(0);
        await expect(page.locator("table.stats-table")).toHaveCount(1);
        await expect(page.locator("table.stats-table")).toContainText("NavigatedDeck");
    });
});
