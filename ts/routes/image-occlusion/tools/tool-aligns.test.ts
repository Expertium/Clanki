// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import type { fabric } from "fabric";
import { expect, test, vi } from "vitest";

import {
    alignBottom,
    alignHorizontalCenter,
    alignLeft,
    alignRight,
    alignTop,
    alignVerticalCenter,
} from "./tool-aligns";

function canvasWithActive(activeObject: unknown): fabric.Canvas {
    return {
        getActiveObject: () => activeObject,
        width: 400,
        height: 300,
        getWidth: () => 400,
        getHeight: () => 300,
        renderAll: vi.fn(),
    } as unknown as fabric.Canvas;
}

const aligners = [
    ["left", alignLeft],
    ["horizontal center", alignHorizontalCenter],
    ["right", alignRight],
    ["top", alignTop],
    ["vertical center", alignVerticalCenter],
    ["bottom", alignBottom],
] as const;

test.each(aligners)(
    "align %s does nothing to an empty active selection",
    (_name, align) => {
        const setCoords = vi.fn();
        const canvas = canvasWithActive({
            type: "activeSelection",
            getObjects: () => [],
            setCoords,
        });

        expect(() => align(canvas)).not.toThrow();
        expect(setCoords).toHaveBeenCalledTimes(1);
        expect(canvas.renderAll).toHaveBeenCalledTimes(1);
    },
);
