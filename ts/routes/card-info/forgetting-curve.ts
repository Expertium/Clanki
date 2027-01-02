// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import type { PlainMessage } from "@bufbuild/protobuf";
import type { FsrsMemoryState } from "@generated/anki/cards_pb";
import {
    type CardStatsResponse_StatsRevlogEntry as RevlogEntry,
    type FsrsCurveRecallRequest,
    type FsrsCurveRecallResponse,
    RevlogEntry_ReviewKind,
} from "@generated/anki/stats_pb";
import * as tr from "@generated/ftl";
import { timeSpan } from "@tslib/time";
import { axisBottom, axisLeft, bisectLeft, extent, line, pointer, scaleLinear, scaleTime, select } from "d3";
import "d3-transition";
import { type GraphBounds, setDataAvailable } from "../graphs/graph-helpers";
import { hideTooltip, showTooltip } from "../graphs/tooltip-utils.svelte";

const MIN_POINTS = 1000;

/**
 * RWKV-Curve's curve after one earlier answered review of the card (spec
 * ui.card-info-rwkv-curve): the review's time in seconds, as the revlog entry
 * has it, and recall on the same elapsed days as the curve after the last
 * review.
 */
export interface RwkvPastSegment {
    reviewTime: bigint | number;
    recall: number[];
    s90: number;
}

/**
 * The forgetting curve after the card's last review: recall at each elapsed
 * day (ascending), and the curve's S90. `past` holds the curves after the
 * earlier reviews that have one. For a card whose preset runs RWKV-Curve,
 * RWKV-Curve's own curves (spec ui.card-info-rwkv-curve); without points RWKV
 * has no curve for the card yet, and the chart stops at the last review. For
 * FSRS-7, the curves fsrs-rs computed in the backend (`fsrs7CurvePoints`).
 */
export interface RwkvCurvePoints {
    elapsedDays: number[];
    recall: number[];
    s90?: number;
    /** True while RWKV is not ready; the curve arrives in a later request. */
    pending?: boolean;
    past?: RwkvPastSegment[];
}

/**
 * Which algorithm's curves an RWKV-Curve card's chart draws. In Advanced mode
 * the chart offers both, one at a time, never mixed (spec
 * ui.card-info-rwkv-curve).
 */
export enum CurveAlgorithm {
    RwkvCurve = "rwkv-curve",
    Fsrs7 = "fsrs7",
}

/**
 * Whether the chart offers the FSRS-7 / RWKV-Curve toggle: a card with
 * RWKV-Curve's curves, for which the backend also sent FSRS-7's own reviews,
 * which it does only in Advanced mode.
 */
export function offersCurveToggle(
    rwkvCurve: RwkvCurvePoints | undefined,
    fsrs7Revlog: RevlogEntry[],
): boolean {
    return rwkvCurve !== undefined && fsrs7Revlog.length > 0;
}

/**
 * The reviews and the RWKV curve the chart draws for the chosen algorithm:
 * RWKV-Curve's own curves, or FSRS-7's from its own memory states, and never
 * both.
 */
export function curveInputs(
    revlog: RevlogEntry[],
    rwkvCurve: RwkvCurvePoints | undefined,
    fsrs7Revlog: RevlogEntry[],
    chosen: CurveAlgorithm,
): { revlog: RevlogEntry[]; rwkvCurve?: RwkvCurvePoints } {
    if (chosen === CurveAlgorithm.Fsrs7 && offersCurveToggle(rwkvCurve, fsrs7Revlog)) {
        return { revlog: fsrs7Revlog, rwkvCurve: undefined };
    }
    return { revlog, rwkvCurve };
}

/**
 * FSRS-7's forgetting curves as the backend sends them: recall at shared
 * elapsed days after each review, computed by fsrs-rs, and the parameters it
 * used. Card info keeps no copy of the FSRS-7 curve (spec
 * sched.fsrs-rs-latest); the chart asks the backend for the exact recall at
 * each of its points (`withExactFsrs7Recall`), and these points are only its
 * fallback.
 */
export interface Fsrs7Curves {
    elapsedDays: number[];
    segments: { reviewTime: bigint | number; recall: number[] }[];
    params?: number[];
}

/** The backend's FsrsCurveRecall: fsrs-rs's recall at given elapsed days. */
export type FsrsCurveRecall = (
    input: PlainMessage<FsrsCurveRecallRequest>,
) => Promise<FsrsCurveRecallResponse>;

