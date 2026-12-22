// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { CongratsInfoResponse } from "@generated/anki/scheduler_pb";

import { expect, installClock, test } from "./fixtures";

const baseInfo = {
    secsUntilNextLearn: 3600,
    learnRemaining: 4,
    reviewRemaining: false,
    newRemaining: false,
    bridgeCommandsSupported: true,
    haveSchedBuried: false,
    haveUserBuried: false,
    isFilteredDeck: false,
    deckDescription: "",
};

test.describe("congrats page states", () => {
    test("shows next learn, review/new limits, buried, custom study and description", async ({ page, rpc }) => {
        rpc.reply(
            "congratsInfo",
            new CongratsInfoResponse({
                ...baseInfo,
                reviewRemaining: true,
                newRemaining: true,
                haveUserBuried: true,
                deckDescription: "<b>Deck notes</b>",
            }),
        );
        await page.goto("/congrats");

        const congrats = page.locator(".congrats");
        await expect(congrats.locator("h1")).toBeVisible();
        await expect(congrats.locator("p")).toHaveCount(5);
        await expect(congrats.locator(".description")).toContainText("Deck notes");
        await expect(congrats.locator("a")).toHaveCount(2);
        await expect(congrats.locator("a[href*='bridgeCommand']")).toHaveCount(2);
    });

    test("hides next-learn text once the next day is reached", async ({ page, rpc }) => {
        rpc.reply(
            "congratsInfo",
            new CongratsInfoResponse({
                ...baseInfo,
                secsUntilNextLearn: 86400,
                learnRemaining: 0,
                bridgeCommandsSupported: false,
            }),
        );
        await page.goto("/congrats");

        await expect(page.locator(".congrats h1")).toBeVisible();
        await expect(page.locator(".congrats p").first()).toHaveText("");
        await expect(page.locator(".congrats p")).toHaveCount(1);
    });

    test("suppresses bridge links when unsupported or filtered", async ({ page, rpc }) => {
        rpc.reply(
            "congratsInfo",
            new CongratsInfoResponse({
                ...baseInfo,
                bridgeCommandsSupported: false,
                haveSchedBuried: true,
                isFilteredDeck: false,
            }),
        );
        await page.goto("/congrats");

        await expect(page.locator(".congrats h1")).toBeVisible();
        await expect(page.locator(".congrats a")).toHaveCount(0);

        rpc.reply(
            "congratsInfo",
            new CongratsInfoResponse({
                ...baseInfo,
                bridgeCommandsSupported: true,
                haveSchedBuried: true,
                isFilteredDeck: true,
            }),
        );
        await page.reload();

        // Buried cards are still actionable, but custom study is hidden for filtered decks.
        await expect(page.locator(".congrats a")).toHaveCount(1);
    });

    test("empty state with no description or remaining limits", async ({ page, rpc }) => {
        rpc.reply(
            "congratsInfo",
            new CongratsInfoResponse({
                ...baseInfo,
                learnRemaining: 0,
                bridgeCommandsSupported: false,
            }),
        );
        await page.goto("/congrats");

        await expect(page.locator(".congrats")).toBeVisible();
        await expect(page.locator(".congrats .description")).toHaveCount(0);
        await expect(page.locator(".congrats p")).toHaveCount(1);
    });

    test("refreshes after 60s and keeps content on refresh failure", async ({ page, rpc }) => {
        let calls = 0;
        rpc.on("congratsInfo", () => {
            calls += 1;
            if (calls === 1) {
                return new CongratsInfoResponse({ ...baseInfo, reviewRemaining: true });
            }
            if (calls === 2) {
                return { status: 500, text: "failed" };
            }
            return new CongratsInfoResponse({
                ...baseInfo,
                learnRemaining: 0,
                newRemaining: true,
            });
        });
        await installClock(page);
        await page.goto("/congrats");

        await expect(page.locator(".congrats p")).toHaveCount(3);
        await page.clock.fastForward(60_000);
        await expect.poll(() => calls).toBe(2);
        await expect(page.locator(".congrats p")).toHaveCount(3);

        await page.clock.fastForward(60_000);
        await expect.poll(() => calls).toBeGreaterThanOrEqual(3);
        await expect(page.locator(".congrats p")).toHaveCount(3);
        await expect(page.locator(".congrats p").nth(1)).toContainText("daily limit");
    });
});
