// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! The collection's one scheduling algorithm (spec sched.one-global-algorithm).
//!
//! The `schedulingAlgorithm` config key is the source of truth. Every preset
//! carries it as its two RWKV flags (a mirror), so the scheduler, the Python
//! code and other clients that read the flags all see the same algorithm.

use std::collections::HashMap;

use anki_proto::deck_config::deck_configs_for_update::SchedulingAlgorithm as SchedulingAlgorithmProto;
use serde::Deserialize;
use serde::Serialize;
use serde_json::Value;

use super::DeckConfigInner;
use crate::config::ConfigKey;
use crate::prelude::*;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub enum SchedulingAlgorithm {
    Fsrs7,
    RwkvCurve,
    RwkvInstant,
}

impl SchedulingAlgorithm {
    /// The algorithm a preset's flags select. RWKV-Curve wins when both RWKV
    /// flags are on (spec deck-options.scheduler-choice).
    pub(crate) fn of_preset(inner: &DeckConfigInner) -> Self {
        if inner.rwkv_review_enabled {
            Self::RwkvCurve
        } else if inner.rwkv_review_instant_order_enabled {
            Self::RwkvInstant
        } else {
            Self::Fsrs7
        }
    }

    pub(crate) fn apply_to(self, inner: &mut DeckConfigInner) {
        inner.rwkv_review_enabled = self == Self::RwkvCurve;
        inner.rwkv_review_instant_order_enabled = self == Self::RwkvInstant;
    }

    /// The name stored against a review, so a later reader knows which
    /// algorithm scheduled it (spec sched.review-scheduler-record). The
    /// names are a stored format: never rename one.
    pub(crate) fn stored_name(self) -> &'static str {
        match self {
            Self::Fsrs7 => "fsrs7",
            Self::RwkvCurve => "rwkv_curve",
            Self::RwkvInstant => "rwkv_instant",
        }
    }

    fn is_applied_to(self, inner: &DeckConfigInner) -> bool {
        inner.rwkv_review_enabled == (self == Self::RwkvCurve)
            && inner.rwkv_review_instant_order_enabled == (self == Self::RwkvInstant)
    }
}

/// Where a change of the collection's algorithm came from (spec
/// sched.algorithm-history). The names are a stored format: never rename one.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) enum AlgorithmChangeSource {
    /// The user's choice in Clanki's deck options.
    User,
    /// The pass after a normal sync.
    Sync,
    /// The pass when the collection opens: the first-open migration, or a
    /// change another program made to the file.
    Open,
    /// The pass after an .apkg import.
    Import,
}

/// One change of the collection's algorithm, kept in the
/// `schedulingAlgorithmHistory` config key, which syncs.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct AlgorithmHistoryEntry {
    pub time: TimestampSecs,
    pub algorithm: SchedulingAlgorithm,
    pub source: AlgorithmChangeSource,
    /// What another device or program sent that caused the change, such as
    /// "fsrs off".
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub remote: Option<String>,
}

/// The history keeps the newest entries only.
const ALGORITHM_HISTORY_LIMIT: usize = 20;

/// The `remote` of a change caused by a collection whose FSRS switch is off.
const FSRS_OFF: &str = "fsrs off";

/// The history with the entries of `other` that it lacks, oldest first, cut
/// to the newest ALGORITHM_HISTORY_LIMIT.
pub(crate) fn merge_algorithm_histories(
    mut history: Vec<AlgorithmHistoryEntry>,
    other: Vec<AlgorithmHistoryEntry>,
) -> Vec<AlgorithmHistoryEntry> {
    for entry in other {
        if !history.contains(&entry) {
            history.push(entry);
        }
    }
    // stable: entries of one second keep their order
    history.sort_by_key(|entry| entry.time);
    let excess = history.len().saturating_sub(ALGORITHM_HISTORY_LIMIT);
    history.drain(..excess);
    history
}

impl From<SchedulingAlgorithm> for SchedulingAlgorithmProto {
    fn from(algorithm: SchedulingAlgorithm) -> Self {
        match algorithm {
            SchedulingAlgorithm::Fsrs7 => Self::Fsrs7,
            SchedulingAlgorithm::RwkvCurve => Self::RwkvCurve,
            SchedulingAlgorithm::RwkvInstant => Self::RwkvInstant,
        }
    }
}

impl From<SchedulingAlgorithmProto> for SchedulingAlgorithm {
    fn from(algorithm: SchedulingAlgorithmProto) -> Self {
        match algorithm {
            SchedulingAlgorithmProto::Fsrs7 => Self::Fsrs7,
            SchedulingAlgorithmProto::RwkvCurve => Self::RwkvCurve,
            SchedulingAlgorithmProto::RwkvInstant => Self::RwkvInstant,
        }
    }
}

impl Collection {
    /// The collection's algorithm; None until the collection has one (an
    /// unknown stored value counts as none).
    pub(crate) fn scheduling_algorithm(&self) -> Option<SchedulingAlgorithm> {
        self.get_config_optional(ConfigKey::SchedulingAlgorithm)
    }

    /// The algorithm deck options show: the collection's, or, before it has
    /// one, the Default preset's.
    pub(crate) fn effective_scheduling_algorithm(&self) -> Result<SchedulingAlgorithm> {
        if let Some(algorithm) = self.scheduling_algorithm() {
            return Ok(algorithm);
        }
        Ok(self
            .get_deck_config(DeckConfigId(1), true)?
            .map(|config| SchedulingAlgorithm::of_preset(&config.inner))
            .unwrap_or(SchedulingAlgorithm::RwkvCurve))
    }

    /// A preset about to be written takes the collection's algorithm, so no
    /// write path (deck options, add-ons, AnkiConnect, import) can give one
    /// preset another algorithm.
    pub(crate) fn apply_scheduling_algorithm(&self, inner: &mut DeckConfigInner) {
        if let Some(algorithm) = self.scheduling_algorithm() {
            algorithm.apply_to(inner);
        }
    }

    /// The changes of the collection's algorithm, oldest first (spec
    /// sched.algorithm-history). An unreadable history counts as empty.
    pub(crate) fn scheduling_algorithm_history(&self) -> Vec<AlgorithmHistoryEntry> {
        self.get_config_optional(ConfigKey::SchedulingAlgorithmHistory)
            .unwrap_or_default()
    }

    /// The algorithm of the newest entry of the history, when there is one.
    fn newest_algorithm_choice(&self) -> Option<SchedulingAlgorithm> {
        self.scheduling_algorithm_history()
            .last()
            .map(|entry| entry.algorithm)
    }

