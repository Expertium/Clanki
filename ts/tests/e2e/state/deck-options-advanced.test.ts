// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { Progress } from "@generated/anki/collection_pb";
import { DeckConfigsForUpdate_SchedulingAlgorithm } from "@generated/anki/deck_config_pb";
import { GetRetentionWorkloadResponse, UpdateDeckConfigsRequest } from "@generated/anki/deck_config_pb";
import { Empty } from "@generated/anki/generic_pb";
import { EvaluateParamsResponse } from "@generated/anki/scheduler_pb";
import { openDeckOptions, setupDeckOptionsBackend } from "./deck-options-helpers";
import { expect, test } from "./fixtures";

test.describe("deck options advanced coverage", () => {
    test("rwkv instant options cover switches, help and maintenance", async ({ page, rpc }) => {
        setupDeckOptionsBackend(rpc, {
            advancedUi: true,
            schedulingAlgorithm: DeckConfigsForUpdate_SchedulingAlgorithm.RWKV_INSTANT,
        });
        rpc.reply("forceBuildRwkvStateCache", new Empty());
        rpc.reply("recomputeRwkvCalibrationData", new Empty());

        await openDeckOptions(page);
        const root = page.locator(".deck-options-page");

        await expect(root.getByText("Review Queue — RWKV-Instant")).toBeVisible();

        const sameDay = root.getByRole("checkbox", {
            name: "Allow a card to repeat on the same day",
        });
        await sameDay.click();
        await expect(
            root.locator("div.setting-title", {
                hasText: "Minimum other reviews before a repeat",
            }),
        ).toBeVisible();
        await expect(
            root.locator("div.setting-title", {
                hasText: "Minimum seconds before a repeat",
            }),
        ).toBeVisible();

        await root
            .locator("div.setting-title", {
                hasText: "Allow a card to repeat on the same day",
            })
            .click();
        const help = page.locator(".modal.show");
        await expect(help).toBeVisible();
        await help.getByRole("button", { name: "OK" }).click();
        await expect(help).toBeHidden();

        await root
            .getByRole("checkbox", { name: "Use faster, approximate queue updates" })
            .click();
        await root
            .getByRole("checkbox", {
                name: "Update the RWKV-Instant queue after reviewing",
            })
            .click();
        await expect(
            root.locator("div.setting-title", {
                hasText: "Update the RWKV-Instant queue every",
            }),
        ).toBeVisible();

        await root.getByRole("button", { name: "Read Review History Again" }).click();
        await root.getByRole("button", { name: "Prepare Stats Graphs" }).click();

        await expect.poll(() => rpc.callsTo("forceBuildRwkvStateCache").length).toBe(1);
        await expect
            .poll(() => rpc.callsTo("recomputeRwkvCalibrationData").length)
            .toBe(1);
        await expect.poll(() => rpc.callsTo("updateDeckConfigs").length).toBe(2);
    });

    test("steps inputs edit, revert and save parsed values", async ({ page, rpc }) => {
        setupDeckOptionsBackend(rpc, { advancedUi: true });
        await openDeckOptions(page);
        const root = page.locator(".deck-options-page");

        const stepInputs = root.locator("input[type=text]");
        const values = await stepInputs.evaluateAll((els) => els.map((el) => (el as HTMLInputElement).value));
        const learningInput = stepInputs.nth(values.indexOf("1m 10m"));
        await expect(learningInput).toHaveValue("1m 10m");
        await learningInput.fill("1m 5m 10m");
        await learningInput.blur();

        const relearnInput = stepInputs.nth(values.indexOf("10m"));
        await expect(relearnInput).toHaveValue("10m");
        await relearnInput.fill("10m 1h");
        await relearnInput.blur();

        const relearnRow = relearnInput.locator(
            "xpath=ancestor::div[contains(@class,'row')][1]",
        );
        const revertBadge = relearnRow.locator(".badge").first();
        await expect(revertBadge).toBeVisible();
        await revertBadge.click();
        const revertItem = page.locator(".dropdown-item").first();
        await expect(revertItem).toBeVisible();
        await revertItem.click();
        await expect(relearnInput).toHaveValue("10m");
        await expect(revertBadge).toBeHidden();
        await relearnInput.fill("10m 1h");
        await relearnInput.blur();

        await page.getByRole("button", { name: "Save", exact: true }).click();
        await expect
            .poll(() => rpc.callsTo("updateDeckConfigsAndClose").length)
            .toBe(1);
        const req = UpdateDeckConfigsRequest.fromBinary(
            rpc.callsTo("updateDeckConfigsAndClose")[0],
        );
        expect(req.configs[0].config?.learnSteps).toEqual([1, 5, 10]);
        expect(req.configs[0].config?.relearnSteps).toEqual([10, 60]);
    });

    test("fsrs advanced options cover optimize, health and parameter controls", async ({ page, rpc }) => {
        setupDeckOptionsBackend(rpc, {
            advancedUi: true,
            config: { fsrsParams7: Array(34).fill(0.12) },
        });
        rpc.reply(
            "evaluateParams",
            new EvaluateParamsResponse({ logLoss: 0.3123, rmseBins: 0.0456 }),
        );
        rpc.reply(
            "getRetentionWorkload",
            new GetRetentionWorkloadResponse({ costs: { 80: 0.75, 90: 1 } }),
        );
        rpc.reply("latestProgress", new Progress());

        await openDeckOptions(page);
        const root = page.locator(".deck-options-page");

        const retentionRow = root
            .locator(".row")
            .filter({ has: page.getByText("Desired retention", { exact: true }) })
            .filter({ has: page.locator("input[type=\"number\"]") })
            .first();
        const retentionInput = retentionRow.locator("input[type=\"number\"]").first();
        await retentionInput.fill("80");
        await retentionInput.blur();
        await expect
            .poll(() => rpc.callsTo("getRetentionWorkload").length)
            .toBeGreaterThan(0);

        await root.locator("div.setting-title", { hasText: "FSRS parameters" }).click();
        const help = page.locator(".modal.show");
        await expect(help).toBeVisible();
        await help.getByRole("button", { name: "Algorithm" }).click();
        await help.getByRole("button", { name: "FSRS parameters" }).click();
        await help.getByRole("button", { name: "OK" }).click();
        await expect(help).toBeHidden();

        await root.getByRole("button", { name: "Optimize All Presets" }).click();
        await expect.poll(() => rpc.callsTo("updateDeckConfigs").length).toBe(1);

        const dialogPromise = page.waitForEvent("dialog");
        await root.getByRole("button", { name: "Check Health" }).click();
        await expect.poll(() => rpc.callsTo("evaluateParams").length).toBe(1);
        const dialog = await dialogPromise;
        expect(dialog.message()).toContain("Log loss: 0.3123");
        await dialog.accept();

        const paramsButton = root.getByRole("button", { name: "FSRS Parameters" });
        await paramsButton.evaluate((el) => {
            const button = el as HTMLElement;
            button.click();
            button.click();
            button.click();
        });
        const paramsInput = root.locator("textarea").first();
        await expect(paramsInput).toBeEnabled();
        await paramsInput.fill(Array(34).fill(0.2).join(", "));
        await paramsInput.blur();
        let savePrompt = "";
        page.once("dialog", async (dialog) => {
            savePrompt = dialog.message();
            await dialog.accept();
        });
        await root
            .getByRole("button", { name: "FSRS Simulator (Experimental)" })
            .click();
        expect(savePrompt).toContain("save");
    });
});
