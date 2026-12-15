# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from collections.abc import Callable, Sequence

from anki.cards import CardId
from anki.collection import Collection, OpChangesWithCount
from anki.decks import DeckId
from aqt.operations import CollectionOp
from aqt.qt import QWidget
from aqt.utils import tooltip, tr


def _update_cards_with_rwkv_state(
    parent: QWidget,
    card_ids: Sequence[CardId],
    task: Callable[[Collection], OpChangesWithCount],
) -> CollectionOp[OpChangesWithCount]:
    def run(col: Collection) -> OpChangesWithCount:
        from aqt import rwkv_scheduler

        return rwkv_scheduler.run_collection_mutation_preserving_rwkv_state(
            col,
            lambda: task(col),
            card_ids=card_ids,
        )

    return CollectionOp(parent, run).success(
        lambda out: tooltip(tr.browsing_cards_updated(count=out.count), parent=parent)
    )


def set_card_deck(
    *, parent: QWidget, card_ids: Sequence[CardId], deck_id: DeckId
) -> CollectionOp[OpChangesWithCount]:
    # a move changes the deck, and maybe the preset, every past review of
    # the cards went through: RWKV keeps its state and rebuilds it in the
    # background (spec sched.rwkv-history-change-keeps-state)
    return _update_cards_with_rwkv_state(
        parent, card_ids, lambda col: col.set_deck(card_ids, deck_id)
    )


def set_card_flag(
    *,
    parent: QWidget,
    card_ids: Sequence[CardId],
    flag: int,
) -> CollectionOp[OpChangesWithCount]:
    return _update_cards_with_rwkv_state(
        parent, card_ids, lambda col: col.set_user_flag_for_cards(flag, card_ids)
    )
