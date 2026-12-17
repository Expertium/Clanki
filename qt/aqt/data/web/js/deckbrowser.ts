/* Copyright: Ankitects Pty Ltd and contributors
 * License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html */

$(init);
// a deck list drawn into the open page (webview.ts) has not loaded
window.addEventListener("clanki-page-shown", init);

// jQuery UI's draggable and droppable widgets are expensive to install on
// every row, and a collapse or expand replaces the table and would install
// them again. Install the draggable on a row when the mouse goes down on it,
// and the drop targets when a drag actually starts.
let listenersInstalled = false;

function init() {
    if (listenersInstalled) {
        return;
    }
    listenersInstalled = true;
    // Capture on the document so the row gets its draggable before the
    // mousedown event reaches the row.
    document.addEventListener("mousedown", initDraggableForRow, true);
}

function initDraggableForRow(event: MouseEvent) {
    const target = event.target as Element | null;
    const row = target?.closest("tr.deck");
    if (!row || row.classList.contains("ui-draggable")) {
        return;
    }
    $(row).draggable({
        scroll: false,

        // can't use "helper: 'clone'" because of a bug in jQuery 1.5
        helper: function(_event) {
            return $(this).clone(false);
        },
        delay: 200,
        opacity: 0.7,
        start: initDroppables,
    });
}

function initDroppables() {
    const table = $("#decktree");
    table.find("tr.deck:not(.ui-droppable):not(.ui-draggable-dragging)").droppable({
        drop: handleDropEvent,
        hoverClass: "drag-hover",
    });
    table.find("tr.top-level-drag-row:not(.ui-droppable)").droppable({
        drop: handleDropEvent,
        hoverClass: "drag-hover",
    });
}

function handleDropEvent(event, ui) {
    const draggedDeckId = ui.draggable.attr("id");
    const ontoDeckId = $(this).attr("id") || "";

    pycmd("drag:" + draggedDeckId + "," + ontoDeckId);
}

/** Replace the rows of the deck table (after a collapse or expand) without
 * reloading the page; deckbrowser.py falls back to a reload when this could
 * give a different page. */
// eslint-disable-next-line @typescript-eslint/no-unused-vars -- called from deckbrowser.py
function replaceDeckTree(html: string) {
    const table = document.getElementById("decktree");
    if (!table) {
        return;
    }
    // the same newlines as around the rows of a freshly drawn page
    table.innerHTML = "\n" + html + "\n";
}
