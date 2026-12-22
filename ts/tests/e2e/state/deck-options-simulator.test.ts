// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { Progress } from "@generated/anki/collection_pb";
import {
    ComputeOptimalRetentionResponse,
    SimulateFsrsPresetWorkload,
    SimulateFsrsReviewResponse,
    SimulateFsrsWorkloadResponse,
} from "@generated/anki/scheduler_pb";

import { openDeckOptions, setupDeckOptionsBackend } from "./deck-options-helpers";
import { expect, test } from "./fixtures";

function reviewResponse() {
    return new SimulateFsrsReviewResponse({
        dailyTimeCost: [12, 20, 25, 22],
        dailyReviewCount: [0, 2, 4, 5],
        dailyNewCount: [1, 1, 1, 0],
        accumulatedKnowledgeAcquisition: [4, 10, 18, 27],
    });
}

function workloadResponse() {
    const r = 3;
    const s = 2;
    return new SimulateFsrsWorkloadResponse({
        cost: { 1: 1, 30: 20, 90: 25, 180: 22 },
        memorized: { 1: 1, 30: 0.5, 90: 2, 180: 4 },
        weightedMemorized: { 1: 0.1, 30: 0.2, 90: 0.7, 180: 1.2 },
        reviewCount: { 1: 1, 30: 10, 90: 15, 180: 12 },
        reviewlessEndMemorized: 0.4,
        reviewlessEndWeightedMemorized: 0.15,
        reviewTimeRBucketCount: r,
        reviewTimeSBucketCount: s,
        reviewTimeAgainSeconds: Array.from({ length: r * s }, (_, i) => 4 + i * 0.5),
        reviewTimeHardSeconds: Array.from({ length: r * s }, (_, i) => 3 + i * 0.4),
        reviewTimeGoodSeconds: Array.from({ length: r * s }, (_, i) => 2 + i * 0.3),
        reviewTimeEasySeconds: Array.from({ length: r * s }, (_, i) => 1.2 + i * 0.2),
        reviewTimeSampleCounts: [10, 20, 5, 30, 8, 12],
        reviewTimeAgainCoeffs: [1, 2, 3, 4, 5],
        reviewTimeHardCoeffs: [1.1, 2.1, 3.1, 4.1, 5.1],
        reviewTimeGoodCoeffs: [0.9, 1.9, 2.9, 3.9, 4.9],
        reviewTimeEasyCoeffs: [0.8, 1.8, 2.8, 3.8, 4.8],
        reviewTimeGradeWeights: [0.2, 0.3, 0.35, 0.15],
        reviewTimeTransitionProbs: Array.from(
            { length: 16 },
            (_, i) => (i % 5) / 10 + 0.05,
        ),
        reviewTimeTransitionCounts: Array.from({ length: 16 }, (_, i) => i + 1),
        reviewTimeSuccessGradeProbs: [0.2, 0.5, 0.3, 0.1, 0.6, 0.3, 0.15, 0.55, 0.3],
        reviewTimeSuccessGradeCounts: [12, 22, 6],
        presetWorkload: [
            new SimulateFsrsPresetWorkload({
                name: "Default",
                cost: { 1: 1, 30: 10, 90: 12, 180: 11 },
                memorized: { 1: 1, 30: 0.3, 90: 1, 180: 2 },
                weightedMemorized: { 1: 0.05, 30: 0.15, 90: 0.4, 180: 0.7 },
                reviewCount: { 1: 1, 30: 5, 90: 8, 180: 6 },
                learnCount: { 1: 2, 30: 1, 90: 0, 180: 0 },
                reviewlessEndMemorized: { 30: 0.2 },
                reviewlessEndWeightedMemorized: { 30: 0.08 },
            }),
            new SimulateFsrsPresetWorkload({
                name: "Other",
                cost: { 1: 1, 30: 12, 90: 14, 180: 13 },
                memorized: { 1: 1, 30: 0.7, 90: 1.5, 180: 2.5 },
                weightedMemorized: { 1: 0.05, 30: 0.25, 90: 0.5, 180: 0.9 },
                reviewCount: { 1: 1, 30: 6, 90: 9, 180: 7 },
                learnCount: { 1: 1, 30: 0, 90: 0, 180: 0 },
            }),
        ],
    });
}

