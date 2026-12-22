// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { ConfigKey_Bool } from "@generated/anki/config_pb";
import { DeckConfigsForUpdate_SchedulingAlgorithm as SchedulingAlgorithm } from "@generated/anki/deck_config_pb";
import { Bool, Empty, Json } from "@generated/anki/generic_pb";
import {
    CalibrationBin,
    GraphPreferences,
    GraphsRequest,
    GraphsRequest_Graph as Graph,
    GraphsResponse,
    GraphsResponse_Added,
    GraphsResponse_Buttons,
    GraphsResponse_Buttons_ButtonCounts,
    GraphsResponse_CardCounts,
    GraphsResponse_CardCounts_Counts,
    GraphsResponse_Eases,
    GraphsResponse_FutureDue,
    GraphsResponse_Hours,
    GraphsResponse_Hours_Hour,
    GraphsResponse_Intervals,
    GraphsResponse_Retrievability,
    GraphsResponse_Retrievability_Series,
    GraphsResponse_ReviewCountsAndTimes,
    GraphsResponse_ReviewCountsAndTimes_Reviews,
    GraphsResponse_Today,
    GraphsResponse_TrueRetentionStats,
    GraphsResponse_TrueRetentionStats_TrueRetention,
    ReviewMetricsJob,
    ReviewMetricsProgress,
    ReviewMetricsProgress_Series,
    ReviewMetricsProgress_State as MetricsState,
    ReviewMetricsProgress_Unavailable as Unavailable,
    ReviewMetricsRequest,
    TotalKnowledgeRequest,
    TotalKnowledgeResponse,
    TotalKnowledgeRwkvJob,
    TotalKnowledgeRwkvProgress,
    TotalKnowledgeRwkvProgress_State as RwkvState,
    TotalKnowledgeRwkvRequest,
    UmPlusBin,
    UmPlusPair,
} from "@generated/anki/stats_pb";

import type { Page } from "@playwright/test";

import type { MockRpc } from "./fixtures";
import { expect, installClock, test } from "./fixtures";

// Trace files are written even for passing tests on some Windows setups and
// can race with the shared output directory between concurrent workers.
test.use({ trace: "off" });

// ---------------------------------------------------------------------------
// Reply builders / shared setup
// ---------------------------------------------------------------------------

function jsonReply(value: unknown): Json {
    return new Json({
        json: new TextEncoder().encode(JSON.stringify(value)),
    });
}

const DEFAULT_SPLIT = {
    "stats.today": false,
    "stats.futureDue": false,
    "stats.calendar": false,
    "stats.reviews": true,
    "stats.cardCounts": true,
    "stats.intervals": false,
    "stats.ease": false,
    "stats.difficulty": false,
    "stats.trueRetention": true,
    "stats.hours": false,
    "stats.buttons": false,
    "stats.added": false,
};

function hoursSeries(): GraphsResponse_Hours_Hour[] {
    return Array.from(
        { length: 24 },
        (_, hour) =>
            new GraphsResponse_Hours_Hour({
                total: (hour % 6) + 1,
                correct: hour % 3,
            }),
    );
}

function buttonSeries(): GraphsResponse_Buttons_ButtonCounts {
    return new GraphsResponse_Buttons_ButtonCounts({
        learning: [1, 2, 3, 1],
        young: [2, 3, 4, 2],
        mature: [3, 4, 5, 3],
    });
}

function trueRetention(y = 4, yn = 1, mp = 6, mn = 2) {
    return new GraphsResponse_TrueRetentionStats_TrueRetention({
        youngPassed: y,
        youngFailed: yn,
        maturePassed: mp,
        matureFailed: mn,
    });
}

function reviewCounts(learn: number, young: number, mature: number) {
    return new GraphsResponse_ReviewCountsAndTimes_Reviews({
        learn,
        relearn: 1,
        young,
        mature,
        filtered: 0,
    });
}

