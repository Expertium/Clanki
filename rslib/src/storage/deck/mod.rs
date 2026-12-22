// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::collections::HashMap;
use std::collections::HashSet;
use std::iter;

use prost::Message;
use rusqlite::params;
use rusqlite::Row;
use rusqlite::Statement;
use unicase::UniCase;

use super::ids_to_string;
use super::SqliteStorage;
use crate::card::CardQueue;
use crate::decks::immediate_parent_name;
use crate::decks::DeckCommon;
use crate::decks::DeckKindContainer;
use crate::decks::DeckSchema11;
use crate::decks::DueCounts;
use crate::error::DbErrorKind;
use crate::prelude::*;

fn row_to_deck(row: &Row) -> Result<Deck> {
    let common = DeckCommon::decode(row.get_ref_unwrap(4).as_blob()?)?;
    let kind = DeckKindContainer::decode(row.get_ref_unwrap(5).as_blob()?)?;
    let id = row.get(0)?;
    Ok(Deck {
        id,
        name: NativeDeckName::from_native_str(row.get_ref_unwrap(1).as_str()?),
        mtime_secs: row.get(2)?,
        usn: row.get(3)?,
        common,
        kind: kind.kind.ok_or_else(|| {
            AnkiError::db_error(
                format!("invalid deck kind: {id}"),
                DbErrorKind::MissingEntity,
            )
        })?,
    })
}

/// One of the counts in [DueCounts].
type CountField = fn(&mut DueCounts) -> &mut u32;

/// The native-name range covering the children of `name`.
fn child_name_range(name: &str) -> (String, String) {
    (format!("{name}\x1f"), format!("{name}\x20"))
}

/// The encoded `common` and `kind` blobs of a deck row.
fn encoded_deck(deck: &Deck) -> Result<(Vec<u8>, Vec<u8>)> {
    let mut common = vec![];
    deck.common.encode(&mut common)?;
    let mut kind = vec![];
    DeckKindContainer {
        kind: Some(deck.kind.clone()),
    }
    .encode(&mut kind)?;
    Ok((common, kind))
}

/// The number of cards of `deck` and `queue` whose due value passes
/// `stmt`'s comparison with `cutoff`. A range seek in the (did, queue, due)
/// index, so it steps only over the due cards.
fn due_cards(stmt: &mut Statement, deck: DeckId, queue: CardQueue, cutoff: u32) -> Result<u32> {
    Ok(stmt.query_row(params![deck, queue as i8, cutoff], |row| row.get(0))?)
}

impl SqliteStorage {
    pub(crate) fn get_all_decks_as_schema11(&self) -> Result<HashMap<DeckId, DeckSchema11>> {
        self.get_all_decks()
            .map(|r| r.into_iter().map(|d| (d.id, d.into())).collect())
    }

    pub(crate) fn get_deck(&self, did: DeckId) -> Result<Option<Deck>> {
        self.db
            .prepare_cached(concat!(include_str!("get_deck.sql"), " where id = ?"))?
            .query_and_then([did], row_to_deck)?
            .next()
            .transpose()
    }

    pub(crate) fn get_deck_by_name(&self, machine_name: &str) -> Result<Option<Deck>> {
        self.db
            .prepare_cached(concat!(include_str!("get_deck.sql"), " WHERE name = ?"))?
            .query_and_then([machine_name], row_to_deck)?
            .next()
            .transpose()
    }

    pub(crate) fn get_all_decks(&self) -> Result<Vec<Deck>> {
        self.db
            .prepare_cached(include_str!("get_deck.sql"))?
            .query_and_then([], row_to_deck)?
            .collect()
    }

    pub(crate) fn get_decks_map(&self) -> Result<HashMap<DeckId, Deck>> {
        self.db
            .prepare_cached(include_str!("get_deck.sql"))?
            .query_and_then([], row_to_deck)?
            .map(|res| res.map(|d| (d.id, d)))
            .collect()
    }

