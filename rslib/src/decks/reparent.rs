// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use crate::error::FilteredDeckError;
use crate::prelude::*;

impl Collection {
    pub fn reparent_decks(
        &mut self,
        deck_ids: &[DeckId],
        new_parent: Option<DeckId>,
    ) -> Result<OpOutput<usize>> {
        self.transact(Op::ReparentDeck, |col| {
            col.reparent_decks_inner(deck_ids, new_parent)
        })
    }

    pub fn reparent_decks_inner(
        &mut self,
        deck_ids: &[DeckId],
        new_parent: Option<DeckId>,
    ) -> Result<usize> {
        let usn = self.usn()?;
        let target_deck = match new_parent {
            Some(target) => self.storage.get_deck(target)?,
            None => None,
        };
        if target_deck.as_ref().is_some_and(|deck| deck.is_filtered()) {
            return Err(FilteredDeckError::MustBeLeafNode.into());
        }
        let target_name = target_deck.as_ref().map(|deck| &deck.name);

        let mut count = 0;
        for deck_id in deck_ids {
            let Some(mut deck) = self.storage.get_deck(*deck_id)? else {
                continue;
            };
            let Some(new_name) = deck.name.reparented_name(target_name) else {
                continue;
            };
            if new_name == deck.name {
                continue;
            }
            count += 1;
            let orig = deck.clone();

            // this is basically update_deck_inner(), except:
            // - we skip the normalization in prepare_for_update()
            // - we skip the match_or_create_parents() step
            // - we skip the final create_missing_parents(), as we don't allow parent->child
            //   renames

            deck.set_modified(usn);
            deck.name = new_name;
            self.ensure_deck_name_unique(&mut deck, usn)?;
            self.rename_child_decks(&orig, &deck.name, usn)?;
            self.update_single_deck_undoable(&mut deck, orig)?;
        }

        Ok(count)
    }
}