function populatedGraphsResponse(advancedUi: boolean): GraphsResponse {
    return new GraphsResponse({
        advancedUi,
        schedulingAlgorithm: SchedulingAlgorithm.FSRS7,
        fsrs: true,
        today: new GraphsResponse_Today({
            answerCount: 5,
            answerMillis: 120_000,
            correctCount: 4,
            matureCorrect: 2,
            matureCount: 3,
            learnCount: 2,
            reviewCount: 2,
            relearnCount: 1,
            earlyReviewCount: 0,
        }),
        futureDue: new GraphsResponse_FutureDue({
            futureDue: { "-2": 1, "0": 2, "1": 3, "3": 4, "10": 2 },
            haveBacklog: true,
            dailyLoad: 5,
        }),
        cardCounts: new GraphsResponse_CardCounts({
            includingInactive: new GraphsResponse_CardCounts_Counts({
                newCards: 1,
                learn: 2,
                relearn: 0,
                young: 3,
                mature: 4,
                suspended: 0,
                buried: 0,
            }),
            excludingInactive: new GraphsResponse_CardCounts_Counts({
                newCards: 1,
                learn: 2,
                relearn: 0,
                young: 3,
                mature: 4,
                suspended: 0,
                buried: 0,
            }),
        }),
        reviews: new GraphsResponse_ReviewCountsAndTimes({
            count: {
                "-2": reviewCounts(1, 2, 3),
                "0": reviewCounts(2, 3, 4),
            },
            time: {
                "-2": reviewCounts(1000, 2000, 3000),
                "0": reviewCounts(1500, 2500, 3500),
            },
        }),
        intervals: new GraphsResponse_Intervals({
            intervals: { 1: 2, 4: 3, 11: 2, 25: 1 },
        }),
        stability: new GraphsResponse_Intervals({
            intervals: { 1: 2, 5: 3, 21: 2 },
        }),
        eases: new GraphsResponse_Eases({
            eases: { 2500: 2, 2700: 4, 3000: 1 },
            average: 2700,
        }),
        difficulty: new GraphsResponse_Eases({
            eases: { 4000: 2, 6000: 3, 8000: 2 },
            average: 6000,
        }),
        retrievability: new GraphsResponse_Retrievability({
            retrievability: { 70: 1, 80: 2, 90: 1 },
            average: 80,
            sumByCard: 4.5,
            sumByNote: 4,
        }),
        trueRetention: new GraphsResponse_TrueRetentionStats({
            today: trueRetention(),
            yesterday: trueRetention(3, 1, 5, 1),
            week: trueRetention(10, 2, 15, 3),
            month: trueRetention(20, 4, 30, 6),
            year: trueRetention(50, 10, 80, 15),
            allTime: trueRetention(60, 12, 90, 18),
        }),
        hours: new GraphsResponse_Hours({
            oneMonth: hoursSeries(),
            threeMonths: hoursSeries(),
            oneYear: hoursSeries(),
            allTime: hoursSeries(),
        }),
        buttons: new GraphsResponse_Buttons({
            oneMonth: buttonSeries(),
            threeMonths: buttonSeries(),
            oneYear: buttonSeries(),
            allTime: buttonSeries(),
        }),
        added: new GraphsResponse_Added({
            added: { "-10": 2, "-2": 1, "0": 3 },
        }),
    });
}

function emptyGraphsResponse(advancedUi: boolean): GraphsResponse {
    const zeroCounts = new GraphsResponse_CardCounts_Counts({
        newCards: 0,
        learn: 0,
        relearn: 0,
        young: 0,
        mature: 0,
        suspended: 0,
        buried: 0,
    });
    const zeroRetention = trueRetention(0, 0, 0, 0);
    const zeroHours = Array.from(
        { length: 24 },
        () => new GraphsResponse_Hours_Hour({ total: 0, correct: 0 }),
    );
    const zeroButtons = new GraphsResponse_Buttons_ButtonCounts({
        learning: [0, 0, 0, 0],
        young: [0, 0, 0, 0],
        mature: [0, 0, 0, 0],
    });
    return new GraphsResponse({
        advancedUi,
        schedulingAlgorithm: SchedulingAlgorithm.FSRS7,
        fsrs: true,
        today: new GraphsResponse_Today(),
        futureDue: new GraphsResponse_FutureDue({
            futureDue: {},
            haveBacklog: false,
            dailyLoad: 0,
        }),
        cardCounts: new GraphsResponse_CardCounts({
            includingInactive: zeroCounts,
            excludingInactive: zeroCounts,
        }),
        reviews: new GraphsResponse_ReviewCountsAndTimes({
            count: {},
            time: {},
        }),
        intervals: new GraphsResponse_Intervals({ intervals: {} }),
        stability: new GraphsResponse_Intervals({ intervals: {} }),
        eases: new GraphsResponse_Eases({ eases: {}, average: 0 }),
        difficulty: new GraphsResponse_Eases({ eases: {}, average: 0 }),
        retrievability: new GraphsResponse_Retrievability({
            retrievability: {},
            average: 0,
            sumByCard: 0,
            sumByNote: 0,
            fsrs: new GraphsResponse_Retrievability_Series({
                retrievability: {},
                average: 0,
                sumByCard: 0,
                sumByNote: 0,
            }),
        }),
        trueRetention: new GraphsResponse_TrueRetentionStats({
            today: zeroRetention,
            yesterday: zeroRetention,
            week: zeroRetention,
            month: zeroRetention,
            year: zeroRetention,
            allTime: zeroRetention,
        }),
        hours: new GraphsResponse_Hours({
            oneMonth: zeroHours,
            threeMonths: zeroHours,
            oneYear: zeroHours,
            allTime: zeroHours,
        }),
        buttons: new GraphsResponse_Buttons({
            oneMonth: zeroButtons,
            threeMonths: zeroButtons,
            oneYear: zeroButtons,
            allTime: zeroButtons,
        }),
        added: new GraphsResponse_Added({ added: {} }),
    });
}

