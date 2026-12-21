// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { expect, type Page } from "@playwright/test";

import { HtmlToTextLineRequest } from "@generated/anki/card_rendering_pb";
import { OpChanges, OpChangesWithCount } from "@generated/anki/collection_pb";
import { ConfigKey_Bool, GetConfigBoolRequest, SetConfigJsonRequest } from "@generated/anki/config_pb";
import { Deck, DeckId, DeckNameId, DeckNames } from "@generated/anki/decks_pb";
import { SetSettingJsonRequest } from "@generated/anki/frontend_pb";
import { Bool, Empty, Json, String as GenericString, StringList, UInt32 } from "@generated/anki/generic_pb";
import { GetImageOcclusionFieldsResponse, ImageOcclusionFieldIndexes } from "@generated/anki/image_occlusion_pb";
import {
    AddNoteRequest,
    AddNoteResponse,
    DeckAndNotetype,
    Note,
    NoteFieldsCheckResponse,
    NoteFieldsCheckResponse_State,
    NoteId,
    UpdateNotesRequest,
} from "@generated/anki/notes_pb";
import {
    GetClozeFieldOrdsResponse,
    Notetype,
    Notetype_Config,
    Notetype_Config_Kind,
    Notetype_Field,
    Notetype_Field_Config,
    NotetypeId,
    NotetypeNameId,
    NotetypeNames,
    StockNotetype_OriginalStockKind,
} from "@generated/anki/notetypes_pb";
import type { MockRpc } from "./fixtures";

const encoder = new TextEncoder();
const decoder = new TextDecoder();

export function jsonMessage(value: unknown): Json {
    return new Json({ json: encoder.encode(JSON.stringify(value)) });
}

function parseJsonBytes(bytes: Uint8Array): unknown {
    return JSON.parse(decoder.decode(bytes));
}

export interface MakeNotetypeOptions {
    id?: bigint;
    name?: string;
    fields?: string[];
    fieldConfigs?: Partial<Notetype_Field_Config>[];
    kind?: Notetype_Config_Kind;
    originalStockKind?: StockNotetype_OriginalStockKind;
    config?: Partial<Notetype_Config>;
}

export function makeNotetype({
    id = 1n,
    name = "Basic",
    fields = ["Front", "Back"],
    fieldConfigs = [],
    kind = Notetype_Config_Kind.NORMAL,
    originalStockKind = StockNotetype_OriginalStockKind.BASIC,
    config = {},
}: MakeNotetypeOptions = {}): Notetype {
    return new Notetype({
        id,
        name,
        config: new Notetype_Config({
            kind,
            originalStockKind,
            css: ".card {}",
            ...config,
        }),
        fields: fields.map(
            (fieldName, index) =>
                new Notetype_Field({
                    ord: new UInt32({ val: index }),
                    name: fieldName,
                    config: new Notetype_Field_Config({
                        fontSize: 20,
                        ...fieldConfigs[index],
                    }),
                }),
        ),
    });
}

export function makeNote({
    id = 42n,
    notetypeId,
    fields,
    tags = [],
}: {
    id?: bigint;
    notetypeId: bigint;
    fields: string[];
    tags?: string[];
}): Note {
    return new Note({
        id,
        guid: "guid",
        notetypeId,
        fields,
        tags,
    });
}

export interface EditorBackendOptions {
    notetype?: Notetype;
    deckName?: string;
    note?: Note;
    notes?: Note[];
    noteFieldsCheckState?: NoteFieldsCheckResponse_State;
    advancedUi?: boolean;
    uiSplit?: Record<string, boolean> | null;
    configJson?: Record<string, unknown>;
    profileConfig?: Record<string, unknown>;
    meta?: Record<string, unknown>;
    clozeOrds?: number[];
    noteFieldsCheck?: () => NoteFieldsCheckResponse;
    imageOcclusionFields?: Partial<ImageOcclusionFieldIndexes>;
    onAddNote?: (request: AddNoteRequest) => AddNoteResponse;
}

/**
 * Registers the RPC responses the editor needs to load, plus config reads.
 * Tests override individual handlers afterwards via rpc.on()/rpc.reply().
 */
