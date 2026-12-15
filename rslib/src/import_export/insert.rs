// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use super::gather::ExchangeData;
use crate::prelude::*;

impl Collection {
    pub(super) fn insert_data(&mut self, data: &ExchangeData) -> Result<()> {
        self.transact_no_undo(|col| {
            for deck in &data.decks {
                col.storage.add_or_update_deck_with_existing_id(deck)?;
            }
            for note in &data.notes {
                col.storage.add_or_update_note(note)?;
            }
            for card in &data.cards {
                col.storage.add_or_update_card(card)?;
            }
            for notetype in &data.notetypes {
                col.storage
                    .add_or_update_notetype_with_existing_id(notetype)?;
            }
            for entry in &data.revlog {
                col.storage.add_revlog_entry(entry, false)?;
            }
            for config in &data.deck_configs {
                col.storage
                    .add_or_update_deck_config_with_existing_id(config)?;
            }
            Ok(())
        })
    }
}
