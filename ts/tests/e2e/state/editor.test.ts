// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { expect, test } from "./fixtures";

import { Card } from "@generated/anki/cards_pb";
import { GetCustomColoursResponse } from "@generated/anki/collection_pb";
import { Bool } from "@generated/anki/generic_pb";
import {
    GetImageOcclusionNoteResponse,
    GetImageOcclusionNoteResponse_ImageOcclusion,
    GetImageOcclusionNoteResponse_ImageOcclusionNote,
    GetImageOcclusionNoteResponse_ImageOcclusionProperty,
    GetImageOcclusionNoteResponse_ImageOcclusionShape,
} from "@generated/anki/image_occlusion_pb";
import {
    DefaultsForAddingRequest,
    NoteFieldsCheckResponse,
    NoteFieldsCheckResponse_State,
    UpdateNotesRequest,
} from "@generated/anki/notes_pb";
import { Notetype, Notetype_Config_Kind, StockNotetype_OriginalStockKind } from "@generated/anki/notetypes_pb";

import {
    editableField,
    fieldContainer,
    loadEditorNote,
    makeNote,
    makeNotetype,
    openEditor,
    setupEditorBackend,
    stubBridgeCommand,
} from "./editor-helpers";

test.beforeEach(async ({ page }) => {
    await stubBridgeCommand(page);
});

test("add mode renders the default notetype and empty fields", async ({ page, rpc }) => {
    setupEditorBackend(rpc);
    await openEditor(page);
    await loadEditorNote(page, { initial: true });

    await expect(page.locator(".note-editor")).toBeVisible();
    const fields = page.locator(".field-container");
    await expect(fields).toHaveCount(2);
    await expect(fields.nth(0).locator(".label-name")).toHaveText("Front");
    await expect(fields.nth(1).locator(".label-name")).toHaveText("Back");
    await expect(editableField(page, 0)).toHaveText("");
    await expect(editableField(page, 1)).toHaveText("");
    await expect(page.getByRole("button", { name: "Add", exact: true })).toBeVisible();

    expect(rpc.callsTo("defaultsForAdding")).toHaveLength(1);
    expect(rpc.callsTo("getNotetype").length).toBeGreaterThan(0);
    expect(rpc.callsTo("getFieldNames")).toHaveLength(1);
    expect(rpc.callsTo("getClozeFieldOrds")).toHaveLength(1);
    expect(rpc.callsTo("newNote")).toHaveLength(1);
    expect(rpc.callsTo("noteFieldsCheck").length).toBeGreaterThan(0);
});

test("field configuration is rendered from the notetype", async ({ page, rpc }) => {
    const notetype = makeNotetype({
        fields: ["Front", "Back"],
        fieldConfigs: [
            { description: "Front help", collapsed: true, sticky: true },
            { plainText: true, rtl: true, fontName: "Courier", fontSize: 27 },
        ],
    });
    setupEditorBackend(rpc, { notetype });
    await openEditor(page);
    await loadEditorNote(page, { initial: true });

    const front = fieldContainer(page, 0);
    const back = fieldContainer(page, 1);
    await expect(front.locator(".editor-field")).toBeHidden();
    await expect(back.locator(".editor-field")).toBeVisible();
    await expect(back.getByRole("textbox")).toBeVisible();
    await expect
        .poll(() => editableField(page, 1).evaluate((el) => getComputedStyle(el).direction))
        .toBe("rtl");

    await front.locator(".collapse-label").click();
    await expect(front.locator(".editor-field")).toBeVisible();
});

test("cloze notetype enables cloze controls", async ({ page, rpc }) => {
    const notetype = makeNotetype({
        kind: Notetype_Config_Kind.CLOZE,
        fields: ["Text", "Back Extra"],
    });
    const clozeOrds = [0];
    setupEditorBackend(rpc, { notetype, clozeOrds });
    await openEditor(page);
    await loadEditorNote(page, { initial: true });

    await expect(page.locator(".field-container")).toHaveCount(2);
    const clozeButton = page.getByTitle("Cloze deletion (new card)");
    await expect(clozeButton).toBeVisible();

    const field = editableField(page, 0);
    await field.click();
    await page.keyboard.type("Hidden");
    await page.keyboard.press("ControlOrMeta+A");
    await expect(clozeButton).toBeEnabled();
    await clozeButton.click();
    await expect(field).toContainText("{{c1::Hidden}}");
});