    /// True when the newest entry of the history names a different algorithm
    /// from the one the `schedulingAlgorithm` key holds: a config block from
    /// another device replaced the key with an older value (spec
    /// sync.global-algorithm-outlives-a-stale-config).
    fn newest_choice_differs_from_key(&self) -> bool {
        self.newest_algorithm_choice()
            .is_some_and(|newest| self.scheduling_algorithm() != Some(newest))
    }

    /// Makes `algorithm` the collection's algorithm and mirrors it into every
    /// preset; a new algorithm is added to the history. Returns the presets
    /// that changed, with the algorithm each ran before.
    fn set_scheduling_algorithm_inner(
        &mut self,
        algorithm: SchedulingAlgorithm,
        source: AlgorithmChangeSource,
        remote: Option<&str>,
    ) -> Result<Vec<(DeckConfig, SchedulingAlgorithm)>> {
        if self.scheduling_algorithm() != Some(algorithm) {
            self.set_config(ConfigKey::SchedulingAlgorithm, &algorithm)?;
            let entry = AlgorithmHistoryEntry {
                time: TimestampSecs::now(),
                algorithm,
                source,
                remote: remote.map(Into::into),
            };
            let mut history = self.scheduling_algorithm_history();
            history.push(entry);
            let excess = history.len().saturating_sub(ALGORITHM_HISTORY_LIMIT);
            history.drain(..excess);
            self.set_config(ConfigKey::SchedulingAlgorithmHistory, &history)?;
        }
        self.mirror_scheduling_algorithm(algorithm)
    }

    /// The user's choice in deck options. FSRS goes on (every algorithm needs
    /// the FSRS memory states). Under FSRS-7, and whenever FSRS was off,
    /// every card's memory state is computed again from its review log, so
    /// no RWKV-Curve stability stays behind; due dates do not change (for the
    /// "Reschedule all cards now" answer, see
    /// [`Self::change_scheduling_algorithm_then`]).
    #[cfg(test)]
    pub(crate) fn change_scheduling_algorithm(
        &mut self,
        algorithm: SchedulingAlgorithm,
    ) -> Result<()> {
        self.change_scheduling_algorithm_then(algorithm, false)
    }

    /// [`Self::change_scheduling_algorithm`]; with `reschedule_all_follows`
    /// the caller runs [`Self::reschedule_all_cards_with_fsrs7_inner`] later
    /// in the same transaction, which computes every memory state again, so
    /// the switch computes none (spec sched.algorithm-change-prompt).
    pub(crate) fn change_scheduling_algorithm_then(
        &mut self,
        algorithm: SchedulingAlgorithm,
        reschedule_all_follows: bool,
    ) -> Result<()> {
        self.change_scheduling_algorithm_from(
            algorithm,
            AlgorithmChangeSource::User,
            None,
            reschedule_all_follows,
        )
    }

    /// As change_scheduling_algorithm_then, for a change that `source` makes
    /// (spec sched.algorithm-history).
    fn change_scheduling_algorithm_from(
        &mut self,
        algorithm: SchedulingAlgorithm,
        source: AlgorithmChangeSource,
        remote: Option<&str>,
        reschedule_all_follows: bool,
    ) -> Result<()> {
        self.set_scheduling_algorithm_inner(algorithm, source, remote)?;
        let fsrs_was_off = !self.get_config_bool(BoolKey::Fsrs);
        if fsrs_was_off {
            self.set_config_bool_inner(BoolKey::Fsrs, true)?;
        }
        if fsrs_was_off || algorithm == SchedulingAlgorithm::Fsrs7 {
            if !reschedule_all_follows {
                let configs = self.storage.get_deck_config_map()?;
                let entries = self.memory_state_entries_for_presets(&configs, false)?;
                self.update_memory_state(entries)?;
            }
            // every memory state now comes from the FSRS-7 parameters, which
            // is all the one-time FSRS-7 migration would compute again
            // (spec sched.fsrs7-only)
            self.set_config_bool_inner(BoolKey::Fsrs7OnlyMigrated, true)?;
        }
        Ok(())
    }

    /// Gives every preset the algorithm's flags. Returns the presets that
    /// changed, as they are now, with the algorithm each ran before.
    fn mirror_scheduling_algorithm(
        &mut self,
        algorithm: SchedulingAlgorithm,
    ) -> Result<Vec<(DeckConfig, SchedulingAlgorithm)>> {
        let usn = self.usn()?;
        let mut changed = Vec::new();
        for original in self.storage.all_deck_config()? {
            if !algorithm.is_applied_to(&original.inner) {
                let before = SchedulingAlgorithm::of_preset(&original.inner);
                let mut config = original.clone();
                algorithm.apply_to(&mut config.inner);
                self.update_deck_config_inner(&mut config, original, Some(usn))?;
                changed.push((config, before));
            }
        }
        Ok(changed)
    }

    /// After the open-time migration or the post-sync mirror moved presets
    /// to FSRS-7: the cards of the presets that ran RWKV-Curve hold its S90
    /// as their stability, so their FSRS-7 memory states are computed again
    /// from their review logs, as a deck-options switch to FSRS-7 does. Due
    /// dates do not change (spec sched.global-algorithm-migration,
    /// sync.global-algorithm-mirror).
    fn recompute_memory_states_left_by_rwkv_curve(
        &mut self,
        algorithm: SchedulingAlgorithm,
        changed: &[(DeckConfig, SchedulingAlgorithm)],
    ) -> Result<()> {
        if algorithm != SchedulingAlgorithm::Fsrs7 {
            return Ok(());
        }
        let configs: HashMap<DeckConfigId, DeckConfig> = changed
            .iter()
            .filter(|(_, before)| *before == SchedulingAlgorithm::RwkvCurve)
            .map(|(config, _)| (config.id, config.clone()))
            .collect();
        if configs.is_empty() {
            return Ok(());
        }
        let entries = self.memory_state_entries_for_presets(&configs, false)?;
        self.update_memory_state(entries)?;
        Ok(())
    }

