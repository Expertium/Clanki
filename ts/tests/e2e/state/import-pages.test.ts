// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { Progress } from "@generated/anki/collection_pb";
import { DeckNames } from "@generated/anki/decks_pb";
import { Empty, String as PbString, StringList } from "@generated/anki/generic_pb";
import {
    CsvMetadata,
    CsvMetadata_Delimiter,
    CsvMetadata_DupeResolution,
    CsvMetadata_MappedNotetype,
    CsvMetadata_MatchScope,
    CsvMetadataRequest,
    ImportAnkiPackageOptions,
    ImportAnkiPackageRequest,
    ImportAnkiPackageUpdateCondition,
    ImportCsvRequest,
    ImportResponse,
    ImportResponse_Log,
    ImportResponse_Note,
} from "@generated/anki/import_export_pb";
import { NoteId } from "@generated/anki/notes_pb";
import { NotetypeNames } from "@generated/anki/notetypes_pb";
import { SearchNode } from "@generated/anki/search_pb";

import { expect, type MockRpc, test } from "./fixtures";

function note(nid: number, fields: string[]): ImportResponse_Note {
    return new ImportResponse_Note({ id: new NoteId({ nid: BigInt(nid) }), fields });
}

function importResponse(log: Partial<ImportResponse_Log> = {}): ImportResponse {
    return new ImportResponse({
        log: new ImportResponse_Log({
            dupeResolution: CsvMetadata_DupeResolution.UPDATE,
            ...log,
        }),
    });
}

