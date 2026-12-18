// @vitest-environment jsdom
// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { expect, test } from "vitest";

import { frameElementTagName, FrameStart } from "./frame-handle";

if (!customElements.get(FrameStart.tagName)) {
    customElements.define(FrameStart.tagName, FrameStart);
}

const spaceCharacter = "\u200a";

function withoutReplaceChildren(run: () => void): void {
    const descriptor = Object.getOwnPropertyDescriptor(
        Element.prototype,
        "replaceChildren",
    );
    const elementPrototype = Element.prototype as { replaceChildren?: unknown };
    delete elementPrototype.replaceChildren;

    try {
        run();
    } finally {
        if (descriptor) {
            Object.defineProperty(Element.prototype, "replaceChildren", descriptor);
        } else {
            delete elementPrototype.replaceChildren;
        }
    }
}

test("refreshSpace replaces children without Element.replaceChildren", () => {
    const handle = new FrameStart();
    handle.append(document.createElement("span"), document.createTextNode("stale"));

    withoutReplaceChildren(() => {
        expect(() => handle.refreshSpace()).not.toThrow();
    });

    expect(handle.childNodes).toHaveLength(1);
    expect(handle.firstChild?.nodeType).toBe(Node.TEXT_NODE);
    expect((handle.firstChild as Text).data).toBe(spaceCharacter);
});

test("connecting a frame handle refreshes its space without replaceChildren", () => {
    const frame = document.createElement(frameElementTagName);
    document.body.append(frame);
    const handle = new FrameStart();
    handle.append(document.createTextNode("stale"));

    withoutReplaceChildren(() => {
        expect(() => frame.append(handle)).not.toThrow();
    });

    expect(handle.childNodes).toHaveLength(1);
    expect((handle.firstChild as Text).data).toBe(spaceCharacter);
    frame.remove();
});
