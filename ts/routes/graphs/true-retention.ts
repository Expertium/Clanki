// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
import * as tr from "@generated/ftl";
import { createLocaleNumberFormat } from "@tslib/i18n";
import { assertUnreachable } from "@tslib/typing";
import { RevlogRange } from "./graph-helpers";

export interface TrueRetentionData {
    youngPassed: number;
    youngFailed: number;
    maturePassed: number;
    matureFailed: number;
}

export interface PeriodTrueRetentionData {
    today: TrueRetentionData;
    yesterday: TrueRetentionData;
    week: TrueRetentionData;
    month: TrueRetentionData;
    year: TrueRetentionData;
    allTime: TrueRetentionData;
}

export enum DisplayMode {
    Young,
    Mature,
    All,
    Summary,
}

export enum Scope {
    Young,
    Mature,
    All,
}

function countInScope(scope: Scope, young: number, mature: number): number {
    switch (scope) {
        case Scope.Young:
            return young;
        case Scope.Mature:
            return mature;
        case Scope.All:
            return young + mature;
        default:
            assertUnreachable(scope);
    }
}

export function getPassed(data: TrueRetentionData, scope: Scope): number {
    return countInScope(scope, data.youngPassed, data.maturePassed);
}

export function getFailed(data: TrueRetentionData, scope: Scope): number {
    return countInScope(scope, data.youngFailed, data.matureFailed);
}

export interface RowData {
    title: string;
    data: TrueRetentionData;
}

function row(title: string, data: TrueRetentionData): RowData {
    return { title, data };
}

export function getRowData(
    allData: PeriodTrueRetentionData,
    revlogRange: RevlogRange,
): RowData[] {
    const rowData = [
        row(tr.statisticsTrueRetentionToday(), allData.today),
        row(tr.statisticsTrueRetentionYesterday(), allData.yesterday),
        row(tr.statisticsTrueRetentionWeek(), allData.week),
        row(tr.statisticsTrueRetentionMonth(), allData.month),
        row(tr.statisticsTrueRetentionYear(), allData.year),
    ];
    if (revlogRange === RevlogRange.All) {
        rowData.push(row(tr.statisticsTrueRetentionAllTime(), allData.allTime));
    }
    return rowData;
}

export function calculateRetentionPercentageString(
    passed: number,
    failed: number,
): string {
    const total = passed + failed;

    if (total === 0) {
        return tr.statisticsTrueRetentionNotApplicable();
    }

    const numberFormat = createLocaleNumberFormat({
        minimumFractionDigits: 1,
        maximumFractionDigits: 1,
        style: "percent",
    });

    return numberFormat.format(passed / total);
}