    /// Get all deck names in sorted, human-readable form (::)
    pub(crate) fn get_all_deck_names(&self) -> Result<Vec<(DeckId, String)>> {
        self.db
            .prepare_cached("select id, name from decks order by name")?
            .query_and_then([], |row| {
                Ok((
                    row.get(0)?,
                    row.get_ref_unwrap(1).as_str()?.replace('\x1f', "::"),
                ))
            })?
            .collect()
    }

    pub(crate) fn get_deck_id(&self, machine_name: &str) -> Result<Option<DeckId>> {
        self.db
            .prepare_cached("select id from decks where name = ?")?
            .query_and_then([machine_name], |row| row.get(0))?
            .next()
            .transpose()
            .map_err(Into::into)
    }

    pub(crate) fn get_decks_for_search_cards(&self) -> Result<Vec<Deck>> {
        self.db
            .prepare_cached(concat!(
                include_str!("get_deck.sql"),
                " WHERE id IN (SELECT DISTINCT did FROM cards WHERE id IN",
                " (SELECT cid FROM search_cids))",
            ))?
            .query_and_then([], row_to_deck)?
            .collect()
    }

    pub(crate) fn get_decks_and_original_for_search_cards(&self) -> Result<Vec<Deck>> {
        self.db
            .prepare_cached(concat!(
                include_str!("get_deck.sql"),
                " WHERE id IN (",
                include_str!("all_decks_and_original_of_search_cards.sql"),
                ")",
            ))?
            .query_and_then([], row_to_deck)?
            .collect()
    }

    /// Returns the deck id of the first existing card of every searched note.
    pub(crate) fn all_decks_of_search_notes(&self) -> Result<HashMap<NoteId, DeckId>> {
        self.db
            .prepare_cached(include_str!("all_decks_of_search_notes.sql"))?
            .query_and_then([], |r| Ok((r.get(0)?, r.get(1)?)))?
            .collect()
    }

    // caller should ensure name unique
    pub(crate) fn add_deck(&self, deck: &mut Deck) -> Result<()> {
        assert_eq!(deck.id.0, 0);
        deck.id.0 = self
            .db
            .prepare_cached(include_str!("alloc_id.sql"))?
            .query_row([TimestampMillis::now()], |r| r.get(0))?;
        self.add_or_update_deck_with_existing_id(deck)
            .inspect_err(|_err| {
                // restore id of 0
                deck.id.0 = 0;
            })
    }

    pub(crate) fn update_deck(&self, deck: &Deck) -> Result<()> {
        require!(deck.id.0 != 0, "deck with id 0");
        let mut stmt = self.db.prepare_cached(include_str!("update_deck.sql"))?;
        let (common, kind) = encoded_deck(deck)?;
        let count = stmt.execute(params![
            deck.name.as_native_str(),
            deck.mtime_secs,
            deck.usn,
            common,
            kind,
            deck.id
        ])?;

        require!(count != 0, "update_deck() called with non-existent deck");
        Ok(())
    }

    /// Used for syncing&undo; will keep existing ID. Shouldn't be used to add
    /// new decks locally, since it does not allocate an id.
    pub(crate) fn add_or_update_deck_with_existing_id(&self, deck: &Deck) -> Result<()> {
        require!(deck.id.0 != 0, "deck with id 0");
        let mut stmt = self
            .db
            .prepare_cached(include_str!("add_or_update_deck.sql"))?;
        let (common, kind) = encoded_deck(deck)?;
        stmt.execute(params![
            deck.id,
            deck.name.as_native_str(),
            deck.mtime_secs,
            deck.usn,
            common,
            kind
        ])?;

        Ok(())
    }

    pub(crate) fn remove_deck(&self, did: DeckId) -> Result<()> {
        self.db
            .prepare_cached("delete from decks where id = ?")?
            .execute([did])?;
        Ok(())
    }

    pub(crate) fn all_cards_in_single_deck(&self, did: DeckId) -> Result<Vec<CardId>> {
        self.db
            .prepare_cached(include_str!("cards_for_deck.sql"))?
            .query_and_then([did], |r| r.get(0).map_err(Into::into))?
            .collect()
    }

