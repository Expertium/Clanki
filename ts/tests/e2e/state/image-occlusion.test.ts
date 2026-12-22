// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import type { Page } from "@playwright/test";

import { expect, test } from "./fixtures";

import { GetCustomColoursResponse, OpChanges } from "@generated/anki/collection_pb";
import { Empty } from "@generated/anki/generic_pb";
import {
    AddImageOcclusionNoteRequest,
    GetImageForOcclusionResponse,
    GetImageOcclusionNoteResponse,
    GetImageOcclusionNoteResponse_ImageOcclusion,
    GetImageOcclusionNoteResponse_ImageOcclusionNote,
    GetImageOcclusionNoteResponse_ImageOcclusionProperty,
    GetImageOcclusionNoteResponse_ImageOcclusionShape,
    UpdateImageOcclusionNoteRequest,
} from "@generated/anki/image_occlusion_pb";

const SVG =
    `<svg xmlns="http://www.w3.org/2000/svg" width="100" height="100"><rect width="100" height="100" fill="red"/></svg>`;
const SVG_BYTES = new TextEncoder().encode(SVG);

function occlusionRect(ordinal: number): GetImageOcclusionNoteResponse_ImageOcclusion {
    return new GetImageOcclusionNoteResponse_ImageOcclusion({
        ordinal,
        shapes: [
            new GetImageOcclusionNoteResponse_ImageOcclusionShape({
                shape: "rect",
                properties: [
                    new GetImageOcclusionNoteResponse_ImageOcclusionProperty({
                        name: "left",
                        value: "0.1",
                    }),
                    new GetImageOcclusionNoteResponse_ImageOcclusionProperty({
                        name: "top",
                        value: "0.2",
                    }),
                    new GetImageOcclusionNoteResponse_ImageOcclusionProperty({
                        name: "width",
                        value: "0.3",
                    }),
                    new GetImageOcclusionNoteResponse_ImageOcclusionProperty({
                        name: "height",
                        value: "0.4",
                    }),
                ],
            }),
        ],
    });
}

async function waitForCanvas(page: Page): Promise<void> {
    await page.waitForFunction(() => {
        const canvas = (globalThis as any).canvas;
        return Boolean(
            typeof canvas?.getObjects === "function"
                && canvas.getObjects().find((o: any) => o.id === "boundingBox"),
        );
    });
}

async function drawRect(
    page: Page,
    [fx1, fy1, fx2, fy2] = [0.2, 0.2, 0.6, 0.65],
): Promise<void> {
    const box = await page.locator("#image").boundingBox();
    expect(box).not.toBeNull();
    const x1 = box!.x + box!.width * fx1;
    const y1 = box!.y + box!.height * fy1;
    const x2 = box!.x + box!.width * fx2;
    const y2 = box!.y + box!.height * fy2;
    await page.mouse.move(x1, y1);
    await page.mouse.down();
    await page.mouse.move(x2, y2, { steps: 5 });
    await page.mouse.up();
}