function doneMetricsProgress(jobId = 1): ReviewMetricsProgress {
    const series = [
        SchedulingAlgorithm.FSRS7,
        SchedulingAlgorithm.RWKV_CURVE,
        SchedulingAlgorithm.RWKV_INSTANT,
    ].map(
        (algorithm, index) =>
            new ReviewMetricsProgress_Series({
                algorithm,
                unavailable: Unavailable.AVAILABLE,
                reviews: 10,
                falsePositiveRate: [0, 0.1, 0.5, 1],
                truePositiveRate: [0, 0.7, 0.9, 1],
                auc: 0.8 + index * 0.01,
                sampleRole: "validation_fold",
                bins: [
                    new CalibrationBin({
                        index: 0,
                        sumPredicted: 2,
                        sumRemembered: 7,
                        count: 10,
                        low: 0.5,
                        high: 0.85,
                    }),
                ],
                averagePredicted: 0.7,
                actualRecall: 0.75,
            }),
    );
    return new ReviewMetricsProgress({
        state: MetricsState.DONE,
        jobId,
        series,
        scored: 10,
        unscored: 0,
        newerReviews: 0,
        sharedRatings: true,
        shared: 10,
        umPlus: [
            [SchedulingAlgorithm.FSRS7, SchedulingAlgorithm.RWKV_CURVE],
            [SchedulingAlgorithm.FSRS7, SchedulingAlgorithm.RWKV_INSTANT],
            [SchedulingAlgorithm.RWKV_CURVE, SchedulingAlgorithm.RWKV_INSTANT],
        ].map(
            ([algorithmA, algorithmB]) =>
                new UmPlusPair({
                    algorithmA,
                    algorithmB,
                    bins: [
                        new UmPlusBin({
                            index: 20,
                            sumDifference: 150,
                            sumErrorA: 40,
                            sumErrorB: 50,
                            count: 1000,
                        }),
                    ],
                    umA: 0.1,
                    umB: 0.12,
                    slopeA: 0.05,
                    slopeB: 0.06,
                    reviews: 1000,
                }),
        ),
    });
}

function emptyMetricsProgress(jobId = 1): ReviewMetricsProgress {
    return new ReviewMetricsProgress({
        state: MetricsState.DONE,
        jobId,
        series: [
            new ReviewMetricsProgress_Series({
                algorithm: SchedulingAlgorithm.FSRS7,
                unavailable: Unavailable.NO_REVIEWS,
            }),
            new ReviewMetricsProgress_Series({
                algorithm: SchedulingAlgorithm.RWKV_CURVE,
                unavailable: Unavailable.NO_MODEL,
            }),
            new ReviewMetricsProgress_Series({
                algorithm: SchedulingAlgorithm.RWKV_INSTANT,
                unavailable: Unavailable.UNSUPPORTED,
            }),
        ],
    });
}

function emptyTotalKnowledge(): TotalKnowledgeResponse {
    return new TotalKnowledgeResponse({
        algorithm: SchedulingAlgorithm.FSRS7,
        firstDay: 0,
        reviewedCards: [],
        sumR: [],
    });
}

function populatedTotalKnowledge(): TotalKnowledgeResponse {
    return new TotalKnowledgeResponse({
        algorithm: SchedulingAlgorithm.FSRS7,
        firstDay: -2,
        reviewedCards: [1, 2, 4],
        sumR: [1, 1.5, 2.5],
    });
}

interface MockOptions {
    advanced?: boolean;
    split?: unknown;
    graphs?: (advanced: boolean) => GraphsResponse;
    metrics?: (jobId: number) => ReviewMetricsProgress;
    totalKnowledge?: () => TotalKnowledgeResponse;
}

/**
 * Installs the handlers every graphs state needs. Returns helpers for
 * inspecting requests and changing the current UI mode (when the page's
 * switch calls setAdvancedUi).
 */
function installGraphRpc(rpc: MockRpc, options: MockOptions = {}) {
    let advanced = options.advanced ?? true;
    const graphsResponse = options.graphs ?? ((mode: boolean) => populatedGraphsResponse(mode));
    const metricsResponse = options.metrics ?? ((jobId: number) => doneMetricsProgress(jobId));
    let nextJobId = 1;

    rpc.reply("getConfigBool", new Bool({ val: advanced }));
    rpc.reply("getUiSplit", jsonReply(options.split ?? DEFAULT_SPLIT));
    rpc.reply(
        "getGraphPreferences",
        new GraphPreferences({
            cardCountsSeparateInactive: false,
            browserLinksSupported: true,
            futureDueShowBacklog: false,
        }),
    );
    rpc.reply("setGraphPreferences", new Empty());
    rpc.reply("setAdvancedUi", new Empty());
    rpc.on("graphs", () => graphsResponse(advanced));
    rpc.on("totalKnowledge", () => (options.totalKnowledge ?? populatedTotalKnowledge)());
    rpc.on("reviewMetricsStart", () => metricsResponse(nextJobId++));
    rpc.on("reviewMetricsProgress", (body) => {
        const job = ReviewMetricsJob.fromBinary(body);
        return metricsResponse(job.jobId || 1);
    });
    rpc.reply("reviewMetricsCancel", new ReviewMetricsProgress());
    rpc.on("totalKnowledgeRwkvStart", (body) => {
        const request = TotalKnowledgeRwkvRequest.fromBinary(body);
        return new TotalKnowledgeRwkvProgress({
            state: RwkvState.DONE,
            jobId: request.curve ? 11 : 12,
            firstDay: -2,
            sumR: [1, 1.5, 2.5],
        });
    });
    rpc.on("totalKnowledgeRwkvProgress", (body) => {
        const job = TotalKnowledgeRwkvJob.fromBinary(body);
        return new TotalKnowledgeRwkvProgress({
            state: RwkvState.DONE,
            jobId: job.jobId || 11,
            firstDay: -2,
            sumR: [1, 1.5, 2.5],
        });
    });
    rpc.reply(
        "totalKnowledgeRwkvCancel",
        new TotalKnowledgeRwkvProgress({ state: RwkvState.DONE }),
    );

    return {
        setAdvanced(value: boolean) {
            advanced = value;
        },
        get advanced() {
            return advanced;
        },
    };
}

