// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { ConvertPastedImageResponse } from "@generated/anki/frontend_pb";
import { Empty, String as ProtoString } from "@generated/anki/generic_pb";
import { AddMediaFromUrlResponse } from "@generated/anki/media_pb";
import { UpdateNotesRequest } from "@generated/anki/notes_pb";
import { Notetype, Notetype_Config_Kind } from "@generated/anki/notetypes_pb";
import { CompleteTagRequest, CompleteTagResponse } from "@generated/anki/tags_pb";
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
import { expect, test } from "./fixtures";

test.beforeEach(async ({ page }) => {
    await stubBridgeCommand(page);
});

test("tag editor covers autocomplete, editing, selection, clipboard and removal", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({
        notetypeId: notetype.id,
        fields: ["Front text", "Back text"],
        tags: ["alpha", "beta", "gamma"],
    });
    setupEditorBackend(rpc, { notetype, note });
    rpc.on("completeTag", (body) => {
        const { input } = CompleteTagRequest.fromBinary(body);
        let tags: string[] = [];
        if (input === "al") {
            tags = ["alpha", "alphabet", "alpine"];
        } else if (input === "be") {
            tags = ["beta", "betamax"];
        }
        return new CompleteTagResponse({ tags });
    });
    await openEditor(page, "current");
    await loadEditorNote(page, {
        nid: note.id,
        notetypeId: notetype.id,
        initial: true,
    });
    const tagEditor = page.locator(".tag-editor");
    await expect(tagEditor).toBeVisible();

    // Enter edit mode on beta and exercise autocomplete navigation/selection.
    await tagEditor.locator("button.tag", { hasText: "beta" }).click();
    const input = tagEditor.locator("input.tag-input");
    await expect(input).toBeFocused();
    const ensureTagInput = async (): Promise<void> => {
        if ((await input.count()) === 0) {
            await tagEditor.locator(".tag-add-button").click();
        }
        await expect(input).toBeFocused();
    };
    await input.fill("");
    await input.type("al");
    const menu = page.locator(".autocomplete-menu");
    await expect(menu).toBeVisible();
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowUp");
    await page.keyboard.press("Tab");
    await page.keyboard.press("Shift+Tab");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await expect(tagEditor.locator("button.tag", { hasText: "alpine" })).toHaveCount(1);

    // Split on space/colon, join with Delete/Backspace, move between tags.
    await ensureTagInput();
    await input.fill("");
    await input.type("one two:three");
    await input.press("Space");
    await input.press("Enter");
    await ensureTagInput();
    await input.fill("");
    await input.press("Delete");
    await input.press("Home");
    await input.press("Backspace");

    // Append with toolbar button and autocomplete menu choose.
    await tagEditor.locator(".tag-add-button").click();
    await ensureTagInput();
    await input.fill("be");
    await page.keyboard.press("ArrowDown");
    await page.keyboard.press("Enter");
    await ensureTagInput();
    await input.press("Escape");

    // Paste multiple tags and copy/cut within the input.
    await ensureTagInput();
    await input.fill("pasta");
    await input.evaluate((element) => {
        const data = new DataTransfer();
        data.setData("text/plain", "pasteone pastetwo:pastedthree");
        element.dispatchEvent(
            new ClipboardEvent("paste", { clipboardData: data, bubbles: true }),
        );
    });
    await input.evaluate((element) => {
        const el = element as HTMLInputElement;
        el.setSelectionRange(0, 3);
        el.dispatchEvent(
            new ClipboardEvent("copy", {
                clipboardData: new DataTransfer(),
                bubbles: true,
            }),
        );
        el.dispatchEvent(
            new ClipboardEvent("cut", {
                clipboardData: new DataTransfer(),
                bubbles: true,
            }),
        );
    });
    await input.press("Tab");

    // Duplicate names are rejected on blur; the existing tag is retained.
    await ensureTagInput();
    await input.fill("alpha");
    await input.blur();
    await expect(tagEditor.locator("button.tag", { hasText: "alpha" })).toHaveCount(1);

    // Select tags with Ctrl+click and use the selection menu.
    await page.keyboard.down("Control");
    await tagEditor.locator("button.tag").nth(0).click();
    await tagEditor.locator("button.tag").nth(1).click();
    await page.keyboard.up("Control");
    const selectionButton = tagEditor.locator(".tags-selected-button");
    const menuItems = page.locator(".dropdown-item");
    const openSelectionMenu = async (): Promise<void> => {
        if (!(await menuItems.first().isVisible())) {
            await selectionButton.click();
        }
        await expect(menuItems.first()).toBeVisible();
    };
    await expect(selectionButton).toBeVisible();
    await openSelectionMenu();
    const selectAll = menuItems.filter({ hasText: /^select all tags/i });
    await expect(selectAll).toBeVisible();
    await selectAll.click();
    await openSelectionMenu();
    const copyItem = menuItems.filter({ hasText: /^copy tags/i });
    await expect(copyItem).toBeVisible();
    await copyItem.click();
    await page.keyboard.down("Control");
    await tagEditor.locator("button.tag").nth(0).click();
    await page.keyboard.up("Control");
    await openSelectionMenu();
    const removeItem = menuItems.filter({ hasText: /^remove tags/i }).first();
    await expect(removeItem).toBeVisible();
    await removeItem.click();

    // Hover a tag and delete it via its delete badge.
    await tagEditor.locator("button.tag").first().hover();
    const deleteBadge = page.locator("button.tag .tag-icon-hover").first();
    await expect(deleteBadge).toBeVisible();
    const tagsBeforeDelete = await tagEditor.locator("button.tag").count();
    await deleteBadge.click();
    await expect(tagEditor.locator("button.tag")).toHaveCount(tagsBeforeDelete - 1);

    // Ensure tag edits were saved back to the backend.
    await expect
        .poll(
            () => rpc.callsTo("updateNote").length + rpc.callsTo("updateNotes").length,
        )
        .toBeGreaterThan(0);
    const savedTagUpdates = rpc
        .callsTo("updateNotes")
        .flatMap((bytes) => UpdateNotesRequest.fromBinary(bytes).notes);
    expect(
        savedTagUpdates.every(
            (updatedNote) =>
                updatedNote.tags.filter((tag) => tag === "alpha").length <= 1
                && new Set(updatedNote.tags).size === updatedNote.tags.length,
        ),
    ).toBe(true);

    // Also cover editing inside the note body after tags.
    const front = editableField(page, 0);
    await front.click();
    await front.fill("Body text");
});