    /// Returns the descendants of the given [Deck] in preorder.
    pub(crate) fn child_decks(&self, parent: &Deck) -> Result<Vec<Deck>> {
        let (prefix_start, prefix_end) = child_name_range(parent.name.as_native_str());
        self.db
            .prepare_cached(concat!(
                include_str!("get_deck.sql"),
                " where name >= ? and name < ? order by name"
            ))?
            .query_and_then([prefix_start, prefix_end], row_to_deck)?
            .collect()
    }

    pub(crate) fn deck_id_with_children(&self, parent: &Deck) -> Result<Vec<DeckId>> {
        let (prefix_start, prefix_end) = child_name_range(parent.name.as_native_str());
        self.db
            .prepare_cached("select id from decks where id = ? or (name >= ? and name < ?)")?
            .query_and_then(params![parent.id, prefix_start, prefix_end], |row| {
                row.get(0).map_err(Into::into)
            })?
            .collect()
    }

    pub(crate) fn deck_with_children(&self, deck_id: DeckId) -> Result<Vec<Deck>> {
        let deck = self.get_deck(deck_id)?.or_not_found(deck_id)?;
        let (prefix_start, prefix_end) = child_name_range(deck.name.as_native_str());
        iter::once(Ok(deck))
            .chain(
                self.db
                    .prepare_cached(concat!(
                        include_str!("get_deck.sql"),
                        " where name > ? and name < ?"
                    ))?
                    .query_and_then([prefix_start, prefix_end], row_to_deck)?,
            )
            .collect()
    }

    /// Return the parents of `child`, with the most immediate parent coming
    /// first.
    pub(crate) fn parent_decks(&self, child: &Deck) -> Result<Vec<Deck>> {
        let mut decks: Vec<Deck> = vec![];
        while let Some(parent_name) = immediate_parent_name(
            decks
                .last()
                .map_or(&child.name, |deck| &deck.name)
                .as_native_str(),
        ) {
            let Some(parent_did) = self.get_deck_id(parent_name)? else {
                // missing parent
                break;
            };
            decks.push(self.get_deck(parent_did)?.unwrap());
        }

        Ok(decks)
    }

    /// The due counts of every deck that has cards. One pass over the
    /// (did, queue, due) index counts the cards of each deck and queue; for
    /// the queues whose due value matters, a range seek then counts only the
    /// due cards. Much cheaper than testing every card against every queue's
    /// condition.
    pub(crate) fn due_counts(
        &self,
        day_cutoff: u32,
        learn_cutoff: u32,
    ) -> Result<HashMap<DeckId, DueCounts>> {
        const NEW: i64 = CardQueue::New as i64;
        const LEARN: i64 = CardQueue::Learn as i64;
        const REVIEW: i64 = CardQueue::Review as i64;
        const DAY_LEARN: i64 = CardQueue::DayLearn as i64;
        const PREVIEW: i64 = CardQueue::PreviewRepeat as i64;
        let mut due_on_or_before = self.db.prepare_cached(
            "select count() from cards where did = ?1 and queue = ?2 and due <= ?3",
        )?;
        let mut due_before = self.db.prepare_cached(
            "select count() from cards where did = ?1 and queue = ?2 and due < ?3",
        )?;
        let mut groups = self
            .db
            .prepare_cached("select did, queue, count() from cards group by did, queue")?;
        let mut rows = groups.query([])?;
        let mut counts: HashMap<DeckId, DueCounts> = HashMap::new();
        while let Some(row) = rows.next()? {
            let did: DeckId = row.get(0)?;
            let cards: u32 = row.get(2)?;
            let deck = counts.entry(did).or_default();
            deck.total_cards += cards;
            // a queue that is not an integer counts towards the total only
            match row.get_ref(1)?.as_i64().ok() {
                Some(NEW) => deck.new = cards,
                Some(REVIEW) => {
                    deck.review =
                        due_cards(&mut due_on_or_before, did, CardQueue::Review, day_cutoff)?
                }
                Some(DAY_LEARN) => {
                    deck.interday_learning =
                        due_cards(&mut due_on_or_before, did, CardQueue::DayLearn, day_cutoff)?
                }
                Some(LEARN) => {
                    deck.intraday_learning +=
                        due_cards(&mut due_before, did, CardQueue::Learn, learn_cutoff)?
                }
                Some(PREVIEW) => {
                    deck.intraday_learning += due_cards(
                        &mut due_on_or_before,
                        did,
                        CardQueue::PreviewRepeat,
                        learn_cutoff,
                    )?
                }
                _ => {}
            }
        }
        for deck in counts.values_mut() {
            // used as-is in v1/v2; recalculated in v3 after limits are applied
            deck.learning = deck.intraday_learning + deck.interday_learning;
        }
        Ok(counts)
    }