    /// Run when the collection opens, after a normal sync and after an .apkg
    /// import: a collection without an algorithm gets the one that schedules
    /// the most cards, and the presets are brought in line with it (another
    /// client may have changed one). A collection without cards and without
    /// an algorithm is left untouched. True if anything changed.
    ///
    /// A collection whose FSRS switch is off would be scheduled by SM-2,
    /// which Clanki does not use (spec sched.no-sm2): FSRS goes on, as a
    /// deck-options choice would turn it on. When the user's last choice of
    /// algorithm in Clanki is newer than the switch going off, the collection
    /// keeps that choice. Otherwise it runs RWKV-Curve, the default, where it
    /// would have run FSRS-7; an RWKV algorithm it already has stays.
    pub(crate) fn enforce_scheduling_algorithm_inner(
        &mut self,
        source: AlgorithmChangeSource,
    ) -> Result<bool> {
        let fsrs_turned_off_after = self.state.fsrs_turned_off_by_sync_after.take();
        if !self.get_config_bool(BoolKey::Fsrs) {
            let algorithm = match self.scheduling_algorithm() {
                Some(algorithm) => algorithm,
                None => match self.most_used_scheduling_algorithm()? {
                    Some(algorithm) => algorithm,
                    None => return Ok(false),
                },
            };
            let algorithm = match self.user_choice_newer_than_fsrs_off(fsrs_turned_off_after)? {
                Some(choice) => choice,
                None => match algorithm {
                    SchedulingAlgorithm::Fsrs7 => SchedulingAlgorithm::RwkvCurve,
                    rwkv => rwkv,
                },
            };
            self.change_scheduling_algorithm_from(algorithm, source, Some(FSRS_OFF), false)?;
            return Ok(true);
        }
        if let Some(algorithm) = self.scheduling_algorithm() {
            // The newest entry of the history is the collection's algorithm;
            // a config block from a device that synced an older copy of the
            // key must not undo a choice made after that device's last sync
            // (spec sync.global-algorithm-outlives-a-stale-config). The entry
            // for the value is already there, so no entry is added. The
            // restored algorithm is the one the presets are mirrored to and
            // the one that decides whether RWKV-Curve memory states are
            // computed again: the replaced one would mirror presets back to
            // the algorithm the collection has just left, and would skip the
            // move to the one it has just taken.
            let mut algorithm = algorithm;
            let restored = match self.newest_algorithm_choice() {
                Some(newest) if self.scheduling_algorithm() != Some(newest) => {
                    self.set_config(ConfigKey::SchedulingAlgorithm, &newest)?;
                    algorithm = newest;
                    true
                }
                _ => false,
            };
            let changed = self.mirror_scheduling_algorithm(algorithm)?;
            self.recompute_memory_states_left_by_rwkv_curve(algorithm, &changed)?;
            return Ok(restored || !changed.is_empty());
        }
        let Some(algorithm) = self.most_used_scheduling_algorithm()? else {
            return Ok(false);
        };
        let changed = self.set_scheduling_algorithm_inner(algorithm, source, None)?;
        self.recompute_memory_states_left_by_rwkv_curve(algorithm, &changed)?;
        Ok(true)
    }

    /// A normal sync is about to replace this collection's config with the
    /// server's (the sync sends config as a whole, newest side first). The
    /// history keeps the entries of both sides (spec
    /// sched.algorithm-history), and an FSRS switch that the server's config
    /// turns off is noted for the pass after the sync (spec sched.no-sm2):
    /// another device turned it off after the last sync.
    pub(crate) fn prepare_for_remote_config(
        &mut self,
        config: &mut HashMap<String, Value>,
    ) -> Result<()> {
        let history_key: &str = ConfigKey::SchedulingAlgorithmHistory.into();
        let remote: Vec<AlgorithmHistoryEntry> = config
            .get(history_key)
            .and_then(|value| serde_json::from_value(value.clone()).ok())
            .unwrap_or_default();
        let merged = merge_algorithm_histories(remote.clone(), self.scheduling_algorithm_history());
        if merged != remote {
            config.insert(history_key.into(), serde_json::to_value(merged)?);
        }
        let fsrs_key: &str = BoolKey::Fsrs.into();
        let remote_fsrs = config
            .get(fsrs_key)
            .and_then(Value::as_bool)
            .unwrap_or(false);
        if self.get_config_bool(BoolKey::Fsrs) && !remote_fsrs {
            self.state.fsrs_turned_off_by_sync_after = Some(
                self.storage
                    .get_collection_timestamps()?
                    .last_sync
                    .as_secs(),
            );
        }
        Ok(())
    }

    /// The algorithm of the user's last choice in Clanki (from the history),
    /// when that choice is newer than the time the FSRS switch went off.
    /// After a sync that brought the switch off, that time is not known: a
    /// sync carries config values without their times. The other device
    /// turned the switch off after the sync before this one, so that sync's
    /// time, `turned_off_after`, stands in for it. Otherwise it is the time
    /// stored with the switch, which the program that turned it off wrote.
    /// Equal times count as newer for the switch.
    fn user_choice_newer_than_fsrs_off(
        &self,
        turned_off_after: Option<TimestampSecs>,
    ) -> Result<Option<SchedulingAlgorithm>> {
        let history = self.scheduling_algorithm_history();
        let Some(choice) = history
            .iter()
            .rev()
            .find(|entry| entry.source == AlgorithmChangeSource::User)
        else {
            return Ok(None);
        };
        let turned_off = match turned_off_after {
            Some(time) => time,
            None => self
                .storage
                .get_config_entry(BoolKey::Fsrs.into())?
                .map(|entry| entry.mtime)
                .unwrap_or_default(),
        };
        Ok((choice.time > turned_off).then_some(choice.algorithm))
    }

    /// FSRS-7 memory states and due dates for every card, when the
    /// collection switches to FSRS-7 and the user chooses to reschedule
    /// (spec sched.algorithm-change-prompt). Writes no review-log rows.
    pub fn reschedule_all_cards_with_fsrs7(&mut self) -> Result<OpOutput<()>> {
        self.transact(Op::UpdateDeckConfig, |col| {
            col.reschedule_all_cards_with_fsrs7_inner()
        })
    }

    /// [`Self::reschedule_all_cards_with_fsrs7`] inside the caller's
    /// transaction.
    pub(crate) fn reschedule_all_cards_with_fsrs7_inner(&mut self) -> Result<()> {
        require!(
            self.effective_scheduling_algorithm()? == SchedulingAlgorithm::Fsrs7,
            "the collection does not run FSRS-7"
        );
        let configs = self.storage.get_deck_config_map()?;
        let entries = self.memory_state_entries_for_presets(&configs, true)?;
        self.update_memory_state(entries)
    }

    /// At open and after a sync. A transaction marks the collection modified,
    /// so it starts only when there is something to write: a new, empty
    /// collection must not need a full sync (upstream issue #5109). True if
    /// anything changed.
    pub(crate) fn enforce_scheduling_algorithm(
        &mut self,
        source: AlgorithmChangeSource,
    ) -> Result<bool> {
        let work_to_do = match self.scheduling_algorithm() {
            // SM-2 would schedule it (spec sched.no-sm2)
            Some(_) if !self.get_config_bool(BoolKey::Fsrs) => true,
            Some(algorithm) => {
                self.newest_choice_differs_from_key()
                    || self
                        .storage
                        .all_deck_config()?
                        .iter()
                        .any(|config| !algorithm.is_applied_to(&config.inner))
            }
            None => self
                .storage
                .db
                .query_row("SELECT EXISTS(SELECT 1 FROM cards)", [], |row| row.get(0))?,
        };
        if !work_to_do {
            self.state.fsrs_turned_off_by_sync_after = None;
            return Ok(false);
        }
        self.transact_no_undo(|col| col.enforce_scheduling_algorithm_inner(source))
    }

