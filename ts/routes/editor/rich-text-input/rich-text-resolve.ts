// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { on } from "@tslib/events";
import { promiseWithResolver } from "@tslib/promise";
import { handleCutOrCopy, handleDragover, handleDrop, handleKeydown, handlePaste } from "./data-transfer";

function bridgeCopyPasteCommands(input: HTMLElement, isLegacy: boolean): { destroy(): void } {
    const removers = [
        on(input, "paste", (evt) => handlePaste(evt, isLegacy)),
        on(input, "copy", (evt) => handleCutOrCopy(evt, isLegacy)),
        on(input, "cut", (evt) => handleCutOrCopy(evt, isLegacy)),
        on(input, "dragover", handleDragover),
        on(input, "drop", handleDrop),
        on(input, "keydown", handleKeydown),
    ];
    return {
        destroy() {
            removers.forEach((remove) => remove());
        },
    };
}

function useRichTextResolve(isLegacy: boolean): [Promise<HTMLElement>, (input: HTMLElement) => void] {
    const [promise, resolve] = promiseWithResolver<HTMLElement>();

    function richTextResolve(input: HTMLElement): { destroy(): void } {
        const destroy = bridgeCopyPasteCommands(input, isLegacy);
        resolve(input);
        return destroy;
    }

    return [promise, richTextResolve];
}

export default useRichTextResolve;