function deferred<T>() {
    let resolve!: (value: T) => void;
    let reject!: (reason?: unknown) => void;
    const promise = new Promise<T>((res, rej) => {
        resolve = res;
        reject = rej;
    });
    return { promise, resolve, reject };
}

function heading(page: Page, name: string) {
    return page.getByRole("heading", { name, exact: true });
}

function graphContainer(page: Page, name: string) {
    return page.locator("div.container", {
        has: heading(page, name),
    });
}

async function installBridgeSpy(page: Page): Promise<void> {
    await page.addInitScript(() => {
        const win = window as unknown as {
            __bridgeCalls: string[];
            bridgeCommand: unknown;
        };
        win.__bridgeCalls = [];
        win.bridgeCommand = (command: string) => win.__bridgeCalls.push(command);
    });
}

// ---------------------------------------------------------------------------
// Loading and error paths
// ---------------------------------------------------------------------------

test("true retention switches young, mature and all scopes and opens help", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: false });
    await page.goto("/graphs");
    await heading(page, "Retention");

    const retention = graphContainer(page, "Retention");
    const young = retention.getByRole("radio", { name: "Young" });
    const mature = retention.getByRole("radio", { name: "Mature" });
    const all = retention.getByRole("radio", { name: "All" });
    await expect(young).toBeVisible();
    await young.check();
    await expect(retention.locator("table")).toBeVisible();
    await mature.check();
    await expect(retention.locator("table")).toBeVisible();
    await all.check();
    await expect(retention.locator("table")).toBeVisible();
    const help = retention.getByRole("button").first();
    await help.click();
    const modal = page.locator(".modal.show");
    await expect(modal).toBeVisible();
    await modal.getByRole("button", { name: "OK" }).click();
    await expect(page.locator(".modal-backdrop")).toHaveCount(0);
});

test("graphs loading state shows spinner until the graphs response resolves", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    const graphsGate = deferred<GraphsResponse>();
    rpc.on("graphs", () => graphsGate.promise.then((message) => message.toBinary()));

    await page.goto("/graphs");

    await expect(page.locator(".spin.loading")).toBeVisible();
    await expect(heading(page, "Card Counts")).toHaveCount(0);

    graphsGate.resolve(populatedGraphsResponse(true));

    await expect(heading(page, "Card Counts")).toBeVisible();
    await expect(page.locator(".spin.loading")).toHaveCount(0);
});

test("graphs RPC error triggers alert and clears loading", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    rpc.on("graphs", () => ({ status: 500, text: "boom from graphs" }));
    const dialogs: string[] = [];
    page.on("dialog", async (dialog) => {
        dialogs.push(dialog.message());
        await dialog.dismiss();
    });

    await page.goto("/graphs");

    await expect.poll(() => dialogs.length).toBe(1);
    expect(dialogs[0]).toContain("boom from graphs");
    await expect(page.locator(".spin.loading")).toHaveCount(0);
    await expect(heading(page, "Today")).toHaveCount(0);
});

// ---------------------------------------------------------------------------
// Simple / Advanced UI mode and requested graph subsets
// ---------------------------------------------------------------------------

test("Simple mode requests and shows only its split graphs, then switching to Advanced shows all", async ({ page, rpc }) => {
    const mock = installGraphRpc(rpc, { advanced: false });
    rpc.on("setAdvancedUi", (body) => {
        mock.setAdvanced(Bool.fromBinary(body).val);
        return new Empty();
    });

    await page.goto("/graphs");

    await expect(heading(page, "Reviews")).toBeVisible();
    await expect(heading(page, "Card Counts")).toBeVisible();
    await expect(heading(page, "Retention")).toBeVisible();
    await expect(heading(page, "Today")).toHaveCount(0);
    await expect(heading(page, "Future Due")).toHaveCount(0);
    await expect(heading(page, "Total Knowledge")).toHaveCount(0);
    await expect(heading(page, "AUC-ROC")).toHaveCount(0);

    expect(rpc.callsTo("getConfigBool").length).toBeGreaterThanOrEqual(1);
    expect(ConfigKey_Bool.ADVANCED_UI).toBeGreaterThan(0);
    expect(rpc.callsTo("getUiSplit").length).toBe(1);
    expect(rpc.callsTo("totalKnowledge")).toHaveLength(0);
    expect(rpc.callsTo("reviewMetricsStart")).toHaveLength(0);

    const request = GraphsRequest.fromBinary(rpc.callsTo("graphs")[0]);
    expect(request.graphs).toEqual([
        Graph.REVIEWS,
        Graph.CARD_COUNTS,
        Graph.TRUE_RETENTION,
    ]);

    await page.getByRole("button", { name: "Advanced", exact: true }).click();

    await expect(heading(page, "Today")).toBeVisible();
    await expect(heading(page, "Total Knowledge")).toBeVisible();
    await expect(heading(page, "AUC-ROC")).toBeVisible();
    await expect.poll(() => rpc.callsTo("graphs").length).toBe(2);
    const advancedRequest = GraphsRequest.fromBinary(rpc.callsTo("graphs")[1]);
    expect(advancedRequest.graphs).toEqual([]);
    await expect.poll(() => rpc.callsTo("totalKnowledge").length).toBe(1);
    await expect.poll(() => rpc.callsTo("setAdvancedUi").length).toBe(1);

    // Switching back hides the Advanced-only graphs again.
    await page.getByRole("button", { name: "Simple", exact: true }).click();
    await expect(heading(page, "Card Counts")).toBeVisible();
    await expect(heading(page, "Total Knowledge")).toHaveCount(0);
    await expect.poll(() => rpc.callsTo("setAdvancedUi").length).toBe(2);
});