    /// The algorithm of the presets that schedule the most review and
    /// relearning cards, counted by each card's home deck; with no such
    /// cards, of the most cards. Ties go to RWKV-Curve, then FSRS-7. None
    /// for a collection without cards (spec sched.global-algorithm-migration).
    fn most_used_scheduling_algorithm(&self) -> Result<Option<SchedulingAlgorithm>> {
        let presets = self.storage.get_deck_config_map()?;
        let default_preset = presets
            .get(&DeckConfigId(1))
            .map(|config| SchedulingAlgorithm::of_preset(&config.inner))
            .unwrap_or(SchedulingAlgorithm::RwkvCurve);
        let mut deck_algorithms = HashMap::new();
        for deck in self.storage.get_all_decks()? {
            if let Ok(normal) = deck.normal() {
                let algorithm = presets
                    .get(&DeckConfigId(normal.config_id))
                    .map(|config| SchedulingAlgorithm::of_preset(&config.inner))
                    .unwrap_or(default_preset);
                deck_algorithms.insert(deck.id, algorithm);
            }
        }
        let mut reviewed: HashMap<SchedulingAlgorithm, u64> = HashMap::new();
        let mut all: HashMap<SchedulingAlgorithm, u64> = HashMap::new();
        let mut stmt = self.storage.db.prepare(
            "SELECT CASE WHEN odid = 0 THEN did ELSE odid END, type IN (2, 3), count(*)
             FROM cards GROUP BY 1, 2",
        )?;
        let mut rows = stmt.query([])?;
        while let Some(row) = rows.next()? {
            let deck_id = DeckId(row.get(0)?);
            let is_review: bool = row.get(1)?;
            let count: u64 = row.get::<_, i64>(2)? as u64;
            let algorithm = deck_algorithms
                .get(&deck_id)
                .copied()
                .unwrap_or(default_preset);
            *all.entry(algorithm).or_default() += count;
            if is_review {
                *reviewed.entry(algorithm).or_default() += count;
            }
        }
        let counts = if reviewed.is_empty() { all } else { reviewed };
        Ok([
            SchedulingAlgorithm::RwkvCurve,
            SchedulingAlgorithm::Fsrs7,
            SchedulingAlgorithm::RwkvInstant,
        ]
        .into_iter()
        .filter_map(|algorithm| counts.get(&algorithm).map(|&count| (algorithm, count)))
        // max_by_key returns the last of equal maxima: reversed, ties go to
        // the earlier algorithm in the list above
        .rev()
        .max_by_key(|&(_, count)| count)
        .map(|(algorithm, _)| algorithm))
    }
}

#[cfg(test)]
mod test {
    use anki_proto::deck_config::deck_configs_for_update::current_deck::Limits;
    use anki_proto::deck_config::UpdateDeckConfigsMode;

    use super::AlgorithmChangeSource::Open;
    use super::SchedulingAlgorithm::*;
    use super::*;
    use crate::card::FsrsMemoryState;
    use crate::deckconfig::UpdateDeckConfigsRequest;
    use crate::tests::DeckAdder;
    use crate::tests::NoteAdder;

    fn add_deck(col: &mut Collection, name: &str, algorithm: SchedulingAlgorithm) -> DeckId {
        DeckAdder::new(name)
            .with_config(|config| algorithm.apply_to(&mut config.inner))
            .add(col)
            .id
    }

    fn add_cards(col: &mut Collection, deck: DeckId, count: usize, review: bool) {
        for _ in 0..count {
            let note = NoteAdder::basic(col).deck(deck).add(col);
            if review {
                col.storage
                    .db
                    .execute(
                        "update cards set type = 2, queue = 2 where nid = ?",
                        [note.id],
                    )
                    .unwrap();
            }
        }
    }

    fn preset_algorithms(col: &Collection) -> Vec<SchedulingAlgorithm> {
        col.storage
            .all_deck_config()
            .unwrap()
            .iter()
            .map(|config| SchedulingAlgorithm::of_preset(&config.inner))
            .collect()
    }

    // Pins spec/scheduling.md#sched.no-sm2
    #[test]
    fn an_sm2_collection_opens_on_rwkv_curve_with_fsrs_on() -> Result<()> {
        let mut col = Collection::new();
        col.set_config_bool(BoolKey::Fsrs, false, false)?;
        NoteAdder::basic(&mut col).add(&mut col);
        // SM-2 schedules this answer: FSRS-7 presets, FSRS off
        col.answer_good();
        assert_eq!(col.effective_scheduling_algorithm()?, Fsrs7);
        let before = col.get_first_card();
        assert!(before.memory_state.is_none());

        assert!(col.enforce_scheduling_algorithm(Open)?);

        assert!(col.get_config_bool(BoolKey::Fsrs));
        assert_eq!(col.scheduling_algorithm(), Some(RwkvCurve));
        assert!(preset_algorithms(&col).iter().all(|a| *a == RwkvCurve));
        // a memory state from the review log, and the due date unmoved
        let after = col.get_first_card();
        assert!(after.memory_state.is_some());
        assert_eq!(after.due, before.due);
        // one replay: the FSRS-7 migration of the same open computes nothing
        // again
        assert!(col.get_config_bool(BoolKey::Fsrs7OnlyMigrated));
        // the next open has nothing to do
        assert!(!col.enforce_scheduling_algorithm(Open)?);
        Ok(())
    }

    // Pins spec/scheduling.md#sched.no-sm2
    #[test]
    fn an_sm2_collection_keeps_its_rwkv_algorithm() -> Result<()> {
        let mut col = Collection::new();
        add_cards(&mut col, DeckId(1), 2, true);
        col.set_config(ConfigKey::SchedulingAlgorithm, &RwkvInstant)?;
        col.set_config_bool(BoolKey::Fsrs, false, false)?;

        assert!(col.enforce_scheduling_algorithm(Open)?);

        assert!(col.get_config_bool(BoolKey::Fsrs));
        assert_eq!(col.scheduling_algorithm(), Some(RwkvInstant));
        Ok(())
    }

    // Pins spec/scheduling.md#sched.no-sm2: a collection that runs FSRS
    // keeps FSRS-7, and one without cards is left alone
    #[test]
    fn only_sm2_collections_with_cards_change() -> Result<()> {
        let mut col = Collection::new();
        add_cards(&mut col, DeckId(1), 2, true);
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        col.enforce_scheduling_algorithm(Open)?;
        assert_eq!(col.scheduling_algorithm(), Some(Fsrs7));

        let mut empty = Collection::new();
        empty.set_config_bool(BoolKey::Fsrs, false, false)?;
        assert!(!empty.enforce_scheduling_algorithm(Open)?);
        assert!(!empty.get_config_bool(BoolKey::Fsrs));
        assert_eq!(empty.scheduling_algorithm(), None);
        Ok(())
    }