/**
 * The chart's points with the recall fsrs-rs computes at each point's own
 * elapsed time, from the memory state of the review whose curve the point is
 * on: the drawn FSRS-7 curve is the crate's own at every point, with nothing
 * joined in between (spec sched.fsrs-rs-latest). Points on no curve keep
 * their value.
 */
export async function withExactFsrs7Recall(
    data: DataPoint[],
    revlog: RevlogEntry[],
    params: number[],
    recall: FsrsCurveRecall,
): Promise<DataPoint[]> {
    const states = new Map<number, FsrsMemoryState>();
    for (const entry of revlog) {
        if (entry.memoryState) {
            states.set(Number(entry.time), entry.memoryState);
        }
    }
    const exact: DataPoint[] = [];
    const curves = new Map<number, DataPoint[]>();
    for (const point of data) {
        const copy = { ...point };
        exact.push(copy);
        if (copy.curveTime !== undefined && states.has(copy.curveTime)) {
            const points = curves.get(copy.curveTime) ?? [];
            points.push(copy);
            curves.set(copy.curveTime, points);
        }
    }
    const times = [...curves.keys()];
    if (times.length === 0) {
        return exact;
    }
    const response = await recall({
        params,
        curves: times.map((time) => ({
            memoryState: states.get(time)!,
            elapsedDays: curves.get(time)!.map((point) => point.elapsedDaysSinceLastReview),
        })),
    });
    times.forEach((time, index) => {
        const values = response.curves[index].recall;
        curves.get(time)!.forEach((point, pointIndex) => {
            point.retrievability = values[pointIndex] * 100;
        });
    });
    return exact;
}

/**
 * The points of an FSRS-7 chart: the backend's curve after each of the chart's
 * reviews (newest first), with that review's S90. Undefined when the backend
 * sent no curve for the last review.
 */
export function fsrs7CurvePoints(
    revlog: RevlogEntry[],
    curves: Fsrs7Curves | undefined,
): RwkvCurvePoints | undefined {
    if (!curves || curves.elapsedDays.length === 0 || revlog.length === 0) {
        return undefined;
    }
    const recallByTime = new Map<number, number[]>();
    for (const segment of curves.segments) {
        recallByTime.set(Number(segment.reviewTime), segment.recall);
    }
    const [latest, ...earlier] = revlog;
    const recall = recallByTime.get(Number(latest.time));
    if (recall === undefined) {
        return undefined;
    }
    const past: RwkvPastSegment[] = [];
    for (const entry of earlier) {
        const segment = recallByTime.get(Number(entry.time));
        if (segment !== undefined && entry.memoryState) {
            past.push({ reviewTime: entry.time, recall: segment, s90: entry.memoryState.stability });
        }
    }
    return { elapsedDays: curves.elapsedDays, recall, s90: latest.memoryState?.stability, past };
}

/**
 * The curve the chart draws: RWKV-Curve's own when the card has one, else
 * FSRS-7's from the backend; never both (spec ui.card-info-one-algorithm).
 */
export function chartCurve(
    filteredRevlog: RevlogEntry[],
    rwkvCurve: RwkvCurvePoints | undefined,
    fsrs7Curves: Fsrs7Curves | undefined,
): RwkvCurvePoints | undefined {
    return rwkvCurve ?? fsrs7CurvePoints(filteredRevlog, fsrs7Curves);
}

/** The recall of `curve` at `days`, linear between its points. */
export function rwkvRecallAt(curve: RwkvCurvePoints, days: number): number {
    const xs = curve.elapsedDays;
    const found = bisectLeft(xs, days);
    if (found === xs.length || found === 0) {
        return curve.recall[found === 0 && xs.length > 0 ? 0 : xs.length - 1];
    }
    const low = found - 1;
    const fraction = (days - xs[low]) / (xs[found] - xs[low]);
    return curve.recall[low] + (curve.recall[found] - curve.recall[low]) * fraction;
}

export interface DataPoint {
    date: Date;
    daysSinceFirstLearn: number;
    elapsedDaysSinceLastReview: number;
    retrievability: number;
    stability: number;
    stabilityS90: number;
    /** A break in the line: the review before it has no curve to draw. */
    gap?: boolean;
    /** The time (seconds) of the review whose curve the point is on. */
    curveTime?: number;
}

export enum TimeRange {
    Week,
    Month,
    Year,
    AllTime,
}

const MAX_DAYS = {
    [TimeRange.Week]: 7,
    [TimeRange.Month]: 30,
    [TimeRange.Year]: 365,
    [TimeRange.AllTime]: Infinity,
};