test("unavailable UI split falls back to showing all graphs in Simple mode", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: false });
    rpc.on("getUiSplit", () => ({ status: 500, text: "split unavailable" }));

    await page.goto("/graphs");

    await expect(heading(page, "Today")).toBeVisible();
    await expect(heading(page, "Card Counts")).toBeVisible();
    await expect(heading(page, "Reviews")).toBeVisible();
    await expect(heading(page, "Future Due")).toBeVisible();
    await expect(heading(page, "Total Knowledge")).toHaveCount(0);
    await expect(heading(page, "AUC-ROC")).toHaveCount(0);
    const request = GraphsRequest.fromBinary(rpc.callsTo("graphs")[0]);
    // Without the split, [] asks the backend for every graph.
    expect(request.graphs).toEqual([]);
});

// ---------------------------------------------------------------------------
// Populated and empty data
// ---------------------------------------------------------------------------

test("populated Advanced graphs render every major graph, tables, controls and prefs", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    await installBridgeSpy(page);

    await page.goto("/graphs");

    const titles = [
        "Today",
        "Future Due",
        "Calendar",
        "Reviews",
        "Card Counts",
        "Review Intervals",
        "Card Stability",
        "Card Difficulty",
        "Card Retrievability",
        "Total Knowledge",
        "AUC-ROC",
        "Calibration",
        "Universal Metric+ cross-comparison",
        "Retention",
        "Hourly Breakdown",
        "Answer Buttons",
        "Added",
    ];
    for (const title of titles) {
        await expect(heading(page, title)).toBeVisible();
    }
    // FSRS-7 hides Card Ease (spec ui.stats-one-algorithm).
    await expect(heading(page, "Card Ease")).toHaveCount(0);

    // Card Counts table has its data (1+2+0+3+4 = 10 cards).
    const counts = graphContainer(page, "Card Counts");
    await expect(counts.getByRole("row", { name: /Total.*10/ })).toBeVisible();

    // Total Knowledge data is drawn without the no-data overlay.
    const totalKnowledge = graphContainer(page, "Total Knowledge");
    await expect(totalKnowledge.getByText(/^Algorithm: /)).toBeVisible();
    const tkSvg = totalKnowledge
        .locator("svg")
        .filter({ has: page.locator(".total-knowledge") });
    await expect(tkSvg.locator(".no-data")).toHaveCount(0);
    await expect(tkSvg.locator(".total-knowledge path").first()).toBeAttached();

    // Retrievability table shows its computed metrics.
    const retrievability = graphContainer(page, "Card Retrievability");
    await expect(retrievability.getByText("Average retrievability")).toBeVisible();
    await expect(retrievability.getByText("Estimated total knowledge")).toBeVisible();

    // True retention table is rendered.
    const retention = graphContainer(page, "Retention");
    await expect(retention.locator("table")).toBeVisible();
    await expect(retention.locator("tbody tr").first()).toBeVisible();

    // Graph preferences: toggling Backlog and Separate inactive saves prefs.
    const futureDue = graphContainer(page, "Future Due");
    const backlog = futureDue.getByRole("checkbox", { name: "Backlog" });
    await expect(backlog).toBeVisible();
    await expect(backlog).not.toBeChecked();
    await backlog.check();
    await expect.poll(() => rpc.callsTo("setGraphPreferences").length).toBe(1);
    expect(
        GraphPreferences.fromBinary(rpc.callsTo("setGraphPreferences")[0])
            .futureDueShowBacklog,
    ).toBe(true);

    await counts.locator("input[type='checkbox']").check();
    await expect.poll(() => rpc.callsTo("setGraphPreferences").length).toBe(2);
    expect(
        GraphPreferences.fromBinary(rpc.callsTo("setGraphPreferences")[1])
            .cardCountsSeparateInactive,
    ).toBe(true);

    // Browser search link in Card Counts dispatches bridgeCommand.
    await counts.locator("button.search-link").first().click();
    await expect
        .poll(async () => {
            return page.evaluate(() => {
                return (window as unknown as { __bridgeCalls: string[] }).__bridgeCalls;
            });
        })
        .toEqual([expect.stringContaining("browserSearch: deck:current")]);

    // Total Knowledge Reviewed checkbox only redraws; it does not reload.
    const loadsBefore = rpc.callsTo("totalKnowledge").length;
    const reviewed = totalKnowledge.getByRole("checkbox", { name: "Reviewed" });
    await expect(reviewed).toBeChecked();
    await reviewed.uncheck();
    await expect(reviewed).not.toBeChecked();
    expect(rpc.callsTo("totalKnowledge")).toHaveLength(loadsBefore);

    // Search box change reloads graphs and Total Knowledge with the new search.
    const search = page.locator("#statisticsSearchText");
    await search.fill("tag:hard");
    await search.blur();
    await expect.poll(() => rpc.callsTo("graphs").length).toBeGreaterThanOrEqual(2);
    const lastGraphs = GraphsRequest.fromBinary(
        rpc.callsTo("graphs")[rpc.callsTo("graphs").length - 1],
    );
    expect(lastGraphs.search).toBe("tag:hard");
    await expect
        .poll(() => {
            return rpc
                .callsTo("totalKnowledge")
                .some(
                    (body) => TotalKnowledgeRequest.fromBinary(body).search === "tag:hard",
                );
        })
        .toBe(true);

    // Choosing "all history" requests days=0.
    await page.getByLabel("all history", { exact: true }).check();
    await expect
        .poll(() => {
            return rpc
                .callsTo("graphs")
                .some((body) => GraphsRequest.fromBinary(body).days === 0);
        })
        .toBe(true);
});