    // Pins spec/scheduling.md#sched.global-algorithm-migration
    #[test]
    fn a_collection_without_an_algorithm_gets_the_one_with_most_review_cards() -> Result<()> {
        let mut col = Collection::new();
        let curve = add_deck(&mut col, "curve", RwkvCurve);
        let instant = add_deck(&mut col, "instant", RwkvInstant);
        // more cards under FSRS-7, but new ones
        add_cards(&mut col, DeckId(1), 5, false);
        add_cards(&mut col, curve, 1, true);
        add_cards(&mut col, instant, 2, true);
        assert_eq!(col.scheduling_algorithm(), None);

        col.enforce_scheduling_algorithm(Open)?;

        assert_eq!(col.scheduling_algorithm(), Some(RwkvInstant));
        assert_eq!(preset_algorithms(&col), vec![RwkvInstant; 3]);
        Ok(())
    }

    // Pins spec/scheduling.md#sched.global-algorithm-migration
    #[test]
    fn migration_counts_filtered_cards_by_home_deck_and_breaks_ties() -> Result<()> {
        let mut col = Collection::new();
        let curve = add_deck(&mut col, "curve", RwkvCurve);
        let filtered = DeckAdder::new("filtered").filtered(true).add(&mut col).id;
        add_cards(&mut col, DeckId(1), 2, true);
        add_cards(&mut col, curve, 1, true);
        // a card of the RWKV-Curve deck, now in a filtered deck
        let note = NoteAdder::basic(&mut col).deck(curve).add(&mut col);
        col.storage.db.execute(
            "update cards set type = 2, queue = 2, odid = did, did = ? where nid = ?",
            [filtered.0, note.id.0],
        )?;
        // 2 against 2: the tie goes to RWKV-Curve
        assert_eq!(col.most_used_scheduling_algorithm()?, Some(RwkvCurve));

        // without review cards, all cards count
        col.storage
            .db
            .execute("update cards set type = 0, queue = 0", [])?;
        add_cards(&mut col, DeckId(1), 1, false);
        assert_eq!(col.most_used_scheduling_algorithm()?, Some(Fsrs7));
        Ok(())
    }

    // Pins spec/scheduling.md#sched.global-algorithm-migration
    #[test]
    fn a_collection_without_cards_gets_no_algorithm() -> Result<()> {
        let mut col = Collection::new();
        let before = col.storage.get_collection_timestamps()?.collection_change;
        col.enforce_scheduling_algorithm(Open)?;
        assert_eq!(col.scheduling_algorithm(), None);
        assert_eq!(
            col.storage.get_collection_timestamps()?.collection_change,
            before
        );
        Ok(())
    }

    // Pins spec/scheduling.md#sched.one-global-algorithm
    #[test]
    fn every_preset_write_takes_the_collection_algorithm() -> Result<()> {
        let mut col = Collection::new();
        col.change_scheduling_algorithm(RwkvCurve)?;
        assert_eq!(preset_algorithms(&col), vec![RwkvCurve]);
        assert!(col.get_config_bool(BoolKey::Fsrs));

        // a new preset
        add_deck(&mut col, "fsrs", Fsrs7);
        // an updated preset
        col.update_default_deck_config(|inner| RwkvInstant.apply_to(inner));
        // the legacy path (old import code, add-ons)
        let mut config = col.get_deck_config(DeckConfigId(1), false)?.unwrap();
        Fsrs7.apply_to(&mut config.inner);
        col.add_or_update_deck_config_legacy(&mut config)?;
        assert_eq!(preset_algorithms(&col), vec![RwkvCurve; 2]);

        // Add preset and Restore defaults in deck options
        let defaults = col
            .get_deck_configs_for_update(DeckId(1))?
            .defaults
            .unwrap()
            .config
            .unwrap();
        assert!(defaults.rwkv_review_enabled && !defaults.rwkv_review_instant_order_enabled);

        // another client changed a preset: the next open (or sync) reverts it
        let mut config = col.get_deck_config(DeckConfigId(1), false)?.unwrap();
        RwkvInstant.apply_to(&mut config.inner);
        col.storage.update_deck_conf(&config)?;
        assert!(col.enforce_scheduling_algorithm_inner(Open)?);
        assert_eq!(preset_algorithms(&col), vec![RwkvCurve; 2]);
        Ok(())
    }

    // Pins spec/deck-options.md#deck-options.scheduler-choice
    #[test]
    fn deck_options_save_cannot_change_the_algorithm() -> Result<()> {
        let mut col = Collection::new();
        col.change_scheduling_algorithm(RwkvCurve)?;
        let mut config = col.get_deck_config(DeckConfigId(1), false)?.unwrap();
        Fsrs7.apply_to(&mut config.inner);
        col.update_deck_configs(UpdateDeckConfigsRequest {
            target_deck_id: DeckId(1),
            configs: vec![config],
            removed_config_ids: vec![],
            mode: UpdateDeckConfigsMode::Normal,
            limits: Limits::default(),
            new_cards_ignore_review_limit: false,
            fsrs: false,
            load_balancer_enabled: false,
            fsrs_short_term_with_steps_enabled: false,
            review_fuzz_config: col.stored_review_fuzz_config(),
        })?;
        assert_eq!(preset_algorithms(&col), vec![RwkvCurve]);
        assert!(col.get_config_bool(BoolKey::Fsrs));
        Ok(())
    }

    // Pins spec/scheduling.md#sched.one-global-algorithm
    #[test]
    fn deck_options_show_and_change_the_algorithm() -> Result<()> {
        let mut col = Collection::new();
        let shown = |col: &mut Collection| {
            col.get_deck_configs_for_update(DeckId(1))
                .unwrap()
                .scheduling_algorithm()
        };
        let save = |col: &mut Collection, algorithm: Option<SchedulingAlgorithmProto>| {
            let config = col
                .get_deck_config(DeckConfigId(1), false)
                .unwrap()
                .unwrap();
            let _changes = crate::services::DeckConfigService::update_deck_configs(
                col,
                anki_proto::deck_config::UpdateDeckConfigsRequest {
                    target_deck_id: 1,
                    configs: vec![config.into()],
                    scheduling_algorithm: algorithm.map(|algorithm| algorithm as i32),
                    ..Default::default()
                },
            )
            .unwrap();
        };
        // before the collection has one: the Default preset's
        assert_eq!(shown(&mut col), SchedulingAlgorithmProto::Fsrs7);

        // an unchanged value writes nothing
        save(&mut col, Some(SchedulingAlgorithmProto::Fsrs7));
        assert_eq!(col.scheduling_algorithm(), None);

        add_deck(&mut col, "second", Fsrs7);
        save(&mut col, Some(SchedulingAlgorithmProto::RwkvInstant));
        assert_eq!(col.scheduling_algorithm(), Some(RwkvInstant));
        assert_eq!(preset_algorithms(&col), vec![RwkvInstant; 2]);
        assert!(col.get_config_bool(BoolKey::Fsrs));
        assert_eq!(shown(&mut col), SchedulingAlgorithmProto::RwkvInstant);

        // a save without the field keeps the algorithm
        save(&mut col, None);
        assert_eq!(col.scheduling_algorithm(), Some(RwkvInstant));
        Ok(())
    }

