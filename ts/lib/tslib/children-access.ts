// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
export type Identifier = Element | string | number;

function findElement<T extends Element>(
    collection: HTMLCollection,
    identifier: Identifier,
): [T, number] | null {
    let element: Element | null;

    if (identifier instanceof Element) {
        element = identifier;
    } else if (typeof identifier === "string") {
        element = collection.namedItem(identifier);
    } else {
        const index = identifier < 0 ? collection.length + identifier : identifier;
        element = collection.item(index);
    }

    const index = element ? Array.prototype.indexOf.call(collection, element) : -1;
    return element && index >= 0 ? [element as T, index] : null;
}

/**
 * Creates a convenient access API for the children
 * of an element via identifiers. Identifiers can be:
 * - integers: signify the position
 * - negative integers: signify the offset from the end (-1 being the last element)
 * - strings: signify the id of an element
 * - the child directly
 */
class ChildrenAccess<T extends Element> {
    parent: T;

    constructor(parent: T) {
        this.parent = parent;
    }

    insertElement(element: Element, identifier: Identifier): number {
        const match = findElement(this.parent.children, identifier);

        if (!match) {
            return -1;
        }

        const [reference, index] = match;
        this.parent.insertBefore(element, reference[0]);

        return index;
    }

    appendElement(element: Element, identifier: Identifier): number {
        const match = findElement(this.parent.children, identifier);

        if (!match) {
            return -1;
        }

        const [before, index] = match;
        const reference = before.nextElementSibling ?? null;
        this.parent.insertBefore(element, reference);

        return index + 1;
    }

    updateElement(
        f: (element: T, index: number) => void,
        identifier: Identifier,
    ): boolean {
        const match = findElement<T>(this.parent.children, identifier);

        if (!match) {
            return false;
        }

        f(...match);
        return true;
    }
}

function childrenAccess<T extends Element>(parent: T): ChildrenAccess<T> {
    return new ChildrenAccess<T>(parent);
}

export default childrenAccess;
export type { ChildrenAccess };
