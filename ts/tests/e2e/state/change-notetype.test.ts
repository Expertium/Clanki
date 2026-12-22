// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { OpChanges } from "@generated/anki/collection_pb";
import {
    ChangeNotetypeInfo,
    ChangeNotetypeRequest,
    GetChangeNotetypeInfoRequest,
    NotetypeNames,
} from "@generated/anki/notetypes_pb";
import type { Page } from "@playwright/test";

import { expect, test } from "./fixtures";

const NOTETYPES = new NotetypeNames({
    entries: [
        { id: 1n, name: "Old Notetype" },
        { id: 2n, name: "Target Notetype" },
        { id: 3n, name: "Third Notetype" },
    ],
});

interface InfoOptions {
    oldId?: bigint;
    newId?: bigint;
    oldFields?: string[];
    newFields?: string[];
    mapping?: number[];
    oldTemplates?: string[];
    newTemplates?: string[];
    templateMapping?: number[];
    oldName?: string;
    noteIds?: bigint[];
    isCloze?: boolean;
}

function makeInfo(options: InfoOptions = {}): ChangeNotetypeInfo {
    const {
        oldId = 1n,
        newId = 2n,
        oldFields = ["Front", "Back", "Extra"],
        newFields = ["Front", "Back", "Notes"],
        mapping = [0, 1, -1],
        oldTemplates = ["Card 1", "Card 2"],
        newTemplates = ["Card 1", "Card 2"],
        templateMapping = [0, -1],
        oldName = "Old Notetype",
        noteIds = [10n, 11n],
        isCloze = false,
    } = options;
    return new ChangeNotetypeInfo({
        oldFieldNames: oldFields,
        oldTemplateNames: oldTemplates,
        newFieldNames: newFields,
        newTemplateNames: newTemplates,
        oldNotetypeName: oldName,
        input: new ChangeNotetypeRequest({
            oldNotetypeId: oldId,
            newNotetypeId: newId,
            newFields: mapping,
            newTemplates: templateMapping,
            noteIds,
            currentSchema: 18n,
            oldNotetypeName: oldName,
            isCloze,
        }),
    });
}

async function selectLabels(page: Page): Promise<string[]> {
    return (await page.locator(".select-container .label").allTextContents()).map((s) => s.trim());
}

