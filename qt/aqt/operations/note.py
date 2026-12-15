# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TypeVar

from anki.collection import Collection, OpChanges, OpChangesWithCount
from anki.decks import DeckId
from anki.notes import Note, NoteId
from aqt.operations import CollectionOp
from aqt.qt import QWidget
from aqt.utils import tooltip, tr

_T = TypeVar("_T")
_Changes = TypeVar("_Changes", bound=OpChanges | OpChangesWithCount)


def _run_preserving_rwkv_state(
    col: Collection,
    mutation: Callable[[], _T],
    *,
    note_ids: Sequence[NoteId] = (),
) -> _T:
    from aqt import rwkv_scheduler

    return rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
        col,
        mutation,
        note_ids=note_ids,
    )


def _preserving_rwkv_state_op(
    parent: QWidget,
    mutation: Callable[[Collection], _Changes],
    *,
    note_ids: Sequence[NoteId] = (),
) -> CollectionOp[_Changes]:
    return CollectionOp(
        parent,
        lambda col: _run_preserving_rwkv_state(
            col,
            lambda: mutation(col),
            note_ids=note_ids,
        ),
    )


def add_note(
    *,
    parent: QWidget,
    note: Note,
    target_deck_id: DeckId,
) -> CollectionOp[OpChangesWithCount]:
    return _preserving_rwkv_state_op(
        parent, lambda col: col.add_note(note, target_deck_id)
    )


def update_note(*, parent: QWidget, note: Note) -> CollectionOp[OpChanges]:
    return _preserving_rwkv_state_op(
        parent, lambda col: col.update_note(note), note_ids=[note.id]
    )


def update_notes(*, parent: QWidget, notes: Sequence[Note]) -> CollectionOp[OpChanges]:
    return _preserving_rwkv_state_op(
        parent,
        lambda col: col.update_notes(notes),
        note_ids=[note.id for note in notes],
    ).success(lambda _: tooltip(tr.browsing_cards_updated(count=len(notes))))


def remove_notes(
    *,
    parent: QWidget,
    note_ids: Sequence[NoteId],
    waiting_window: bool = True,
    on_success: Callable[[], None] | None = None,
) -> CollectionOp[OpChangesWithCount]:
    """Delete the notes and their cards.

    `waiting_window=False` for a delete the reviewer starts: it is a click
    on the way to the next card and never opens the "Processing..." window
    (spec ui.no-waiting-windows). `on_success` runs before the tooltip and
    before the screens hear of the change."""

    def succeeded(out: OpChangesWithCount) -> None:
        if on_success is not None:
            on_success()
        tooltip(tr.browsing_cards_deleted(count=out.count))

    op = _preserving_rwkv_state_op(
        parent, lambda col: col.remove_notes(note_ids), note_ids=note_ids
    ).success(succeeded)
    return op if waiting_window else op.without_waiting_window()


def find_and_replace(
    *,
    parent: QWidget,
    note_ids: Sequence[NoteId],
    search: str,
    replacement: str,
    regex: bool,
    field_name: str | None,
    match_case: bool,
) -> CollectionOp[OpChangesWithCount]:
    return _preserving_rwkv_state_op(
        parent,
        lambda col: col.find_and_replace(
            note_ids=note_ids,
            search=search,
            replacement=replacement,
            regex=regex,
            field_name=field_name,
            match_case=match_case,
        ),
        note_ids=note_ids,
    ).success(
        lambda out: tooltip(
            tr.findreplace_notes_updated(changed=out.count, total=len(note_ids)),
            parent=parent,
        )
    )