export function setupEditorBackend(rpc: MockRpc, options: EditorBackendOptions = {}): void {
    let notetype = options.notetype ?? makeNotetype();
    const deckId = 1n;
    const notes = new Map<bigint, Note>();
    for (const note of [...(options.note ? [options.note] : []), ...(options.notes ?? [])]) {
        notes.set(note.id, note);
    }

    const configJson: Record<string, unknown> = {
        pasteImagesAsPng: false,
        pasteStripsFormatting: false,
        normalizeNoteText: false,
        ...options.configJson,
    };
    const profileConfig = { ...options.profileConfig };
    const meta = { addTagsCollapsed: false, ...options.meta };

    rpc.reply(
        "getNotetypeNames",
        new NotetypeNames({
            entries: [new NotetypeNameId({ id: notetype.id, name: notetype.name })],
        }),
    );
    rpc.reply(
        "getDeck",
        new Deck({ id: deckId, name: options.deckName ?? "Default" }),
    );
    rpc.reply(
        "getDeckNames",
        new DeckNames({
            entries: [new DeckNameId({ id: deckId, name: options.deckName ?? "Default" })],
        }),
    );
    rpc.reply(
        "defaultsForAdding",
        new DeckAndNotetype({ deckId, notetypeId: notetype.id }),
    );
    const requireNotetype = (ntid: bigint): Notetype => {
        if (ntid !== notetype.id) {
            throw new Error(`Unmocked notetype id: ${ntid}`);
        }
        return notetype;
    };
    rpc.on("getNotetype", (body) => {
        const request = NotetypeId.fromBinary(body);
        return requireNotetype(request.ntid);
    });
    rpc.on("updateNotetype", (body) => {
        notetype = Notetype.fromBinary(body);
        return new OpChanges();
    });
    rpc.on("getFieldNames", (body) => {
        const current = requireNotetype(NotetypeId.fromBinary(body).ntid);
        return new StringList({ vals: current.fields.map((field) => field.name) });
    });
    rpc.on("getClozeFieldOrds", (body) => {
        const current = requireNotetype(NotetypeId.fromBinary(body).ntid);
        const ords = options.clozeOrds
            ?? current.fields
                .filter((field) => field.name === "Text" || field.name === "Cloze")
                .map((field) => field.ord?.val ?? 0);
        return new GetClozeFieldOrdsResponse({ ords });
    });
    rpc.on("newNote", (body) => {
        const request = NotetypeId.fromBinary(body);
        requireNotetype(request.ntid);
        return makeNote({
            notetypeId: request.ntid,
            fields: notetype.fields.map(() => ""),
        });
    });
    rpc.on("getNote", (body) => {
        const request = NoteId.fromBinary(body);
        return notes.get(request.nid) ?? new Note({ id: request.nid });
    });
    rpc.on("defaultDeckForNotetype", () => new DeckId({ did: deckId }));
    rpc.on("getImageOcclusionFields", () =>
        new GetImageOcclusionFieldsResponse({
            fields: new ImageOcclusionFieldIndexes({
                occlusions: 0,
                image: 1,
                header: 2,
                backExtra: 3,
                ...options.imageOcclusionFields,
            }),
        }));
    rpc.on("encodeIriPaths", (body) => body);
    rpc.on("decodeIriPaths", (body) => body);
    rpc.on(
        "htmlToTextLine",
        (body) =>
            new GenericString({
                val: HtmlToTextLineRequest.fromBinary(body).text,
            }),
    );
    rpc.on("noteFieldsCheck", () =>
        options.noteFieldsCheck?.()
            ?? new NoteFieldsCheckResponse({
                state: options.noteFieldsCheckState ?? NoteFieldsCheckResponse_State.NORMAL,
            }));
    rpc.on("getConfigBool", (body) => {
        const key = GetConfigBoolRequest.fromBinary(body).key;
        if (key === ConfigKey_Bool.ADVANCED_UI) {
            return new Bool({ val: options.advancedUi ?? false });
        }
        if (key === ConfigKey_Bool.PASTE_IMAGES_AS_PNG) {
            return new Bool({ val: Boolean(configJson.pasteImagesAsPng) });
        }
        if (key === ConfigKey_Bool.PASTE_STRIPS_FORMATTING) {
            return new Bool({ val: Boolean(configJson.pasteStripsFormatting) });
        }
        if (key === ConfigKey_Bool.NORMALIZE_NOTE_TEXT) {
            return new Bool({ val: Boolean(configJson.normalizeNoteText) });
        }
        return new Bool({ val: false });
    });
    rpc.on("getConfigJson", (body) => {
        const key = readStringBody(body);
        return jsonMessage(key in configJson ? configJson[key] : null);
    });
    rpc.on("getProfileConfigJson", (body) => {
        const key = readStringBody(body);
        return jsonMessage(key in profileConfig ? profileConfig[key] : null);
    });
    rpc.on("getMetaJson", (body) => {
        const key = readStringBody(body);
        return jsonMessage(key in meta ? meta[key] : null);
    });
    rpc.on("getUiSplit", () => jsonMessage(options.uiSplit ?? null));
    rpc.on("setConfigJson", (body) => {
        const request = SetConfigJsonRequest.fromBinary(body);
        configJson[request.key] = parseJsonBytes(request.valueJson);
        return new OpChanges();
    });
    rpc.on("setProfileConfigJson", (body) => {
        const request = SetSettingJsonRequest.fromBinary(body);
        profileConfig[request.key] = parseJsonBytes(request.valueJson);
        return new Empty();
    });
    rpc.on("setMetaJson", (body) => {
        const request = SetSettingJsonRequest.fromBinary(body);
        meta[request.key] = parseJsonBytes(request.valueJson);
        return new Empty();
    });
    rpc.on("updateNote", () => new OpChanges());
    rpc.on("updateNotes", (body) => {
        UpdateNotesRequest.fromBinary(body);
        return new OpChanges();
    });
    rpc.on(
        "addNote",
        (body) =>
            options.onAddNote?.(AddNoteRequest.fromBinary(body))
                ?? new AddNoteResponse({
                    noteId: 43n,
                    changes: new OpChangesWithCount({ count: 1 }),
                }),
    );
    rpc.on("extractMediaFiles", () => new StringList({ vals: [] }));

    rpc.on("closeAddCards", () => new Empty());
    rpc.on("closeEditCurrent", () => new Empty());
    rpc.on("askUser", () => new Bool({ val: true }));
    rpc.on("showMessageBox", () => new Empty());
    rpc.on("getMediaFilesNames", () => new StringList({ vals: [] }));
}