test("editor toolbar formats, colors, lists, latex and options", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({
        notetypeId: notetype.id,
        fields: ["hello world", ""],
        tags: [],
    });
    setupEditorBackend(rpc, { notetype, note, advancedUi: true });
    rpc.reply("saveCustomColours", new Empty({}));
    await openEditor(page, "current");
    await loadEditorNote(page, {
        nid: note.id,
        notetypeId: notetype.id,
        initial: true,
    });

    const front = editableField(page, 0);
    await front.press("ControlOrMeta+A");

    // Inline formatting around an active selection.
    for (const name of [/bold text/i, /italic text/i, /underline text/i]) {
        const button = page.getByRole("button", { name }).first();
        await expect(button).toBeVisible();
        await button.click();
    }

    await front.press("ControlOrMeta+A");
    for (const name of [/superscript/i, /subscript/i, /highlight/i]) {
        const button = page.getByRole("button", { name }).first();
        await expect(button).toBeVisible();
        await button.click();
    }

    // Text color picker opens and updates the last used color.
    const colorInputs = page.locator("input[type=color]");
    await expect(colorInputs.first()).toBeVisible();
    await colorInputs.first().fill("#ff0000");
    await colorInputs.first().dispatchEvent("change");
    await front.press("ControlOrMeta+A");
    await expect
        .poll(() =>
            front.evaluate((element) =>
                Array.from(element.querySelectorAll("span")).some(
                    (span) => span.style.color === "rgb(255, 0, 0)",
                )
            )
        )
        .toBe(true);
    const colorButton = page.getByRole("button", { name: /text color/i }).first();
    await expect(colorButton).toBeVisible();
    await colorButton.click();

    // Lists, alignment, and block controls.
    for (const name of [/unordered list/i, /ordered list/i]) {
        const button = page.getByRole("button", { name }).first();
        await expect(button).toBeVisible();
        await button.click();
    }

    // Open and close the split alignment menu.
    const alignButton = page.getByRole("button", { name: /alignment/i }).first();
    await expect(alignButton).toBeVisible();
    const ensureAlignMenu = async (): Promise<void> => {
        const first = page.getByRole("button", { name: /align left/i }).first();
        if (!(await first.isVisible())) {
            await alignButton.click();
            await expect(first).toBeVisible();
        }
    };
    await ensureAlignMenu();
    for (const name of [/align left/i, /^center/i, /align right/i, /justify/i]) {
        await ensureAlignMenu();
        const item = page.getByRole("button", { name }).first();
        await expect(item).toBeVisible();
        await item.click();
    }
    for (const name of [/decrease indent/i, /increase indent/i]) {
        await ensureAlignMenu();
        const item = page.getByRole("button", { name }).first();
        await expect(item).toBeVisible();
        page.once("dialog", (dialog) => dialog.accept());
        await item.click();
    }

    // Remove-formatting button after formats are active.
    const removeFormat = page.getByRole("button", { name: /^remove formatting/i }).first();
    await expect(removeFormat).toBeVisible();
    await removeFormat.click();

    // Open the MathJax editor via the latex button.
    await front.press("ControlOrMeta+A");
    const latex = page.getByRole("button", { name: /equations/i }).first();
    await expect(latex).toBeVisible();
    await latex.click();
    const inline = page
        .locator(".dropdown-item")
        .filter({ has: page.getByText("MathJax inline", { exact: true }) });
    await expect(inline).toBeVisible();
    await inline.click();
    const mathjax = front.locator("anki-mathjax").first();
    await expect(mathjax).toHaveAttribute("focusonmount", "");
    await expect
        .poll(() =>
            mathjax.evaluate((element) => {
                const stored = (element as HTMLElement).dataset.mathjax;
                return stored ?? element.textContent ?? "";
            })
        )
        .toContain("hello world");
});

