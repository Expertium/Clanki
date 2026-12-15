// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

export interface CaretLocation {
    coordinates: number[];
    offset: number;
}

export enum Position {
    Before = -1,
    Equal,
    After,
}

/**
 * @returns: Whether first is positioned {before,equal to,after} second
 */
export function compareLocations(
    first: CaretLocation,
    second: CaretLocation,
): Position {
    const smallerLength = Math.min(first.coordinates.length, second.coordinates.length);

    for (let i = 0; i <= smallerLength; i++) {
        if (first.coordinates.length === i) {
            if (second.coordinates.length !== i) {
                return Position.Before;
            }
            if (first.offset === second.offset) {
                return Position.Equal;
            }
            return first.offset < second.offset ? Position.Before : Position.After;
        } else if (second.coordinates.length === i) {
            return Position.After;
        } else if (first.coordinates[i] !== second.coordinates[i]) {
            return first.coordinates[i] < second.coordinates[i]
                ? Position.Before
                : Position.After;
        }
    }

    throw new Error("compareLocations: Should never happen");
}