    /// The due counts of the given decks, as `due_counts()` has them, except
    /// that each deck's new count stops at its cap and `total_cards` is not
    /// counted. Cheap: every count is a range seek per deck in the
    /// (did, queue, due) index, which visits only the cards it counts.
    pub(crate) fn capped_due_counts(
        &self,
        decks_and_new_caps: &[(DeckId, u32)],
        day_cutoff: u32,
        learn_cutoff: u32,
    ) -> Result<HashMap<DeckId, DueCounts>> {
        let mut counts: HashMap<DeckId, DueCounts> = decks_and_new_caps
            .iter()
            .map(|&(did, _)| (did, DueCounts::default()))
            .collect();
        let mut deck_ids = String::new();
        ids_to_string(&mut deck_ids, decks_and_new_caps.iter().map(|(did, _)| did));
        let due_queues: [(CardQueue, &str, u32, CountField); 4] = [
            (CardQueue::Review, "<=", day_cutoff, |c| &mut c.review),
            (CardQueue::DayLearn, "<=", day_cutoff, |c| {
                &mut c.interday_learning
            }),
            (CardQueue::Learn, "<", learn_cutoff, |c| {
                &mut c.intraday_learning
            }),
            (CardQueue::PreviewRepeat, "<=", learn_cutoff, |c| {
                &mut c.intraday_learning
            }),
        ];
        for (queue, comparison, cutoff, field) in due_queues {
            let sql = format!(
                "select did, count() from cards where did in {deck_ids} \
                 and queue = ? and due {comparison} ? group by did"
            );
            let mut stmt = self.db.prepare(&sql)?;
            let mut rows = stmt.query(params![queue as i8, cutoff])?;
            while let Some(row) = rows.next()? {
                if let Some(deck) = counts.get_mut(&row.get::<_, DeckId>(0)?) {
                    *field(deck) += row.get::<_, u32>(1)?;
                }
            }
        }
        let mut new_cards = self.db.prepare_cached(
            "select count() from (select 1 from cards where did = ? and queue = ? limit ?)",
        )?;
        for &(did, cap) in decks_and_new_caps {
            let deck = counts.get_mut(&did).unwrap();
            deck.new =
                new_cards.query_row(params![did, CardQueue::New as i8, cap], |row| row.get(0))?;
        }
        for deck in counts.values_mut() {
            deck.learning = deck.intraday_learning + deck.interday_learning;
        }
        Ok(counts)
    }

    /// Decks referenced by cards but missing.
    pub(crate) fn missing_decks(&self) -> Result<Vec<DeckId>> {
        self.db
            .prepare_cached(include_str!("missing-decks.sql"))?
            .query_and_then([], |r| r.get(0).map_err(Into::into))?
            .collect()
    }

    pub(crate) fn deck_is_empty(&self, did: DeckId) -> Result<bool> {
        Ok(self
            .db
            .prepare_cached("select null from cards where did=?")?
            .query([did])?
            .next()?
            .is_none())
    }

    pub(crate) fn clear_deck_usns(&self) -> Result<()> {
        self.db
            .prepare_cached("update decks set usn = 0 where usn != 0")?
            .execute([])?;
        Ok(())
    }