test("editor toolbar media, equations and remove-format menus", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({
        notetypeId: notetype.id,
        fields: ["hello", ""],
        tags: [],
    });
    setupEditorBackend(rpc, { notetype, note, advancedUi: true });
    rpc.reply("openFilePicker", new ProtoString({ val: "/tmp/pic.png" }));
    rpc.reply("addMediaFromPath", new ProtoString({ val: "attached.mp3" }));
    rpc.reply("recordAudio", new ProtoString({ val: "/tmp/rec.wav" }));
    rpc.reply("playFile", new Empty({}));
    await openEditor(page, "current");
    await loadEditorNote(page, {
        nid: note.id,
        notetypeId: notetype.id,
        initial: true,
    });

    const front = editableField(page, 0);
    await front.click();

    await page.locator("button[title^=\"Attach pictures\"]").first().click();
    await expect.poll(() => rpc.callsTo("openFilePicker").length).toBe(1);
    await expect.poll(() => rpc.callsTo("addMediaFromPath").length).toBe(1);
    await expect.poll(() => rpc.callsTo("playFile").length).toBeGreaterThan(0);

    await page.locator("button[title^=\"Record audio\"]").first().click();
    await expect.poll(() => rpc.callsTo("recordAudio").length).toBe(1);

    const equations = page.locator("button[title=\"Equations\"]").first();
    const menuItems = page.locator(".dropdown-item");
    const menuItem = (label: string) => menuItems.filter({ has: page.getByText(label, { exact: true }) });
    for (
        const label of [
            "MathJax inline",
            "MathJax block",
            "MathJax chemistry",
            "LaTeX",
            "LaTeX equation",
            "LaTeX math env.",
        ]
    ) {
        await equations.click();
        const item = menuItem(label);
        await expect(item).toBeVisible();
        const htmlBefore = await front.innerHTML();
        await item.click();
        await expect.poll(() => front.innerHTML()).not.toBe(htmlBefore);
    }
    await page.getByRole("button", { name: "Options" }).click();
    const preview = menuItem("MathJax Preview");
    await expect(preview).toBeVisible();
    await preview.click();
    await front.click();
    for (const label of ["MathJax inline", "MathJax block", "MathJax chemistry"]) {
        await equations.click();
        const item = menuItem(label);
        await expect(item).toBeVisible();
        const htmlBefore = await front.innerHTML();
        await item.click();
        await expect.poll(() => front.innerHTML()).not.toBe(htmlBefore);
    }

    const removeMenu = page.locator(".remove-format-button").first();
    const modifierCases: ("Alt" | "Shift")[][] = [["Alt", "Shift"], ["Alt"], []];
    for (const modifiers of modifierCases) {
        const item = menuItem("Bold text");
        if (!(await item.isVisible())) {
            await removeMenu.click();
        }
        await expect(item).toBeVisible();
        await item.click({ modifiers });
    }
});