test.describe("image occlusion", () => {
    test("add mode loads image, colours, and mask tools", async ({ page, rpc }) => {
        rpc.reply(
            "getCustomColours",
            new GetCustomColoursResponse({
                colours: ["#ff0000", "#ffffff", "#00ff00"],
            }),
        );
        rpc.reply(
            "getImageForOcclusion",
            new GetImageForOcclusionResponse({ data: SVG_BYTES }),
        );

        await page.goto("/image-occlusion/test.svg");
        await waitForCanvas(page);

        await expect(page.locator(".tab-item").nth(0)).toHaveText("Mask");
        await expect(page.locator(".tab-item").nth(1)).toHaveText("Note");
        await expect(page.locator("button.draw-rectangle")).toHaveClass(/active-tool/);
        await expect
            .poll(() => page.locator("#colour-palette option").allTextContents())
            .toEqual(["#ffeba2", "#ff0000", "#00ff00"]);
        expect(rpc.callsTo("getImageForOcclusion")).toHaveLength(1);
        await expect(page.locator("#header--div")).toBeHidden();
    });

    test("add mode saves drawn shapes through addImageOcclusionNote", async ({ page, rpc }) => {
        rpc.reply("getCustomColours", new GetCustomColoursResponse({ colours: [] }));
        rpc.reply(
            "getImageForOcclusion",
            new GetImageForOcclusionResponse({ data: SVG_BYTES }),
        );
        rpc.reply("addImageOcclusionNote", new OpChanges({ note: true }));

        await page.goto("/image-occlusion/test.svg");
        await waitForCanvas(page);

        await drawRect(page);
        await page.evaluate(() => (globalThis as any).anki.imageOcclusion.save());

        await expect.poll(() => rpc.callsTo("addImageOcclusionNote").length).toBe(1);
        const req = AddImageOcclusionNoteRequest.fromBinary(
            rpc.callsTo("addImageOcclusionNote")[0],
        );
        expect(req.imagePath).toBe("test.svg");
        expect(req.notetypeId).toBe(0n);
        expect(req.occlusions).toMatch(
            /\{\{c1::image-occlusion:rect:left=\.?\d+:top=\.?\d+:width=\.?\d+:height=\.?\d+:oi=1\}\}<br>/,
        );
        expect(req.header).toBe("");
        expect(req.backExtra).toBe("");
        expect(req.tags).toEqual([]);
    });

    test("changing mask colour saves custom colours", async ({ page, rpc }) => {
        rpc.reply(
            "getCustomColours",
            new GetCustomColoursResponse({ colours: ["#ff0000", "#ffffff"] }),
        );
        rpc.reply("saveCustomColours", new Empty());
        rpc.reply(
            "getImageForOcclusion",
            new GetImageForOcclusionResponse({ data: SVG_BYTES }),
        );

        await page.goto("/image-occlusion/test.svg");
        await waitForCanvas(page);

        await expect
            .poll(() => page.locator("#colour-palette option").allTextContents())
            .toEqual(["#ffeba2", "#ff0000"]);
        await page.locator("input[type=\"color\"]").evaluate((el: HTMLInputElement) => {
            el.value = "#112233";
            el.dispatchEvent(new Event("input", { bubbles: true }));
            el.dispatchEvent(new Event("change", { bubbles: true }));
        });

        await expect.poll(() => rpc.callsTo("saveCustomColours").length).toBe(1);
        await expect
            .poll(() => page.locator("#colour-palette option").allTextContents())
            .toEqual(["#ffeba2", "#ff0000"]);
    });

    test("tabs switch between mask editor and note fields", async ({ page, rpc }) => {
        rpc.reply("getCustomColours", new GetCustomColoursResponse({ colours: [] }));
        rpc.reply(
            "getImageForOcclusion",
            new GetImageForOcclusionResponse({ data: SVG_BYTES }),
        );

        await page.goto("/image-occlusion/test.svg");
        await waitForCanvas(page);

        await expect(page.locator("#header--div")).toBeHidden();
        await page.locator(".tab-item").nth(1).click();
        await expect(page.locator("#header--div")).toBeVisible();
        await expect(page.locator("#back-extra--div")).toBeVisible();
        await expect(page.locator("#canvas")).toBeHidden();
        await expect(page.locator(".upper-canvas")).toBeHidden();

        await page.locator("#header--div").fill("Question header");
        await page.locator("#back-extra--div").fill("Extra back");
        await page.locator(".tab-item").nth(0).click();
        await expect(page.locator("#canvas")).toBeVisible();
        await expect(page.locator("#header--div")).toBeHidden();
    });

    test("edit mode loads note fields and existing occlusions", async ({ page, rpc }) => {
        rpc.reply("getCustomColours", new GetCustomColoursResponse({ colours: [] }));
        rpc.reply(
            "getImageOcclusionNote",
            new GetImageOcclusionNoteResponse({
                value: {
                    case: "note",
                    value: new GetImageOcclusionNoteResponse_ImageOcclusionNote({
                        imageData: SVG_BYTES,
                        imageFileName: "existing.svg",
                        header: "<b>Existing header</b>",
                        backExtra: "Existing extra",
                        tags: ["tag-one", "tag-two"],
                        occludeInactive: false,
                        occlusions: [occlusionRect(1)],
                    }),
                },
            }),
        );

        await page.goto("/image-occlusion/12345");
        await waitForCanvas(page);

        const req = rpc.callsTo("getImageOcclusionNote");
        expect(req).toHaveLength(1);
        await expect(page.locator("#header--div")).toBeHidden();
        await page.locator(".tab-item").nth(1).click();
        await expect(page.locator("#header--div")).toHaveText("Existing header");
        await expect(page.locator("#back-extra--div")).toHaveText("Existing extra");
        await expect(page.getByText("tag-one")).toBeVisible();
        await expect(page.getByText("tag-two")).toBeVisible();
        expect(
            await page.evaluate(() => {
                const g = globalThis as any;
                return g.canvas.getObjects().filter((o: any) => o.id !== "boundingBox")
                    .length;
            }),
        ).toBe(1);
    });

    test("edit mode saves changes through updateImageOcclusionNote", async ({ page, rpc }) => {
        rpc.reply("getCustomColours", new GetCustomColoursResponse({ colours: [] }));
        rpc.reply(
            "getImageOcclusionNote",
            new GetImageOcclusionNoteResponse({
                value: {
                    case: "note",
                    value: new GetImageOcclusionNoteResponse_ImageOcclusionNote({
                        imageData: SVG_BYTES,
                        imageFileName: "existing.svg",
                        header: "Header",
                        backExtra: "Extra",
                        tags: ["tag-one"],
                        occludeInactive: false,
                        occlusions: [occlusionRect(1)],
                    }),
                },
            }),
        );
        rpc.reply("updateImageOcclusionNote", new OpChanges({ note: true }));

        await page.goto("/image-occlusion/12345");
        await waitForCanvas(page);

        await page.locator("button.draw-rectangle").click();
        await drawRect(page, [0.55, 0.1, 0.9, 0.45]);
        await page.evaluate(() => (globalThis as any).anki.imageOcclusion.save());

        await expect.poll(() => rpc.callsTo("updateImageOcclusionNote").length).toBe(1);
        const req = UpdateImageOcclusionNoteRequest.fromBinary(
            rpc.callsTo("updateImageOcclusionNote")[0],
        );
        expect(req.noteId).toBe(12345n);
        expect(req.header).toContain("Header");
        expect(req.backExtra).toContain("Extra");
        expect(req.tags).toEqual(["tag-one"]);
        expect(req.occlusions.match(/image-occlusion:rect/g)).toHaveLength(2);
        expect(req.occlusions).toContain("{{c1::image-occlusion:rect");
        expect(req.occlusions).toContain("{{c2::image-occlusion:rect");
    });

    test("mask tools, top toolbar actions, zoom, pan and keyboard shortcuts", async ({ page, rpc }) => {
        rpc.reply(
            "getCustomColours",
            new GetCustomColoursResponse({ colours: ["#123456"] }),
        );
        rpc.reply("saveCustomColours", new Empty());
        rpc.reply(
            "getImageForOcclusion",
            new GetImageForOcclusionResponse({ data: SVG_BYTES }),
        );
        rpc.reply("addImageOcclusionNote", new OpChanges({ note: true }));

        await page.goto("/image-occlusion/tools.svg");
        await waitForCanvas(page);

        // Draw a rectangle, ellipse and polygon.
        await page.locator("button.draw-rectangle").click();
        await drawRect(page, [0.1, 0.1, 0.35, 0.35]);

        await page.locator("button.draw-ellipse").click();
        await drawRect(page, [0.4, 0.1, 0.65, 0.35]);

        await page.locator("button.draw-polygon").click();
        const box = await page.locator("#image").boundingBox();
        expect(box).not.toBeNull();
        const pt = (fx: number, fy: number) => [box!.x + box!.width * fx, box!.y + box!.height * fy] as const;
        const [p1x, p1y] = pt(0.15, 0.55);
        const [p2x, p2y] = pt(0.4, 0.55);
        const [p3x, p3y] = pt(0.25, 0.85);
        await page.mouse.click(p1x, p1y);
        await page.mouse.click(p2x, p2y);
        await page.mouse.click(p3x, p3y);
        await page.mouse.click(p1x, p1y);

        // Draw text and type into it.
        await page.locator("button.draw-text").click();
        const [tx, ty] = pt(0.7, 0.6);
        await page.mouse.click(tx, ty);
        await page.keyboard.type("Label");

        // Fill tool opens the custom colour picker.
        await page.locator("button.fill-mask").click();
        await page.keyboard.press("Escape");
        await page.locator("button.cursor").click();

        // Select all, duplicate, group/ungroup, align and delete through the toolbar.
        const clickButton = async (pattern: RegExp) => {
            const button = page.getByRole("button", { name: pattern }).first();
            expect(await button.count()).toBeGreaterThan(0);
            await button.click();
        };
        await clickButton(/select all/i);
        await clickButton(/duplicate/i);
        await clickButton(/group/i);
        await clickButton(/ungroup/i);
        await clickButton(/zoom out/i);
        await clickButton(/zoom in/i);
        await clickButton(/reset zoom/i);
        await clickButton(/translucen/i);
        await clickButton(/undo/i);
        await clickButton(/redo/i);

        // Alignment dropdown, applied to a multi-object selection, then to one object.
        const alignButton = page.locator("button.dropdown-tool");
        const alignSelection = async () => {
            await alignButton.click();
            const items = page.locator(".dropdown-content.show button");
            expect(await items.count()).toBe(6);
            for (let i = 0; i < 6; i++) {
                await items.nth(i).click();
            }
            await alignButton.click();
        };
        await clickButton(/select all/i);
        await alignSelection();
        // Pick a single shape and exercise the single-object alignment branch.
        await page.keyboard.press("Escape");
        const selectedSingleShape = await page.evaluate(() => {
            const canvas = (globalThis as any).canvas;
            canvas.discardActiveObject();
            const shape = canvas.getObjects().find((o: any) => o.type === "i-text");
            if (!shape) {
                return false;
            }
            canvas.setActiveObject(shape);
            canvas.requestRenderAll();
            return canvas.getActiveObject() === shape;
        });
        expect(selectedSingleShape).toBe(true);
        await alignSelection();

        // Delete the selected shape through the toolbar and verify the object count drops.
        const countMasks = () =>
            page.evaluate(() =>
                (globalThis as any).canvas.getObjects().filter((o: any) => o.fill !== "transparent")
                    .length
            );
        const masksBeforeDelete = await countMasks();
        expect(masksBeforeDelete).toBeGreaterThan(0);
        await clickButton(/^delete/i);
        await expect.poll(countMasks).toBe(masksBeforeDelete - 1);
        await page.keyboard.press("Escape");

        // Occlusion mode dropdown: choose hide one, then hide all.
        const modeButton = page.locator("button.dropdown-tool-mode");
        await modeButton.click();
        const modeItems = page.locator(".popover .dropdown-item, .dropdown-item");
        await expect(modeItems).toHaveCount(2);
        await expect(modeItems.first()).toBeVisible();
        await expect(modeItems.last()).toBeVisible();
        await modeItems.last().click();
        await modeButton.click();
        await expect(modeItems).toHaveCount(2);
        await expect(modeItems.first()).not.toHaveClass(/active/);
        await expect(modeItems.last()).toHaveClass(/active/);
        await modeItems.first().click();
        await modeButton.click();
        await expect(modeItems.first()).toHaveClass(/active/);
        await expect(modeItems.last()).not.toHaveClass(/active/);
        await modeButton.click();

        // Modifier keys and wheel/touch events.
        await page.keyboard.down("Space");
        await page.mouse.move(box!.x + 10, box!.y + 10);
        await page.mouse.move(box!.x + 20, box!.y + 20);
        await page.mouse.up();
        await page.keyboard.up("Space");
        await page.keyboard.down("Control");
        await page.mouse.wheel(0, -50);
        await page.keyboard.up("Control");
        await page.keyboard.down("Shift");
        await page.mouse.wheel(20, 0);
        await page.keyboard.up("Shift");
        await page.mouse.wheel(0, 20);
        await page.evaluate(() => {
            document.dispatchEvent(
                // eslint-disable-next-line compat/compat
                new TouchEvent("touchstart", {
                    touches: [
                        // eslint-disable-next-line compat/compat
                        new Touch({
                            identifier: 1,
                            target: document.body,
                            clientX: 1,
                            clientY: 2,
                        }),
                    ],
                    bubbles: true,
                }),
            );
        });

        // Switch to notes, toggle HTML code view, edit tags and switch back.
        await page.locator(".tab-item").nth(1).click();
        await page.locator("#header--div").focus();
        await clickButton(/^code/i);
        await expect(page.locator("#header--div")).toBeHidden();
        await expect(page.locator("#header--textarea")).toBeVisible();
        await page.locator("#header--textarea").fill("Header changed");
        await clickButton(/^code/i);
        await expect(page.locator("#header--div")).toBeVisible();
        await expect(page.locator("#header--textarea")).toBeHidden();
        await page.locator(".tab-item").nth(0).click();

        await page.evaluate(() => (globalThis as any).anki.imageOcclusion.save());
        await expect.poll(() => rpc.callsTo("addImageOcclusionNote").length).toBe(1);
        const req = AddImageOcclusionNoteRequest.fromBinary(
            rpc.callsTo("addImageOcclusionNote")[0],
        );
        expect(req.header).toContain("Header changed");
        expect(req.occlusions).toContain("image-occlusion:ellipse");
        expect(req.occlusions).toContain("image-occlusion:polygon");
        const clozeCount = req.occlusions.match(/\{\{c\d+::/g)?.length ?? 0;
        expect(clozeCount).toBeGreaterThan(0);
        expect(req.occlusions.match(/oi=1/g)).toHaveLength(clozeCount);
    });

    test("edit mode error response does not create a canvas", async ({ page, rpc }) => {
        rpc.reply("getCustomColours", new GetCustomColoursResponse({ colours: [] }));
        rpc.reply(
            "getImageOcclusionNote",
            new GetImageOcclusionNoteResponse({
                value: { case: "error", value: "Note is not image occlusion" },
            }),
        );

        await page.goto("/image-occlusion/999");
        await expect.poll(() => rpc.callsTo("getImageOcclusionNote").length).toBe(1);
        await page.waitForTimeout(100);

        const hasEditor = await page.evaluate(() => Boolean((globalThis as any).maskEditor));
        expect(hasEditor).toBe(false);
        expect(rpc.callsTo("getImageForOcclusion")).toHaveLength(0);
    });
});