function progress(label = "Importing cards..."): Progress {
    return new Progress({ value: { case: "importing", value: label } });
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

function searchNodeIds(body: Uint8Array): bigint[] {
    const node = SearchNode.fromBinary(body);
    expect(node.filter.case).toBe("nids");
    return (node.filter.value as { ids: bigint[] }).ids;
}

function names(entries: [bigint, string][]): NotetypeNames {
    return new NotetypeNames({ entries: entries.map(([id, name]) => ({ id, name })) });
}

function deckNames(entries: [bigint, string][]): DeckNames {
    return new DeckNames({ entries: entries.map(([id, name]) => ({ id, name })) });
}

function metadata(overrides: Record<string, unknown> = {}): CsvMetadata {
    const base: Record<string, unknown> = {
        delimiter: CsvMetadata_Delimiter.COMMA,
        isHtml: false,
        globalTags: [" global "],
        updatedTags: [" updated "],
        columnLabels: ["Front", "Back", ""],
        deck: { case: "deckName", value: "Imported Deck" },
        notetype: {
            case: "globalNotetype",
            value: new CsvMetadata_MappedNotetype({ id: 1n, fieldColumns: [1, 2] }),
        },
        tagsColumn: 0,
        forceDelimiter: false,
        forceIsHtml: false,
        preview: [
            new StringList({ vals: ["Front 1", "Back 1", "Extra"] }),
            new StringList({ vals: ["Front 2", "Back 2", "Extra 2"] }),
        ],
        guidColumn: 0,
        dupeResolution: CsvMetadata_DupeResolution.UPDATE,
        matchScope: CsvMetadata_MatchScope.NOTETYPE,
    };
    const fields: Record<string, unknown> = { ...base };
    for (const [key, value] of Object.entries(overrides)) {
        if (value === undefined) {
            delete fields[key];
        } else {
            fields[key] = value;
        }
    }
    return new CsvMetadata(fields as never);
}

test.describe("import-page states", () => {
    test("pre-import screen shows filename and importing spinner/progress", async ({ page, rpc }) => {
        const pending = deferred<ImportResponse>();
        rpc.on("importJsonFile", () => pending.promise);
        rpc.reply("latestProgress", progress());
        rpc.reply("importDone", new Empty({}));

        await page.goto("/import-page/exports/deck-export");

        await expect(page.locator(".filename")).toHaveText("deck-export");
        await expect(page.locator(".import")).toHaveText("Import");
        expect(rpc.callsTo("importJsonFile")).toHaveLength(0);

        await page.locator(".import").click();

        await expect(page.locator(".progress .spinner")).toBeVisible();
        await expect(page.locator("#label")).toHaveText("Importing cards...");
        await expect.poll(() => rpc.callsTo("importJsonFile").length).toBe(1);
        const request = PbString.fromBinary(rpc.callsTo("importJsonFile")[0]);
        expect(request.val).toBe("exports/deck-export");
        expect(rpc.callsTo("importDone")).toHaveLength(0);

        pending.resolve(importResponse({ foundNotes: 0 }));

        await expect(page.locator("p").filter({ hasText: "found in file" })).toContainText(
            "found in file. Of those:",
        );
        await expect(page.locator("p").filter({ hasText: "found in file" })).toContainText("0");
        await expect(page.getByText("Overview", { exact: true })).toBeVisible();
        await expect(page.getByText("Details", { exact: true })).toBeVisible();
        await expect(page.locator(".progress")).toHaveCount(0);
        await expect(page.locator(".pre-import-page")).toHaveCount(0);
        await expect(page.locator("ul li")).toHaveCount(0);
        await expect.poll(() => rpc.callsTo("importDone").length).toBe(1);
    });

    test("populated log shows queue summaries, details, and browses notes", async ({ page, rpc }) => {
        rpc.reply("latestProgress", progress());
        rpc.reply("importDone", new Empty({}));
        rpc.reply("searchInBrowser", new Empty({}));
        rpc.reply(
            "importJsonFile",
            importResponse({
                foundNotes: 10,
                dupeResolution: CsvMetadata_DupeResolution.DUPLICATE,
                new: [
                    note(101, ["Front 101", "Back 101"]),
                    note(102, ["Front 102", "Back 102"]),
                ],
                firstFieldMatch: [
                    note(201, ["Front 201", "Back 201"]),
                    note(202, ["Front 202", "Back 202"]),
                ],
                duplicate: [note(301, ["Front 301", "Back 301"])],
                updated: [note(401, ["Front 401", "Back 401"])],
                conflicting: [note(501, ["Front 501", "Back 501"])],
                missingNotetype: [note(502, ["Front 502", "Back 502"])],
                missingDeck: [note(503, ["Front 503", "Back 503"])],
                emptyFirstField: [note(504, ["", "Back 504"])],
            }),
        );

        await page.goto("/import-page/backup");
        await page.locator(".import").click();

        await expect(page.locator("p").filter({ hasText: "found in file" })).toContainText("10");
        await expect(page.locator("p").filter({ hasText: "found in file" })).toContainText(
            "found in file. Of those:",
        );
        await expect(page.getByText("Overview", { exact: true })).toBeVisible();
        await expect(page.getByText("Details", { exact: true })).toBeVisible();

        const summaries = page.locator("ul li");
        await expect(summaries).toHaveCount(4);
        await expect(summaries.nth(0)).toContainText("new notes imported.");
        await expect(summaries.nth(0)).toContainText("4");
        await expect(summaries.nth(1)).toContainText("note already present in your collection.");
        await expect(summaries.nth(1)).toContainText("1");
        await expect(summaries.nth(2)).toContainText("note was used to update existing ones.");
        await expect(summaries.nth(2)).toContainText("1");
        await expect(summaries.nth(3)).toContainText("notes could not be imported.");
        await expect(summaries.nth(3)).toContainText("4");
        await expect(page.getByRole("button", { name: "Show" })).toHaveCount(3);

        await expect(page.getByText("Front 101,Back 101")).toBeVisible();
        await expect(page.locator(".details-table")).toContainText("Added");

        await page.getByRole("button", { name: "Show" }).first().click();
        await expect.poll(() => rpc.callsTo("searchInBrowser").length).toBe(1);
        expect(searchNodeIds(rpc.callsTo("searchInBrowser")[0])).toEqual([101n, 102n, 201n, 202n]);

        await page.locator(".details-table .search-icon").first().click();
        await expect.poll(() => rpc.callsTo("searchInBrowser").length).toBe(2);
        expect(searchNodeIds(rpc.callsTo("searchInBrowser")[1])).toEqual([101n]);
    });

    test("import error shows error page and OK closes the dialog", async ({ page, rpc }) => {
        const dialogs: string[] = [];
        page.on("dialog", async (dialog) => {
            dialogs.push(dialog.message());
            await dialog.dismiss();
        });
        rpc.on("importJsonFile", () => ({ status: 500, text: "Import failed: bad file" }));
        rpc.reply("importDialogRequireClose", new Empty({}));
        rpc.reply("latestProgress", progress());

        await page.goto("/import-page/corrupt");
        await page.locator(".import").click();

        await expect(page.locator(".error-box .error-text")).toContainText("Import failed: bad file");
        await expect.poll(() => dialogs.length).toBe(1);
        expect(dialogs[0]).toContain("Import failed: bad file");
        expect(rpc.callsTo("importDone")).toHaveLength(0);

        await page.locator(".error-box button").click();
        await expect.poll(() => rpc.callsTo("importDialogRequireClose").length).toBe(1);
    });
});

test.describe("import-anki-package states", () => {
    function presets(overrides: Partial<{
        mergeNotetypes: boolean;
        updateNotes: ImportAnkiPackageUpdateCondition;
        updateNotetypes: ImportAnkiPackageUpdateCondition;
        withScheduling: boolean;
        withDeckConfigs: boolean;
    }> = {}): ImportAnkiPackageOptions {
        return new ImportAnkiPackageOptions({
            mergeNotetypes: true,
            updateNotes: ImportAnkiPackageUpdateCondition.ALWAYS,
            updateNotetypes: ImportAnkiPackageUpdateCondition.NEVER,
            withScheduling: true,
            withDeckConfigs: false,
            ...overrides,
        });
    }

    test("presets populate options, updates section toggles, and import sends edited options", async ({ page, rpc }) => {
        rpc.reply("getImportAnkiPackagePresets", presets());
        rpc.reply("latestProgress", progress());
        rpc.reply("importDone", new Empty({}));
        const pending = deferred<ImportResponse>();
        rpc.on("importAnkiPackage", () => pending.promise);

        await page.goto("/import-anki-package/shared-deck");

        await expect(page.locator(".filename")).toHaveText("shared-deck");
        const switches = page.locator(".form-switch input");
        await expect(switches.nth(0)).toBeChecked();
        await expect(switches.nth(1)).not.toBeChecked();

        const details = page.locator("details");
        await expect(details).not.toHaveAttribute("open", "");
        await details.locator("summary").click();
        await expect(details).toHaveAttribute("open", "");
        await expect(switches.nth(2)).toBeChecked();

        const selects = details.locator(".select-container");
        await expect(selects.nth(0).locator(".label")).toHaveText("Always");
        await expect(selects.nth(1).locator(".label")).toHaveText("Never");

        await switches.nth(1).check();
        await expect(switches.nth(1)).toBeChecked();
        await switches.nth(2).uncheck();
        await expect(switches.nth(2)).not.toBeChecked();

        await selects.nth(0).click();
        await page.getByRole("option", { name: "Never" }).click();
        await expect(selects.nth(0).locator(".label")).toHaveText("Never");

        await page.locator(".import").click();
        await expect(page.locator(".progress .spinner")).toBeVisible();
        await expect.poll(() => rpc.callsTo("importAnkiPackage").length).toBe(1);
        const request = ImportAnkiPackageRequest.fromBinary(rpc.callsTo("importAnkiPackage")[0]);
        expect(request.packagePath).toBe("shared-deck");
        expect(request.options?.withScheduling).toBe(true);
        expect(request.options?.withDeckConfigs).toBe(true);
        expect(request.options?.mergeNotetypes).toBe(false);
        expect(request.options?.updateNotes).toBe(ImportAnkiPackageUpdateCondition.NEVER);
        expect(request.options?.updateNotetypes).toBe(ImportAnkiPackageUpdateCondition.NEVER);

        pending.resolve(importResponse({ foundNotes: 0 }));
        await expect(page.locator("p").filter({ hasText: "found in file" })).toContainText(
            "found in file. Of those:",
        );
        await expect(page.locator("p").filter({ hasText: "found in file" })).toContainText("0");
        await expect.poll(() => rpc.callsTo("importDone").length).toBe(1);
    });

    test("import error shows error page without alert", async ({ page, rpc }) => {
        const dialogs: string[] = [];
        page.on("dialog", async (dialog) => {
            dialogs.push(dialog.message());
            await dialog.dismiss();
        });
        rpc.reply("getImportAnkiPackagePresets", presets());
        rpc.on("importAnkiPackage", () => ({
            status: 500,
            text: "The provided file is not a valid .apkg file.",
        }));
        rpc.reply("importDialogRequireClose", new Empty({}));
        rpc.reply("latestProgress", progress());

        await page.goto("/import-anki-package/broken");
        await page.locator(".import").click();

        await expect(page.locator(".error-box .error-text")).toContainText(
            "The provided file is not a valid .apkg file.",
        );
        expect(dialogs).toHaveLength(0);

        await page.locator(".error-box button").click();
        await expect.poll(() => rpc.callsTo("importDialogRequireClose").length).toBe(1);
    });
});

test.describe("import-csv states", () => {
    function mockNames(rpc: MockRpc): void {
        rpc.reply(
            "getNotetypeNames",
            names([
                [1n, "Basic"],
                [2n, "Cloze"],
            ]),
        );
        rpc.reply(
            "getDeckNames",
            deckNames([
                [1n, "Default"],
                [2n, "Spanish"],
            ]),
        );
    }

    test("initial metadata load error renders ErrorPage", async ({ page, rpc }) => {
        mockNames(rpc);
        rpc.on("getCsvMetadata", () => ({
            status: 500,
            text: "Selected file was not in UTF-8 format.",
        }));
        rpc.reply("importDialogRequireClose", new Empty({}));

        await page.goto("/import-csv/broken-rows");

        await expect(page.locator(".error-box .error-text")).toContainText(
            "Selected file was not in UTF-8 format.",
        );
        await expect(page.locator(".pre-import-page")).toHaveCount(0);

        await page.locator(".error-box button").click();
        await expect.poll(() => rpc.callsTo("importDialogRequireClose").length).toBe(1);
    });

    test("metadata renders options, preview, mapper, and refetches on delimiter and html changes", async ({ page, rpc }) => {
        mockNames(rpc);
        rpc.reply("getFieldNames", new StringList({ vals: ["Front", "Back"] }));
        const metadataRequests: CsvMetadataRequest[] = [];
        rpc.on("getCsvMetadata", (body) => {
            const req = CsvMetadataRequest.fromBinary(body);
            metadataRequests.push(req);
            const delimiter = req.delimiter ?? CsvMetadata_Delimiter.COMMA;
            const isHtml = req.isHtml ?? false;
            const semicolon = delimiter === CsvMetadata_Delimiter.SEMICOLON;
            const columnLabels = semicolon ? ["Term", "Definition"] : ["Front", "Back", ""];
            const preview = semicolon
                ? [
                    new StringList({
                        vals: isHtml ? ["<b>Html</b>", "Def 1"] : ["Semi 1", "Semi 2"],
                    }),
                ]
                : [
                    new StringList({ vals: ["Front 1", "Back 1", "Extra"] }),
                    new StringList({ vals: ["Front 2", "Back 2", "Extra 2"] }),
                ];
            return metadata({
                delimiter,
                isHtml,
                columnLabels,
                preview,
            });
        });

        await page.goto("/import-csv/spanish-rows");

        await expect(page.locator(".filename")).toHaveText("spanish-rows");
        await expect(
            page.getByRole("heading", { name: "File", exact: true, level: 1 }).first(),
        ).toBeVisible();
        await expect(
            page.getByRole("heading", { name: "Import options", exact: true, level: 1 }).first(),
        ).toBeVisible();
        await expect(
            page.getByRole("heading", { name: "Field mapping", exact: true, level: 1 }).first(),
        ).toBeVisible();
        await expect(
            page.locator(".setting-title").filter({ hasText: "Field separator (guessed)" }).first(),
        ).toBeVisible();
        const deckWarning = page.locator(".alert", { hasText: "A new deck will be created" });
        await expect(deckWarning).toBeVisible();
        await expect(deckWarning).toContainText("Imported Deck");

        const combos = page.locator(".select-container");
        await expect(combos).toHaveCount(8);
        await expect(combos.nth(0).locator(".label")).toHaveText("Comma");
        await expect(combos.nth(1).locator(".label")).toHaveText("Basic");
        await expect(combos.nth(2).locator(".label")).toHaveText("Imported Deck");
        await expect(combos.nth(3).locator(".label")).toHaveText("Update");
        await expect(combos.nth(4).locator(".label")).toHaveText("Note Type");
        await expect(combos.nth(5).locator(".label")).toHaveText("1: Front");
        await expect(combos.nth(6).locator(".label")).toHaveText("2: Back");
        await expect(combos.nth(7).locator(".label")).toHaveText("(Nothing)");

        const headers = page.locator("table.preview th");
        await expect(headers).toHaveText(["1: Front", "2: Back", "3"]);
        await expect(page.locator("table.preview tbody tr")).toHaveCount(2);
        await expect(page.locator("table.preview tbody tr").nth(0).locator("td")).toHaveText([
            "Front 1",
            "Back 1",
            "Extra",
        ]);

        // Remapping a field column does not refetch metadata.
        await combos.nth(6).click();
        await page.getByRole("option", { name: "3: Extra" }).click();
        await expect(combos.nth(6).locator(".label")).toHaveText("3: Extra");
        expect(metadataRequests).toHaveLength(1);

        // Changing the delimiter refetches metadata and updates the preview.
        await combos.nth(0).click();
        await page.getByRole("option", { name: "Semicolon" }).click();
        await expect.poll(() => metadataRequests.length).toBeGreaterThanOrEqual(2);
        const delimiterRequests = metadataRequests.slice(1);
        expect(
            delimiterRequests.every(
                (request) =>
                    request.path === "spanish-rows"
                    && request.delimiter === CsvMetadata_Delimiter.SEMICOLON,
            ),
        ).toBe(true);
        await expect(headers).toHaveText(["1: Term", "2: Definition"]);
        await expect(page.locator("table.preview tbody tr td")).toHaveText(["Semi 1", "Semi 2"]);

        // Toggling HTML refetches metadata again and keeps the new delimiter.
        await page.locator("input[type='checkbox']").first().check();
        await expect
            .poll(() => metadataRequests.some((request) => request.isHtml))
            .toBe(true);
        const htmlRequests = metadataRequests.filter((request) => request.isHtml);
        expect(
            htmlRequests.every(
                (request) => request.delimiter === CsvMetadata_Delimiter.SEMICOLON,
            ),
        ).toBe(true);
        await expect(page.locator("table.preview tbody tr td")).toHaveText(["<b>Html</b>", "Def 1"]);
        expect(rpc.callsTo("getFieldNames")).toHaveLength(1);
    });

    test("forced flags, missing notetype/deck, and empty preview", async ({ page, rpc }) => {
        mockNames(rpc);
        rpc.reply(
            "getCsvMetadata",
            metadata({
                delimiter: CsvMetadata_Delimiter.TAB,
                isHtml: true,
                columnLabels: ["Word", "Meaning"],
                notetype: undefined,
                deck: undefined,
                preview: [],
                forceDelimiter: true,
                forceIsHtml: true,
                dupeResolution: CsvMetadata_DupeResolution.PRESERVE,
                matchScope: CsvMetadata_MatchScope.NOTETYPE_AND_DECK,
                globalTags: [],
                updatedTags: [],
            }),
        );

        await page.goto("/import-csv/minimal-rows");

        await expect(
            page.locator(".setting-title").filter({ hasText: "Field separator" }).first(),
        ).toBeVisible();
        const combos = page.locator(".select-container");
        await expect(combos).toHaveCount(4);
        await expect(combos.nth(0).locator(".label")).toHaveText("Tab");
        await expect(combos.nth(0)).toHaveClass(/disabled/);
        await expect(combos.nth(1).locator(".label")).toHaveText("Preserve");
        await expect(combos.nth(2).locator(".label")).toHaveText("Note type and deck");
        await expect(combos.nth(3).locator(".label")).toHaveText("(Nothing)");

        const htmlSwitch = page.locator("input[type='checkbox']").first();
        await expect(htmlSwitch).toBeChecked();
        await expect(htmlSwitch).toBeDisabled();

        await expect(page.locator("table.preview th")).toHaveText(["1: Word", "2: Meaning"]);
        await expect(page.locator("table.preview tbody tr")).toHaveCount(0);
        await expect(page.locator(".alert", { hasText: "A new deck will be created" })).toHaveCount(0);
        expect(rpc.callsTo("getFieldNames")).toHaveLength(0);
    });

    test("preview with more than 1000 columns shows truncation warning", async ({ page, rpc }) => {
        mockNames(rpc);
        const wideLabels = Array.from({ length: 1001 }, (_, i) => `Col ${i + 1}`);
        const wideRow = Array.from({ length: 1001 }, (_, i) => `cell ${i + 1}`);
        rpc.reply(
            "getCsvMetadata",
            metadata({
                columnLabels: wideLabels,
                preview: [new StringList({ vals: wideRow })],
                notetype: undefined,
                deck: undefined,
            }),
        );

        await page.goto("/import-csv/wide-rows");

        const truncationWarning = page.locator(".alert", { hasText: "Only the first" });
        await expect(truncationWarning).toBeVisible();
        await expect(truncationWarning).toContainText("columns are shown");
        await expect(page.locator("table.preview th")).toHaveCount(1001);
        await expect(page.locator("table.preview tbody tr td")).toHaveCount(1000);
        await expect(page.locator("table.preview th").nth(999)).toHaveText("1000: Col 1000");
    });

    test("import sends preview-less metadata and shows result log", async ({ page, rpc }) => {
        mockNames(rpc);
        rpc.reply("getFieldNames", new StringList({ vals: ["Front", "Back"] }));
        rpc.reply("getCsvMetadata", metadata());
        rpc.reply("latestProgress", progress());
        rpc.reply("importDone", new Empty({}));
        rpc.reply("searchInBrowser", new Empty({}));
        const pending = deferred<ImportResponse>();
        rpc.on("importCsv", () => pending.promise);

        await page.goto("/import-csv/spanish-rows");
        await page.locator(".import").click();

        await expect(page.locator(".progress .spinner")).toBeVisible();
        await expect.poll(() => rpc.callsTo("importCsv").length).toBe(1);
        const request = ImportCsvRequest.fromBinary(rpc.callsTo("importCsv")[0]);
        expect(request.path).toBe("spanish-rows");
        expect(request.metadata?.preview).toEqual([]);
        expect(request.metadata?.delimiter).toBe(CsvMetadata_Delimiter.COMMA);
        expect(request.metadata?.globalTags).toEqual([" global "]);
        expect(request.metadata?.updatedTags).toEqual([" updated "]);

        pending.resolve(
            importResponse({
                foundNotes: 2,
                new: [note(901, ["Front 901", "Back 901"])],
                duplicate: [note(902, ["Front 902", "Back 902"])],
            }),
        );

        await expect(page.locator("p").filter({ hasText: "found in file" })).toContainText("2");
        await expect(page.locator("p").filter({ hasText: "found in file" })).toContainText(
            "found in file. Of those:",
        );
        await expect(page.locator("ul li").nth(0)).toContainText("new note imported.");
        await expect(page.locator("ul li").nth(0)).toContainText("1");
        await expect(page.locator("ul li").nth(1)).toContainText("note already present in your collection.");
        await expect(page.locator("ul li").nth(1)).toContainText("1");
        await expect.poll(() => rpc.callsTo("importDone").length).toBe(1);
    });

    test("import error shows error page without alert", async ({ page, rpc }) => {
        const dialogs: string[] = [];
        page.on("dialog", async (dialog) => {
            dialogs.push(dialog.message());
            await dialog.dismiss();
        });
        mockNames(rpc);
        rpc.reply("getFieldNames", new StringList({ vals: ["Front", "Back"] }));
        rpc.reply("getCsvMetadata", metadata());
        rpc.on("importCsv", () => ({ status: 500, text: "CSV import failed" }));
        rpc.reply("importDialogRequireClose", new Empty({}));
        rpc.reply("latestProgress", progress());

        await page.goto("/import-csv/bad-import");
        await page.locator(".import").click();

        await expect(page.locator(".error-box .error-text")).toContainText("CSV import failed");
        expect(dialogs).toHaveLength(0);

        await page.locator(".error-box button").click();
        await expect.poll(() => rpc.callsTo("importDialogRequireClose").length).toBe(1);
    });
});
