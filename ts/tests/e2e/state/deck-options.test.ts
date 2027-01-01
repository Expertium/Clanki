// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import {
    DeckConfigsForUpdate_SchedulingAlgorithm,
    UpdateDeckConfigsMode,
    UpdateDeckConfigsRequest,
} from "@generated/anki/deck_config_pb";
import { DeckId } from "@generated/anki/decks_pb";
import { Bool, Empty } from "@generated/anki/generic_pb";
import type { Page } from "@playwright/test";
import { defaultSimpleItems, openDeckOptions, setupDeckOptionsBackend } from "./deck-options-helpers";
import { expect, test } from "./fixtures";

async function openSaveMenu(page: Page) {
    await page.locator("button.chevron").click();
}

test("simple mode shows the curated settings and hides advanced ones", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    const root = page.locator(".deck-options-page");
    await expect(root).toHaveClass(/\bsimple\b/);
    const titles = page.locator(".setting-title");
    await expect(titles.filter({ hasText: "New cards/day" }).first()).toBeVisible();
    await expect(titles.filter({ hasText: "Learning steps" })).toHaveCount(0);
    await expect(page.locator(".select-container")).toContainText("My Preset");
});

test("advanced mode shows the per-topic sections", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, { advancedUi: true });
    await openDeckOptions(page);
    const root = page.locator(".deck-options-page");
    await expect(root).not.toHaveClass(/\bsimple\b/);
    const titles = page.locator(".setting-title");
    await expect(titles.filter({ hasText: "Learning steps" }).first()).toBeVisible();
    await expect(titles.filter({ hasText: "New cards/day" }).first()).toBeVisible();
    await expect(
        titles.filter({ hasText: "Hide related cards until tomorrow" }).first(),
    ).toBeVisible();
});

test("simple mode can show extra settings from the ui split", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, { simpleItems: defaultSimpleItems({ all: true }) });
    await openDeckOptions(page);
    await expect(page.locator(".deck-options-page")).toHaveClass(/\bsimple\b/);
    const titles = page.locator(".setting-title");
    await expect(titles.filter({ hasText: "Learning steps" }).first()).toBeVisible();
});

test("simple mode shows all settings when the ui split is missing", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, { simpleItems: null });
    await openDeckOptions(page);
    await expect(page.locator(".deck-options-page")).toHaveClass(/\bsimple\b/);
    const titles = page.locator(".setting-title");
    await expect(titles.filter({ hasText: "Learning steps" }).first()).toBeVisible();
});

test("switching to advanced mode updates the backend", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    rpc.reply("setAdvancedUi", new Empty());
    await openDeckOptions(page);
    await page.getByRole("button", { name: "Advanced", exact: true }).click();
    await expect(page.locator(".deck-options-page")).not.toHaveClass(/\bsimple\b/);
    await expect.poll(() => rpc.callsTo("setAdvancedUi").length).toBe(1);
    expect(Bool.fromBinary(rpc.callsTo("setAdvancedUi")[0]).val).toBe(true);
    const dateInput = page
        .locator(".item")
        .filter({ hasText: "Ignore cards reviewed before" })
        .locator("input[type=\"date\"]");
    await expect(dateInput).toHaveValue("1970-01-01");
    await dateInput.fill("");
    await expect(dateInput).toHaveValue("1970-01-01");
    let dialogShown = false;
    page.on("dialog", async (dialog) => {
        dialogShown = true;
        await dialog.dismiss();
    });
    await page.evaluate(() => (globalThis as any).anki.deckOptionsPendingChanges());
    await expect.poll(() => rpc.callsTo("deckOptionsRequireClose").length).toBe(1);
    expect(dialogShown).toBe(false);
});

test("saving sends the current config and closes", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    expect(req.targetDeckId).toBe(123n);
    expect(req.mode).toBe(UpdateDeckConfigsMode.NORMAL);
    expect(req.configs.map((c) => c.id)).toEqual([2n]);
    expect(req.configs[0].config?.ignoreRevlogsBeforeDate).toBe("1970-01-01");
});

test("saving to all subdecks uses the children update mode", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await openSaveMenu(page);
    await page.getByText("Save to All Subdecks").click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigs").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigs")[0],
    );
    expect(req.mode).toBe(UpdateDeckConfigsMode.APPLY_TO_CHILDREN);
    expect(rpc.callsTo("updateDeckConfigsAndClose")).toHaveLength(0);
});

test("adding a preset creates a new config on save", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await openSaveMenu(page);
    await page.getByText("Add Preset", { exact: true }).click();
    await page.locator("#prompt-input").fill("Fresh");
    await page.getByRole("button", { name: "OK" }).click();
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    const newConfig = req.configs.find((c) => c.id === 0n);
    expect(newConfig?.name).toBe("Fresh");
    await expect(page.locator(".select-container")).toContainText("Fresh");
});

test("renaming the current preset updates the saved config name", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await openSaveMenu(page);
    await page.getByText("Rename Preset", { exact: true }).click();
    await page.locator("#prompt-input").fill("Renamed");
    await page.getByRole("button", { name: "OK" }).click();
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    expect(req.configs[0].name).toBe("Renamed");
});

test("removing a preset sends removed config ids", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    page.on("dialog", (dialog) => dialog.accept());
    await openDeckOptions(page);
    await openSaveMenu(page);
    await page.getByText("Remove Preset", { exact: true }).click();
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    expect(req.removedConfigIds).toEqual([2n]);
});