    /// Write active decks into temporary active_decks table.
    pub(crate) fn update_active_decks(&self, current: &Deck) -> Result<()> {
        self.db.execute_batch(concat!(
            "drop table if exists active_decks;",
            "create temporary table active_decks (id integer not null unique);"
        ))?;

        let top = current.name.as_native_str();
        let (prefix_start, prefix_end) = child_name_range(top);
        self.db
            .prepare_cached(include_str!("update_active.sql"))?
            .execute([top, &prefix_start, &prefix_end])?;

        Ok(())
    }

    pub(crate) fn get_active_deck_ids_sorted(&self) -> Result<Vec<DeckId>> {
        self.db
            .prepare_cached(include_str!("active_deck_ids_sorted.sql"))?
            .query_and_then([], |row| row.get(0).map_err(Into::into))?
            .collect()
    }

    // Upgrading/downgrading/legacy

    pub(super) fn add_default_deck(&self, tr: &I18n) -> Result<()> {
        let mut deck = Deck::new_normal();
        deck.id.0 = 1;
        // fixme: separate key
        deck.name = NativeDeckName::from_native_str(tr.deck_config_default_name());
        self.add_or_update_deck_with_existing_id(&deck)
    }

    pub(crate) fn upgrade_decks_to_schema15(&self, server: bool) -> Result<()> {
        let usn = self.usn(server)?;
        let decks = self
            .get_schema11_decks()
            .map_err(|e| AnkiError::JsonError {
                info: format!("decoding decks: {e}"),
            })?;
        let mut names = HashSet::new();
        for (_id, deck) in decks {
            let oldname = deck.name().to_string();
            let mut deck = Deck::from(deck);
            if deck.human_name() != oldname {
                deck.set_modified(usn);
            }
            loop {
                let name = UniCase::new(deck.name.as_native_str().to_string());
                if names.insert(name) {
                    break;
                }
                deck.name.add_suffix("_");
                deck.set_modified(usn);
            }
            self.add_or_update_deck_with_existing_id(&deck)?;
        }
        self.db.execute("update col set decks = ''", [])?;
        Ok(())
    }

    pub(crate) fn downgrade_decks_from_schema15(&self) -> Result<()> {
        let decks = self.get_all_decks_as_schema11()?;
        self.set_schema11_decks(decks)
    }

    fn get_schema11_decks(&self) -> Result<HashMap<DeckId, DeckSchema11>> {
        let mut stmt = self.db.prepare_cached("select decks from col")?;
        let decks = stmt
            .query_and_then([], |row| -> Result<HashMap<DeckId, DeckSchema11>> {
                let v: HashMap<DeckId, DeckSchema11> =
                    serde_json::from_str(row.get_ref_unwrap(0).as_str()?)?;
                Ok(v)
            })?
            .next()
            .ok_or_else(|| AnkiError::db_error("col table empty", DbErrorKind::MissingEntity))??;
        Ok(decks)
    }

    pub(crate) fn set_schema11_decks(&self, decks: HashMap<DeckId, DeckSchema11>) -> Result<()> {
        let json = serde_json::to_string(&decks)?;
        self.db.execute("update col set decks = ?", [json])?;
        Ok(())
    }
}

#[cfg(test)]
pub(crate) mod test {
    use rand::rngs::StdRng;
    use rand::Rng;
    use rand::SeedableRng;
    use rusqlite::named_params;

    use super::*;
    use crate::card::Card;
    use crate::collection::Collection;
    use crate::config::BoolKey;
    use crate::deckconfig::DeckConfig;
    use crate::decks::tree::test::assert_due_counts_match_tree;
    use crate::decks::NormalDeckDayLimit;

    const DAY_CUTOFF: u32 = 100;
    const LEARN_CUTOFF: u32 = 1_700_000_000;

    type Counts = (u32, u32, u32, u32, u32, u32);

    fn as_tuple(c: DueCounts) -> Counts {
        (
            c.new,
            c.review,
            c.learning,
            c.intraday_learning,
            c.interday_learning,
            c.total_cards,
        )
    }