type PastePayload = {
    html?: string;
    text?: string;
    uriList?: string;
    files?: { name: string; type: string; bytes: number[] }[];
};

async function fireClipboardEvent(
    field: ReturnType<typeof editableField>,
    type: "paste" | "copy" | "cut" | "drop" | "dragover" | "dragstart",
    payload: PastePayload,
): Promise<void> {
    await field.evaluate(
        (el, { type, payload }) => {
            const dt = new DataTransfer();
            if (payload.html) {
                dt.setData("text/html", payload.html);
            }
            if (payload.text) {
                dt.setData("text/plain", payload.text);
            }
            if (payload.uriList) {
                dt.setData("text/uri-list", payload.uriList);
            }
            for (const file of payload.files ?? []) {
                dt.items.add(
                    new File([new Uint8Array(file.bytes)], file.name, {
                        type: file.type,
                    }),
                );
            }
            const ev = type === "paste" || type === "copy" || type === "cut"
                ? new ClipboardEvent(type, {
                    bubbles: true,
                    cancelable: true,
                    composed: true,
                })
                : new DragEvent(type, {
                    bubbles: true,
                    cancelable: true,
                    composed: true,
                });
            Object.defineProperty(ev, "clipboardData", { value: dt });
            Object.defineProperty(ev, "dataTransfer", { value: dt });
            let target = el as HTMLElement;
            while (target.shadowRoot) {
                const inner = target.shadowRoot.querySelector<HTMLElement>(
                    "[contenteditable='true']",
                ) ?? target.shadowRoot.querySelector<HTMLElement>(".editable");
                if (!inner) {
                    break;
                }
                target = inner;
            }
            target.focus();
            target.dispatchEvent(ev);
        },
        { type, payload } as const,
    );
}

test("rich text options menu and context menu execute actions", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({
        notetypeId: notetype.id,
        fields: ["hello world", "Back text"],
    });
    setupEditorBackend(rpc, { notetype, note });
    rpc.reply("setConfigJson", new Empty());
    await openEditor(page, "current");
    await loadEditorNote(page, {
        nid: note.id,
        notetypeId: notetype.id,
        initial: true,
    });

    const field = editableField(page, 0);
    await field.press("ControlOrMeta+A");

    const optionsButton = page.getByRole("button", { name: "Options" });
    for (const item of ["Shrink Images", "MathJax Preview", "Auto-close HTML tags"]) {
        const menuItem = page.getByText(item, { exact: true }).last();
        if (!(await menuItem.isVisible())) {
            await optionsButton.click();
        }
        await menuItem.click();
    }
    if (await page.locator(".dropdown-item:visible").count()) {
        await page.keyboard.press("Escape");
    }
    await expect.poll(() => rpc.callsTo("setConfigJson").length).toBeGreaterThan(0);

    await field.press("ControlOrMeta+A");
    await field.click({ button: "right" });
    const menu = page.locator(".context-menu");
    await expect(menu).toBeVisible();
    for (const [index, action] of ["Cut", "Copy", "Paste"].entries()) {
        const item = menu.getByText(action, { exact: true });
        await expect(item).toBeVisible();
        await item.click();
        if (index < 2) {
            await field.click({ button: "right" });
            await expect(menu).toBeVisible();
        }
    }
    const bridgeCalls = await page.evaluate(() => (globalThis as any).__bridgeCalls);
    expect(JSON.stringify(bridgeCalls)).toMatch(/cut|copy|paste/i);
});

