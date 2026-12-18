// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

/**
 * Regression for #107: while the RWKV curve is still being computed, the
 * card-info page must ask again on its own instead of staying on the pending
 * message until the user reopens the page.
 */

import { DeckConfigsForUpdate_SchedulingAlgorithm as SchedulingAlgorithm } from "@generated/anki/deck_config_pb";
import { CardStatsResponse } from "@generated/anki/stats_pb";

import { expect, test } from "./fixtures";

test("card info retries cardStats while the RWKV curve is pending", async ({ page }) => {
    let requests = 0;
    await page.route("**/_anki/cardStats", async (route) => {
        requests++;
        const response = new CardStatsResponse({
            advancedUi: true,
            schedulingAlgorithm: SchedulingAlgorithm.RWKV_CURVE,
            memoryState: { stability: 1, difficulty: 5 },
            rwkvCurve: requests === 1
                ? { pending: true }
                : { pending: false, s90: 1, currentRecall: 0.9 },
        });
        await route.fulfill({
            status: 200,
            contentType: "application/octet-stream",
            body: Buffer.from(response.toBinary()),
        });
    });

    await page.goto("/card-info/999999");
    await expect(page.getByRole("cell", { name: "Calculating…" })).toBeVisible();
    await expect.poll(() => requests, { timeout: 5_000 }).toBeGreaterThanOrEqual(2);
    await expect(page.getByRole("cell", { name: "Calculating…" })).toHaveCount(0);
    await expect(page.getByRole("cell", { name: "90%" })).toBeVisible();
});