test("editing a limit marks the page dirty and updates the saved config", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    const input = page
        .locator(".item")
        .filter({ hasText: "New cards/day" })
        .locator("input")
        .first();
    await input.fill("55");
    await input.blur();
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    expect(req.configs[0].config?.newPerDay).toBe(55);
});

test("switching preset shows its values and saves it", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await page.locator(".select-container").click();
    await page.getByRole("option", { name: /^Default/ }).click();
    await expect(page.locator(".select-container")).toContainText("Default");
    const input = page
        .locator(".item")
        .filter({ hasText: "New cards/day" })
        .locator("input")
        .first();
    await expect(input).toHaveValue("10");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    expect(req.configs.map((c) => c.id)).toContain(1n);
});

test("cloning a preset copies its config into a new preset", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await openSaveMenu(page);
    await page.getByText("Clone Preset", { exact: true }).click();
    await page.locator("#prompt-input").fill("Cloned");
    await page.getByRole("button", { name: "OK" }).click();
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    const cloned = req.configs.find((c) => c.id === 0n);
    expect(cloned?.name).toBe("Cloned");
    expect(cloned?.config?.newPerDay).toBe(40);
});

test("removing the default preset alerts and keeps it", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await page.locator(".select-container").click();
    await page.getByRole("option", { name: /^Default/ }).click();
    let message = "";
    page.once("dialog", async (dialog) => {
        message = dialog.message();
        await dialog.accept();
    });
    await openSaveMenu(page);
    await page.getByText("Remove Preset", { exact: true }).click();
    await expect.poll(() => message).not.toBe("");
    expect(message).toContain("can't be removed");
    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const req = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    expect(req.removedConfigIds).toEqual([]);
});

test("pending changes closes immediately when nothing changed", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await page.evaluate(() => (globalThis as any).anki.deckOptionsPendingChanges());
    await expect.poll(() => rpc.callsTo("deckOptionsRequireClose").length).toBe(1);
});

test("pending changes asks to discard edits and respects the answer", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    const input = page
        .locator(".item")
        .filter({ hasText: "New cards/day" })
        .locator("input")
        .first();
    await input.fill("55");
    await input.blur();
    page.once("dialog", (dialog) => dialog.dismiss());
    await page.evaluate(() => (globalThis.anki as any).deckOptionsPendingChanges());
    expect(rpc.callsTo("deckOptionsRequireClose")).toHaveLength(0);
    page.once("dialog", (dialog) => dialog.accept());
    await page.evaluate(() => (globalThis.anki as any).deckOptionsPendingChanges());
    await expect.poll(() => rpc.callsTo("deckOptionsRequireClose").length).toBe(1);
});

test("fsrs mode shows first intervals and optimize all presets", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await expect(page.locator(".interval-preview-table")).toBeVisible();
    await expect(
        page.getByRole("button", { name: "Optimize All Presets", exact: true }),
    ).toBeVisible();
});

test("rwkv-curve hides fsrs workload controls and keeps the retention note", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, {
        schedulingAlgorithm: DeckConfigsForUpdate_SchedulingAlgorithm.RWKV_CURVE,
    });
    await openDeckOptions(page);
    await expect(page.locator(".interval-preview-table")).toHaveCount(0);
    await expect(
        page.getByRole("button", { name: "Optimize All Presets", exact: true }),
    ).toHaveCount(0);
    await expect(page.locator(".alert-info").first()).toContainText(
        "The higher your desired retention",
    );
});

test("rwkv-instant explains that there are no intervals", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, {
        schedulingAlgorithm: DeckConfigsForUpdate_SchedulingAlgorithm.RWKV_INSTANT,
    });
    await openDeckOptions(page);
    await expect(page.locator(".interval-preview-table")).toHaveCount(0);
    await expect(page.locator(".alert-info").first()).toContainText("RWKV-Instant");
});

test("time to optimize warning shows only when auto optimize is off", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, {
        advancedUi: true,
        autoOptimizeDays: 0,
        daysSinceLastFsrsOptimize: 31,
    });
    await openDeckOptions(page);
    await expect(
        page.locator(".alert-warning").filter({ hasText: "It's been a while" }),
    ).toBeVisible();
});

test("control+enter saves and closes", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc);
    await openDeckOptions(page);
    await page.keyboard.press("Control+Enter");
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
});

test("auto-optimize warning is hidden when automatic optimization is enabled", async ({ page, rpc }) => {
    setupDeckOptionsBackend(rpc, {
        advancedUi: true,
        daysSinceLastFsrsOptimize: 31,
    });
    await openDeckOptions(page);
    await expect(
        page.locator(".alert-warning").filter({ hasText: "It's been a while" }),
    ).toHaveCount(0);
});

test("switching decks reloads options for the new deck id", async ({ page, rpc }) => {
    const { data } = setupDeckOptionsBackend(rpc);
    rpc.on("getDeckConfigsForUpdate", () => data);
    await openDeckOptions(page);

    await page.evaluate(
        (url) => (globalThis as any).anki.deckOptionsSwitch(url),
        "/deck-options/456",
    );
    await expect.poll(() => rpc.callsTo("getDeckConfigsForUpdate").length).toBe(2);
    const secondRequest = DeckId.fromBinary(rpc.callsTo("getDeckConfigsForUpdate")[1]);
    expect(secondRequest.did).toBe(456n);

    await page.getByRole("button", { name: "Save", exact: true }).click();
    await expect.poll(() => rpc.callsTo("updateDeckConfigsAndClose").length).toBe(1);
    const saved = UpdateDeckConfigsRequest.fromBinary(
        rpc.callsTo("updateDeckConfigsAndClose")[0],
    );
    expect(saved.targetDeckId).toBe(456n);
});