test("image occlusion notetype shows the picker and hides image fields", async ({ page, rpc }) => {
    const notetype = makeNotetype({
        kind: Notetype_Config_Kind.NORMAL,
        originalStockKind: StockNotetype_OriginalStockKind.IMAGE_OCCLUSION,
        fields: ["Occlusions", "Image", "Header", "Back Extra"],
    });
    setupEditorBackend(rpc, { notetype });
    await openEditor(page);
    await loadEditorNote(page, { initial: true }, { waitForFields: false });

    await expect(page.locator(".image-occlusion-picker")).toBeVisible();
    await expect(page.locator("#io-pick-image-file")).toBeVisible();
    await expect(page.locator(".field-container")).toHaveCount(0);
    expect(rpc.callsTo("getImageOcclusionFields")).toHaveLength(1);
});

test("current mode loads populated fields, tags and duplicate state", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({
        id: 42n,
        notetypeId: notetype.id,
        fields: ["Hello", "World"],
        tags: ["alpha", "beta"],
    });
    setupEditorBackend(rpc, {
        notetype,
        notes: [note],
        noteFieldsCheckState: NoteFieldsCheckResponse_State.DUPLICATE,
    });
    await openEditor(page, "current");
    const loadArgs = { nid: 42n, notetypeId: notetype.id, initial: true };
    await loadEditorNote(page, loadArgs);

    await expect(editableField(page, 0)).toHaveText("Hello");
    await expect(editableField(page, 1)).toHaveText("World");
    await expect(page.locator(".editor-field.dupe")).toHaveCount(1);
    await expect(page.locator(".duplicate-link")).toHaveCount(1);
    await expect(page.getByText("alpha")).toBeVisible();
    await expect(page.getByText("beta")).toBeVisible();
    await expect(page.getByRole("button", { name: "Add", exact: true })).toHaveCount(0);
});

test("editing a field saves it and re-checks fields", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({
        id: 42n,
        notetypeId: notetype.id,
        fields: ["Old front", "Back"],
    });
    setupEditorBackend(rpc, { notetype, notes: [note] });
    await openEditor(page, "current");
    await loadEditorNote(page, {
        nid: 42n,
        notetypeId: notetype.id,
        initial: true,
    });

    await editableField(page, 0).click();
    await page.keyboard.type(" changed");
    await expect(editableField(page, 0)).toHaveText("Old front changed");
    await editableField(page, 1).click();
    await expect(editableField(page, 1)).toBeFocused();

    await expect
        .poll(() =>
            rpc
                .callsTo("updateNotes")
                .some((bytes) =>
                    UpdateNotesRequest.fromBinary(bytes).notes[0]?.fields[0]?.includes(
                        "changed",
                    )
                )
        )
        .toBe(true);
    const updates = rpc.callsTo("updateNotes");
    const update = UpdateNotesRequest.fromBinary(updates.at(-1)!);
    expect(update.notes).toHaveLength(1);
    expect(update.notes[0].id).toBe(42n);
    expect(update.notes[0].fields[0]).toContain("changed");
    await expect.poll(() => rpc.callsTo("noteFieldsCheck").length).toBeGreaterThan(1);
});

test("adding a note sends the fields and resets the editor", async ({ page, rpc }) => {
    const notetype = makeNotetype({
        fields: ["Front", "Back"],
        fieldConfigs: [{ sticky: true }, {}],
    });
    setupEditorBackend(rpc, { notetype });
    await openEditor(page);
    await loadEditorNote(page, { initial: true });

    await editableField(page, 0).click();
    await page.keyboard.type("Sticky front");
    await editableField(page, 1).click();
    await page.keyboard.type("Back side");
    await page.getByRole("button", { name: "Add", exact: true }).click();

    await expect.poll(() => rpc.callsTo("addNote").length).toBe(1);
    const request = rpc.callsTo("addNote")[0];
    expect(new TextDecoder().decode(request)).toContain("Sticky front");
    expect(new TextDecoder().decode(request)).toContain("Back side");
    await expect(editableField(page, 0)).toHaveText("Sticky front");
    await expect(editableField(page, 1)).toHaveText("");
});