    // Pins spec/scheduling.md#sched.algorithm-change-prompt
    #[test]
    fn a_switch_to_fsrs7_recomputes_memory_states_and_the_reschedule_writes_no_review_log(
    ) -> Result<()> {
        let mut col = Collection::new();
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        NoteAdder::basic(&mut col).add(&mut col);
        col.answer_good();
        let revlog_rows = col.storage.get_all_revlog_entries(TimestampSecs(0))?.len();
        col.change_scheduling_algorithm(RwkvCurve)?;
        // the reschedule belongs to FSRS-7 only
        assert!(col.reschedule_all_cards_with_fsrs7().is_err());
        let computed = col.get_first_card().memory_state.unwrap();

        // a stability RWKV-Curve wrote
        let mut card = col.get_first_card();
        card.memory_state.as_mut().unwrap().stability = 123.0;
        col.storage.update_card(&card)?;
        col.change_scheduling_algorithm(Fsrs7)?;
        let recomputed = col.get_first_card().memory_state.unwrap();
        assert_eq!(recomputed.stability, computed.stability);

        col.reschedule_all_cards_with_fsrs7()?;
        assert_eq!(
            col.storage.get_all_revlog_entries(TimestampSecs(0))?.len(),
            revlog_rows
        );
        Ok(())
    }

    // Pins spec/scheduling.md#sched.algorithm-change-prompt: a deck-options
    // save that switches to FSRS-7 with "Reschedule all cards now" is one
    // operation and one undo step, and leaves the collection exactly as the
    // switch followed by the separate reschedule did (cards, presets, config
    // and review log; only modification times may differ).
    #[test]
    fn a_switch_to_fsrs7_with_reschedule_is_one_undo_step_with_the_same_result() -> Result<()> {
        let (mut col, dir) = crate::tests::open_fs_test_collection("switch");
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        col.set_config_bool(BoolKey::FsrsReschedule, true, false)?;
        col.transact_no_undo(|col| col.change_scheduling_algorithm(RwkvCurve))?;
        let mut cards = vec![];
        for (name, days) in [("a", 17), ("b", 29), ("c", 41)] {
            let (card_id, _) = add_answered_card(&mut col, name, RwkvCurve);
            // RWKV-Curve's own interval, not FSRS-7's
            let mut card = col.storage.get_card(card_id)?.unwrap();
            card.interval = days;
            card.due += days as i32;
            col.storage.update_card(&card)?;
            cards.push(card_id);
        }
        // more review cards without history, and a new card
        let deck = col.get_first_card().deck_id;
        add_cards(&mut col, deck, 3, true);
        add_cards(&mut col, deck, 1, false);
        col.close(None)?;
        let path = dir.path().join("switch.anki2");
        let copy = dir.path().join("switch-copy.anki2");
        std::fs::copy(&path, &copy)?;
        let mut two_steps = crate::collection::CollectionBuilder::new(&path).build()?;
        let mut one_step = crate::collection::CollectionBuilder::new(&copy).build()?;

        // the save switches to FSRS-7 and changes a preset's desired
        // retention, which reschedules that preset's cards by itself too
        let save = |col: &mut Collection, reschedule_all_cards: bool| {
            let card = col.storage.get_card(cards[0]).unwrap().unwrap();
            let config_id = col
                .get_deck(card.deck_id)
                .unwrap()
                .unwrap()
                .config_id()
                .unwrap();
            let mut config = col.get_deck_config(config_id, false).unwrap().unwrap();
            config.inner.desired_retention = 0.85;
            let _changes = crate::services::DeckConfigService::update_deck_configs(
                col,
                anki_proto::deck_config::UpdateDeckConfigsRequest {
                    target_deck_id: card.deck_id.0,
                    configs: vec![config.into()],
                    scheduling_algorithm: Some(SchedulingAlgorithmProto::Fsrs7 as i32),
                    reschedule_all_cards,
                    fsrs: true,
                    ..Default::default()
                },
            )
            .unwrap();
        };
        let before = one_step.storage.get_card(cards[0])?.unwrap();
        let two_steps_before: Vec<Card> = cards
            .iter()
            .map(|&id| two_steps.storage.get_card(id).unwrap().unwrap())
            .collect();
        save(&mut two_steps, false);
        two_steps.reschedule_all_cards_with_fsrs7()?;
        save(&mut one_step, true);

        let rows = |col: &Collection, sql: &str| -> Vec<String> {
            let mut stmt = col.storage.db.prepare(sql).unwrap();
            let columns = stmt.column_count();
            stmt.query_map([], |row| {
                Ok((0..columns)
                    .map(|i| format!("{:?}", row.get_ref(i).unwrap()))
                    .collect::<Vec<_>>()
                    .join("|"))
            })
            .unwrap()
            .collect::<std::result::Result<_, _>>()
            .unwrap()
        };
        let tables = [
            "SELECT id, nid, did, ord, usn, type, queue, due, ivl, factor, reps, lapses, \
             left, odue, odid, flags, data FROM cards ORDER BY id",
            "SELECT id, name, usn, config FROM deck_config ORDER BY id",
            // the history holds the wall clock: compared below without it
            "SELECT KEY, usn, val FROM config WHERE KEY != 'schedulingAlgorithmHistory'              ORDER BY KEY",
            "SELECT * FROM revlog ORDER BY id",
        ];
        for sql in tables {
            assert_eq!(rows(&one_step, sql), rows(&two_steps, sql), "{sql}");
        }
        let history_without_times = |col: &Collection| {
            col.scheduling_algorithm_history()
                .into_iter()
                .map(|entry| (entry.algorithm, entry.source, entry.remote))
                .collect::<Vec<_>>()
        };
        assert_eq!(
            history_without_times(&one_step),
            history_without_times(&two_steps)
        );
        // the save really rescheduled the cards, also those of the presets
        // whose desired retention did not change
        for &card_id in &cards {
            let rescheduled = one_step.storage.get_card(card_id)?.unwrap();
            let original = two_steps_before
                .iter()
                .find(|card| card.id == card_id)
                .unwrap();
            assert_ne!(rescheduled.due, original.due);
        }

        // one undo step undoes the whole save
        assert_eq!(one_step.undo_status().undo, Some(Op::UpdateDeckConfig));
        one_step.undo()?;
        assert_eq!(one_step.scheduling_algorithm(), Some(RwkvCurve));
        let undone = one_step.storage.get_card(cards[0])?.unwrap();
        assert_eq!(
            (undone.due, undone.memory_state),
            (before.due, before.memory_state)
        );
        assert_eq!(one_step.undo_status().undo, None);
        Ok(())
    }