test("paste, copy, drop and HTML filter branches cover media and sanitisation paths", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const note = makeNote({ notetypeId: notetype.id, fields: ["", ""] });
    setupEditorBackend(rpc, { notetype, note });
    rpc.reply(
        "addMediaFromUrl",
        new AddMediaFromUrlResponse({ filename: "download.png" }),
    );
    rpc.reply("playFile", new Empty({}));
    rpc.on("addMediaFile", (body) => {
        const decoded = new TextDecoder().decode(body);
        return new ProtoString({
            val: decoded.includes("sound.mp3") ? "sound.mp3" : "pasted.png",
        });
    });
    rpc.reply(
        "convertPastedImage",
        new ConvertPastedImageResponse({ data: new Uint8Array([1, 2, 3]) }),
    );
    await openEditor(page, "add");
    await loadEditorNote(page, { notetypeId: notetype.id, initial: true });
    const front = editableField(page, 0);
    await front.click();

    // Plain text with whitespace, a URL and an inline data image.
    const mediaBeforeText = rpc.callsTo("addMediaFile").length;
    const urlBeforeText = rpc.callsTo("addMediaFromUrl").length;
    await fireClipboardEvent(front, "paste", {
        text: "  hello   world\tline\nhttp://example.com/a.png data:image/png;base64,iVBORw0KGgo=",
    });
    await expect.poll(() => front.innerText()).toContain("hello");
    await expect.poll(() => front.locator("img").count()).toBeGreaterThan(0);
    await expect.poll(() => rpc.callsTo("addMediaFile").length).toBeGreaterThan(mediaBeforeText);
    await expect.poll(() => rpc.callsTo("addMediaFromUrl").length).toBeGreaterThan(urlBeforeText);

    // Rich HTML exercises the sanitiser and image/link rewriting paths.
    const urlBeforeHtml = rpc.callsTo("addMediaFromUrl").length;
    await fireClipboardEvent(front, "paste", {
        html: "<b>bold</b><script>bad()</script><iframe src=\"x\"></iframe>"
            + "<img src=\"http://example.com/remote.png\"><img src=\"data:image/png;base64,iVBORw0KGgo=\">"
            + "<a href=\"http://example.com/page\">link</a><table><tr><td>cell</td></tr></table>",
    });
    await expect.poll(() => rpc.callsTo("addMediaFromUrl").length).toBeGreaterThan(urlBeforeHtml);
    await expect.poll(() => front.locator("b").count()).toBeGreaterThan(0);
    await expect.poll(() => front.locator("script").count()).toBe(0);
    await expect.poll(() => front.locator("iframe").count()).toBe(0);
    await expect
        .poll(() => front.locator("a[href=\"http://example.com/page\"]").count())
        .toBeGreaterThan(0);

    // Image-only paste uses the pasted image conversion path.
    const mediaBeforeImage = rpc.callsTo("addMediaFile").length;
    const convertBeforeImage = rpc.callsTo("convertPastedImage").length;
    const pastedBeforeImage = await front.locator("img[src=\"pasted.png\"]").count();
    await fireClipboardEvent(front, "paste", {
        files: [{ name: "image.png", type: "image/png", bytes: [137, 80, 78, 71] }],
    });
    await expect.poll(() => rpc.callsTo("convertPastedImage").length).toBe(
        convertBeforeImage + 1,
    );
    await expect.poll(() => rpc.callsTo("addMediaFile").length).toBe(mediaBeforeImage + 1);
    await expect.poll(() => front.locator("img[src=\"pasted.png\"]").count()).toBe(
        pastedBeforeImage + 1,
    );

    // Audio-only paste uses the audio media path.
    const mediaBeforeAudio = rpc.callsTo("addMediaFile").length;
    const playBeforeAudio = rpc.callsTo("playFile").length;
    await fireClipboardEvent(front, "paste", {
        files: [{ name: "sound.mp3", type: "audio/mpeg", bytes: [1, 2, 3, 4] }],
    });
    await expect.poll(() => rpc.callsTo("addMediaFile").length).toBe(mediaBeforeAudio + 1);
    await expect.poll(() => rpc.callsTo("playFile").length).toBeGreaterThan(playBeforeAudio);
    await expect.poll(() => front.innerHTML()).toContain("[sound:sound.mp3]");

    // Drop with HTML uses the sanitised HTML branch.
    await fireClipboardEvent(front, "drop", { html: "<b>dropped</b>" });
    await expect.poll(() => front.innerText()).toContain("dropped");

    // URI-only drop uses the URL retrieval path.
    const urlBeforeDrop = rpc.callsTo("addMediaFromUrl").length;
    const downloadBeforeDrop = await front.locator("img[src=\"download.png\"]").count();
    await fireClipboardEvent(front, "dragover", {
        uriList: "http://example.com/drop.png\r\n",
    });
    await fireClipboardEvent(front, "drop", {
        uriList: "http://example.com/drop.png\r\n",
    });
    await expect.poll(() => rpc.callsTo("addMediaFromUrl").length).toBe(urlBeforeDrop + 1);
    await expect.poll(() => front.locator("img[src=\"download.png\"]").count()).toBe(
        downloadBeforeDrop + 1,
    );

    // File-only drop uses the pasted image path.
    const mediaBeforeDrop = rpc.callsTo("addMediaFile").length;
    const convertBeforeDrop = rpc.callsTo("convertPastedImage").length;
    const pastedBeforeDrop = await front.locator("img[src=\"pasted.png\"]").count();
    await fireClipboardEvent(front, "drop", {
        files: [{ name: "dropped.png", type: "image/png", bytes: [137, 80, 78, 71] }],
    });
    await expect.poll(() => rpc.callsTo("convertPastedImage").length).toBe(
        convertBeforeDrop + 1,
    );
    await expect.poll(() => rpc.callsTo("addMediaFile").length).toBe(mediaBeforeDrop + 1);
    await expect.poll(() => front.locator("img[src=\"pasted.png\"]").count()).toBe(
        pastedBeforeDrop + 1,
    );

    // Copy internal HTML and paste with no clipboard data to use the internal
    // path, rewriting a mediasrv URL to a relative media filename.
    await fireClipboardEvent(front, "copy", {
        html: "<b>copied</b><img src=\"http://127.0.0.1:40000/copied.png\">",
    });
    await fireClipboardEvent(front, "paste", {});
    await expect.poll(() => front.locator("img[src=\"copied.png\"]").count()).toBeGreaterThan(0);
    await expect.poll(() => front.innerText()).toContain("copied");
});