    /// The due counts exactly as the original one-pass query computed them.
    fn reference_due_counts(storage: &SqliteStorage) -> HashMap<DeckId, Counts> {
        storage
            .db
            .prepare(
                "SELECT did, sum(queue = :new_queue),
                   sum(queue = :review_queue AND due <= :day_cutoff),
                   sum(queue = :daylearn_queue AND due <= :day_cutoff),
                   sum((queue = :learn_queue AND due < :learn_cutoff)
                       OR (queue = :preview_queue AND due <= :learn_cutoff)),
                   COUNT(1)
                 FROM cards GROUP BY did",
            )
            .unwrap()
            .query_and_then(
                named_params! {
                    ":new_queue": CardQueue::New as u8,
                    ":review_queue": CardQueue::Review as u8,
                    ":day_cutoff": DAY_CUTOFF,
                    ":learn_queue": CardQueue::Learn as u8,
                    ":learn_cutoff": LEARN_CUTOFF,
                    ":daylearn_queue": CardQueue::DayLearn as u8,
                    ":preview_queue": CardQueue::PreviewRepeat as u8,
                },
                |row| -> Result<_> {
                    let interday: u32 = row.get(3)?;
                    let intraday: u32 = row.get(4)?;
                    Ok((
                        row.get(0)?,
                        (
                            row.get(1)?,
                            row.get(2)?,
                            interday + intraday,
                            intraday,
                            interday,
                            row.get(5)?,
                        ),
                    ))
                },
            )
            .unwrap()
            .collect::<Result<_>>()
            .unwrap()
    }

    /// `count` random cards of every queue in the given decks, due around the
    /// cutoffs, and a few of them moved to a queue that does not exist.
    pub(crate) fn add_cards_around_cutoffs(
        col: &mut Collection,
        decks: &[DeckId],
        day_cutoff: u32,
        learn_cutoff: u32,
        seed: u64,
        count: usize,
    ) {
        let queues = [
            CardQueue::New,
            CardQueue::Learn,
            CardQueue::Review,
            CardQueue::DayLearn,
            CardQueue::PreviewRepeat,
            CardQueue::Suspended,
            CardQueue::SchedBuried,
            CardQueue::UserBuried,
        ];
        let mut rng = StdRng::seed_from_u64(seed);
        for _ in 0..count {
            let queue = queues[rng.random_range(0..queues.len())];
            let near = if rng.random_bool(0.5) {
                learn_cutoff
            } else {
                day_cutoff
            };
            let due = match queue {
                CardQueue::Learn | CardQueue::PreviewRepeat => learn_cutoff as i32,
                CardQueue::Review | CardQueue::DayLearn => day_cutoff as i32,
                CardQueue::New => 0,
                _ => near as i32,
            } + rng.random_range(-3..=3);
            let mut card = Card {
                deck_id: decks[rng.random_range(0..decks.len())],
                queue,
                due,
                ..Default::default()
            };
            col.storage.add_card(&mut card).unwrap();
        }
        // a few cards in a queue that does not exist
        col.storage
            .db
            .execute_batch("UPDATE cards SET queue = 9 WHERE id % 97 = 0")
            .unwrap();
    }