    /// A card answered under FSRS-7 whose stability another client's
    /// RWKV-Curve then replaced with the curve's S90 (123 days), in a deck of
    /// its own that runs `algorithm`; the card's id and its FSRS-7 memory
    /// state.
    fn add_answered_card(
        col: &mut Collection,
        name: &str,
        algorithm: SchedulingAlgorithm,
    ) -> (CardId, FsrsMemoryState) {
        let deck = add_deck(col, name, Fsrs7);
        let note = NoteAdder::basic(col).deck(deck).add(col);
        let mut card = col.storage.all_cards_of_note(note.id).unwrap().remove(0);
        col.set_current_deck(deck).unwrap();
        col.answer_good();
        card = col.storage.get_card(card.id).unwrap().unwrap();
        let fsrs7 = card.memory_state.unwrap();
        card.memory_state.as_mut().unwrap().stability = 123.0;
        col.storage.update_card(&card).unwrap();
        let config_id = col.get_deck(deck).unwrap().unwrap().config_id().unwrap();
        let mut config = col.storage.get_deck_config(config_id).unwrap().unwrap();
        algorithm.apply_to(&mut config.inner);
        col.storage.update_deck_conf(&config).unwrap();
        (card.id, fsrs7)
    }

    fn stability(col: &Collection, card_id: CardId) -> f32 {
        col.storage
            .get_card(card_id)
            .unwrap()
            .unwrap()
            .memory_state
            .unwrap()
            .stability
    }

    // Pins spec/scheduling.md#sched.global-algorithm-migration and
    // spec/sync.md#sync.global-algorithm-mirror: presets that ran
    // RWKV-Curve and now run FSRS-7 get their cards' FSRS-7 memory states
    // again; other cards keep theirs.
    #[test]
    fn a_move_to_fsrs7_recomputes_the_cards_of_rwkv_curve_presets() -> Result<()> {
        // the mirror: the key says FSRS-7, another client flipped one preset
        let mut col = Collection::new();
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        let (curve_card, fsrs7) = add_answered_card(&mut col, "curve", RwkvCurve);
        let (fsrs7_card, _) = add_answered_card(&mut col, "fsrs7", Fsrs7);
        col.set_config(ConfigKey::SchedulingAlgorithm, &Fsrs7)?;
        assert!(col.enforce_scheduling_algorithm(Open)?);
        assert!(preset_algorithms(&col).iter().all(|a| *a == Fsrs7));
        assert!((stability(&col, curve_card) - fsrs7.stability).abs() < 1e-3);
        assert_eq!(stability(&col, fsrs7_card), 123.0);

        // the migration of a collection without the key: FSRS-7 has more
        // review cards
        let mut col = Collection::new();
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        let (curve_card, fsrs7) = add_answered_card(&mut col, "curve", RwkvCurve);
        let (first, _) = add_answered_card(&mut col, "fsrs7 one", Fsrs7);
        let (second, _) = add_answered_card(&mut col, "fsrs7 two", Fsrs7);
        col.storage
            .db
            .execute("update cards set type = 2, queue = 2", [])?;
        assert_eq!(col.scheduling_algorithm(), None);
        assert!(col.enforce_scheduling_algorithm(Open)?);
        assert_eq!(col.scheduling_algorithm(), Some(Fsrs7));
        assert!((stability(&col, curve_card) - fsrs7.stability).abs() < 1e-3);
        assert_eq!(stability(&col, first), 123.0);
        assert_eq!(stability(&col, second), 123.0);

        // a move to RWKV-Curve recomputes nothing
        let mut col = Collection::new();
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        let (card, _) = add_answered_card(&mut col, "fsrs7", Fsrs7);
        col.set_config(ConfigKey::SchedulingAlgorithm, &RwkvCurve)?;
        assert!(col.enforce_scheduling_algorithm(Open)?);
        assert_eq!(stability(&col, card), 123.0);
        Ok(())
    }

    // Pins spec/sync.md#sync.global-algorithm-outlives-a-stale-config and
    // spec/sync.md#sync.global-algorithm-mirror: the restored algorithm, not
    // the one the stale key carried, decides which presets are mirrored and
    // whose memory states are computed again.
    #[test]
    fn a_restored_algorithm_decides_the_mirror_and_the_memory_states() -> Result<()> {
        // the key says FSRS-7, the newest choice is RWKV-Curve: the presets
        // stay and keep the S90 they hold
        let mut col = Collection::new();
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        col.change_scheduling_algorithm(RwkvCurve)?;
        let (curve_card, _) = add_answered_card(&mut col, "curve", RwkvCurve);
        assert_eq!(stability(&col, curve_card), 123.0);
        col.set_config(ConfigKey::SchedulingAlgorithm, &Fsrs7)?;
        assert!(col.enforce_scheduling_algorithm(AlgorithmChangeSource::Sync)?);
        assert_eq!(col.scheduling_algorithm(), Some(RwkvCurve));
        assert!(preset_algorithms(&col).iter().all(|a| *a == RwkvCurve));
        assert_eq!(stability(&col, curve_card), 123.0);

        // the key says RWKV-Curve, the newest choice is FSRS-7: the presets
        // move, and their cards get FSRS-7's memory states
        let mut col = Collection::new();
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        let (curve_card, fsrs7) = add_answered_card(&mut col, "curve", RwkvCurve);
        col.set_config(ConfigKey::SchedulingAlgorithm, &RwkvCurve)?;
        col.set_config(
            ConfigKey::SchedulingAlgorithmHistory,
            &vec![AlgorithmHistoryEntry {
                time: TimestampSecs::now(),
                algorithm: Fsrs7,
                source: AlgorithmChangeSource::Sync,
                remote: None,
            }],
        )?;
        assert!(col.enforce_scheduling_algorithm(AlgorithmChangeSource::Sync)?);
        assert_eq!(col.scheduling_algorithm(), Some(Fsrs7));
        assert!(preset_algorithms(&col).iter().all(|a| *a == Fsrs7));
        assert!((stability(&col, curve_card) - fsrs7.stability).abs() < 1e-3);
        Ok(())
    }

