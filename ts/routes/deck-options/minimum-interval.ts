// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

type Unit = [string, number];

const DAY_SECS = 86_400;
const MINUTE_SECS = 60;
const HOUR_SECS = 60 * MINUTE_SECS;
const WEEK_SECS = 7 * DAY_SECS;
const MONTH_SECS = 30 * DAY_SECS;
const YEAR_SECS = 365 * DAY_SECS;
const MAX_INTERVAL_SECS = 36_500 * DAY_SECS;
const MAX_INTERVAL_DAYS = 36_500;

const MINIMUM_INTERVAL_UNITS: Unit[] = [
    ["d", DAY_SECS],
    ["h", HOUR_SECS],
    ["m", MINUTE_SECS],
    ["s", 1],
];

const MAXIMUM_INTERVAL_UNITS: Unit[] = [
    ["y", YEAR_SECS],
    ["m", MONTH_SECS],
    ["w", WEEK_SECS],
    ["d", DAY_SECS],
    ["s", 1],
];

export function minimumIntervalToString(seconds: number): string {
    const rounded = Math.max(1, Math.round(seconds));
    return formatInterval(rounded, MINIMUM_INTERVAL_UNITS, ["s", 1]);
}

export function stringToMinimumInterval(text: string): number | undefined {
    return parseIntervalSeconds(text, /^([1-9]\d*)([smhd])$/i, MINIMUM_INTERVAL_UNITS);
}

export function maximumIntervalToString(days: number): string {
    const seconds = Math.max(1, Math.round(days)) * DAY_SECS;
    return formatInterval(seconds, MAXIMUM_INTERVAL_UNITS, ["d", DAY_SECS]);
}

export function stringToMaximumInterval(text: string): number | undefined {
    const seconds = parseIntervalSeconds(text, /^([1-9]\d*)([sdwmy])$/i, MAXIMUM_INTERVAL_UNITS);
    if (seconds === undefined) {
        return undefined;
    }
    return Math.min(Math.max(1, Math.ceil(seconds / DAY_SECS)), MAX_INTERVAL_DAYS);
}

function formatInterval(seconds: number, units: Unit[], fallback: Unit): string {
    const [suffix, unitSeconds] = units.find(([, unitSeconds]) => seconds % unitSeconds === 0)
        ?? fallback;
    return `${seconds / unitSeconds}${suffix}`;
}

function parseIntervalSeconds(text: string, pattern: RegExp, units: Unit[]): number | undefined {
    const match = text.trim().match(pattern);
    if (!match) {
        return undefined;
    }
    const unitSeconds = units.find(([suffix]) => suffix === match[2].toLowerCase())?.[1];
    if (!unitSeconds) {
        return undefined;
    }
    return Math.min(Number(match[1]) * unitSeconds, MAX_INTERVAL_SECS);
}