test("fsrs simulator runs review simulation and covers graph controls", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, { advancedUi: true });
    rpc.reply("latestProgress", new Progress());
    rpc.reply("simulateFsrsReview", reviewResponse());
    rpc.reply(
        "computeOptimalRetention",
        new ComputeOptimalRetentionResponse({ optimalRetention: 0.94 }),
    );
    await openDeckOptions(page);
    await page.getByRole("button", { name: /FSRS Simulator/i }).click();
    const modal = page.locator(".modal.show");
    await expect(modal).toBeVisible();

    await modal.getByRole("button", { name: "Simulate", exact: true }).click();
    await expect.poll(() => rpc.callsTo("simulateFsrsReview").length).toBe(1);
    await expect(modal.locator("svg .legend")).toContainText("#1");

    for (const name of ["Reviews", "Time", "Memorized"]) {
        await modal.getByRole("radio", { name }).check();
    }

    const details = modal.locator("details");
    await details.nth(0).locator("summary").click();
    await details.nth(1).locator("summary").click();
    const smooth = modal.getByRole("checkbox", { name: "Smooth graph" });
    await smooth.click();
    await smooth.click();
    const leeches = modal.getByRole("checkbox", { name: "Suspend leeches" });
    await leeches.click();
    await leeches.click();

    const svg = modal.locator(".svg-container svg");
    const box = await svg.boundingBox();
    if (box) {
        for (const fraction of [0.4, 0.6, 0.8, 0.2]) {
            await page.mouse.move(
                box.x + box.width * fraction,
                box.y + box.height * (0.3 + fraction * 0.2),
            );
        }
    }
    await svg.dispatchEvent("mouseleave");
    await svg.evaluate((element) => {
        const fire = (target: Element, type: string) => {
            target.dispatchEvent(
                new MouseEvent(type, {
                    bubbles: true,
                    clientX: 10,
                    clientY: 10,
                }),
            );
        };
        for (const rect of element.querySelectorAll(".hover-columns rect")) {
            fire(rect, "mousemove");
            fire(rect, "mouseout");
        }
        const legendItem = element.querySelector(".legend g");
        if (legendItem) {
            fire(legendItem, "mousemove");
            fire(legendItem, "mouseout");
            fire(legendItem, "click");
        }
    });

    page.once("dialog", (dialog) => dialog.accept());
    await modal.getByRole("button", { name: /save.*preset/i }).click();
    await modal.getByRole("button", { name: /clear/i }).click();

    // Hidden legacy "compute optimal retention" control is still reachable
    // programmatically; verify its progress/result path too.
    await modal
        .locator("div[style*='display:none'] button")
        .evaluate((el) => (el as HTMLButtonElement).click());
    await expect.poll(() => rpc.callsTo("computeOptimalRetention").length).toBe(1);

    await modal.locator(".btn-close").click();
    await expect(modal).not.toBeVisible();
});

test("fsrs workload simulator renders matrix, preset split and all subgraphs", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, { advancedUi: true, subtreeConfigIds: [1n, 2n] });
    rpc.reply("latestProgress", new Progress());
    rpc.reply("simulateFsrsWorkload", workloadResponse());
    await openDeckOptions(page);
    await page.getByRole("button", { name: /Help Me Decide/i }).click();
    const modal = page.locator(".modal.show");
    await expect(modal).toBeVisible();

    await modal.getByRole("button", { name: "Simulate", exact: true }).click();
    await expect
        .poll(() => rpc.callsTo("simulateFsrsWorkload").length)
        .toBeGreaterThan(0);
    const matrixDetails = modal.locator("details.review-time-matrix");
    await matrixDetails.locator("summary").click();
    await expect(matrixDetails).toHaveAttribute("open", "");
    await expect(modal.locator(".review-time-matrix-table").first()).toBeVisible();
    await expect(modal.locator(".review-time-line").first()).toBeVisible();
    const advancedDetails = modal.locator("details").filter({ hasText: "Advanced Settings" });
    await advancedDetails.locator("summary").click();
    await expect(advancedDetails).toHaveAttribute("open", "");
    const split = modal.getByRole("checkbox", { name: "Split by active preset" });
    await expect(split).not.toBeChecked();
    await split.click();
    await expect(split).toBeChecked();
    for (const radio of await modal.locator("input[type=radio]").all()) {
        await radio.check();
    }
    const svg = modal.locator(".svg-container svg");
    const box = await svg.boundingBox();
    if (box) {
        await page.mouse.move(box.x + box.width * 0.5, box.y + box.height * 0.5);
    }
    const callsBeforeSecondSimulation = rpc.callsTo("simulateFsrsWorkload").length;
    await modal.getByRole("button", { name: "Simulate", exact: true }).click();
    await expect
        .poll(() => rpc.callsTo("simulateFsrsWorkload").length)
        .toBeGreaterThan(callsBeforeSecondSimulation);
    await modal.getByRole("button", { name: /clear/i }).click();
    await modal.locator(".btn-close").click();
});
