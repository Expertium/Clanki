// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { CongratsInfoResponse } from "@generated/anki/scheduler_pb";

import { expect, test } from "./fixtures";

test.describe("mocked state harness", () => {
    test("serves mocked RPC replies and records calls", async ({ page, rpc }) => {
        rpc.reply("congratsInfo", new CongratsInfoResponse({ learnRemaining: 3 }));
        await page.goto("/congrats");

        await expect(page.locator(".congrats h1")).toBeVisible();
        expect(rpc.callsTo("congratsInfo").length).toBeGreaterThan(0);
    });

    test("fetches i18n resources on every page load", async ({ page, rpc }) => {
        rpc.reply("congratsInfo", new CongratsInfoResponse());
        await page.goto("/congrats");
        await expect(page.locator(".congrats h1")).toBeVisible();
        const initialFetches = rpc.callsTo("i18nResources").length;
        await page.reload();
        await expect(page.locator(".congrats h1")).toBeVisible();

        await expect
            .poll(() => rpc.callsTo("i18nResources").length)
            .toBeGreaterThan(initialFetches);
    });
});