test("missing cloze add prompts the user and respects cancellation", async ({ page, rpc }) => {
    setupEditorBackend(rpc, {
        noteFieldsCheck: () =>
            new NoteFieldsCheckResponse({
                state: NoteFieldsCheckResponse_State.MISSING_CLOZE,
            }),
    });
    rpc.reply("askUser", new Bool({ val: false }));
    await openEditor(page);
    await loadEditorNote(page, { initial: true });

    await editableField(page, 0).click();
    await page.keyboard.type("Plain text");
    await page.getByRole("button", { name: "Add", exact: true }).click();

    await expect.poll(() => rpc.callsTo("askUser").length).toBe(1);
    expect(rpc.callsTo("addNote")).toHaveLength(0);
    await expect(editableField(page, 0)).toHaveText("Plain text");
});

test("empty note shows a warning message box instead of adding", async ({ page, rpc }) => {
    setupEditorBackend(rpc, {
        noteFieldsCheck: () =>
            new NoteFieldsCheckResponse({
                state: NoteFieldsCheckResponse_State.EMPTY,
            }),
    });
    await openEditor(page);
    await loadEditorNote(page, { initial: true });

    await page.getByRole("button", { name: "Add", exact: true }).click();

    await expect.poll(() => rpc.callsTo("showMessageBox").length).toBe(1);
    expect(rpc.callsTo("addNote")).toHaveLength(0);
});

test("deleted note on load keeps the previously loaded fields", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({
        id: 42n,
        notetypeId: notetype.id,
        fields: ["Existing", "Content"],
    });
    setupEditorBackend(rpc, { notetype, notes: [note] });
    await openEditor(page, "browser");
    await loadEditorNote(page, { nid: 42n, notetypeId: notetype.id, initial: true });
    await expect(editableField(page, 0)).toHaveText("Existing");
    await expect(editableField(page, 1)).toHaveText("Content");

    rpc.on("getNote", () => ({ status: 500, text: "note was deleted" }));
    await loadEditorNote(
        page,
        { nid: 99n, notetypeId: notetype.id, initial: true },
        { waitForFields: false },
    );

    await expect(page.locator(".field-container")).toHaveCount(2);
    await expect(editableField(page, 0)).toHaveText("Existing");
    await expect(editableField(page, 1)).toHaveText("Content");
    expect(rpc.callsTo("getNote")).toHaveLength(2);
});

test("shift+f9 makes all fields sticky and preserves them after adding", async ({ page, rpc }) => {
    setupEditorBackend(rpc);
    await openEditor(page);
    await loadEditorNote(page, { initial: true });

    await editableField(page, 0).click();
    await page.keyboard.type("One");
    await editableField(page, 1).click();
    await page.keyboard.type("Two");
    await page.keyboard.press("Shift+F9");

    await expect.poll(() => rpc.callsTo("updateNotetype").length).toBe(1);
    const updated = Notetype.fromBinary(rpc.callsTo("updateNotetype")[0]);
    expect(updated.fields.map((field) => field.config?.sticky)).toEqual([true, true]);
    await expect.poll(() => page.locator(".field-container span.highlighted").count()).toBe(2);

    await page.getByRole("button", { name: "Add", exact: true }).click();
    await expect.poll(() => rpc.callsTo("addNote").length).toBe(1);
    await expect(editableField(page, 0)).toHaveText("One");
    await expect(editableField(page, 1)).toHaveText("Two");
});

test("browser mode shows preview and invokes the bridge command", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({
        id: 42n,
        notetypeId: notetype.id,
        fields: ["Front", "Back"],
    });
    setupEditorBackend(rpc, { notetype, notes: [note] });
    await openEditor(page, "browser");
    await loadEditorNote(page, { nid: 42n, notetypeId: notetype.id, initial: true });

    await page.getByRole("button", { name: "Preview", exact: true }).click();
    const calls = await page.evaluate(() => (globalThis as any).__bridgeCalls);
    expect(calls).toContain("preview");
});