test("image overlay covers size, float and resize controls", async ({ page, rpc }) => {
    const notetype = makeNotetype();
    const png =
        "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='2000' height='1500'%3E%3Crect width='2000' height='1500' fill='red'/%3E%3C/svg%3E";
    const note = makeNote({
        notetypeId: notetype.id,
        fields: [`<img src="${png}">`, "Back text"],
    });
    setupEditorBackend(rpc, { notetype, note });
    await openEditor(page, "current");
    await loadEditorNote(page, {
        nid: note.id,
        notetypeId: notetype.id,
        initial: true,
    });

    const field = editableField(page, 0);
    const img = field.locator("img");
    await img.click();
    const overlay = page.locator(".image-overlay");
    await expect(overlay.locator(".handle-control .control.nw")).toBeVisible();

    await page.getByRole("button", { name: "Float left" }).click();
    await page.getByRole("button", { name: "Float right" }).click();
    await page.getByRole("button", { name: "No float" }).click();
    await page.getByRole("button", { name: /Toggle actual size/i }).click();

    const handle = overlay.locator(".handle-control .control.nw");
    await expect(handle).toHaveClass(/active/);
    await handle.hover();
    const box = await handle.boundingBox();
    expect(box).not.toBeNull();
    if (box) {
        const x = box.x + box.width / 2;
        const y = box.y + box.height / 2;
        await page.mouse.move(x, y);
        await page.mouse.down();
        await page.mouse.move(x + 12, y + 12, { steps: 4 });
        await page.mouse.move(x + 44, y + 44, { steps: 4 });
        await page.mouse.up();
    }
    await expect.poll(() => img.getAttribute("width")).not.toBeFalsy();
    const restore = page.getByRole("button", { name: /Restore original size/i });
    await expect(restore).toBeEnabled();
    await restore.click();
    await expect.poll(() => img.getAttribute("width")).toBeFalsy();

    await overlay.locator(".handle-background").dblclick();
    await expect(handle).not.toHaveClass(/active/);
    await overlay.locator(".handle-background").dblclick();
    await expect(handle).toHaveClass(/active/);
    await page.keyboard.press("Escape");
});