function readStringBody(body: Uint8Array): string {
    return GenericString.fromBinary(body).val;
}

export function stubBridgeCommand(page: Page): void {
    return void page.addInitScript(() => {
        const calls: unknown[] = [];
        (globalThis as any).__bridgeCalls = calls;
        (globalThis as any).bridgeCommand = (command: unknown) => {
            calls.push(command);
        };
    });
}

export async function openEditor(
    page: Page,
    mode: "add" | "browser" | "current" = "add",
): Promise<void> {
    await page.goto(`/editor/?mode=${mode}`);
    await expect(page.locator(".note-editor")).toBeVisible();
    await page.waitForFunction(() => typeof (globalThis as any).loadNote === "function");
}

export async function loadEditorNote(
    page: Page,
    args: Record<string, unknown> = { initial: true },
    options: { waitForFields?: boolean } = {},
): Promise<void> {
    await page.evaluate(
        (loadArgs) => (globalThis as any).loadNote(loadArgs),
        args,
    );
    if (options.waitForFields !== false) {
        await expect(page.locator(".field-container").first()).toBeVisible();
    }
}

export const loadNote = loadEditorNote;

export function fieldContainer(page: Page, index: number) {
    return page.locator(`.field-container[data-index="${index}"]`);
}

export function editableField(page: Page, index: number) {
    return fieldContainer(page, index)
        .locator(".rich-text-editable")
        .locator("anki-editable[contenteditable='true']");
}

export const editable = editableField;

export async function setFieldText(
    page: Page,
    index: number,
    text: string,
): Promise<void> {
    const field = editableField(page, index);
    await field.click();
    await field.fill(text);
}

export async function getFieldText(
    page: Page,
    index: number,
): Promise<string> {
    return await editableField(page, index).innerText();
}
