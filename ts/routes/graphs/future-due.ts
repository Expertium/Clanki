// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

/* eslint
@typescript-eslint/no-explicit-any: "off",
 */

import type { GraphsResponse } from "@generated/anki/stats_pb";
import * as tr from "@generated/ftl";
import { localizedNumber } from "@tslib/i18n";
import { dayLabel } from "@tslib/time";
import type { Bin } from "d3";
import { bin, extent, interpolateGreens, scaleLinear, scaleSequential } from "d3";

import type { GraphRange, SearchDispatch, TableDatum } from "./graph-helpers";
import { getNumericMapBinValue } from "./graph-helpers";
import type { HistogramData } from "./histogram-graph";

export interface GraphData {
    dueCounts: Map<number, number>;
    haveBacklog: boolean;
    backlogCount: number;
    dailyLoad: number;
}

export function gatherData(data: GraphsResponse): GraphData {
    const msg = data.futureDue!;
    const dueCounts = new Map<number, number>();
    let backlog = 0;
    for (const key of Object.keys(msg.futureDue)) {
        const day = Number(key);
        const count = msg.futureDue[key];
        dueCounts.set(day, count);
        if (day < 0) {
            backlog += +count || 0;
        }
    }
    return { dueCounts, haveBacklog: msg.haveBacklog, backlogCount: backlog, dailyLoad: msg.dailyLoad };
}

export interface FutureDueResponse {
    histogramData: HistogramData | null;
    tableData: TableDatum[];
}

const RANGE_MAX_DAYS = [31, 90, 365];

function makeQuery(start: number, end: number): string {
    if (start === end) {
        return `"prop:due=${start}"`;
    } else {
        const fromQuery = `"prop:due>=${start}"`;
        const tillQuery = `"prop:due<=${end}"`;
        return `${fromQuery} AND ${tillQuery}`;
    }
}

export function backlogCount(data: Map<number, number>): number {
    let total = 0;
    for (const [day, count] of data) {
        if (day < 0) {
            total += +count || 0;
        }
    }
    return total;
}

export function buildHistogram(
    sourceData: GraphData,
    range: GraphRange,
    includeBacklog: boolean,
    dispatch: SearchDispatch,
    browserLinksSupported: boolean,
): FutureDueResponse {
    const output = { histogramData: null, tableData: [] };
    // get min/max
    const data = sourceData.dueCounts;
    if (!data) {
        return output;
    }
    const entries: [number, number][] = [];
    for (const entry of data) {
        if (includeBacklog || entry[0] >= 0) {
            entries.push(entry);
        }
    }
    const [xMinOrig, origXMax] = extent(entries, (entry) => entry[0]);
    const xMin = includeBacklog ? xMinOrig : 0;
    // cap max to selected range
    const xMax = RANGE_MAX_DAYS[range] ?? origXMax;
    // cap bars to available range
    const desiredBars = Math.min(70, xMax! - xMin!);

    const x = scaleLinear().domain([xMin!, xMax!]);
    const bins = bin()
        .value((m) => {
            return m[0];
        })
        .domain(x.domain() as any)
        .thresholds(x.ticks(desiredBars))(entries as any);

    let count = 0;
    let total = 0;
    for (const bin of bins) {
        count += bin.length;
        total += getNumericMapBinValue(bin as any) || 0;
    }
    // empty graph?
    if (!count) {
        return output;
    }

    const xTickFormat = (n: number): string => localizedNumber(n);
    const adjustedRange = scaleLinear().range([0.7, 0.3]);
    const colourScale = scaleSequential((n) => interpolateGreens(adjustedRange(n)!)).domain([xMin!, xMax!]);

    function hoverText(
        bin: Bin<number, number>,
        cumulative: number,
        _percent: number,
    ): string {
        const days = dayLabel(bin.x0!, bin.x1 === xMax ? bin.x1! + 1 : bin.x1!);
        const cards = tr.statisticsCardsDue({
            cards: getNumericMapBinValue(bin as any),
        });
        const totalLabel = tr.statisticsRunningTotal();

        return `${days}:<br>${cards}<br>${totalLabel}: ${localizedNumber(cumulative)}`;
    }

    function onClick(bin: Bin<number, number>): void {
        const start = bin.x0!;
        // x1 in last bin is inclusive
        const end = bin.x1 === xMax ? bin.x1! : bin.x1! - 1;
        const query = makeQuery(start, end);
        dispatch("search", { query });
    }

    const periodDays = xMax! - xMin!;
    const tableData = [
        {
            label: tr.statisticsTotal(),
            value: tr.statisticsReviews({ reviews: total }),
        },
        {
            label: tr.statisticsAverage(),
            value: tr.statisticsReviewsPerDay({
                count: Math.round(total / periodDays),
            }),
        },
        {
            label: tr.statisticsBacklogCheckbox(),
            value: tr.statisticsReviews({
                reviews: sourceData.backlogCount,
            }),
        },
        {
            label: tr.statisticsDueTomorrow(),
            value: tr.statisticsReviews({
                reviews: sourceData.dueCounts.get(1) ?? 0,
            }),
        },
        {
            label: tr.statisticsDailyLoad(),
            value: tr.statisticsReviewsPerDay({
                count: sourceData.dailyLoad,
            }),
        },
    ];

    return {
        histogramData: {
            scale: x,
            bins,
            total,
            hoverText,
            onClick: browserLinksSupported ? onClick : null,
            showArea: true,
            colourScale,
            binValue: getNumericMapBinValue,
            xTickFormat,
        },
        tableData,
    };
}