test("mathjax overlay covers editing, block/inline and cloze actions", async ({ page, rpc }) => {
    const notetype = makeNotetype({ kind: Notetype_Config_Kind.CLOZE });
    const note = makeNote({
        notetypeId: notetype.id,
        fields: ["\\(\\frac{1}{2}\\) and \\(x\\)", "Back text"],
    });
    setupEditorBackend(rpc, { notetype, note, clozeOrds: [0] });
    await openEditor(page, "current");
    await loadEditorNote(page, {
        nid: note.id,
        notetypeId: notetype.id,
        initial: true,
    });

    const field = editableField(page, 0);
    await field.locator("img.mathjax").first().waitFor();
    await field.locator("img.mathjax").first().click();
    const editor = page.locator(".mathjax-editor");
    await expect(editor).toBeVisible();
    await page.locator(".mathjax-editor .CodeMirror").click();
    await page.keyboard.type("+1");
    await page.keyboard.press("ControlOrMeta+A");
    await page.getByTitle("Cloze deletion (new card)").last().click();
    await page.getByTitle("MathJax block").last().click();
    await page.getByTitle("MathJax inline").last().click();
    await page.keyboard.press("Escape");
    await expect(editor).toBeHidden();

    // Reopen and delete the second formula.
    await field.locator("img.mathjax").nth(1).click();
    await expect(editor).toBeVisible();
    await page.getByTitle("Delete", { exact: true }).click();
    await expect.poll(() => field.locator("img.mathjax").count()).toBe(1);
});

test("plain text mode toggles rich text and HTML editor", async ({ page, rpc }) => {
    const notetype = makeNotetype({ fieldConfigs: [{ plainText: true }, {}] });
    const note = makeNote({
        notetypeId: notetype.id,
        fields: ["<b>plain text</b>", "rich back"],
        tags: [],
    });
    setupEditorBackend(rpc, { notetype, note, advancedUi: true });
    await openEditor(page, "current");
    await loadEditorNote(page, {
        nid: note.id,
        notetypeId: notetype.id,
        initial: true,
    });

    const plainText = fieldContainer(page, 0).locator(".plain-text-input:visible");
    await expect(plainText).toBeVisible();
    await plainText.locator(".CodeMirror").click();
    await page.keyboard.press("ControlOrMeta+A");
    await page.keyboard.type("typed plain");
    await page.keyboard.press("Control+Shift+X");
    const richFront = editableField(page, 0);
    await expect(richFront).toBeVisible();
    await richFront.click();
    await page.keyboard.type(" edited");

    const back = editableField(page, 1);
    await back.click();
    await page.keyboard.press("Control+Shift+X");
    const html = fieldContainer(page, 1).locator(".plain-text-input:visible");
    await expect(html).toBeVisible();
    await html.locator(".CodeMirror").click();
    await page.keyboard.press("ControlOrMeta+A");
    await page.keyboard.type("<b>edited html</b>");
    await page.keyboard.press("Control+Shift+X");
    await expect(back).toBeVisible();
    await expect(fieldContainer(page, 1).locator(".plain-text-input")).toBeHidden();
});