    #[test]
    fn deck_due_counts_match_the_deck_tree_under_random_limits() {
        let mut col = Collection::new();
        let timing = col.timing_today().unwrap();
        let today = timing.days_elapsed;
        let learn_cutoff = timing.now.0 as u32 + col.learn_ahead_secs();
        let mut rng = StdRng::seed_from_u64(7);
        let mut configs = vec![];
        for (new, review) in [(4, 9), (25, 60), (0, 30), (9999, 9999)] {
            let mut conf = DeckConfig::default();
            conf.inner.new_per_day = new;
            conf.inner.reviews_per_day = review;
            col.add_or_update_deck_config(&mut conf).unwrap();
            configs.push(conf.id);
        }
        let mut decks = vec![DeckId(1)];
        for name in ["A", "A::B", "A::B::C", "A::D", "E", "E::F", "E::F::G"] {
            let mut deck = col.get_or_create_normal_deck(name).unwrap();
            let normal = deck.normal_mut().unwrap();
            normal.config_id = configs[rng.random_range(0..configs.len())].0;
            if rng.random_bool(0.3) {
                normal.new_limit_today = Some(NormalDeckDayLimit {
                    limit: rng.random_range(0..10),
                    today,
                });
            }
            if rng.random_bool(0.3) {
                normal.review_limit_today = Some(NormalDeckDayLimit {
                    limit: rng.random_range(0..40),
                    today,
                });
            }
            deck.common.last_day_studied = today;
            deck.common.new_studied = rng.random_range(-3..5);
            deck.common.review_studied = rng.random_range(-5..20);
            col.add_or_update_deck(&mut deck).unwrap();
            decks.push(deck.id);
        }
        let mut filtered = Deck::new_filtered();
        filtered.name = NativeDeckName::from_native_str("A::Filtered");
        col.add_or_update_deck(&mut filtered).unwrap();
        decks.push(filtered.id);
        // E::F::G keeps no cards
        decks.remove(7);

        for (seed, count) in [(1, 12), (2, 60), (3, 2500)] {
            add_cards_around_cutoffs(&mut col, &decks, today, learn_cutoff, seed, count);
            for (all_parent_limits, new_ignores_review_limit) in
                [(false, false), (true, false), (false, true), (true, true)]
            {
                col.set_config_bool(BoolKey::ApplyAllParentLimits, all_parent_limits, false)
                    .unwrap();
                col.set_config_bool(
                    BoolKey::NewCardsIgnoreReviewLimit,
                    new_ignores_review_limit,
                    false,
                )
                .unwrap();
                assert_due_counts_match_tree(&mut col, timing.now);
            }
        }
    }

    #[test]
    fn due_counts_match_the_one_pass_query() {
        let mut col = Collection::new();
        let mut decks = vec![DeckId(1), DeckId(424_242)]; // default + missing
                                                          // deck
        for name in ["A", "A::B", "A::B::C", "D"] {
            decks.push(col.get_or_create_normal_deck(name).unwrap().id);
        }
        for (seed, count) in [(0, 6), (1, 40), (2, 3000)] {
            add_cards_around_cutoffs(&mut col, &decks, DAY_CUTOFF, LEARN_CUTOFF, seed, count);
            let counts: HashMap<DeckId, Counts> = col
                .storage
                .due_counts(DAY_CUTOFF, LEARN_CUTOFF)
                .unwrap()
                .into_iter()
                .map(|(did, c)| (did, as_tuple(c)))
                .collect();
            assert_eq!(counts, reference_due_counts(&col.storage));
        }
        assert_eq!(
            col.storage
                .due_counts(DAY_CUTOFF, LEARN_CUTOFF)
                .unwrap()
                .len(),
            decks.len()
        );
    }

    #[test]
    fn schema15_deck_upgrade_and_downgrade_cover_duplicates_and_bad_json() {
        let col = Collection::new();
        let mut d1 = Deck::new_normal();
        d1.id.0 = 2;
        d1.name = NativeDeckName::from_native_str("Dup");
        let mut d2 = Deck::new_normal();
        d2.id.0 = 3;
        d2.name = NativeDeckName::from_native_str("Dup");
        let mut map = HashMap::new();
        map.insert(d1.id, DeckSchema11::from(d1.clone()));
        map.insert(d2.id, DeckSchema11::from(d2.clone()));
        col.storage.set_schema11_decks(map).unwrap();
        col.storage.upgrade_decks_to_schema15(false).unwrap();
        let names: Vec<String> = col
            .storage
            .get_all_decks()
            .unwrap()
            .into_iter()
            .map(|d| d.human_name())
            .collect();
        assert!(names.contains(&"Dup".to_string()));
        assert!(names.contains(&"Dup_".to_string()));
        col.storage.downgrade_decks_from_schema15().unwrap();
        col.storage
            .db
            .execute("update col set decks = 'not json'", [])
            .unwrap();
        assert!(col.storage.upgrade_decks_to_schema15(false).is_err());
    }
}
