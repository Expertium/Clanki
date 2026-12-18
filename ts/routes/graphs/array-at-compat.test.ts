// @vitest-environment jsdom
// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { interpolateBlues, scaleLinear, scaleSequential } from "d3";
import { expect, test } from "vitest";

import { renderCards } from "./card-counts";
import { defaultGraphBounds } from "./graph-helpers";
import type { HistogramData } from "./histogram-graph";
import { histogramGraph } from "./histogram-graph";

const svgNamespace = "http://www.w3.org/2000/svg";

function withoutArrayAt(run: () => void): void {
    const typedArrayPrototype = Object.getPrototypeOf(Float64Array.prototype);
    const targets = [Array.prototype, typedArrayPrototype] as any[];
    const descriptors = targets.map((target) => Object.getOwnPropertyDescriptor(target, "at"));

    for (const target of targets) {
        delete target.at;
    }

    try {
        run();
    } finally {
        targets.forEach((target, index) => {
            const descriptor = descriptors[index];
            if (descriptor) {
                Object.defineProperty(target, "at", descriptor);
            }
        });
    }
}

function svgWith(tags: [string, string][]): SVGSVGElement {
    const svg = document.createElementNS(svgNamespace, "svg");
    for (const [tag, className] of tags) {
        const element = document.createElementNS(svgNamespace, tag);
        element.setAttribute("class", className);
        svg.append(element);
    }
    return svg;
}

test("card counts render without Array.prototype.at", () => {
    const svg = svgWith([["g", "counts"]]);
    let table: ReturnType<typeof renderCards> = [];

    withoutArrayAt(() => {
        table = renderCards(svg, defaultGraphBounds(), {
            title: "Card Counts",
            counts: [
                ["New", 3, true, "deck:new"],
                ["Learn", 0, false, ""],
            ],
            totalCards: "3",
        });
    });

    expect(table).toHaveLength(1);
    expect(table[0].label).toBe("New");
    expect(table[0].query).toBe("deck:new");
    expect(table[0].percent).toMatch(/100/);
    expect(svg.querySelectorAll(".counts path")).toHaveLength(2);
});

test("histogram with cumulative area renders without Array.prototype.at", () => {
    const svg = svgWith([
        ["g", "no-data"],
        ["g", "x-ticks"],
        ["g", "y-ticks"],
        ["g", "y2-ticks"],
        ["g", "bars"],
        ["g", "hover-columns"],
        ["path", "cumulative-overlay"],
    ]);
    const data: HistogramData = {
        scale: scaleLinear().domain([0, 2]),
        bins: [
            { x0: 0, x1: 1, length: 2, x: 0.5 },
            { x0: 1, x1: 2, length: 3, x: 1.5 },
        ] as any,
        total: 5,
        hoverText: () => "",
        onClick: null,
        showArea: true,
        colourScale: scaleSequential(interpolateBlues),
    };

    withoutArrayAt(() => {
        expect(() => histogramGraph(svg, defaultGraphBounds(), data)).not.toThrow();
    });

    expect(svg.querySelectorAll("g.bars rect")).toHaveLength(2);
    expect(svg.querySelectorAll("g.hover-columns rect")).toHaveLength(2);
    expect(
        svg.querySelector("path.cumulative-overlay")?.getAttribute("d"),
    ).toBeTruthy();
});