test("hovering over populated graphs triggers chart tooltips", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    await page.goto("/graphs");
    await expect(heading(page, "Today")).toBeVisible();
    await expect
        .poll(() => page.locator("div.container svg").count())
        .toBeGreaterThan(0);

    const titles = [
        "Future Due",
        "Calendar",
        "Reviews",
        "Card Counts",
        "Review Intervals",
        "Card Stability",
        "Card Difficulty",
        "Card Retrievability",
        "Total Knowledge",
        "AUC-ROC",
        "Calibration",
        "Universal Metric+ cross-comparison",
        "Hourly Breakdown",
        "Answer Buttons",
        "Added",
    ];
    for (const title of titles) {
        const container = graphContainer(page, title);
        const svgs = container.locator("svg");
        await expect.poll(() => svgs.count()).toBeGreaterThan(0);
        const count = await svgs.count();
        expect(count, title).toBeGreaterThan(0);
        for (let i = 0; i < count; i++) {
            const svg = svgs.nth(i);
            if (!(await svg.isVisible())) {
                continue;
            }
            await svg.scrollIntoViewIfNeeded();
            const box = await svg.boundingBox();
            if (!box || box.width < 2 || box.height < 2) {
                continue;
            }
            for (const fx of [0.2, 0.5, 0.8]) {
                for (const fy of [0.3, 0.7]) {
                    await page.mouse.move(
                        box.x + box.width * fx,
                        box.y + box.height * fy,
                    );
                }
            }
            await container.evaluate((root) => {
                for (const el of root.querySelectorAll("svg *")) {
                    const listeners = (el as any).__on as { type: string }[] | undefined;
                    const rect = el.getBoundingClientRect();
                    const init = {
                        bubbles: true,
                        clientX: rect.x + rect.width / 2,
                        clientY: rect.y + rect.height / 2,
                    };
                    const types = listeners?.length
                        ? [...new Set(listeners.map((entry) => entry.type))]
                        : ["mousemove", "mouseover", "mouseout", "mouseleave"];
                    for (const type of types) {
                        if (type.startsWith("mouse")) {
                            el.dispatchEvent(new MouseEvent(type, init));
                        }
                    }
                }
            });
        }
    }

    const answerRect = graphContainer(page, "Answer Buttons")
        .locator("g.hover-columns rect")
        .first();
    await expect(answerRect).toBeVisible();
    await answerRect.hover();
    const tooltip = page.locator(".tooltip").first();
    await expect(tooltip).toHaveCSS("opacity", "1");
    await expect(tooltip).not.toHaveText("");
});

test("empty graphs response renders no-data overlays instead of crashing", async ({ page, rpc }) => {
    installGraphRpc(rpc, {
        advanced: true,
        graphs: () => emptyGraphsResponse(true),
        metrics: () => emptyMetricsProgress(1),
        totalKnowledge: emptyTotalKnowledge,
    });

    await page.goto("/graphs");

    await expect(heading(page, "Card Counts")).toBeVisible();
    await expect(heading(page, "Reviews")).toBeVisible();
    await expect(heading(page, "Total Knowledge")).toBeVisible();
    await expect(heading(page, "AUC-ROC")).toBeVisible();
    await expect(heading(page, "Calibration")).toBeVisible();
    await expect(heading(page, "Universal Metric+ cross-comparison")).toBeVisible();

    // The data graphs have drawn their "No data" overlays.
    await expect(page.locator(".no-data text")).toHaveCount(14, { timeout: 10_000 });
    await expect(page.getByText("NO DATA").first()).toBeVisible();
    await expect(
        graphContainer(page, "Today").getByText(/No cards have been studied today/i),
    ).toBeVisible();

    // Card Counts still renders a zero total.
    await expect(
        graphContainer(page, "Card Counts").getByRole("row", { name: /Total.*0/ }),
    ).toBeVisible();

    // The metrics unavailable notes are present, never another algorithm's data.
    const roc = graphContainer(page, "AUC-ROC");
    await expect(roc.locator(".description .note").first()).toBeVisible();
});