test("editor bridge helpers cover metadata, focus, sticky toggle and close", async ({ page, rpc }) => {
    const notetype = makeNotetype({
        fieldConfigs: [
            { sticky: false, description: "quote \" slash \\" },
            { sticky: false },
        ],
    });
    setupEditorBackend(rpc, { notetype });
    await openEditor(page, "add");
    await loadEditorNote(page, { notetypeId: notetype.id, initial: true });

    const info = await page.evaluate(() => (globalThis as any).getNoteInfo());
    expect(info.mid).toBe(notetype.id.toString());

    const field = page.locator(".field-container").first();
    await field.scrollIntoViewIfNeeded();
    const box = (await field.boundingBox())!;
    const hit = await page.evaluate(
        ({ x, y }) => (globalThis as any).focusIfField(x, y),
        { x: box.x + box.width / 2, y: box.y + 8 },
    );
    expect(typeof hit).toBe("boolean");
    const miss = await page.evaluate(() => (globalThis as any).focusIfField(0, 0));
    expect(miss).toBe(false);

    await page.evaluate(() => {
        const g = globalThis as any;
        g.focusField(0);
        g.focusField(null);
        g.setClozeHint("cloze hint");
        g.setBackgrounds(["", ""]);
        g.setDescriptions(["desc"]);
        g.setFonts([
            ["Font L", 16, true],
            ["Font", 14, false],
        ]);
        g.setMathjaxEnabled(false);
        g.setMathjaxEnabled(true);
        g.setFields(["Front", "Back"], ["only front", "only back"]);
        g.setFields(["Front", "Back"], ["one", "two"]);
        g.setCollapsed([false, false]);
        g.setClozeFields([false, false]);
        g.setPlainTexts([false, false]);
        g.setTags(["tag"]);
        g.setTagsCollapsed(false);
        g.setNoteId(123n);
        g.triggerChanges();
    });
    const noteId = await page.evaluate(() => (globalThis as any).getNoteId());
    expect(noteId).toBeGreaterThan(0);

    // Shift+F9 toggles sticky fields on and back off.
    const updatesBefore = rpc.callsTo("updateNotetype").length;
    await page.keyboard.press("Shift+F9");
    await expect.poll(() => rpc.callsTo("updateNotetype").length).toBe(updatesBefore + 1);
    await page.keyboard.press("Shift+F9");
    await expect.poll(() => rpc.callsTo("updateNotetype").length).toBe(updatesBefore + 2);
    const updateCalls = rpc.callsTo("updateNotetype");
    const updatedNotetype = Notetype.fromBinary(updateCalls[updateCalls.length - 1]);
    expect(updatedNotetype.fields.map((field) => field.config?.sticky)).toEqual([false, false]);

    // Collapse the tag editor through its label.
    const tagCollapse = page.locator(".collapse-label", { hasText: /tag/i }).last();
    if (await tagCollapse.count()) {
        await tagCollapse.click();
    }

    await page.evaluate(async () => {
        await (globalThis as any).saveNow();
        await (globalThis as any).closeAddCards();
    });
    await expect.poll(() => rpc.callsTo("closeAddCards").length).toBeGreaterThan(0);
});
