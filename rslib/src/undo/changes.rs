// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use crate::card::undo::UndoableCardChange;
use crate::collection::undo::UndoableCollectionChange;
use crate::config::undo::UndoableConfigChange;
use crate::deckconfig::undo::UndoableDeckConfigChange;
use crate::decks::undo::UndoableDeckChange;
use crate::notes::undo::UndoableNoteChange;
use crate::notetype::undo::UndoableNotetypeChange;
use crate::prelude::*;
use crate::revlog::undo::UndoableRevlogChange;
use crate::scheduler::queue::undo::UndoableQueueChange;
use crate::tags::undo::UndoableTagChange;

#[derive(Debug)]
pub(crate) enum UndoableChange {
    Card(UndoableCardChange),
    Note(UndoableNoteChange),
    Deck(UndoableDeckChange),
    DeckConfig(UndoableDeckConfigChange),
    Tag(UndoableTagChange),
    Revlog(UndoableRevlogChange),
    Queue(UndoableQueueChange),
    Config(UndoableConfigChange),
    Collection(UndoableCollectionChange),
    Notetype(UndoableNotetypeChange),
}

impl UndoableChange {
    pub(super) fn undo(self, col: &mut Collection) -> Result<()> {
        match self {
            UndoableChange::Card(c) => col.undo_card_change(c),
            UndoableChange::Note(c) => col.undo_note_change(c),
            UndoableChange::Deck(c) => col.undo_deck_change(c),
            UndoableChange::Tag(c) => col.undo_tag_change(c),
            UndoableChange::Revlog(c) => col.undo_revlog_change(c),
            UndoableChange::Queue(c) => col.undo_queue_change(c),
            UndoableChange::Config(c) => col.undo_config_change(c),
            UndoableChange::DeckConfig(c) => col.undo_deck_config_change(c),
            UndoableChange::Collection(c) => col.undo_collection_change(c),
            UndoableChange::Notetype(c) => col.undo_notetype_change(c),
        }
    }
}

macro_rules! impl_from_undoable_change {
    ($($variant:ident($inner:ty)),+ $(,)?) => {
        $(
            impl From<$inner> for UndoableChange {
                fn from(c: $inner) -> Self {
                    UndoableChange::$variant(c)
                }
            }
        )+
    };
}

impl_from_undoable_change! {
    Card(UndoableCardChange),
    Note(UndoableNoteChange),
    Deck(UndoableDeckChange),
    DeckConfig(UndoableDeckConfigChange),
    Tag(UndoableTagChange),
    Revlog(UndoableRevlogChange),
    Queue(UndoableQueueChange),
    Config(UndoableConfigChange),
    Collection(UndoableCollectionChange),
    Notetype(UndoableNotetypeChange),
}