test("FSRS-disabled graphs show Card Ease and can show RWKV pending Retrievability", async ({ page, rpc }) => {
    const rwkv = populatedGraphsResponse(true);
    rwkv.fsrs = false;
    rwkv.schedulingAlgorithm = SchedulingAlgorithm.RWKV_CURVE;
    rwkv.retrievability = new GraphsResponse_Retrievability({
        retrievability: {},
        average: 0,
        sumByCard: 0,
        sumByNote: 0,
        rwkv: new GraphsResponse_Retrievability_Series({
            retrievability: { 75: 1, 85: 2 },
            average: 82,
            sumByCard: 2,
            sumByNote: 2,
        }),
        rwkvPending: true,
    });
    installGraphRpc(rpc, { advanced: true, graphs: () => rwkv });

    await page.goto("/graphs");

    await expect(heading(page, "Card Ease")).toBeVisible();
    await expect(heading(page, "Card Difficulty")).toHaveCount(0);
    await expect(heading(page, "Card Stability")).toHaveCount(0);
    const retrievability = graphContainer(page, "Card Retrievability");
    await expect(retrievability).toBeVisible();
    await expect(page.getByText(/Calculating/)).toHaveCount(1);
});

// ---------------------------------------------------------------------------
// Total Knowledge states
// ---------------------------------------------------------------------------

test("Total Knowledge shows Calculating while loading, then data", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    const gate = deferred<TotalKnowledgeResponse>();
    rpc.on("totalKnowledge", () => gate.promise.then((message) => message.toBinary()));

    await page.goto("/graphs");

    const totalKnowledge = graphContainer(page, "Total Knowledge");
    await expect(heading(page, "Total Knowledge")).toBeVisible();
    await expect(page.getByText(/Calculating/)).toHaveCount(1);

    gate.resolve(populatedTotalKnowledge());

    await expect(page.getByText(/Calculating/)).toHaveCount(0);
    await expect(totalKnowledge.getByText(/^Algorithm: /)).toBeVisible();
    await expect(
        totalKnowledge
            .locator("svg")
            .filter({ has: page.locator(".total-knowledge") })
            .locator(".no-data"),
    ).toHaveCount(0);
});

test("Total Knowledge RWKV polls from COMPUTING to DONE with clock control", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    rpc.on(
        "totalKnowledge",
        () =>
            new TotalKnowledgeResponse({
                algorithm: SchedulingAlgorithm.RWKV_CURVE,
                firstDay: -2,
                reviewedCards: [1, 2, 4],
                sumR: [],
            }),
    );
    let rwkvRequest: TotalKnowledgeRwkvRequest | undefined;
    rpc.on("totalKnowledgeRwkvStart", (body) => {
        rwkvRequest = TotalKnowledgeRwkvRequest.fromBinary(body);
        return new TotalKnowledgeRwkvProgress({
            state: RwkvState.COMPUTING,
            jobId: 7,
            firstDay: -2,
            sumR: [1],
        });
    });
    let progressCalls = 0;
    rpc.on("totalKnowledgeRwkvProgress", (body) => {
        const job = TotalKnowledgeRwkvJob.fromBinary(body);
        expect(job.jobId).toBe(7);
        progressCalls += 1;
        if (progressCalls === 1) {
            return new TotalKnowledgeRwkvProgress({
                state: RwkvState.COMPUTING,
                jobId: 7,
                firstDay: -2,
                sumR: [1, 1.5],
            });
        }
        return new TotalKnowledgeRwkvProgress({
            state: RwkvState.DONE,
            jobId: 7,
            firstDay: -2,
            sumR: [1, 1.5, 2.5],
        });
    });
    await page.clock.install({ time: new Date("2025-01-01T00:00:00Z") });
    await page.clock.pauseAt(new Date("2025-01-01T00:00:01Z"));
    await page.goto("/graphs");

    const totalKnowledge = graphContainer(page, "Total Knowledge");
    const sweep = totalKnowledge
        .locator("svg")
        .filter({ has: page.locator(".total-knowledge") })
        .locator(".total-knowledge-sweep");
    await expect(page.getByText(/Calculating/)).toHaveCount(1);
    await expect.poll(() => rpc.callsTo("totalKnowledgeRwkvStart").length).toBe(1);
    expect(rwkvRequest?.search).toBe("deck:current");
    expect(rwkvRequest?.curve).toBe(true);
    await expect(totalKnowledge.locator(".computing")).toHaveText(/Calculating/);
    await expect(sweep).toHaveCount(1);
    const initialSweepX = await sweep.getAttribute("x1");

    await page.clock.fastForward(500);
    await expect.poll(() => progressCalls).toBe(1);
    await expect.poll(async () => (await sweep.getAttribute("x1")) !== initialSweepX).toBe(true);
    await expect(totalKnowledge.locator(".computing")).toHaveText(/Calculating/);

    await page.clock.fastForward(500);
    await expect.poll(() => progressCalls).toBe(2);
    await expect(totalKnowledge.locator(".computing")).toHaveCount(0);
    await expect(sweep).toHaveCount(0);
});