function filterDataByTimeRange(data: DataPoint[], maxDays: number): DataPoint[] {
    return data.filter((point) => point.daysSinceFirstLearn <= maxDays);
}

export function filterRevlogEntryByReviewKind(entry: RevlogEntry): boolean {
    return (
        entry.reviewKind !== RevlogEntry_ReviewKind.MANUAL
        && entry.reviewKind !== RevlogEntry_ReviewKind.RESCHEDULED
        && (entry.reviewKind !== RevlogEntry_ReviewKind.FILTERED || entry.ease !== 0)
    );
}

export function filterRevlog(revlog: RevlogEntry[]): RevlogEntry[] {
    const result: RevlogEntry[] = [];
    for (const entry of revlog) {
        if (
            (entry.reviewKind === RevlogEntry_ReviewKind.MANUAL && entry.ease === 0)
            || entry.memoryState === undefined
        ) {
            break;
        }
        result.push(entry);
    }

    return result.filter((entry) => filterRevlogEntryByReviewKind(entry));
}

/** The card's latest answered review, if it has one. */
export function latestAnsweredReview(revlog: RevlogEntry[]): RevlogEntry | undefined {
    return revlog.find((entry) => entry.buttonChosen > 0 && filterRevlogEntryByReviewKind(entry));
}

/** An RWKV-Curve card's stored curves after its earlier reviews, by review time. */
function rwkvPastSegments(rwkvCurve: RwkvCurvePoints): Map<number, RwkvPastSegment> {
    const segments = new Map<number, RwkvPastSegment>();
    for (const segment of rwkvCurve.past ?? []) {
        const time = Number(segment.reviewTime);
        if (!segments.has(time)) {
            segments.set(time, segment);
        }
    }
    return segments;
}

/**
 * The reviews the chart starts its segments at, newest first. For an FSRS-7
 * card, the reviews FSRS-7 has a memory state for. For an RWKV-Curve card, its
 * answered reviews from the oldest one that has an RWKV curve stored, and
 * always the last answered one: only RWKV's own curves are drawn, never
 * FSRS-7's (spec ui.card-info-rwkv-curve). RWKV's curve needs no FSRS-7 memory
 * state, so the RWKV-Curve chart also draws for a card that FSRS-7 has no
 * memory state for, a card that was reset for example (spec
 * ui.card-info-curve-messages).
 */
export function chartRevlog(revlog: RevlogEntry[], rwkvCurve?: RwkvCurvePoints): RevlogEntry[] {
    if (rwkvCurve) {
        const answered = revlog.filter(
            (entry) => entry.buttonChosen > 0 && filterRevlogEntryByReviewKind(entry),
        );
        const segments = rwkvPastSegments(rwkvCurve);
        // newest first, so the oldest review with a curve has the highest index
        let oldest = 0;
        answered.forEach((entry, index) => {
            if (segments.has(Number(entry.time))) {
                oldest = index;
            }
        });
        return answered.slice(0, oldest + 1);
    }
    return filterRevlog(revlog);
}

/**
 * The message the forgetting-curve box shows instead of a curve, or undefined
 * when it draws one. Each message says why there is no curve, in the
 * collection's own algorithm; none of them falls back to the other algorithm
 * (spec ui.card-info-curve-messages).
 */
export function forgettingCurveMessage(
    revlog: RevlogEntry[],
    rwkvCurve?: RwkvCurvePoints,
): string | undefined {
    if (rwkvCurve?.pending) {
        return tr.cardStatsCalculating();
    }
    const latest = latestAnsweredReview(revlog);
    if (latest === undefined) {
        return tr.cardStatsForgettingCurveNoAnswerYet();
    }
    if (rwkvCurve !== undefined && rwkvCurve.elapsedDays.length === 0) {
        return tr.cardStatsForgettingCurveNoRwkvCurve();
    }
    if (chartRevlog(revlog, rwkvCurve).length > 0) {
        return undefined;
    }
    const reset = revlog.find(
        (entry) => entry.reviewKind === RevlogEntry_ReviewKind.MANUAL && entry.ease === 0,
    );
    if (reset !== undefined && reset.time >= latest.time) {
        return tr.cardStatsForgettingCurveCardWasReset();
    }
    return tr.cardStatsForgettingCurveNotEnoughHistory();
}

