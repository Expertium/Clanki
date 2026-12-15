// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import { addImageOcclusionNote, updateImageOcclusionNote } from "@generated/backend";
import * as tr from "@generated/ftl";
import { get } from "svelte/store";

import type { IOAddingMode, IOMode } from "./lib";
import { exportShapesToClozeDeletions } from "./shapes/to-cloze";
import { notesDataStore, tagsWritable } from "./store";
import { showToast } from "./toast-utils.svelte";

export async function addOrUpdateNote(
    mode: IOMode,
    occludeInactive: boolean,
): Promise<void> {
    const { clozes: occlusionCloze, noteCount } = exportShapesToClozeDeletions(occludeInactive);
    if (noteCount === 0) {
        return;
    }

    const fieldsData: { id: string; title: string; divValue: string; textareaValue: string }[] = get(notesDataStore);
    const tags = get(tagsWritable);
    const header = fieldsData[0].textareaValue ? `<div>${fieldsData[0].textareaValue}</div>` : "";
    const backExtra = fieldsData[1].textareaValue ? `<div>${fieldsData[1].textareaValue}</div>` : "";

    if (mode.kind == "edit") {
        const result = await updateImageOcclusionNote({
            noteId: mode.noteId,
            occlusions: occlusionCloze,
            header,
            backExtra,
            tags,
        });
        if (result.note) {
            showResult(mode.noteId, noteCount);
        }
    } else {
        await addImageOcclusionNote({
            // IOCloningMode is not used on mobile
            notetypeId: BigInt((<IOAddingMode> mode).notetypeId),
            imagePath: (<IOAddingMode> mode).imagePath,
            occlusions: occlusionCloze,
            header,
            backExtra,
            tags,
        });
        showResult(null, noteCount);
    }
}

const showResult = (noteId: bigint | null, count: number) => {
    const message = noteId ? tr.browsingCardsUpdated({ count }) : tr.importingCardsAdded({ count });
    showToast(message, "success");
};