test("Total Knowledge shows RPC failure and RWKV failure in the overlay", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    rpc.on(
        "totalKnowledge",
        () =>
            new TotalKnowledgeResponse({
                algorithm: SchedulingAlgorithm.RWKV_CURVE,
                firstDay: -2,
                reviewedCards: [1, 2, 4],
                sumR: [],
            }),
    );
    rpc.on("totalKnowledgeRwkvStart", () => ({
        status: 500,
        text: "rwkv worker exploded",
    }));

    await page.goto("/graphs");

    const totalKnowledge = graphContainer(page, "Total Knowledge");
    await expect(totalKnowledge.getByText(/rwkv worker exploded/)).toBeVisible();
});

test("Total Knowledge RPC error is displayed without an alert dialog", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    rpc.on("totalKnowledge", () => ({ status: 500, text: "knowledge unavailable" }));
    const dialogs: string[] = [];
    page.on("dialog", async (dialog) => {
        dialogs.push(dialog.message());
        await dialog.dismiss();
    });

    await page.goto("/graphs");

    const totalKnowledge = graphContainer(page, "Total Knowledge");
    await expect(totalKnowledge.getByText(/knowledge unavailable/)).toBeVisible();
    expect(dialogs).toEqual([]);
});

// ---------------------------------------------------------------------------
// Model-quality metrics (ROC / Calibration / UM+)
// ---------------------------------------------------------------------------

test("model metrics show Calculating while COMPUTING then DONE graphs after polling", async ({ page, rpc }) => {
    installGraphRpc(rpc, { advanced: true });
    let starts = 0;
    const startRequests: ReviewMetricsRequest[] = [];
    rpc.on("reviewMetricsStart", (body) => {
        startRequests.push(ReviewMetricsRequest.fromBinary(body));
        starts += 1;
        return new ReviewMetricsProgress({
            state: MetricsState.COMPUTING,
            jobId: 100 + starts,
        });
    });
    let progressCalls = 0;
    rpc.on("reviewMetricsProgress", (body) => {
        const job = ReviewMetricsJob.fromBinary(body);
        progressCalls += 1;
        return doneMetricsProgress(job.jobId);
    });
    await installClock(page);
    await page.goto("/graphs");

    const roc = graphContainer(page, "AUC-ROC");
    const calibration = graphContainer(page, "Calibration");
    const umPlus = graphContainer(page, "Universal Metric+ cross-comparison");
    await expect
        .poll(async () => page.getByText(/Calculating/).count())
        .toBeGreaterThanOrEqual(6);
    await expect.poll(() => starts).toBe(3);
    expect(
        startRequests.every((r) => r.search === "deck:current" && r.days === 365),
    ).toBe(true);

    await page.clock.fastForward(500);
    await expect.poll(() => progressCalls).toBe(3);
    await expect(page.getByText(/Calculating/)).toHaveCount(0);

    // ROC curves and legend with AUC values.
    await expect(roc.locator(".roc-curve path")).toHaveCount(4);
    await expect(roc.getByText(/FSRS-7.*AUC=/)).toBeVisible();
    await expect(roc.getByText(/Random chance, AUC=/)).toBeVisible();

    // Calibration tiles for FSRS-7 (70.0% / 75.0% / 10) and chooser options.
    const tiles = calibration.locator(".tile .value");
    await expect(tiles).toHaveCount(3);
    await expect(tiles.nth(0)).toHaveText("70%");
    await expect(tiles.nth(1)).toHaveText("75%");
    await expect(tiles.nth(2)).toHaveText("10");
    await expect(calibration.locator("select option")).toHaveCount(3);

    // UM+ select and legend are populated.
    await expect(umPlus.locator("select option")).toHaveCount(3);
    await expect(umPlus.locator(".legend > span")).toHaveCount(2);
    await expect(umPlus.locator("svg .um-plus-drawing .um-plus-a")).toHaveCount(1);
    await expect(umPlus.locator("svg .um-plus-drawing .um-plus-b")).toHaveCount(1);
});

test("model metrics FAILED state shows its error text", async ({ page, rpc }) => {
    installGraphRpc(rpc, {
        advanced: true,
        metrics: () =>
            new ReviewMetricsProgress({
                state: MetricsState.FAILED,
                error: "metrics computation failed",
                series: [],
            }),
    });

    await page.goto("/graphs");

    for (
        const title of [
            "AUC-ROC",
            "Calibration",
            "Universal Metric+ cross-comparison",
        ]
    ) {
        const container = graphContainer(page, title);
        await expect(container.getByText("metrics computation failed")).toBeVisible();
        await expect(page.getByText(/Calculating/)).toHaveCount(0);
    }
});