/**
 * The points of the chart: after each review, the curve after that review, up
 * to the next review; after the last one, up to now and then as a preview. A
 * review with no curve gets no segment, only a break in the line. For an
 * RWKV-Curve card the curves are RWKV's own, and no FSRS-7 value is read here
 * (spec ui.card-info-rwkv-curve).
 */
export function prepareData(
    revlog: RevlogEntry[],
    maxDays: number,
    points: RwkvCurvePoints,
    now: number = Date.now() / 1000,
): DataPoint[] {
    const reviews = revlog.slice().reverse();
    if (reviews.length === 0) {
        return [];
    }
    const segments = rwkvPastSegments(points);
    const step = Math.min(maxDays / MIN_POINTS, 1);
    const data: DataPoint[] = [];
    const push = (
        time: number,
        daysSinceFirstLearn: number,
        elapsed: number,
        retrievability: number,
        s90: number,
        gap = false,
        curveTime?: number,
    ) => {
        const point: DataPoint = {
            date: new Date(time * 1000),
            daysSinceFirstLearn,
            elapsedDaysSinceLastReview: elapsed,
            retrievability,
            stability: s90,
            stabilityS90: s90,
        };
        if (gap) {
            point.gap = true;
        }
        if (curveTime !== undefined) {
            point.curveTime = curveTime;
        }
        data.push(point);
    };

    const firstTime = Number(reviews[0].time);
    let s90 = segments.get(firstTime)?.s90 ?? points.s90 ?? 0;
    // after the last review, the curve RWKV holds for the card now
    const lastCurve = points.elapsedDays.length > 0
        ? { recall: points.recall, s90: points.s90 ?? 0 }
        : undefined;
    for (let index = 0; index < reviews.length; index++) {
        const reviewTime = Number(reviews[index].time);
        const sinceFirst = (reviewTime - firstTime) / 86400;
        const last = index === reviews.length - 1;
        const segment = last ? lastCurve : segments.get(reviewTime);
        if (segment) {
            s90 = segment.s90;
        }
        push(reviewTime, sinceFirst, 0, 100, s90, false, segment ? reviewTime : undefined);
        if (last) {
            if (!segment) {
                return filterDataByTimeRange(data, maxDays);
            }
            break;
        }
        const nextTime = Number(reviews[index + 1].time);
        const totalDaysElapsed = (nextTime - reviewTime) / 86400;
        if (!segment) {
            push(reviewTime, sinceFirst, 0, 100, s90, true);
            continue;
        }
        const curve = { elapsedDays: points.elapsedDays, recall: segment.recall };
        let elapsedDays = 0;
        while (elapsedDays < totalDaysElapsed - step) {
            elapsedDays += step;
            push(
                reviewTime + elapsedDays * 86400,
                sinceFirst + elapsedDays,
                elapsedDays,
                rwkvRecallAt(curve, elapsedDays) * 100,
                s90,
                false,
                reviewTime,
            );
        }
    }

    // after the last review, RWKV's curve after it: to now, then a preview
    const lastReviewTime = Number(reviews[reviews.length - 1].time);
    const sinceFirst = (lastReviewTime - firstTime) / 86400;
    const totalDaysSinceLastReview = (now - lastReviewTime) / 86400;
    let elapsedDays = 0;
    while (elapsedDays < totalDaysSinceLastReview - step) {
        elapsedDays += step;
        push(
            lastReviewTime + elapsedDays * 86400,
            sinceFirst + elapsedDays,
            elapsedDays,
            rwkvRecallAt(points, elapsedDays) * 100,
            s90,
            false,
            lastReviewTime,
        );
    }
    push(
        now,
        sinceFirst + totalDaysSinceLastReview,
        totalDaysSinceLastReview,
        rwkvRecallAt(points, totalDaysSinceLastReview) * 100,
        s90,
        false,
        lastReviewTime,
    );
    const previewDays = maxDays - totalDaysSinceLastReview;
    let previewDaysElapsed = 0;
    while (previewDaysElapsed < previewDays) {
        previewDaysElapsed += step;
        push(
            now + previewDaysElapsed * 86400,
            sinceFirst + totalDaysSinceLastReview + previewDaysElapsed,
            totalDaysSinceLastReview + previewDaysElapsed,
            rwkvRecallAt(points, elapsedDays + previewDaysElapsed) * 100,
            s90,
            false,
            lastReviewTime,
        );
    }
    return filterDataByTimeRange(data, maxDays);
}