    /// The history's entries as (algorithm, source, remote).
    fn history(
        col: &Collection,
    ) -> Vec<(SchedulingAlgorithm, AlgorithmChangeSource, Option<String>)> {
        col.scheduling_algorithm_history()
            .into_iter()
            .map(|entry| (entry.algorithm, entry.source, entry.remote))
            .collect()
    }

    /// Moves the time of every history entry `secs` seconds back.
    fn age_history(col: &mut Collection, secs: i64) {
        let mut history = col.scheduling_algorithm_history();
        for entry in &mut history {
            entry.time = TimestampSecs(entry.time.0 - secs);
        }
        col.set_config(ConfigKey::SchedulingAlgorithmHistory, &history)
            .unwrap();
    }

    /// Turns the FSRS switch off as another program would, `secs_ago`
    /// seconds ago.
    fn turn_fsrs_off(col: &Collection, secs_ago: i64) {
        col.storage
            .set_config_entry(&crate::config::ConfigEntry {
                key: "fsrs".into(),
                value: b"false".to_vec(),
                usn: Usn(-1),
                mtime: TimestampSecs(TimestampSecs::now().0 - secs_ago),
            })
            .unwrap();
    }

    // Pins spec/scheduling.md#sched.algorithm-history
    #[test]
    fn the_history_records_every_change_of_the_algorithm() -> Result<()> {
        let mut col = Collection::new();
        col.set_config_bool(BoolKey::Fsrs, true, false)?;
        add_cards(&mut col, DeckId(1), 1, true);
        // the first-open migration
        col.enforce_scheduling_algorithm(Open)?;
        assert_eq!(history(&col), vec![(Fsrs7, Open, None)]);
        // the user's choice; the same choice again adds nothing
        col.change_scheduling_algorithm(RwkvInstant)?;
        col.change_scheduling_algorithm(RwkvInstant)?;
        age_history(&mut col, 10);
        col.change_scheduling_algorithm(Fsrs7)?;
        // a collection whose FSRS switch another program turned off
        age_history(&mut col, 10);
        turn_fsrs_off(&col, 0);
        col.enforce_scheduling_algorithm(AlgorithmChangeSource::Import)?;
        assert_eq!(
            history(&col),
            vec![
                (Fsrs7, Open, None),
                (RwkvInstant, AlgorithmChangeSource::User, None),
                (Fsrs7, AlgorithmChangeSource::User, None),
                (
                    RwkvCurve,
                    AlgorithmChangeSource::Import,
                    Some(FSRS_OFF.into())
                ),
            ]
        );

        // the newest entries stay
        for i in 0..ALGORITHM_HISTORY_LIMIT {
            let algorithm = [RwkvInstant, Fsrs7][i % 2];
            col.change_scheduling_algorithm(algorithm)?;
        }
        let history = history(&col);
        assert_eq!(history.len(), ALGORITHM_HISTORY_LIMIT);
        assert_eq!(history.last().unwrap().0, Fsrs7);
        Ok(())
    }

    // Pins spec/scheduling.md#sched.algorithm-history
    #[test]
    fn merged_histories_keep_both_sides_in_time_order() {
        let entry = |time, algorithm| AlgorithmHistoryEntry {
            time: TimestampSecs(time),
            algorithm,
            source: AlgorithmChangeSource::User,
            remote: None,
        };
        let merged = merge_algorithm_histories(
            vec![entry(1, Fsrs7), entry(5, RwkvCurve)],
            vec![entry(3, RwkvInstant), entry(5, RwkvCurve)],
        );
        assert_eq!(
            merged,
            vec![entry(1, Fsrs7), entry(3, RwkvInstant), entry(5, RwkvCurve)]
        );
        let long: Vec<_> = (0..30).map(|time| entry(time, Fsrs7)).collect();
        let merged = merge_algorithm_histories(long, vec![]);
        assert_eq!(merged.len(), ALGORITHM_HISTORY_LIMIT);
        assert_eq!(merged[0].time, TimestampSecs(10));
    }

    // Pins spec/scheduling.md#sched.no-sm2: the FSRS switch went off after
    // the user's last choice, so FSRS-7 becomes RWKV-Curve
    #[test]
    fn fsrs_off_newer_than_the_users_choice_moves_fsrs7_to_rwkv_curve() -> Result<()> {
        let mut col = Collection::new();
        add_cards(&mut col, DeckId(1), 1, true);
        col.change_scheduling_algorithm(Fsrs7)?;
        age_history(&mut col, 100);
        turn_fsrs_off(&col, 50);

        assert!(col.enforce_scheduling_algorithm(Open)?);

        assert!(col.get_config_bool(BoolKey::Fsrs));
        assert_eq!(col.scheduling_algorithm(), Some(RwkvCurve));
        assert_eq!(
            history(&col).last().unwrap(),
            &(RwkvCurve, Open, Some(FSRS_OFF.into()))
        );
        Ok(())
    }

    // Pins spec/scheduling.md#sched.no-sm2: the user's last choice is newer
    // than the FSRS switch going off, so the choice stays, even where the
    // key no longer holds it
    #[test]
    fn a_users_choice_newer_than_fsrs_off_stays() -> Result<()> {
        let mut col = Collection::new();
        add_cards(&mut col, DeckId(1), 1, true);
        col.change_scheduling_algorithm(Fsrs7)?;
        age_history(&mut col, 10);
        turn_fsrs_off(&col, 50);

        assert!(col.enforce_scheduling_algorithm(Open)?);

        assert!(col.get_config_bool(BoolKey::Fsrs));
        assert_eq!(col.scheduling_algorithm(), Some(Fsrs7));
        assert!(preset_algorithms(&col).iter().all(|a| *a == Fsrs7));
        assert_eq!(history(&col).len(), 1);

        // the key holds an older algorithm, as after a sync that brought
        // another device's older config
        col.set_config(ConfigKey::SchedulingAlgorithm, &RwkvInstant)?;
        turn_fsrs_off(&col, 50);
        assert!(col.enforce_scheduling_algorithm(Open)?);
        assert_eq!(col.scheduling_algorithm(), Some(Fsrs7));

        // equal times count as newer for the switch
        let mut col = Collection::new();
        add_cards(&mut col, DeckId(1), 1, true);
        col.change_scheduling_algorithm(Fsrs7)?;
        age_history(&mut col, 50);
        turn_fsrs_off(&col, 50);
        assert!(col.enforce_scheduling_algorithm(Open)?);
        assert_eq!(col.scheduling_algorithm(), Some(RwkvCurve));
        Ok(())
    }
}