test.describe("change-notetype states", () => {
    test("non-cloze mapping shows fields, templates, Nothing and discard warnings", async ({ page, rpc }) => {
        rpc.reply("getNotetypeNames", NOTETYPES);
        rpc.reply("getChangeNotetypeInfo", makeInfo());

        await page.goto("/change-notetype/1/2");

        await expect(page.getByText("Fields", { exact: true })).toBeVisible();
        await expect(page.getByText("Templates", { exact: true })).toBeVisible();
        await expect(page.locator(".select-container .label")).toHaveCount(7);
        expect(await selectLabels(page)).toEqual([
            "Old Notetype",
            "Target Notetype",
            "Front",
            "Back",
            "(Nothing)",
            "Card 1",
            "(Nothing)",
        ]);
        // New field/template names appear on the right side of each mapper row.
        await expect(page.getByText("Notes", { exact: true })).toBeVisible();
        await expect(page.locator("th, td, div", { hasText: /^New$/ }).first()).toBeVisible();

        const alerts = page.locator(".alert-warning");
        await expect(alerts).toHaveCount(2);
        await expect(alerts.nth(0)).toContainText(
            "Will discard content on the following fields:",
        );
        await expect(alerts.nth(0)).toContainText("Extra");
        await expect(alerts.nth(1)).toContainText("Will remove the following cards:");
        await expect(alerts.nth(1)).toContainText("Card 2");
    });

    test("cloze variant hides template mapping and shows the cloze explanation", async ({ page, rpc }) => {
        rpc.reply("getNotetypeNames", NOTETYPES);
        rpc.reply(
            "getChangeNotetypeInfo",
            makeInfo({
                isCloze: true,
                oldFields: ["Text", "Back Extra"],
                newFields: ["Text", "Back Extra", "Notes"],
                mapping: [0, -1, -1],
                oldTemplates: ["Card 1"],
                newTemplates: [],
                templateMapping: [],
                oldName: "Old Cloze",
            }),
        );

        await page.goto("/change-notetype/1/2");

        await expect(page.getByText("Templates", { exact: true })).toBeVisible();
        await expect(
            page.getByText("When changing to or from a Cloze note type"),
        ).toBeVisible();
        // Toolbar pair + 3 field rows; no template mapper rows.
        await expect(page.locator(".select-container .label")).toHaveCount(5);
        expect(await selectLabels(page)).toEqual([
            "Old Cloze",
            "Target Notetype",
            "Text",
            "(Nothing)",
            "(Nothing)",
        ]);
        // Only the field discard warning is shown; unused templates stay hidden.
        const alerts = page.locator(".alert-warning");
        await expect(alerts).toHaveCount(1);
        await expect(alerts).toContainText("Back Extra");
        await expect(alerts).not.toContainText("Card 1");
    });

    test("unused items beyond three collapse and expand in the warning", async ({ page, rpc }) => {
        rpc.reply("getNotetypeNames", NOTETYPES);
        rpc.reply(
            "getChangeNotetypeInfo",
            makeInfo({
                oldFields: ["A", "B", "C", "D", "E", "F"],
                newFields: ["X"],
                mapping: [0],
                oldTemplates: ["Card 1"],
                newTemplates: ["Card 1"],
                templateMapping: [0],
            }),
        );

        await page.goto("/change-notetype/1/2");

        const alert = page.locator(".alert-warning");
        await expect(alert).toHaveCount(1);
        await expect(alert).toContainText("B, C, D ... (+2)");
        const toggle = alert.locator("[role=button]");
        await expect(toggle).toContainText("Expand");
        await expect(toggle).toHaveAttribute("aria-expanded", "false");

        await toggle.click();
        await expect(toggle).toContainText("Collapse");
        await expect(toggle).toHaveAttribute("aria-expanded", "true");
        await expect(alert.locator("li")).toHaveText(["B", "C", "D", "E", "F"]);
    });

    test("unchanged route without target uses old id and Save alerts without RPC", async ({ page, rpc }) => {
        rpc.reply("getNotetypeNames", NOTETYPES);
        const infoRequests: GetChangeNotetypeInfoRequest[] = [];
        rpc.on("getChangeNotetypeInfo", (body) => {
            const request = GetChangeNotetypeInfoRequest.fromBinary(body);
            infoRequests.push(request);
            return makeInfo({
                oldId: 1n,
                newId: 1n,
                oldFields: ["Front", "Back"],
                newFields: ["Front", "Back"],
                mapping: [0, 1],
                oldTemplates: ["Card 1"],
                newTemplates: ["Card 1"],
                templateMapping: [0],
            });
        });

        await page.goto("/change-notetype/1");

        await expect(page.locator(".select-container .label")).toHaveCount(5);
        expect(await selectLabels(page)).toEqual([
            "Old Notetype",
            "Old Notetype",
            "Front",
            "Back",
            "Card 1",
        ]);

        expect(infoRequests.length).toBeGreaterThanOrEqual(1);
        for (const request of infoRequests) {
            expect(request.oldNotetypeId).toBe(1n);
            expect(request.newNotetypeId).toBe(1n);
        }
        const dialogPromise = page.waitForEvent("dialog").then(async (dialog) => {
            const message = dialog.message();
            await dialog.accept();
            return message;
        });
        await page.getByText("Save", { exact: true }).click();
        expect(await dialogPromise).toBe("No changes to save");
        expect(rpc.callsTo("changeNotetype")).toHaveLength(0);
    });

    test("changed mapping updates the UI and Save sends the expected payload", async ({ page, rpc }) => {
        rpc.reply("getNotetypeNames", NOTETYPES);
        let infoCalls = 0;
        rpc.on("getChangeNotetypeInfo", () => {
            infoCalls += 1;
            return infoCalls === 1
                ? makeInfo()
                : makeInfo({ newFields: ["Front", "Back", "Mount Notes"] });
        });
        rpc.reply("changeNotetype", new OpChanges());

        await page.goto("/change-notetype/1/2");
        await expect(page.getByText("Mount Notes", { exact: true })).toBeVisible();
        await expect(page.locator(".alert-warning")).toHaveCount(2);

        // Remap "Back" to the old "Extra" field via the mapper select.
        const backRow = page.locator(".select-container").filter({
            has: page.locator(".label", { hasText: /^Back$/ }),
        });
        await expect(backRow).toHaveCount(1);
        await backRow.click();
        await expect(page.getByRole("option")).toHaveText([
            "Front",
            "Back",
            "Extra",
            "(Nothing)",
        ]);
        await page.getByRole("option", { name: "Extra", exact: true }).click();
        await expect(page.locator(".select-container .label").nth(3)).toHaveText("Extra");
        // Old "Back" is now unused, while "Extra" is mapped; template warning stays.
        await expect(page.locator(".alert-warning")).toHaveCount(2);
        await expect(page.locator(".alert-warning").nth(0)).toContainText("Back");
        await expect(page.locator(".alert-warning").nth(0)).not.toContainText("Extra");

        await page.getByText("Save", { exact: true }).click();

        await expect.poll(() => rpc.callsTo("changeNotetype").length).toBe(1);
        const saved = ChangeNotetypeRequest.fromBinary(rpc.callsTo("changeNotetype")[0]);
        expect(saved.oldNotetypeId).toBe(1n);
        expect(saved.newNotetypeId).toBe(2n);
        expect(saved.newFields).toEqual([0, 2, -1]);
        expect(saved.newTemplates).toEqual([0, -1]);
        expect(saved.noteIds).toEqual([10n, 11n]);
        expect(saved.currentSchema).toBe(18n);
        expect(saved.oldNotetypeName).toBe("Old Notetype");
        expect(saved.isCloze).toBe(false);
    });

    test("switching target notetype re-fetches info and updates the mapper", async ({ page, rpc }) => {
        rpc.reply("getNotetypeNames", NOTETYPES);
        const infoRequests: GetChangeNotetypeInfoRequest[] = [];
        rpc.on("getChangeNotetypeInfo", (body) => {
            const request = GetChangeNotetypeInfoRequest.fromBinary(body);
            infoRequests.push(request);
            if (request.newNotetypeId === 3n) {
                return makeInfo({
                    oldId: 1n,
                    newId: 3n,
                    oldFields: ["Front", "Back"],
                    newFields: ["Title", "Body"],
                    mapping: [0, 1],
                    oldTemplates: ["Card 1"],
                    newTemplates: ["Card 1"],
                    templateMapping: [0],
                });
            }
            return makeInfo({
                oldId: 1n,
                newId: 2n,
                oldFields: ["Front", "Back"],
                newFields: ["Front", "Back"],
                mapping: [0, 1],
                oldTemplates: ["Card 1"],
                newTemplates: ["Card 1"],
                templateMapping: [0],
                oldName: infoRequests.length === 2 ? "Mount Old" : "Old Notetype",
            });
        });

        await page.goto("/change-notetype/1/2");
        await expect(page.locator(".select-container .label").first()).toHaveText("Mount Old");
        await expect(page.locator(".select-container .label")).toHaveCount(5);
        const initialRequests = infoRequests.length;
        expect(initialRequests).toBeGreaterThanOrEqual(1);
        for (const request of infoRequests) {
            expect(request.newNotetypeId).toBe(2n);
        }
        await expect(page.locator(".select-container .label").nth(1)).toHaveText(
            "Target Notetype",
        );

        const targetSelect = page.locator(".select-container").nth(1);
        await targetSelect.click();
        await expect(targetSelect).toHaveAttribute("aria-expanded", "true");
        await expect(page.getByRole("option")).toHaveText([
            "Old Notetype",
            "Target Notetype",
            "Third Notetype",
        ]);
        await targetSelect.click();
        await expect(targetSelect).toHaveAttribute("aria-expanded", "false");

        await targetSelect.click();
        await page.getByRole("option", { name: "Third Notetype", exact: true }).click();

        await expect.poll(() => infoRequests.some((r) => r.newNotetypeId === 3n)).toBe(true);
        const second = infoRequests.find((r) => r.newNotetypeId === 3n)!;
        expect(infoRequests.length).toBeGreaterThan(initialRequests);
        expect(second.oldNotetypeId).toBe(1n);
        expect(second.newNotetypeId).toBe(3n);
        await expect(page.locator(".select-container .label").nth(1)).toHaveText(
            "Third Notetype",
        );
        await expect(page.getByText("Title", { exact: true })).toBeVisible();
        await expect(page.getByText("Body", { exact: true })).toBeVisible();
        expect(await selectLabels(page)).toEqual([
            "Old Notetype",
            "Third Notetype",
            "Front",
            "Back",
            "Card 1",
        ]);
        await expect(page.getByText("Front", { exact: true }).first()).toBeVisible();
    });

    test("changing only the target notetype selection marks state changed and saves", async ({ page, rpc }) => {
        rpc.reply("getNotetypeNames", NOTETYPES);
        let infoCalls = 0;
        rpc.on("getChangeNotetypeInfo", (body) => {
            const request = GetChangeNotetypeInfoRequest.fromBinary(body);
            infoCalls += 1;
            return makeInfo({
                oldId: 1n,
                newId: request.newNotetypeId,
                oldFields: ["Front", "Back"],
                newFields: ["Front", "Back"],
                mapping: [0, 1],
                oldTemplates: ["Card 1"],
                newTemplates: ["Card 1"],
                templateMapping: [0],
                oldName: infoCalls === 2 ? "Mount Old" : "Old Notetype",
            });
        });
        rpc.reply("changeNotetype", new OpChanges());

        await page.goto("/change-notetype/1/2");
        await expect(page.locator(".select-container .label").first()).toHaveText("Mount Old");
        const targetSelect = page.locator(".select-container").nth(1);
        await targetSelect.click();
        await page.getByRole("option", { name: "Third Notetype", exact: true }).click();
        await expect(targetSelect.locator(".label")).toHaveText("Third Notetype");

        await page.getByText("Save", { exact: true }).click();
        await expect.poll(() => rpc.callsTo("changeNotetype").length).toBe(1);
        const saved = ChangeNotetypeRequest.fromBinary(rpc.callsTo("changeNotetype")[0]);
        expect(saved.oldNotetypeId).toBe(1n);
        expect(saved.newNotetypeId).toBe(3n);
        expect(saved.newFields).toEqual([0, 1]);
        expect(saved.newTemplates).toEqual([0]);
    });
});