export function calculateMaxDays(filteredRevlog: RevlogEntry[], timeRange: TimeRange): number {
    if (filteredRevlog.length === 0) {
        return 0;
    }
    const today = new Date();
    const daysSinceFirstLearn = (today.getTime() / 1000 - Number(filteredRevlog[filteredRevlog.length - 1].time))
        / 86400;
    const totalDaysSinceLastReview = (today.getTime() / 1000 - Number(filteredRevlog[0].time))
        / 86400;
    const lastScheduledDays = Number(filteredRevlog[0].interval) / 86400;
    const previewDays = Math.max(lastScheduledDays * 1.5 - totalDaysSinceLastReview, lastScheduledDays * 0.5);
    return Math.min(daysSinceFirstLearn + previewDays, MAX_DAYS[timeRange]);
}

/** The hover text of one point of the forgetting curve. It names
 * retrievability, so the curve is Advanced-only (spec
 * ui.retrievability-advanced-only). */
export function forgettingCurveTooltip(d: DataPoint, maxDays: number): string {
    return `${maxDays >= 365 ? "Date" : "Date Time"}: ${
        maxDays >= 365 ? d.date.toLocaleDateString() : d.date.toLocaleString()
    }<br>
        ${tr.cardStatsReviewLogElapsedTime()}: ${
        timeSpan(d.elapsedDaysSinceLastReview * 86400)
    }<br>${tr.cardStatsFsrsRetrievability()}: ${
        d.retrievability.toFixed(2)
    }%<br>${tr.cardStatsFsrsStability()} (S90): ${timeSpan(d.stabilityS90 * 86400)}`;
}

/** The latest render of each chart, so a late exact-recall answer for an
 * older render draws nothing. */
const latestRender = new WeakMap<SVGElement, number>();

/**
 * Draws the chart. With `exactRecall` (FSRS-7), it draws once the backend has
 * sent the exact recall at every point, and returns the promise of that draw;
 * if the request fails, it draws the joined points instead.
 */
export function renderForgettingCurve(
    filteredRevlog: RevlogEntry[],
    timeRange: TimeRange,
    svgElem: SVGElement,
    bounds: GraphBounds,
    desiredRetention: number,
    curve: RwkvCurvePoints | undefined,
    exactRecall?: (data: DataPoint[]) => Promise<DataPoint[]>,
): Promise<void> | void {
    const svg = select(svgElem);
    const render = (svgElem ? latestRender.get(svgElem) ?? 0 : 0) + 1;
    if (svgElem) {
        latestRender.set(svgElem, render);
    }
    if (filteredRevlog.length === 0 || !curve || curve.elapsedDays.length === 0) {
        setDataAvailable(svg, false);
        return;
    }
    const maxDays = calculateMaxDays(filteredRevlog, timeRange);

    const data = prepareData(filteredRevlog, maxDays, curve);

    if (data.length === 0) {
        setDataAvailable(svg, false);
        return;
    }
    if (!exactRecall || !svgElem) {
        drawForgettingCurve(svgElem, bounds, desiredRetention, data, maxDays);
        return;
    }
    return exactRecall(data)
        .catch((error) => {
            console.warn("exact FSRS-7 recall failed; drawing the joined points", error);
            return data;
        })
        .then((exact) => {
            if (latestRender.get(svgElem) === render) {
                drawForgettingCurve(svgElem, bounds, desiredRetention, exact, maxDays);
            }
        });
}

