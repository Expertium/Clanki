// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

function getNodeCoordinatesRecursive(
    node: Node,
    base: Node,
    coordinates: number[],
): number[] {
    /* parentNode: Element | Document | DocumentFragment */
    if (!node.parentNode || node === base) {
        return coordinates;
    }

    const parent = node.parentNode;
    const newCoordinates = [
        Array.prototype.indexOf.call(parent.childNodes, node),
        ...coordinates,
    ];
    return getNodeCoordinatesRecursive(parent, base, newCoordinates);
}

export function getNodeCoordinates(node: Node, base: Node): number[] {
    return getNodeCoordinatesRecursive(node, base, []);
}

export function findNodeFromCoordinates(
    base: Node,
    coordinates: number[],
): Node | null {
    if (coordinates.length === 0) {
        return base;
    }

    const child = base.childNodes[coordinates[0]];
    return child ? findNodeFromCoordinates(child, coordinates.slice(1)) : null;
}