test("add mode uses the current review card's home deck default", async ({ page, rpc }) => {
    setupEditorBackend(rpc);
    rpc.reply("getCard", new Card({ id: 77n, deckId: 6n, originalDeckId: 5n }));
    await openEditor(page);
    await loadEditorNote(page, { initial: true, reviewerCardId: 77n });

    expect(rpc.callsTo("getCard")).toHaveLength(1);
    const request = DefaultsForAddingRequest.fromBinary(
        rpc.callsTo("defaultsForAdding")[0],
    );
    expect(request.homeDeckOfCurrentReviewCard).toBe(5n);
});

test("editing an existing image occlusion note loads its mask editor", async ({ page, rpc }) => {
    const svg =
        "<svg xmlns=\"http://www.w3.org/2000/svg\" width=\"100\" height=\"100\"><rect width=\"100\" height=\"100\" fill=\"red\"/></svg>";
    const notetype = makeNotetype({
        kind: Notetype_Config_Kind.NORMAL,
        originalStockKind: StockNotetype_OriginalStockKind.IMAGE_OCCLUSION,
        fields: ["Occlusions", "Image", "Header", "Back Extra"],
    });
    const note = makeNote({
        id: 42n,
        notetypeId: notetype.id,
        fields: [
            "{{c1::image-occlusion:rect:left=0.1:top=0.2:width=0.3:height=0.4:oi=1}}",
            "<img src=\"existing.svg\">",
            "Header",
            "Extra",
        ],
    });
    setupEditorBackend(rpc, {
        notetype,
        notes: [note],
        imageOcclusionFields: { occlusions: 0, image: 1, header: 2, backExtra: 3 },
    });
    rpc.reply("getCustomColours", new GetCustomColoursResponse({ colours: [] }));
    rpc.reply(
        "getImageOcclusionNote",
        new GetImageOcclusionNoteResponse({
            value: {
                case: "note",
                value: new GetImageOcclusionNoteResponse_ImageOcclusionNote({
                    imageData: new TextEncoder().encode(svg),
                    imageFileName: "existing.svg",
                    header: "Header",
                    backExtra: "Extra",
                    tags: [],
                    occludeInactive: false,
                    occlusions: [
                        new GetImageOcclusionNoteResponse_ImageOcclusion({
                            ordinal: 1,
                            shapes: [
                                new GetImageOcclusionNoteResponse_ImageOcclusionShape({
                                    shape: "rect",
                                    properties: [
                                        new GetImageOcclusionNoteResponse_ImageOcclusionProperty(
                                            { name: "left", value: "0.1" },
                                        ),
                                        new GetImageOcclusionNoteResponse_ImageOcclusionProperty(
                                            { name: "top", value: "0.2" },
                                        ),
                                        new GetImageOcclusionNoteResponse_ImageOcclusionProperty(
                                            { name: "width", value: "0.3" },
                                        ),
                                        new GetImageOcclusionNoteResponse_ImageOcclusionProperty(
                                            { name: "height", value: "0.4" },
                                        ),
                                    ],
                                }),
                            ],
                        }),
                    ],
                }),
            },
        }),
    );

    await openEditor(page, "current");
    await loadEditorNote(
        page,
        { nid: 42n, notetypeId: notetype.id, initial: true },
        { waitForFields: false },
    );
    await page.waitForFunction(() => {
        const canvas = (globalThis as any).canvas;
        return typeof canvas?.getObjects === "function"
            && canvas.getObjects().some((object: any) => object.id !== "boundingBox");
    });
    expect(rpc.callsTo("getImageOcclusionNote")).toHaveLength(1);
    const occlusions = await page.evaluate(() =>
        (globalThis as any).canvas
            .getObjects()
            .filter((object: any) => object.id !== "boundingBox")
    );
    expect(occlusions.length).toBeGreaterThan(0);
});
