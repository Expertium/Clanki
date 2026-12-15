// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { nodeIsElement, nodeIsText } from "@tslib/dom";

export function moveChildOutOfElement(
    element: Element,
    child: Node,
    placement: "beforebegin" | "afterend",
): Node {
    if (child.isConnected) {
        child.parentNode!.removeChild(child);
    }

    let referenceNode: Node;

    if (nodeIsElement(child)) {
        referenceNode = element.insertAdjacentElement(placement, child)!;
    } else if (nodeIsText(child)) {
        element.insertAdjacentText(placement, child.wholeText);
        referenceNode = placement === "beforebegin"
            ? element.previousSibling!
            : element.nextSibling!;
    } else {
        throw "moveChildOutOfElement: unsupported";
    }

    return referenceNode;
}
