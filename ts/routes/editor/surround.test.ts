// @vitest-environment jsdom
// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { writable } from "svelte/store";
import { expect, test } from "vitest";

import { easyBold } from "$lib/domlib/surround/test-utils";
import useInputHandler from "$lib/sveltelib/input-handler";

import type { SurroundedAPI } from "./surround";
import { Surrounder } from "./surround";

function selectNode(node: Node): void {
    const range = new Range();
    range.selectNode(node);
    const selection = window.getSelection()!;
    selection.removeAllRanges();
    selection.addRange(range);
}

function editorWithText(text: string): HTMLDivElement {
    const base = document.createElement("div");
    base.textContent = text;
    document.body.append(base);
    return base;
}

test("surround wraps the current selection and isSurrounded sees it", async () => {
    const base = editorWithText("hello");
    selectNode(base.firstChild!);
    const [inputHandler] = useInputHandler();
    const apiStore = writable<SurroundedAPI | null>({
        element: Promise.resolve(base),
        inputHandler,
    });
    const surrounder = Surrounder.make(apiStore);
    surrounder.registerFormat("bold", easyBold);

    await surrounder.surround("bold");

    expect(base.innerHTML).toBe("<b>hello</b>");
    expect(await surrounder.isSurrounded("bold")).toBe(true);
    base.remove();
    apiStore.set(null);
});

test("surround reads the selection after the base element resolves", async () => {
    const base = document.createElement("div");
    const first = document.createTextNode("alpha ");
    const second = document.createTextNode("beta");
    base.append(first, second);
    document.body.append(base);
    selectNode(first);
    const [inputHandler] = useInputHandler();
    let resolveBase!: (element: HTMLElement) => void;
    const element = new Promise<HTMLElement>((resolve) => {
        resolveBase = resolve;
    });
    const apiStore = writable<SurroundedAPI | null>({ element, inputHandler });
    const surrounder = Surrounder.make(apiStore);
    surrounder.registerFormat("bold", easyBold);

    const pending = surrounder.surround("bold");
    resolveBase(base);
    // Runs after the base promise reaction but before surround resumes.
    queueMicrotask(() => selectNode(second));
    await pending;

    expect(base.innerHTML).toBe("alpha <b>beta</b>");
    base.remove();
    apiStore.set(null);
});