function drawForgettingCurve(
    svgElem: SVGElement,
    bounds: GraphBounds,
    desiredRetention: number,
    data: DataPoint[],
    maxDays: number,
) {
    const svg = select(svgElem);
    const trans = svg.transition().duration(600) as any;
    setDataAvailable(svg, true);

    svg.selectAll(".forgetting-curve-line").remove();
    svg.select(".hover-columns").remove();

    const [xMin, xMax] = extent(data, (d) => d.date);
    const x = scaleTime()
        .domain([xMin!, xMax!])
        .range([bounds.marginLeft, bounds.width - bounds.marginRight]);
    const minRetrievability = data.reduce((m, d) => Math.min(m, d.retrievability), Infinity);
    const yMin = Math.max(0, 100 - 1.2 * (100 - minRetrievability));
    const y = scaleLinear()
        .domain([yMin, 100])
        .range([bounds.height - bounds.marginBottom, bounds.marginTop]);

    svg.select<SVGGElement>(".x-ticks")
        .call((selection) => selection.transition(trans).call(axisBottom(x).ticks(5).tickSizeOuter(0)))
        .attr("direction", "ltr");

    svg.select<SVGGElement>(".y-ticks")
        .attr("transform", `translate(${bounds.marginLeft},0)`)
        .call((selection) => selection.transition(trans).call(axisLeft(y).tickSizeOuter(0)))
        .attr("direction", "ltr");

    svg.select(".y-ticks .y-axis-title").remove();
    svg.select(".y-ticks")
        .append("text")
        .attr("class", "y-axis-title")
        .attr("transform", "rotate(-90)")
        .attr("y", 0 - bounds.marginLeft)
        .attr("x", 0 - (bounds.height / 2))
        .attr("font-size", "1rem")
        .attr("dy", "1.1em")
        .attr("fill", "currentColor");

    // a review without a stored RWKV curve leaves a break in the line
    const lineGenerator = line<DataPoint>()
        .defined((d) => !d.gap)
        .x((d) => x(d.date))
        .y((d) => y(d.retrievability));

    // gradient color
    const desiredRetentionY = desiredRetention * 100;
    svg.append("linearGradient")
        .attr("id", "line-gradient")
        .attr("gradientUnits", "userSpaceOnUse")
        .attr("x1", 0)
        .attr("y1", y(0))
        .attr("x2", 0)
        .attr("y2", y(100))
        .selectAll("stop")
        .data([
            { offset: "0%", color: "tomato" },
            { offset: `${desiredRetentionY}%`, color: "steelblue" },
            { offset: "100%", color: "green" },
        ])
        .enter().append("stop")
        .attr("offset", d => d.offset)
        .attr("stop-color", d => d.color);

    // Split data into past and future
    const today = new Date();
    const pastData = data.filter(d => d.date <= today);
    const futureData = data.filter(d => d.date >= today);

    // Draw solid line for past data
    svg.append("path")
        .datum(pastData)
        .attr("class", "forgetting-curve-line")
        .attr("fill", "none")
        .attr("stroke", "url(#line-gradient)")
        .attr("stroke-width", 1.5)
        .attr("d", lineGenerator);

    // Draw dashed line for future data
    svg.append("path")
        .datum(futureData)
        .attr("class", "forgetting-curve-line")
        .attr("fill", "none")
        .attr("stroke", "url(#line-gradient)")
        .attr("stroke-width", 1.5)
        .attr("stroke-dasharray", "4 4")
        .attr("d", lineGenerator);

    svg.select(".desired-retention-line").remove();
    if (desiredRetentionY > yMin) {
        svg.append("line")
            .attr("class", "desired-retention-line")
            .attr("x1", bounds.marginLeft)
            .attr("x2", bounds.width - bounds.marginRight)
            .attr("y1", y(desiredRetentionY))
            .attr("y2", y(desiredRetentionY))
            .attr("stroke", "steelblue")
            .attr("stroke-dasharray", "4 4")
            .attr("stroke-width", 1.2);
    }

    const focusLine = svg.append("line")
        .attr("class", "focus-line")
        .attr("y1", bounds.marginTop)
        .attr("y2", bounds.height - bounds.marginBottom)
        .attr("stroke", "black")
        .attr("stroke-width", 1)
        .style("opacity", 0);

    function tooltipText(d: DataPoint): string {
        return forgettingCurveTooltip(d, maxDays);
    }

    // hover/tooltip
    svg.append("g")
        .attr("class", "hover-columns")
        .selectAll("rect")
        .data(data.filter((d) => !d.gap))
        .join("rect")
        .attr("x", d => x(d.date) - 1)
        .attr("y", bounds.marginTop)
        .attr("width", 2)
        .attr("height", bounds.height - bounds.marginTop - bounds.marginBottom)
        .attr("fill", "transparent")
        .on("mousemove", (event: MouseEvent, d: DataPoint) => {
            const [x1, y1] = pointer(event, document.body);
            const [_, y2] = pointer(event, svg.node());

            const lineY = y(desiredRetentionY);
            focusLine.attr("x1", x(d.date) - 1).attr("x2", x(d.date) + 1).style(
                "opacity",
                1,
            );
            let text = tooltipText(d);
            const desiredRetentionPercent = desiredRetention * 100;
            if (y2 >= lineY - 10 && y2 <= lineY + 10) {
                text += `<br>${tr.cardStatsFsrsForgettingCurveDesiredRetention()}: ${
                    desiredRetentionPercent.toFixed(0)
                }%`;
            }
            showTooltip(text, x1, y1);
        })
        .on("mouseout", () => {
            focusLine.style("opacity", 0);
            hideTooltip();
        });
}
