// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! Keeping FSRS-7's per-review predictions ready for the model-quality
//! graphs (spec ui.stats-fsrs-predictions-ready).
//!
//! The graphs read stored rows and never compute; this is what fills them.
//! A prediction belongs to the parameters that produced it, so a preset's
//! rows go the moment its parameters change and the pass writes them again.
//! Every pass here is preset-wide and collection-wide: it never follows the
//! search the Stats page happens to show, because a pass that filled only
//! the deck on screen would leave the same gap everywhere else.

use std::collections::HashMap;
use std::collections::HashSet;
use std::time::Duration;

use crate::collection::CollectionOpenId;
use crate::deckconfig::DeckConfig;
use crate::prelude::*;
use crate::revlog::RevlogEntry;
use crate::scheduler::fsrs::params::fsrs_optimizer_search;
use crate::scheduler::fsrs::params::fsrs_review_retrievability_cache_rows;
use crate::scheduler::fsrs::params::ignore_revlogs_before_ms_from_config;
use crate::scheduler::fsrs::params::FsrsReviewPredictionContext;
use crate::scheduler::rwkv::RwkvCollectionHold;
use crate::search::writer::preset_search;
use crate::search::SortMode;
use crate::storage::FsrsReviewRetrievabilityCacheRow;
use crate::storage::UncoveredReviews;

/// What the pass stores its rows under. The same string names them again
/// when a batch has to be taken back.
pub(crate) const FSRS_PREDICTION_PASS_SOURCE: &str = "fsrs_calibration_recompute";

/// How many rows one write holds the collection for. A whole preset in one
/// write held it for over six seconds on a large collection, and every
/// click in that time waited; a batch of this size is a fraction of a
/// second (spec ui.stats-fsrs-predictions-ready). This is the shape the
/// RWKV recording pass already uses (spec sched.rwkv-recordings-automatic):
/// short batches, and the user's own work in between two of them. With
/// 10,000 rows a batch held it for 44 ms, and "show answer" in the reviewer
/// waited for one (bench/action_lag_probe2.py); with 2,500 it is 15 ms
/// (bench_prediction_write_batch_holds).
pub(crate) const PREDICTION_WRITE_BATCH_ROWS: usize = 2_500;

/// How long the pass rests between two batches. The collection is free the
/// whole time, and the rest is what lets a click that is already waiting
/// for it take it before the pass asks again.
const PREDICTION_WRITE_BATCH_REST: Duration = Duration::from_millis(5);

/// What one batch write did.
pub(crate) enum PredictionBatchOutcome {
    /// The batch is stored; this many rows went in.
    Stored(u32),
    /// The preset was saved or its decks changed since the job read them.
    /// The batches already written are gone, and the pass stops: the preset
    /// stays stale for the next pass.
    Superseded,
    /// The collection open now is not the one the job read: the profile
    /// closed or switched between two batches. Nothing is written and
    /// nothing is taken back, in either collection, and the pass stops.
    OtherCollection,
}

/// Writes one preset's rows a batch at a time, giving the collection back
/// between two batches (spec ui.stats-fsrs-predictions-ready). `with_col`
/// takes the collection for one batch and gives it back when it returns, so
/// a click waits for one batch at most rather than for the whole preset.
/// Returns how many rows were written, or 0 when the preset was superseded
/// mid-write.
pub(crate) fn store_fsrs_review_predictions_in_batches<F>(
    job: &FsrsReviewPredictionJob,
    rows: &[FsrsReviewRetrievabilityCacheRow],
    batch_rows: usize,
    mut with_col: F,
) -> Result<u32>
where
    F: FnMut(
        &FsrsReviewPredictionJob,
        &[FsrsReviewRetrievabilityCacheRow],
        &[FsrsReviewRetrievabilityCacheRow],
    ) -> Result<PredictionBatchOutcome>,
{
    let batch_rows = batch_rows.max(1);
    let mut written = 0u32;
    let mut done = 0usize;
    while done < rows.len() {
        let end = (done + batch_rows).min(rows.len());
        match with_col(job, &rows[done..end], &rows[..done])? {
            PredictionBatchOutcome::Superseded => return Ok(0),
            // what went into the job's own collection stays there, as when
            // the pass is cut off in any other way
            PredictionBatchOutcome::OtherCollection => return Ok(written),
            PredictionBatchOutcome::Stored(stored) => written += stored,
        }
        done = end;
        if done < rows.len() {
            std::thread::sleep(PREDICTION_WRITE_BATCH_REST);
        }
    }
    Ok(written)
}

/// Review-log rows per part of the stale-preset read: about 10 ms of the
/// collection on Andrew's collection (868k reviews). With 32,768 rows a
/// part held it for 35-38 ms, and 150 ms while an RWKV rebuild used the
/// machine; the whole read takes as long with either size.
pub(crate) const STALE_PRESETS_PART_ROWS: usize = 8_192;
/// Reads in parts that a write may interrupt before the stale presets are
/// read in one piece instead.
const STALE_PRESETS_READ_ATTEMPTS: usize = 3;

/// `Collection::presets_with_stale_fsrs_review_predictions`, with the
/// collection held for one part of the review log at a time (spec
/// ui.stats-fsrs-predictions-ready). In one piece it held the collection
/// for 1.9 s on a large collection, and a click in the reviewer waited for
/// it. The parts are one read only when nothing wrote to the collection
/// between the first and the last (`SqliteStorage::change_stamp`). After a
/// write the read starts over; a collection that keeps changing is read in
/// one piece. Either way the result is that of one read.
pub(crate) fn presets_with_stale_fsrs_review_predictions_in_parts(
    part_rows: usize,
    hold: &mut RwkvCollectionHold,
) -> Result<Vec<DeckConfigId>> {
    for _ in 0..STALE_PRESETS_READ_ATTEMPTS {
        let mut uncovered: HashMap<DeckId, UncoveredReviews> = HashMap::new();
        let mut stamp = None;
        let mut after = Some(i64::MIN);
        let mut unchanged = true;
        while let (Some(from), true) = (after, unchanged) {
            hold(&mut |col| {
                let now = col.storage.change_stamp();
                unchanged = *stamp.get_or_insert(now) == now;
                if unchanged {
                    let (part, next) = col
                        .storage
                        .decks_with_uncovered_fsrs_review_predictions_part(from, Some(part_rows))?;
                    for (deck, reviews) in part {
                        uncovered.entry(deck).or_default().add(reviews);
                    }
                    after = next;
                }
                Ok(())
            })?;
        }
        if !unchanged {
            continue;
        }
        let mut stale = None;
        hold(&mut |col| {
            if Some(col.storage.change_stamp()) == stamp {
                let uncovered = std::mem::take(&mut uncovered).into_iter().collect();
                stale = Some(col.presets_of_uncovered_decks(uncovered)?);
            }
            Ok(())
        })?;
        if let Some(stale) = stale {
            return Ok(stale);
        }
    }
    let mut stale = None;
    hold(&mut |col| {
        stale = Some(col.presets_with_stale_fsrs_review_predictions()?);
        Ok(())
    })?;
    stale.or_invalid("stale presets never read")
}

/// Recomputes ONE preset's rows, holding the collection through `hold` only
/// to read its reviews, to write one batch of rows, and to record what the
/// pass left uncovered (spec ui.stats-fsrs-predictions-ready). Returns how
/// many rows were written.
pub(crate) fn refresh_fsrs_review_predictions_of_preset(
    preset: DeckConfigId,
    batch_rows: usize,
    hold: &mut RwkvCollectionHold,
) -> Result<u32> {
    if !delete_stale_fsrs_predictions_in_parts(preset, batch_rows, hold)? {
        return Ok(0);
    }
    let Some(read) =
        fsrs_review_prediction_read_in_parts(preset, PREDICTION_READ_PART_CARDS, hold)?
    else {
        return Ok(0);
    };
    let coverage = read.coverage.clone();
    let written = match read.job() {
        Some(job) => {
            let rows = job.rows()?;
            store_fsrs_review_predictions_in_batches(
                &job,
                &rows,
                batch_rows,
                |job, batch, already_written| {
                    let mut outcome = None;
                    hold(&mut |col| {
                        outcome = Some(col.store_fsrs_review_prediction_batch(
                            job,
                            batch,
                            already_written,
                        )?);
                        Ok(())
                    })?;
                    outcome.or_invalid("batch never written")
                },
            )?
        }
        None => 0,
    };
    record_fsrs_prediction_coverage_in_parts(&coverage, PREDICTION_COVERAGE_PART_CARDS, hold)?;
    Ok(written)
}

/// Cards per part of the two reads of a preset that a pass makes with the
/// collection held: its reviews before the fit, and its uncovered reviews
/// after the write. In one piece each held the collection for up to 350 and
/// 630 ms on a large preset of Andrew's collection (247k reviews over 42k
/// cards), and a click in the reviewer waited for it. With these sizes a
/// part of either read holds it for about 20 ms at most there, less than
/// the preset's search (about 30 ms); the count looks up every review in the
/// prediction cache, so its parts are smaller.
pub(crate) const PREDICTION_READ_PART_CARDS: usize = 1_024;
pub(crate) const PREDICTION_COVERAGE_PART_CARDS: usize = 256;
/// Reads in parts that a write may interrupt before a read is made in one
/// piece instead.
const PREDICTION_READ_ATTEMPTS: usize = 3;

/// [`Collection::fsrs_review_prediction_read`], with the collection held for
/// the search, then for the reviews of `part_cards` cards at a time, then to
/// finish (spec ui.stats-fsrs-predictions-ready). The parts are one read
/// only when nothing wrote to the collection between the first hold and the
/// last (`SqliteStorage::change_stamp`); after a write the read starts over,
/// and a collection that keeps changing is read in one piece. Either way the
/// result is that of one read.
pub(crate) fn fsrs_review_prediction_read_in_parts(
    preset: DeckConfigId,
    part_cards: usize,
    hold: &mut RwkvCollectionHold,
) -> Result<Option<FsrsReviewPredictionRead>> {
    for _ in 0..PREDICTION_READ_ATTEMPTS {
        let mut start = None;
        hold(&mut |col| {
            start = Some((
                col.storage.change_stamp(),
                col.fsrs_review_prediction_read_cards(preset)?,
            ));
            Ok(())
        })?;
        let (stamp, found) = start.or_invalid("preset never read")?;
        let Some((config, cards)) = found else {
            return Ok(None);
        };
        let Some(cards) = cards else {
            // a whole-collection search: one piece
            break;
        };
        let mut revlogs = vec![];
        let mut unchanged = true;
        for part in cards.chunks(part_cards.max(1)) {
            hold(&mut |col| {
                unchanged = col.storage.change_stamp() == stamp;
                if unchanged {
                    revlogs.extend(
                        col.storage
                            .get_revlog_entries_of_cards_in_card_order(part)?,
                    );
                }
                Ok(())
            })?;
            if !unchanged {
                break;
            }
        }
        if !unchanged {
            continue;
        }
        let mut config = Some(config);
        let mut read = None;
        hold(&mut |col| {
            if col.storage.change_stamp() == stamp {
                let config = config.take().or_invalid("preset read twice")?;
                read =
                    Some(col.fsrs_review_prediction_read_of(config, std::mem::take(&mut revlogs))?);
            }
            Ok(())
        })?;
        if read.is_some() {
            return Ok(read);
        }
    }
    let mut read = None;
    hold(&mut |col| {
        read = col.fsrs_review_prediction_read(preset)?;
        Ok(())
    })?;
    Ok(read)
}

/// [`Collection::record_fsrs_prediction_coverage`], with the collection held
/// to check the preset, then for the uncovered reviews of `part_cards` of its
/// decks' cards at a time, then to record them (spec
/// ui.stats-fsrs-predictions-ready). As in
/// [`fsrs_review_prediction_read_in_parts`], a write between the first hold
/// and the last starts the count over, and a collection that keeps changing
/// is counted in one piece: what is recorded is always one count.
pub(crate) fn record_fsrs_prediction_coverage_in_parts(
    coverage: &FsrsPredictionCoverageJob,
    part_cards: usize,
    hold: &mut RwkvCollectionHold,
) -> Result<()> {
    let decks = &coverage.key.decks;
    for _ in 0..PREDICTION_READ_ATTEMPTS {
        let mut start = None;
        hold(&mut |col| {
            start = Some((
                col.storage.change_stamp(),
                col.fsrs_prediction_coverage_is_current(coverage)?,
            ));
            Ok(())
        })?;
        let (stamp, current) = start.or_invalid("coverage never checked")?;
        if !current {
            return Ok(());
        }
        let mut uncovered: HashMap<DeckId, UncoveredReviews> = HashMap::new();
        let mut after = Some(i64::MIN);
        let mut unchanged = true;
        while let (Some(from), true) = (after, unchanged) {
            hold(&mut |col| {
                unchanged = col.storage.change_stamp() == stamp;
                if unchanged {
                    let (part, next) = col
                        .storage
                        .uncovered_fsrs_review_predictions_of_decks_part(
                            decks,
                            coverage.newest_review,
                            from,
                            part_cards,
                        )?;
                    for (deck, reviews) in part {
                        uncovered.entry(deck).or_default().add(reviews);
                    }
                    after = next;
                }
                Ok(())
            })?;
        }
        if !unchanged {
            continue;
        }
        let mut uncovered: Vec<_> = uncovered.into_iter().collect();
        uncovered.sort_unstable_by_key(|(deck, _)| *deck);
        let mut recorded = false;
        hold(&mut |col| {
            if col.storage.change_stamp() == stamp {
                col.storage.set_fsrs_prediction_coverage(
                    decks,
                    coverage.key.preset,
                    &coverage.selection,
                    &uncovered,
                )?;
                recorded = true;
            }
            Ok(())
        })?;
        if recorded {
            return Ok(());
        }
    }
    hold(&mut |col| col.record_fsrs_prediction_coverage(coverage))
}

/// Cards per part while the deletion gathers a stale preset's reviews: a
/// few milliseconds of the collection each.
const STALE_SWEEP_PART_CARDS: usize = 1_000;

/// Where the deletion of a stale preset's rows has got to.
#[derive(Default)]
pub(crate) struct StalePredictionSweep {
    /// The open collection the sweep began in.
    collection: Option<CollectionOpenId>,
    /// The preset's decks when the sweep (last) began.
    decks: Option<Vec<DeckId>>,
    /// While gathering: the last card whose reviews are gathered, None
    /// before the first part.
    after_card: Option<i64>,
    /// The reviews of the preset's cards gathered so far.
    gathered: Vec<i64>,
    /// Once gathered: the reviews whose rows are still to be deleted, in
    /// descending review-id order (the next part is at the end).
    to_delete: Option<Vec<i64>>,
}

/// What one part of that deletion did.
pub(crate) enum StaleSweepStep {
    /// A part is done and more may follow.
    More,
    /// The preset's rows are gone and its mark with them, or it had no mark.
    Done,
    /// The collection open now is not the one the sweep began in.
    OtherCollection,
}

/// Deletes the stored rows of a preset marked stale, and then the mark,
/// holding the collection for one short part at a time (spec
/// ui.stats-fsrs-predictions-ready). The save that marked the preset
/// deleted nothing: deleting a large preset's rows in one write held the
/// collection for about a second, and the click that saved waited for it.
///
/// First the preset's reviews are gathered, a part of its cards at a time;
/// then their rows are deleted in review-id order, `part_reviews` reviews
/// per write. The cache is keyed by review, so a part in review order
/// touches one stretch of it; a part in card order touched pages all over
/// the file and took several times as long.
///
/// False when the collection changed under the sweep: the pass then stops.
pub(crate) fn delete_stale_fsrs_predictions_in_parts(
    preset: DeckConfigId,
    part_reviews: usize,
    hold: &mut RwkvCollectionHold,
) -> Result<bool> {
    let mut sweep = StalePredictionSweep::default();
    loop {
        let mut step = None;
        hold(&mut |col| {
            step = Some(col.delete_stale_fsrs_predictions_part(
                preset,
                &mut sweep,
                STALE_SWEEP_PART_CARDS,
                part_reviews,
            )?);
            Ok(())
        })?;
        match step.or_invalid("stale rows never deleted")? {
            StaleSweepStep::More => std::thread::sleep(PREDICTION_WRITE_BATCH_REST),
            StaleSweepStep::Done => return Ok(true),
            StaleSweepStep::OtherCollection => return Ok(false),
        }
    }
}

/// What a pass records once it has written a preset: the reviews it left
/// uncovered, which no later pass can cover either until the preset or its
/// reviews change.
#[derive(Clone)]
pub(crate) struct FsrsPredictionCoverageJob {
    key: FsrsReviewPredictionJobKey,
    /// The preset's selection of reviews (`coverage_selection`).
    selection: String,
    /// The newest review of the collection when the pass read the preset:
    /// a review after it was not read, so it stays uncovered and unrecorded.
    newest_review: i64,
}

/// The settings that decide which of a preset's reviews its folds can
/// cover: its search filter and its "Ignore reviews before" date.
fn coverage_selection(config: &DeckConfig) -> String {
    format!(
        "{}\u{1f}{}",
        config.inner.param_search.trim(),
        config.inner.ignore_revlogs_before_date
    )
}

/// One preset's recompute, split so that only reading its reviews and
/// writing its rows need the collection; the fold fits in [`Self::rows`] run
/// without it.
pub(crate) struct FsrsReviewPredictionJob {
    key: FsrsReviewPredictionJobKey,
    params: Vec<f32>,
    context: FsrsReviewPredictionContext,
    own_reviews: Option<HashSet<RevlogId>>,
}

/// What the rows depend on besides the reviews read: the preset as saved
/// (its parameters, and anything else a save changes) and the decks that
/// use it. If either differs at write time the rows are dropped, since a
/// parameter change deletes the old rows and must not see them come back.
#[derive(PartialEq, Eq, Debug, Clone)]
struct FsrsReviewPredictionJobKey {
    // the open collection the job read; checked before anything else, so
    // a job never writes to or deletes from another collection, not even
    // an identical copy
    collection: CollectionOpenId,
    preset: DeckConfigId,
    preset_mtime: TimestampSecs,
    // as bits; a save within the same second leaves the mtime unchanged
    params: Vec<u32>,
    decks: Vec<DeckId>,
}

/// What one preset's recompute reads with the collection held: the preset
/// and its reviews, in card order. The rest of the job is built from it
/// without the collection.
pub(crate) struct FsrsReviewPredictionRead {
    key: FsrsReviewPredictionJobKey,
    coverage: FsrsPredictionCoverageJob,
    params: Vec<f32>,
    revlogs: Vec<RevlogEntry>,
    /// The preset's own reviews among `revlogs`; None when all are.
    own_reviews: Option<HashSet<RevlogId>>,
    ignore_revlogs_before: TimestampMillis,
    num_relearning_steps: usize,
}

impl FsrsReviewPredictionRead {
    /// The job, built without the collection: turning the reviews into
    /// items costs as much as reading them. None when no review gives an
    /// item.
    pub(crate) fn job(self) -> Option<FsrsReviewPredictionJob> {
        let context = FsrsReviewPredictionContext::from_revlogs(
            self.revlogs,
            self.ignore_revlogs_before,
            self.num_relearning_steps,
            // always on (spec deck-options.fsrs-only-controls)
            true,
        )?;
        Some(FsrsReviewPredictionJob {
            key: self.key,
            params: self.params,
            context,
            own_reviews: self.own_reviews,
        })
    }
}

impl FsrsReviewPredictionJob {
    /// The preset's rows, in review-id order. The folds produce them
    /// grouped by fold, which scatters each batch's writes over the whole
    /// cache index; in this order one batch touches one range of it, and
    /// the rows a batch shares with its neighbours are written once rather
    /// than once per batch. Nothing downstream depends on the order: the
    /// write is an upsert keyed by review, fold and source.
    pub(crate) fn rows(&self) -> Result<Vec<FsrsReviewRetrievabilityCacheRow>> {
        let mut rows =
            fsrs_review_retrievability_cache_rows(&self.params, &self.context, true, None)?;
        if let Some(own) = &self.own_reviews {
            rows.retain(|row| own.contains(&row.revlog_id));
        }
        rows.sort_unstable_by_key(|row| (row.revlog_id, row.fold_index));
        Ok(rows)
    }
}

impl Collection {
    /// The presets whose cards hold rated reviews that no validation fold
    /// covers. A preset with no such review needs no pass.
    pub(crate) fn presets_with_stale_fsrs_review_predictions(
        &mut self,
    ) -> Result<Vec<DeckConfigId>> {
        let (uncovered, _) = self
            .storage
            .decks_with_uncovered_fsrs_review_predictions_part(i64::MIN, None)?;
        self.presets_of_uncovered_decks(uncovered)
    }

    /// The presets of the decks that hold uncovered reviews, given with how
    /// many each holds.
    ///
    /// A deck is not stale when its uncovered reviews are exactly those the
    /// last pass of its preset left uncovered, for the same selection of
    /// reviews: the pass could not cover them, and running it again would
    /// not either.
    fn presets_of_uncovered_decks(
        &mut self,
        uncovered: Vec<(DeckId, UncoveredReviews)>,
    ) -> Result<Vec<DeckConfigId>> {
        let marked = self.storage.fsrs_prediction_stale_presets()?;
        if uncovered.is_empty() && marked.is_empty() {
            return Ok(vec![]);
        }
        let config_of_deck: HashMap<DeckId, DeckConfigId> = self
            .storage
            .get_all_decks()?
            .into_iter()
            .filter_map(|deck| {
                let config_id = deck.config_id()?;
                Some((deck.id, config_id))
            })
            .collect();
        let selections: HashMap<DeckConfigId, String> = self
            .storage
            .all_deck_config()?
            .iter()
            .map(|config| (config.id, coverage_selection(config)))
            .collect();
        let recorded = self.storage.fsrs_prediction_coverage()?;
        let mut stale: Vec<DeckConfigId> = uncovered
            .into_iter()
            .filter(|(_, reviews)| reviews.count > 0)
            .filter_map(|(deck_id, reviews)| {
                let config_id = *config_of_deck.get(&deck_id)?;
                let unchanged = recorded.get(&deck_id).is_some_and(|record| {
                    record.preset == config_id
                        && Some(&record.selection) == selections.get(&config_id)
                        && record.uncovered == reviews
                });
                (!unchanged).then_some(config_id)
            })
            .collect();
        // a preset marked stale is stale whatever its rows cover: they are
        // the rows of its old parameters or of its old decks
        stale.extend(
            marked
                .into_iter()
                .filter(|preset| selections.contains_key(preset)),
        );
        stale.sort_unstable();
        stale.dedup();
        Ok(stale)
    }

    /// Marks the stored predictions of these presets' cards stale, instead
    /// of deleting them where the change is saved: a large preset's rows
    /// took half a second to delete and as long again to commit, and the
    /// save showed a waiting window for it. While the mark stands no graph
    /// reads the rows ([`Self::fsrs_predictions_hidden_reviews`]), and the
    /// prediction pass deletes them in parts before it writes the preset
    /// again (spec ui.stats-fsrs-predictions-ready).
    pub(crate) fn mark_fsrs_predictions_stale(&mut self, presets: &[DeckConfigId]) -> Result<()> {
        self.storage.mark_fsrs_predictions_stale(presets)
    }

    /// The reviews whose stored predictions a stale mark hides: those of
    /// the cards of every deck of a marked preset, in review-id order. The
    /// graphs read them as absent, exactly as if the rows were gone.
    pub(crate) fn fsrs_predictions_hidden_reviews(&mut self) -> Result<Vec<RevlogId>> {
        let marked = self.storage.fsrs_prediction_stale_presets()?;
        if marked.is_empty() {
            return Ok(vec![]);
        }
        let decks = self.decks_of_presets(&marked)?;
        self.storage.reviews_of_cards_in_decks(&decks)
    }

    /// The normal decks that use one of these presets, in id order.
    fn decks_of_presets(&mut self, presets: &[DeckConfigId]) -> Result<Vec<DeckId>> {
        let mut decks: Vec<DeckId> = self
            .storage
            .get_all_decks()?
            .into_iter()
            .filter(|deck| {
                deck.config_id()
                    .is_some_and(|config_id| presets.contains(&config_id))
            })
            .map(|deck| deck.id)
            .collect();
        decks.sort_unstable();
        Ok(decks)
    }

    /// One part of the deletion of a stale preset's stored predictions
    /// (spec ui.stats-fsrs-predictions-ready): gathers the reviews of a
    /// part of its cards, or deletes the rows of a part of those reviews.
    /// The parts go by the decks the preset has now; when they changed
    /// since the sweep began, the sweep starts over, so a deck moved in
    /// meanwhile loses its rows too. The mark goes with the last part, in
    /// the same write.
    pub(crate) fn delete_stale_fsrs_predictions_part(
        &mut self,
        preset: DeckConfigId,
        sweep: &mut StalePredictionSweep,
        part_cards: usize,
        part_reviews: usize,
    ) -> Result<StaleSweepStep> {
        match sweep.collection {
            Some(collection) if collection != self.state.open_id => {
                return Ok(StaleSweepStep::OtherCollection)
            }
            _ => sweep.collection = Some(self.state.open_id),
        }
        if !self
            .storage
            .fsrs_prediction_stale_presets()?
            .contains(&preset)
        {
            return Ok(StaleSweepStep::Done);
        }
        let decks = self.decks_of_presets(&[preset])?;
        if sweep.decks.as_ref() != Some(&decks) {
            *sweep = StalePredictionSweep {
                collection: sweep.collection,
                decks: Some(decks.clone()),
                ..Default::default()
            };
        }
        let Some(to_delete) = &mut sweep.to_delete else {
            let (reviews, last) = self.storage.reviews_of_cards_in_decks_part(
                &decks,
                sweep.after_card.unwrap_or(i64::MIN),
                part_cards,
            )?;
            sweep.gathered.extend(reviews);
            sweep.after_card = last;
            if last.is_none() {
                let mut gathered = std::mem::take(&mut sweep.gathered);
                gathered.sort_unstable_by(|a, b| b.cmp(a));
                sweep.to_delete = Some(gathered);
            }
            return Ok(StaleSweepStep::More);
        };
        let part = to_delete.split_off(to_delete.len().saturating_sub(part_reviews.max(1)));
        let last = to_delete.is_empty();
        self.storage
            .delete_stale_fsrs_predictions_part(preset, &part, last)?;
        Ok(if last {
            StaleSweepStep::Done
        } else {
            StaleSweepStep::More
        })
    }

    /// Reads what ONE preset's recompute needs, with the collection held:
    /// the preset and its reviews. None when the preset is gone; the job
    /// ([`FsrsReviewPredictionRead::job`]) is None when it has no reviews to
    /// predict. One preset per call, so the collection is free between them
    /// and the main thread is never shut out for the length of a whole
    /// backfill; the backend also releases it while
    /// [`FsrsReviewPredictionRead::job`] and [`FsrsReviewPredictionJob::rows`]
    /// run (spec ui.stats-fsrs-predictions-ready). The rows are validation
    /// folds, so nothing that produced a row had seen the review it predicts
    /// (spec ui.stats-model-metrics).
    pub(crate) fn fsrs_review_prediction_read(
        &mut self,
        preset: DeckConfigId,
    ) -> Result<Option<FsrsReviewPredictionRead>> {
        let Some(config) = self.storage.get_deck_config(preset)? else {
            return Ok(None);
        };
        // the reviews the optimizer trains this preset on (spec
        // ui.stats-fsrs-predictions-ready)
        let revlogs = self.revlog_for_srs(fsrs_optimizer_search(&config)?.as_str())?;
        self.fsrs_review_prediction_read_of(config, revlogs)
            .map(Some)
    }

    /// The first step of [`fsrs_review_prediction_read_in_parts`]: the
    /// preset, and the cards whose reviews its read takes. None when the
    /// preset is gone; no cards for a whole-collection search, which is read
    /// in one piece.
    fn fsrs_review_prediction_read_cards(
        &mut self,
        preset: DeckConfigId,
    ) -> Result<Option<(DeckConfig, Option<Vec<CardId>>)>> {
        let Some(config) = self.storage.get_deck_config(preset)? else {
            return Ok(None);
        };
        let cards = self.cards_for_srs(fsrs_optimizer_search(&config)?.as_str())?;
        Ok(Some((config, cards)))
    }

    /// [`Self::fsrs_review_prediction_read`] from the preset and the
    /// reviews its search reads.
    fn fsrs_review_prediction_read_of(
        &mut self,
        config: DeckConfig,
        revlogs: Vec<RevlogEntry>,
    ) -> Result<FsrsReviewPredictionRead> {
        // a search filter can reach cards of other presets: those reviews
        // train the folds, but only the preset's own reviews get rows
        let own_reviews = if config.inner.param_search.trim().is_empty() {
            None
        } else {
            let own_cards: HashSet<CardId> = self
                .search_cards(preset_search(&config.name).as_str(), SortMode::NoOrder)?
                .into_iter()
                .collect();
            Some(
                revlogs
                    .iter()
                    .filter(|revlog| own_cards.contains(&revlog.cid))
                    .map(|revlog| revlog.id)
                    .collect(),
            )
        };
        let key = self.fsrs_review_prediction_job_key(&config)?;
        let newest_review =
            self.storage
                .db
                .query_row("select coalesce(max(id), 0) from revlog", [], |row| {
                    row.get(0)
                })?;
        Ok(FsrsReviewPredictionRead {
            coverage: FsrsPredictionCoverageJob {
                key: key.clone(),
                selection: coverage_selection(&config),
                newest_review,
            },
            key,
            params: config.fsrs_params().to_vec(),
            revlogs,
            own_reviews,
            ignore_revlogs_before: ignore_revlogs_before_ms_from_config(&config)?,
            num_relearning_steps: config.inner.relearn_steps.len(),
        })
    }

    /// Writes one batch of a job's rows, unless its preset was saved or its
    /// decks changed since the job read them. `already_written` is the rows
    /// of this job that earlier batches stored; on a mismatch they are
    /// deleted and nothing more is written, so the cache never holds rows
    /// that two different sets of parameters produced, and the preset stays
    /// stale for the next pass. No progress handling: this runs while the
    /// user is doing something else, and a background pass must not clear
    /// or contend with the progress the main thread is showing.
    pub(crate) fn store_fsrs_review_prediction_batch(
        &mut self,
        job: &FsrsReviewPredictionJob,
        batch: &[FsrsReviewRetrievabilityCacheRow],
        already_written: &[FsrsReviewRetrievabilityCacheRow],
    ) -> Result<PredictionBatchOutcome> {
        if job.key.collection != self.state.open_id {
            return Ok(PredictionBatchOutcome::OtherCollection);
        }
        let superseded = match self.storage.get_deck_config(job.key.preset)? {
            // the preset is gone, so its rows are nobody's
            None => true,
            Some(config) => self.fsrs_review_prediction_job_key(&config)? != job.key,
        };
        if superseded {
            let reviews: Vec<RevlogId> = already_written.iter().map(|row| row.revlog_id).collect();
            self.storage
                .clear_fsrs_review_predictions_of_reviews(&reviews, FSRS_PREDICTION_PASS_SOURCE)?;
            return Ok(PredictionBatchOutcome::Superseded);
        }
        let stored = self
            .storage
            .set_fsrs_review_retrievability_predictions(batch, FSRS_PREDICTION_PASS_SOURCE)?;
        Ok(PredictionBatchOutcome::Stored(stored as u32))
    }

    /// Records the reviews a pass left uncovered in the preset's decks,
    /// unless the preset was saved or its decks changed since the pass read
    /// it: the preset is then stale for the next pass anyway.
    pub(crate) fn record_fsrs_prediction_coverage(
        &mut self,
        coverage: &FsrsPredictionCoverageJob,
    ) -> Result<()> {
        if !self.fsrs_prediction_coverage_is_current(coverage)? {
            return Ok(());
        }
        let decks = &coverage.key.decks;
        let uncovered = self
            .storage
            .uncovered_fsrs_review_predictions_of_decks(decks, coverage.newest_review)?;
        self.storage.set_fsrs_prediction_coverage(
            decks,
            coverage.key.preset,
            &coverage.selection,
            &uncovered,
        )
    }

    /// False when the preset is gone, was saved or its decks changed since
    /// the pass read it.
    fn fsrs_prediction_coverage_is_current(
        &mut self,
        coverage: &FsrsPredictionCoverageJob,
    ) -> Result<bool> {
        let Some(config) = self.storage.get_deck_config(coverage.key.preset)? else {
            return Ok(false);
        };
        Ok(self.fsrs_review_prediction_job_key(&config)? == coverage.key)
    }

    fn fsrs_review_prediction_job_key(
        &mut self,
        config: &DeckConfig,
    ) -> Result<FsrsReviewPredictionJobKey> {
        let mut decks: Vec<DeckId> = self
            .storage
            .get_all_decks()?
            .into_iter()
            .filter(|deck| deck.config_id() == Some(config.id))
            .map(|deck| deck.id)
            .collect();
        decks.sort_unstable();
        Ok(FsrsReviewPredictionJobKey {
            collection: self.state.open_id,
            preset: config.id,
            preset_mtime: config.mtime_secs,
            params: config.fsrs_params().iter().map(|p| p.to_bits()).collect(),
            decks,
        })
    }
}

#[cfg(test)]
mod test {
    use super::*;
    use crate::collection::CollectionBuilder;
    use crate::revlog::RevlogReviewKind;
    use crate::scheduler::fsrs::params::PrepareComputeParamsInput;
    use crate::storage::FsrsReviewRetrievabilityCacheRow;
    use crate::storage::FsrsReviewRetrievabilitySampleRole;
    use crate::tests::DeckAdder;
    use crate::tests::NoteAdder;

    fn rated_card(col: &mut Collection, days_ago: i64) -> RevlogId {
        rated_card_in(col, DeckId(1), days_ago)
    }

    fn rated_card_in(col: &mut Collection, deck: DeckId, days_ago: i64) -> RevlogId {
        let note = NoteAdder::basic(col).deck(deck).add(col);
        let card = col
            .storage
            .all_cards_of_note(note.id)
            .unwrap()
            .pop()
            .unwrap();
        // unique per card, as in `card_with_reviews`
        let review =
            RevlogId(TimestampMillis::now().0 + card.id.0 % 100_000 - days_ago * 86_400_000);
        col.storage
            .add_revlog_entry(
                &RevlogEntry {
                    id: review,
                    cid: card.id,
                    button_chosen: 3,
                    review_kind: RevlogReviewKind::Review,
                    interval: 10,
                    ease_factor: 2500,
                    ..Default::default()
                },
                false,
            )
            .unwrap();
        review
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready
    #[test]
    fn the_pass_covers_every_preset_with_uncovered_reviews() -> Result<()> {
        let mut col = Collection::new();
        let first = rated_card(&mut col, 30);
        let second = rated_card(&mut col, 20);

        // no stored row covers either review, so the preset is stale
        assert_eq!(
            col.presets_with_stale_fsrs_review_predictions()?,
            vec![DeckConfigId(1)]
        );

        // a validation fold over one of them is not enough
        col.storage.set_fsrs_review_retrievability_predictions(
            &[FsrsReviewRetrievabilityCacheRow {
                revlog_id: first,
                prediction: 0.9,
                sample_role: FsrsReviewRetrievabilitySampleRole::ValidationFold,
                fold_index: 0,
            }],
            "test",
        )?;
        assert_eq!(
            col.presets_with_stale_fsrs_review_predictions()?,
            vec![DeckConfigId(1)]
        );

        // a row of another role does not count: the graph takes the first
        // role of its list that has any row, so answering never fills the
        // folds
        col.storage.set_fsrs_review_retrievability_predictions(
            &[FsrsReviewRetrievabilityCacheRow {
                revlog_id: second,
                prediction: 0.8,
                sample_role: FsrsReviewRetrievabilitySampleRole::PostOptimization,
                fold_index: -1,
            }],
            "test",
        )?;
        assert_eq!(
            col.presets_with_stale_fsrs_review_predictions()?,
            vec![DeckConfigId(1)]
        );

        // both reviews covered by folds: nothing left to do
        col.storage.set_fsrs_review_retrievability_predictions(
            &[FsrsReviewRetrievabilityCacheRow {
                revlog_id: second,
                prediction: 0.8,
                sample_role: FsrsReviewRetrievabilitySampleRole::ValidationFold,
                fold_index: 0,
            }],
            "test",
        )?;
        assert!(col.presets_with_stale_fsrs_review_predictions()?.is_empty());
        Ok(())
    }

    fn card_with_reviews(col: &mut Collection) {
        card_with_reviews_in(col, DeckId(1));
    }

    fn card_with_reviews_in(col: &mut Collection, deck: DeckId) -> CardId {
        card_with_reviews_days_later(col, deck, 0)
    }

    /// The reviews of `card_with_reviews`, `later` days closer to today.
    fn card_with_reviews_days_later(col: &mut Collection, deck: DeckId, later: i64) -> CardId {
        let note = NoteAdder::basic(col).deck(deck).add(col);
        let card = col
            .storage
            .all_cards_of_note(note.id)
            .unwrap()
            .pop()
            .unwrap();
        // The review ids come from the clock. Two cards made in the same
        // millisecond got the same ids, and the insert ignores a duplicate, so
        // the second card lost its reviews (seen on the macOS CI runner). The
        // card id, unique, sets them apart.
        let now = TimestampMillis::now().0 + card.id.0 % 100_000;
        for (days_ago, interval) in [(40, 0), (39, 3), (30, 10)] {
            col.storage
                .add_revlog_entry(
                    &RevlogEntry {
                        id: RevlogId(now - (days_ago - later) * 86_400_000),
                        cid: card.id,
                        button_chosen: 3,
                        review_kind: if interval == 0 {
                            RevlogReviewKind::Learning
                        } else {
                            RevlogReviewKind::Review
                        },
                        interval,
                        ease_factor: 2500,
                        ..Default::default()
                    },
                    false,
                )
                .unwrap();
        }
        card.id
    }

    fn fold_rows(col: &Collection) -> usize {
        col.storage
            .db
            .query_row(
                "select count() from search_stats_fsrs_review_retrievability",
                [],
                |row| row.get::<_, i64>(0),
            )
            // the table appears with its first write
            .unwrap_or(0) as usize
    }

    /// Writes a whole preset in batches of `batch_rows`, the way the backend
    /// does, and reports the size of every batch.
    fn store_in_batches(
        col: &mut Collection,
        job: &FsrsReviewPredictionJob,
        rows: &[FsrsReviewRetrievabilityCacheRow],
        batch_rows: usize,
        batch_sizes: &mut Vec<usize>,
    ) -> Result<u32> {
        store_fsrs_review_predictions_in_batches(job, rows, batch_rows, |job, batch, written| {
            batch_sizes.push(batch.len());
            col.store_fsrs_review_prediction_batch(job, batch, written)
        })
    }

    fn bump_params(col: &mut Collection, preset: DeckConfigId) -> Result<()> {
        let mut config = col.storage.get_deck_config(preset)?.unwrap();
        let mut params = config.fsrs_params().to_vec();
        params[0] *= 1.01;
        config.inner.fsrs_params_7 = params;
        col.storage.update_deck_conf(&config)?;
        Ok(())
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready: the rows are computed
    // without the collection, so a preset saved meanwhile must not get back
    // the rows its save deleted.
    #[test]
    fn rows_computed_before_a_preset_save_are_not_written() -> Result<()> {
        let mut col = Collection::new();
        for _ in 0..4 {
            card_with_reviews(&mut col);
        }
        let preset = DeckConfigId(1);

        let job = col
            .fsrs_review_prediction_read(preset)?
            .and_then(FsrsReviewPredictionRead::job)
            .expect("a job");
        let rows = job.rows()?;
        assert!(!rows.is_empty());
        bump_params(&mut col, preset)?;
        let mut sizes = vec![];
        assert_eq!(
            store_in_batches(&mut col, &job, &rows, rows.len(), &mut sizes)?,
            0
        );
        assert_eq!(fold_rows(&col), 0);

        // with nothing saved in between, the same steps write the rows
        let job = col
            .fsrs_review_prediction_read(preset)?
            .and_then(FsrsReviewPredictionRead::job)
            .expect("a job");
        let rows = job.rows()?;
        let mut sizes = vec![];
        assert_eq!(
            store_in_batches(&mut col, &job, &rows, rows.len(), &mut sizes)? as usize,
            rows.len()
        );
        assert_eq!(fold_rows(&col), rows.len());
        Ok(())
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready: the write holds the
    // collection for one bounded batch, not for a whole preset.
    #[test]
    fn a_presets_rows_are_written_one_bounded_batch_at_a_time() -> Result<()> {
        let mut col = Collection::new();
        for _ in 0..6 {
            card_with_reviews(&mut col);
        }
        let preset = DeckConfigId(1);
        let job = col
            .fsrs_review_prediction_read(preset)?
            .and_then(FsrsReviewPredictionRead::job)
            .expect("a job");
        let rows = job.rows()?;
        assert!(rows.len() > 2, "the preset needs several rows to batch");

        let mut sizes = vec![];
        let written = store_in_batches(&mut col, &job, &rows, 2, &mut sizes)?;

        // every batch is bounded, they cover the rows exactly once, and a
        // preset of this many rows takes more than one of them
        assert!(sizes.len() > 1, "one batch is not a bounded write");
        assert!(
            sizes.iter().all(|size| *size <= 2),
            "a batch ran over: {sizes:?}"
        );
        assert_eq!(sizes.iter().sum::<usize>(), rows.len());
        assert_eq!(written as usize, rows.len());
        assert_eq!(fold_rows(&col), rows.len());
        Ok(())
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready: a preset saved while
    // its rows are being written takes back the batches already written, so
    // the cache never holds rows that two sets of parameters produced.
    #[test]
    fn a_save_midway_through_the_write_takes_back_what_was_written() -> Result<()> {
        let mut col = Collection::new();
        for _ in 0..6 {
            card_with_reviews(&mut col);
        }
        let preset = DeckConfigId(1);

        // another preset, with a row of its own that nothing here may touch
        let other_deck = DeckAdder::new("other")
            .with_config(|config| config.name = "Other".to_string())
            .add(&mut col);
        let other_review = rated_card_in(&mut col, other_deck.id, 15);
        col.storage.set_fsrs_review_retrievability_predictions(
            &[FsrsReviewRetrievabilityCacheRow {
                revlog_id: other_review,
                prediction: 0.7,
                sample_role: FsrsReviewRetrievabilitySampleRole::ValidationFold,
                fold_index: 0,
            }],
            FSRS_PREDICTION_PASS_SOURCE,
        )?;
        assert_eq!(fold_rows(&col), 1);

        let job = col
            .fsrs_review_prediction_read(preset)?
            .and_then(FsrsReviewPredictionRead::job)
            .expect("a job");
        let rows = job.rows()?;
        assert!(rows.len() > 2, "the preset needs several rows to batch");

        // the preset is saved after the first batch has gone in
        let mut batches = 0;
        let written =
            store_fsrs_review_predictions_in_batches(&job, &rows, 2, |job, batch, written| {
                batches += 1;
                if batches == 2 {
                    // the first batch is on disk by now
                    assert!(fold_rows(&col) > 1, "the first batch wrote nothing");
                    bump_params(&mut col, preset)?;
                }
                col.store_fsrs_review_prediction_batch(job, batch, written)
            })?;

        // the pass stopped at the batch that found the save, and took back
        // what it had written
        assert_eq!(written, 0);
        assert_eq!(batches, 2);
        // only the other preset's row is left
        assert_eq!(fold_rows(&col), 1);
        assert_eq!(
            col.storage.db.query_row(
                "select revlog_id from search_stats_fsrs_review_retrievability",
                [],
                |row| row.get::<_, i64>(0),
            )?,
            other_review.0
        );
        Ok(())
    }

    fn stored_rows(col: &Collection) -> Vec<(i64, i64, f64)> {
        let mut statement = col
            .storage
            .db
            .prepare(
                "select revlog_id, fold_index, prediction
                 from search_stats_fsrs_review_retrievability
                 order by revlog_id, fold_index",
            )
            .unwrap();
        statement
            .query_map([], |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)))
            .unwrap()
            .collect::<std::result::Result<_, _>>()
            .unwrap()
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready: every profile opens
    // on the one backend, so a job still between batches when the profile
    // switches finds another collection in its next batch. Even an
    // identical copy, whose preset passes every other check, is not the
    // job's collection: nothing is written there and nothing taken back.
    #[test]
    fn a_job_never_touches_another_collection_with_an_identical_preset() -> Result<()> {
        let dir = tempfile::tempdir()?;
        let first_path = dir.path().join("first.anki2");
        let second_path = dir.path().join("second.anki2");
        {
            let mut col = CollectionBuilder::new(&first_path).build()?;
            for _ in 0..6 {
                card_with_reviews(&mut col);
            }
            col.close(None)?;
        }
        std::fs::copy(&first_path, &second_path)?;
        let preset = DeckConfigId(1);

        let mut first = CollectionBuilder::new(&first_path).build()?;
        let job = first
            .fsrs_review_prediction_read(preset)?
            .and_then(FsrsReviewPredictionRead::job)
            .expect("a job");
        let rows = job.rows()?;
        assert!(rows.len() > 4, "the preset needs several rows to batch");

        // the copy holds rows of its own for the reviews of the first two
        // batches, under the pass's own source, so a write would change
        // them and a take-back would delete them
        let own: Vec<FsrsReviewRetrievabilityCacheRow> = rows[..4]
            .iter()
            .map(|row| FsrsReviewRetrievabilityCacheRow {
                revlog_id: row.revlog_id,
                prediction: 0.125,
                sample_role: FsrsReviewRetrievabilitySampleRole::ValidationFold,
                fold_index: row.fold_index,
            })
            .collect();
        let mut open = Some(first);
        let mut second_before = vec![];
        let mut batches = 0;
        let written =
            store_fsrs_review_predictions_in_batches(&job, &rows, 2, |job, batch, written| {
                batches += 1;
                if batches == 2 {
                    // the profile switches between the first and the second
                    // batch
                    open.take().unwrap().close(None)?;
                    let second = CollectionBuilder::new(&second_path).build()?;
                    second.storage.set_fsrs_review_retrievability_predictions(
                        &own,
                        FSRS_PREDICTION_PASS_SOURCE,
                    )?;
                    second_before = stored_rows(&second);
                    open = Some(second);
                }
                open.as_mut()
                    .unwrap()
                    .store_fsrs_review_prediction_batch(job, batch, written)
            })?;

        // the job stopped at the batch that found the other collection
        assert_eq!(batches, 2);
        let second = open.take().unwrap();
        assert_eq!(second_before.len(), 4);
        assert_eq!(stored_rows(&second), second_before);
        second.close(None)?;
        // and the first batch stays in the job's own collection
        let first = CollectionBuilder::new(&first_path).build()?;
        assert_eq!(written as usize, stored_rows(&first).len());
        assert!(written > 0);
        Ok(())
    }

    fn cover(col: &mut Collection, review: RevlogId) -> Result<()> {
        col.storage.set_fsrs_review_retrievability_predictions(
            &[FsrsReviewRetrievabilityCacheRow {
                revlog_id: review,
                prediction: 0.9,
                sample_role: FsrsReviewRetrievabilitySampleRole::ValidationFold,
                fold_index: 0,
            }],
            "test",
        )?;
        Ok(())
    }

    /// Three presets over 15 reviews, interleaved in the review log: the
    /// default one and "Other" have uncovered reviews, "Covered" has none.
    /// Returns the collection and the decks of "Other" and "Covered".
    fn collection_with_three_presets() -> Result<(Collection, Deck, Deck)> {
        let mut col = Collection::new();
        let other = DeckAdder::new("other")
            .with_config(|config| config.name = "Other".to_string())
            .add(&mut col);
        let covered = DeckAdder::new("covered")
            .with_config(|config| config.name = "Covered".to_string())
            .add(&mut col);
        for days_ago in [50, 40, 30, 20, 10] {
            rated_card(&mut col, days_ago);
            let review = rated_card_in(&mut col, covered.id, days_ago + 1);
            cover(&mut col, review)?;
            rated_card_in(&mut col, other.id, days_ago + 2);
        }
        Ok((col, other, covered))
    }

    /// The collection is free between the parts of the read, and the parts
    /// give exactly the presets of one read, whatever their size.
    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready
    #[test]
    fn stale_presets_in_parts_are_those_of_one_read() -> Result<()> {
        let (mut col, other, _) = collection_with_three_presets()?;
        let whole = col.presets_with_stale_fsrs_review_predictions()?;
        let mut expected = vec![DeckConfigId(1), other.config_id().unwrap()];
        expected.sort_unstable();
        assert_eq!(whole, expected);
        for part_rows in [1, 2, 3, 7, 15, 1_000] {
            let mut holds = 0;
            let in_parts =
                presets_with_stale_fsrs_review_predictions_in_parts(part_rows, &mut |step| {
                    holds += 1;
                    step(&mut col)
                })?;
            assert_eq!(in_parts, whole, "part_rows={part_rows}");
            // the parts of the 15 review-log rows (one more when a last part
            // is full) and the mapping to presets: never one hold for the
            // whole read
            assert_eq!(holds, (15 / part_rows + 1) + 1, "part_rows={part_rows}");
        }
        Ok(())
    }

    /// A write between two parts would mix two collections in one read, so
    /// the read starts over; a collection that keeps changing is read in one
    /// piece. Either way the presets are those of one read of the collection
    /// as the pass finds it at the end.
    #[test]
    fn a_write_between_the_parts_makes_the_stale_presets_read_again() -> Result<()> {
        let (mut col, _, covered) = collection_with_three_presets()?;
        let covered_preset = covered.config_id().unwrap();
        let days_ago = std::cell::Cell::new(100);
        // an uncovered review early in the review log, in a part the read
        // has already passed: without the check, the pass would miss it
        let review_now = |col: &mut Collection| {
            days_ago.set(days_ago.get() + 1);
            rated_card_in(col, covered.id, days_ago.get());
        };

        let mut holds = 0;
        let stale = presets_with_stale_fsrs_review_predictions_in_parts(4, &mut |step| {
            holds += 1;
            if holds == 2 {
                review_now(&mut col);
            }
            step(&mut col)
        })?;
        assert_eq!(stale, col.presets_with_stale_fsrs_review_predictions()?);
        assert!(stale.contains(&covered_preset));
        // the first read stopped at its second part; the second read is
        // whole: the 16 review-log rows and the mapping
        assert_eq!(holds, 2 + ((16 / 4 + 1) + 1));

        // a review before every hold: after three reads, one piece
        let mut holds = 0;
        let stale = presets_with_stale_fsrs_review_predictions_in_parts(4, &mut |step| {
            holds += 1;
            review_now(&mut col);
            step(&mut col)
        })?;
        assert_eq!(stale, col.presets_with_stale_fsrs_review_predictions()?);
        assert_eq!(holds, 3 * 2 + 1);
        Ok(())
    }

    /// The job built from the reviews read under the collection is the job
    /// the old path built with everything held: the same items, card ids,
    /// review ids, prediction sources and settings.
    #[test]
    fn the_job_built_outside_the_collection_is_the_job_built_inside_it() -> Result<()> {
        let mut col = Collection::new();
        for _ in 0..6 {
            card_with_reviews(&mut col);
        }
        let preset = DeckConfigId(1);
        let mut config = col.storage.get_deck_config(preset)?.unwrap();
        for relearn_steps in [vec![], vec![10.0, 60.0]] {
            config.inner.relearn_steps = relearn_steps;
            col.storage.update_deck_conf(&config)?;
            let prepared = col.prepare_compute_params(PrepareComputeParamsInput {
                search: &preset_search(&config.name),
                ignore_revlogs_before: 0.into(),
                current_params: config.fsrs_params(),
                num_of_relearning_steps: config.inner.relearn_steps.len(),
                enable_scheduling_penalties: true,
            })?;
            let job = col
                .fsrs_review_prediction_read(preset)?
                .expect("a read")
                .job()
                .expect("a job");
            assert!(!prepared.items.is_empty());
            assert_eq!(
                job.context,
                FsrsReviewPredictionContext::from_prepared(&prepared)
            );
            assert_eq!(job.params, config.fsrs_params());
        }
        Ok(())
    }

    fn refresh(col: &mut Collection, preset: DeckConfigId) -> Result<u32> {
        refresh_fsrs_review_predictions_of_preset(preset, 2, &mut |step| step(col))
    }

    /// A pass leaves some reviews uncovered for good: each card's first
    /// rating, the reviews before the first fold, a preset too small for any
    /// fold. The preset is then covered until it or its reviews change,
    /// instead of being fitted again every day.
    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready
    #[test]
    fn a_preset_is_covered_after_its_pass_until_it_changes() -> Result<()> {
        let mut col = Collection::new();
        let small = DeckAdder::new("small")
            .with_config(|config| config.name = "Small".to_string())
            .add(&mut col);
        let small_preset = small.config_id().unwrap();
        for _ in 0..8 {
            card_with_reviews(&mut col);
        }
        // one rating only: no item, so no fold at all
        rated_card_in(&mut col, small.id, 5);
        let preset = DeckConfigId(1);
        let mut both = vec![preset, small_preset];
        both.sort_unstable();
        assert_eq!(col.presets_with_stale_fsrs_review_predictions()?, both);

        assert!(refresh(&mut col, preset)? > 0);
        assert_eq!(refresh(&mut col, small_preset)?, 0);
        // some reviews are still uncovered, and no pass can cover them
        let (uncovered, _) = col
            .storage
            .decks_with_uncovered_fsrs_review_predictions_part(i64::MIN, None)?;
        assert!(uncovered.iter().any(|(deck, _)| *deck == DeckId(1)));
        assert!(col.presets_with_stale_fsrs_review_predictions()?.is_empty());
        assert!(
            presets_with_stale_fsrs_review_predictions_in_parts(3, &mut |step| { step(&mut col) })?
                .is_empty()
        );

        // a new review makes its preset stale again, and only its preset
        rated_card(&mut col, 0);
        assert_eq!(
            col.presets_with_stale_fsrs_review_predictions()?,
            vec![preset]
        );
        refresh(&mut col, preset)?;
        assert!(col.presets_with_stale_fsrs_review_predictions()?.is_empty());

        // so does a new selection of reviews
        let mut config = col.storage.get_deck_config(small_preset)?.unwrap();
        config.inner.param_search = "deck:small".to_string();
        col.storage.update_deck_conf(&config)?;
        assert_eq!(
            col.presets_with_stale_fsrs_review_predictions()?,
            vec![small_preset]
        );
        refresh(&mut col, small_preset)?;
        assert!(col.presets_with_stale_fsrs_review_predictions()?.is_empty());

        // and new parameters, whose save marks the preset's rows stale
        bump_params(&mut col, preset)?;
        col.mark_fsrs_predictions_stale(&[preset])?;
        assert_eq!(
            col.presets_with_stale_fsrs_review_predictions()?,
            vec![preset]
        );
        Ok(())
    }

    /// A row of the pass's own kind for every review in the collection.
    fn cover_every_review(col: &mut Collection) -> Result<()> {
        let reviews: Vec<i64> = col
            .storage
            .db
            .prepare("select id from revlog")?
            .query_map([], |row| row.get(0))?
            .collect::<std::result::Result<_, _>>()?;
        for review in reviews {
            cover(col, RevlogId(review))?;
        }
        Ok(())
    }

    fn move_deck(col: &mut Collection, deck: DeckId, preset: DeckConfigId) -> Result<()> {
        let mut moved = col.storage.get_deck(deck)?.unwrap();
        moved.normal_mut()?.config_id = preset.0;
        col.storage.update_deck(&moved)?;
        Ok(())
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready: the pass deletes a
    // stale preset's rows one bounded part at a time, with the collection
    // free between two parts, and the mark goes with the last part. Another
    // preset's rows stay.
    #[test]
    fn a_stale_presets_rows_go_one_bounded_part_at_a_time() -> Result<()> {
        let mut col = Collection::new();
        for _ in 0..4 {
            card_with_reviews(&mut col);
        }
        let other = DeckAdder::new("other")
            .with_config(|config| config.name = "Other".to_string())
            .add(&mut col);
        let other_review = rated_card_in(&mut col, other.id, 15);
        cover_every_review(&mut col)?;
        assert_eq!(fold_rows(&col), 13);
        let preset = DeckConfigId(1);
        col.mark_fsrs_predictions_stale(&[preset])?;

        let mut deleted_per_hold = vec![];
        let finished = delete_stale_fsrs_predictions_in_parts(preset, 2, &mut |step| {
            let before = fold_rows(&col);
            step(&mut col)?;
            deleted_per_hold.push(before - fold_rows(&col));
            Ok(())
        })?;

        assert!(finished);
        assert!(
            deleted_per_hold.len() > 1,
            "one part is not a bounded write"
        );
        assert!(
            deleted_per_hold.iter().all(|rows| *rows <= 2),
            "a part ran over: {deleted_per_hold:?}"
        );
        assert_eq!(deleted_per_hold.iter().sum::<usize>(), 12);
        // only the other preset's row is left, and the mark is gone
        let left: Vec<i64> = stored_rows(&col).into_iter().map(|row| row.0).collect();
        assert_eq!(left, vec![other_review.0]);
        assert!(col.storage.fsrs_prediction_stale_presets()?.is_empty());
        Ok(())
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready: a deck moved into the
    // preset while its rows are being deleted loses its rows too; the
    // deletion starts over with the preset's decks as they are now.
    #[test]
    fn a_deck_moved_in_during_the_deletion_loses_its_rows_too() -> Result<()> {
        let mut col = Collection::new();
        for _ in 0..4 {
            card_with_reviews(&mut col);
        }
        let other = DeckAdder::new("other")
            .with_config(|config| config.name = "Other".to_string())
            .add(&mut col);
        rated_card_in(&mut col, other.id, 15);
        cover_every_review(&mut col)?;
        let preset = DeckConfigId(1);
        col.mark_fsrs_predictions_stale(&[preset])?;

        let mut holds = 0;
        delete_stale_fsrs_predictions_in_parts(preset, 2, &mut |step| {
            holds += 1;
            if holds == 2 {
                move_deck(&mut col, other.id, preset)?;
            }
            step(&mut col)
        })?;

        assert_eq!(fold_rows(&col), 0);
        assert!(col.storage.fsrs_prediction_stale_presets()?.is_empty());
        Ok(())
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready: like a batch of the
    // write, a part of the deletion never touches another collection.
    #[test]
    fn the_deletion_never_touches_another_collection() -> Result<()> {
        let preset = DeckConfigId(1);
        let mut first = Collection::new();
        let mut second = Collection::new();
        for col in [&mut first, &mut second] {
            for _ in 0..4 {
                card_with_reviews(col);
            }
            cover_every_review(col)?;
            col.mark_fsrs_predictions_stale(&[preset])?;
        }

        let mut holds = 0;
        let finished = delete_stale_fsrs_predictions_in_parts(preset, 2, &mut |step| {
            holds += 1;
            // the profile switches after the first part
            if holds == 1 {
                step(&mut first)
            } else {
                step(&mut second)
            }
        })?;

        assert!(!finished);
        assert_eq!(holds, 2);
        // the first part only gathered the reviews
        assert_eq!(fold_rows(&first), 12);
        assert_eq!(fold_rows(&second), 12);
        assert_eq!(
            second.storage.fsrs_prediction_stale_presets()?,
            vec![preset]
        );
        Ok(())
    }

    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready: a preset marked stale
    // is stale whatever its rows cover, until its pass has run.
    #[test]
    fn a_marked_preset_is_stale_until_its_pass() -> Result<()> {
        let (mut col, other, covered) = collection_with_three_presets()?;
        let covered_preset = covered.config_id().unwrap();
        let mut expected = vec![DeckConfigId(1), other.config_id().unwrap()];
        expected.sort_unstable();
        assert_eq!(col.presets_with_stale_fsrs_review_predictions()?, expected);

        col.mark_fsrs_predictions_stale(&[covered_preset])?;
        expected.push(covered_preset);
        expected.sort_unstable();
        assert_eq!(col.presets_with_stale_fsrs_review_predictions()?, expected);
        assert_eq!(
            presets_with_stale_fsrs_review_predictions_in_parts(4, &mut |step| step(&mut col))?,
            expected
        );

        // its pass deletes the rows and drops the mark
        refresh(&mut col, covered_preset)?;
        assert!(col.storage.fsrs_prediction_stale_presets()?.is_empty());
        assert!(!col
            .presets_with_stale_fsrs_review_predictions()?
            .contains(&covered_preset));
        Ok(())
    }

    /// A pass that reads a preset while the user answers a card records
    /// nothing about the new review: the preset stays stale for it.
    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready
    #[test]
    fn a_review_after_the_read_is_not_recorded_as_uncoverable() -> Result<()> {
        let mut col = Collection::new();
        for _ in 0..8 {
            card_with_reviews(&mut col);
        }
        let preset = DeckConfigId(1);
        let read = col.fsrs_review_prediction_read(preset)?.expect("a read");
        let coverage = read.coverage.clone();
        let job = read.job().expect("a job");
        let rows = job.rows()?;
        let mut sizes = vec![];
        store_in_batches(&mut col, &job, &rows, rows.len(), &mut sizes)?;
        // answered after the read, before the record
        rated_card(&mut col, 0);
        col.record_fsrs_prediction_coverage(&coverage)?;
        assert_eq!(
            col.presets_with_stale_fsrs_review_predictions()?,
            vec![preset]
        );
        Ok(())
    }

    /// The folds train on the reviews the optimizer trains the preset on:
    /// no suspended card, and nothing before "Ignore reviews before".
    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready
    #[test]
    fn the_folds_train_on_the_optimizers_reviews() -> Result<()> {
        let mut col = Collection::new();
        // learned 40 and 20 days ago
        let cards: Vec<CardId> = (0..8)
            .map(|card| card_with_reviews_days_later(&mut col, DeckId(1), (card % 2) * 20))
            .collect();
        col.storage
            .db
            .execute("update cards set queue = -1 where id = ?", [cards[1].0])?;
        let preset = DeckConfigId(1);
        let mut config = col.storage.get_deck_config(preset)?.unwrap();
        // after the older cards' last review (30 days ago), before the newer
        // cards' first (20)
        config.inner.ignore_revlogs_before_date = chrono::Utc::now()
            .checked_sub_signed(chrono::Duration::days(25))
            .unwrap()
            .format("%Y-%m-%d")
            .to_string();
        col.storage.update_deck_conf(&config)?;

        let optimizer = |col: &mut Collection, search: &str, ignore_before| {
            col.prepare_compute_params(PrepareComputeParamsInput {
                search,
                ignore_revlogs_before: ignore_before,
                current_params: config.fsrs_params(),
                num_of_relearning_steps: config.inner.relearn_steps.len(),
                enable_scheduling_penalties: true,
            })
        };
        let prepared = optimizer(
            &mut col,
            &fsrs_optimizer_search(&config)?,
            ignore_revlogs_before_ms_from_config(&config)?,
        )?;
        let job = col
            .fsrs_review_prediction_read(preset)?
            .expect("a read")
            .job()
            .expect("a job");
        assert_eq!(
            job.context,
            FsrsReviewPredictionContext::from_prepared(&prepared)
        );
        // before the date, suspended, and a card that trains
        assert!(!prepared.item_card_ids.contains(&cards[0].0));
        assert!(!prepared.item_card_ids.contains(&cards[1].0));
        assert!(prepared.item_card_ids.contains(&cards[3].0));
        // the control: the whole preset, with every review, is another set
        let everything = optimizer(&mut col, &preset_search(&config.name), 0.into())?;
        assert_ne!(
            job.context,
            FsrsReviewPredictionContext::from_prepared(&everything)
        );
        Ok(())
    }

    /// A search filter that reaches another preset's cards trains the folds
    /// on them, but gives rows to the preset's own reviews only.
    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready
    #[test]
    fn a_search_filter_writes_rows_for_the_presets_own_reviews_only() -> Result<()> {
        let mut col = Collection::new();
        let other = DeckAdder::new("other")
            .with_config(|config| config.name = "Other".to_string())
            .add(&mut col);
        let mut own = HashSet::new();
        for _ in 0..8 {
            own.insert(card_with_reviews_in(&mut col, DeckId(1)));
            card_with_reviews_in(&mut col, other.id);
        }
        let preset = DeckConfigId(1);
        let mut config = col.storage.get_deck_config(preset)?.unwrap();
        config.inner.param_search = "deck:*".to_string();
        col.storage.update_deck_conf(&config)?;

        let job = col
            .fsrs_review_prediction_read(preset)?
            .expect("a read")
            .job()
            .expect("a job");
        let prepared = col.prepare_compute_params(PrepareComputeParamsInput {
            search: "deck:*",
            ignore_revlogs_before: 0.into(),
            current_params: config.fsrs_params(),
            num_of_relearning_steps: config.inner.relearn_steps.len(),
            enable_scheduling_penalties: true,
        })?;
        assert_eq!(
            job.context,
            FsrsReviewPredictionContext::from_prepared(&prepared)
        );
        let rows = job.rows()?;
        assert!(!rows.is_empty());
        let card_of = |review: RevlogId| -> CardId {
            col.storage
                .db
                .query_row("select cid from revlog where id = ?", [review.0], |row| {
                    row.get(0)
                })
                .unwrap()
        };
        for row in &rows {
            assert!(own.contains(&card_of(row.revlog_id)));
        }
        Ok(())
    }

    /// A measurement harness, not a test: how long the stale-preset read
    /// holds the collection with the query it replaced, in one piece, and
    /// read in parts, at most in one hold, in alternating pairs. One CSV line
    /// per pair: `pair,old_query_ms,longest_hold_ms,in_parts_total_ms`. Point
    /// `ANKI_STALE_PRESETS_BENCH_COL` at a COPY of a collection and run
    /// `cargo test -p anki --release bench_stale_presets_holds -- --ignored
    /// --nocapture`; `ANKI_STALE_PRESETS_BENCH_PAIRS` sets the pairs (100).
    #[test]
    #[ignore]
    fn bench_stale_presets_holds() -> Result<()> {
        use std::time::Instant;

        let path = std::env::var("ANKI_STALE_PRESETS_BENCH_COL")
            .expect("set ANKI_STALE_PRESETS_BENCH_COL to a copy of a collection");
        let pairs: usize = std::env::var("ANKI_STALE_PRESETS_BENCH_PAIRS")
            .map_or(100, |pairs| pairs.parse().unwrap());
        let mut col = crate::collection::CollectionBuilder::new(path).build()?;
        let ms = |duration: std::time::Duration| duration.as_secs_f64() * 1000.0;
        // the query before this change, led by the cards
        let old_query = |col: &mut Collection| -> Result<_> {
            let at = Instant::now();
            let uncovered: Vec<(DeckId, UncoveredReviews)> = col
                .storage
                .db
                .prepare(
                    "select c.did, count(*), max(r.id) from revlog r
                     join cards c on c.id = r.cid
                     where r.ease > 0
                       and not exists (
                           select 1 from retrievability_cache.search_stats_fsrs_review_retrievability t
                           where t.revlog_id = r.id and t.sample_role = 'validation_fold'
                       )
                     group by c.did",
                )?
                .query_and_then((), |row| {
                    Ok((
                        row.get(0)?,
                        UncoveredReviews {
                            count: row.get(1)?,
                            newest: row.get(2)?,
                        },
                    ))
                })?
                .collect::<Result<_>>()?;
            let stale = col.presets_of_uncovered_decks(uncovered)?;
            Ok((stale, ms(at.elapsed())))
        };
        let in_parts = |col: &mut Collection| -> Result<_> {
            let mut longest = 0f64;
            let at = Instant::now();
            let stale = presets_with_stale_fsrs_review_predictions_in_parts(
                STALE_PRESETS_PART_ROWS,
                &mut |step| {
                    let held = Instant::now();
                    let result = step(col);
                    longest = longest.max(ms(held.elapsed()));
                    result
                },
            )?;
            Ok((stale, longest, ms(at.elapsed())))
        };
        println!("pair,old_query_ms,longest_hold_ms,in_parts_total_ms");
        for pair in 0..pairs {
            let (old, parts) = if pair % 2 == 0 {
                let old = old_query(&mut col)?;
                (old, in_parts(&mut col)?)
            } else {
                let parts = in_parts(&mut col)?;
                (old_query(&mut col)?, parts)
            };
            assert_eq!(old.0, parts.0, "pair {pair}");
            println!("{pair},{:.2},{:.2},{:.2}", old.1, parts.1, parts.2);
        }
        Ok(())
    }

    /// A measurement harness, not a test: how long one preset's recompute
    /// holds the collection to read, with the old path (reviews, items and
    /// a clone of them, all held) and with the new read (reviews only), in
    /// alternating pairs, on the preset with the most reviews. One CSV line
    /// per pair: `pair,old_hold_ms,new_hold_ms,new_build_ms`. Point
    /// `ANKI_STALE_PRESETS_BENCH_COL` at a COPY of a collection and run
    /// `cargo test -p anki --release bench_prediction_job_read_holds --
    /// --ignored --nocapture`; `ANKI_STALE_PRESETS_BENCH_PAIRS` sets the
    /// pairs (100).
    #[test]
    #[ignore]
    fn bench_prediction_job_read_holds() -> Result<()> {
        use std::time::Instant;

        let path = std::env::var("ANKI_STALE_PRESETS_BENCH_COL")
            .expect("set ANKI_STALE_PRESETS_BENCH_COL to a copy of a collection");
        let pairs: usize = std::env::var("ANKI_STALE_PRESETS_BENCH_PAIRS")
            .map_or(100, |pairs| pairs.parse().unwrap());
        let mut col = crate::collection::CollectionBuilder::new(path).build()?;
        let ms = |duration: std::time::Duration| duration.as_secs_f64() * 1000.0;
        let mut biggest = (0, DeckConfigId(1));
        for config in col.storage.all_deck_config()? {
            let reviews = col
                .revlog_for_srs(preset_search(&config.name).as_str())?
                .len();
            biggest = biggest.max((reviews, config.id));
        }
        let preset = biggest.1;
        println!("preset {} with {} reviews", preset.0, biggest.0);
        // the path before this change, all of it with the collection held
        let old = |col: &mut Collection| -> Result<_> {
            let at = Instant::now();
            let config = col.storage.get_deck_config(preset)?.unwrap();
            let params = config.fsrs_params().to_vec();
            let prepared = col.prepare_compute_params(PrepareComputeParamsInput {
                search: &preset_search(&config.name),
                ignore_revlogs_before: config
                    .inner
                    .ignore_revlogs_before_date
                    .parse()
                    .unwrap_or(0.into()),
                current_params: &params,
                num_of_relearning_steps: config.inner.relearn_steps.len(),
                enable_scheduling_penalties: true,
            })?;
            let context = FsrsReviewPredictionContext::from_prepared(&prepared);
            let _key = col.fsrs_review_prediction_job_key(&config)?;
            Ok((context, ms(at.elapsed())))
        };
        let new = |col: &mut Collection| -> Result<_> {
            let at = Instant::now();
            let read = col.fsrs_review_prediction_read(preset)?.unwrap();
            let held = ms(at.elapsed());
            let at = Instant::now();
            let job = read.job().unwrap();
            Ok((job.context, held, ms(at.elapsed())))
        };
        println!("pair,old_hold_ms,new_hold_ms,new_build_ms");
        for pair in 0..pairs {
            let (old, new) = if pair % 2 == 0 {
                let old = old(&mut col)?;
                (old, new(&mut col)?)
            } else {
                let new = new(&mut col)?;
                (old(&mut col)?, new)
            };
            assert!(old.0 == new.0, "pair {pair}");
            println!("{pair},{:.2},{:.2},{:.2}", old.1, new.1, new.2);
        }
        Ok(())
    }

    /// A measurement harness, not a test: the longest batch hold and the
    /// whole write of the largest preset's rows, with batches of
    /// `PREDICTION_WRITE_BATCH_ROWS` against `ANKI_BATCH_BENCH_ROWS` rows, in
    /// alternating pairs. One CSV line per pair: `pair,current_longest_ms,
    /// candidate_longest_ms,current_total_ms,candidate_total_ms`.
    #[test]
    #[ignore]
    fn bench_prediction_write_batch_holds() -> Result<()> {
        use std::time::Instant;

        let path = std::env::var("ANKI_STALE_PRESETS_BENCH_COL")
            .expect("set ANKI_STALE_PRESETS_BENCH_COL to a copy of a collection");
        let candidate: usize =
            std::env::var("ANKI_BATCH_BENCH_ROWS").map_or(2_500, |rows| rows.parse().unwrap());
        let pairs: usize = std::env::var("ANKI_STALE_PRESETS_BENCH_PAIRS")
            .map_or(100, |pairs| pairs.parse().unwrap());
        let mut col = crate::collection::CollectionBuilder::new(path).build()?;
        let ms = |duration: std::time::Duration| duration.as_secs_f64() * 1000.0;
        let mut biggest = (0, DeckConfigId(1));
        for config in col.storage.all_deck_config()? {
            let reviews = col
                .revlog_for_srs(preset_search(&config.name).as_str())?
                .len();
            biggest = biggest.max((reviews, config.id));
        }
        let job = col
            .fsrs_review_prediction_read(biggest.1)?
            .and_then(FsrsReviewPredictionRead::job)
            .expect("a job");
        let rows = job.rows()?;
        println!("preset {} with {} rows", biggest.1 .0, rows.len());
        let write = |col: &mut Collection, batch: usize| -> Result<(f64, f64)> {
            let mut longest = 0f64;
            let at = Instant::now();
            store_fsrs_review_predictions_in_batches(&job, &rows, batch, |job, part, done| {
                let held = Instant::now();
                let outcome = col.store_fsrs_review_prediction_batch(job, part, done);
                longest = longest.max(ms(held.elapsed()));
                outcome
            })?;
            Ok((longest, ms(at.elapsed())))
        };
        println!(
            "pair,current_longest_ms,candidate_longest_ms,current_total_ms,candidate_total_ms"
        );
        for pair in 0..pairs {
            let (current, candidate) = if pair % 2 == 0 {
                let current = write(&mut col, PREDICTION_WRITE_BATCH_ROWS)?;
                (current, write(&mut col, candidate)?)
            } else {
                let candidate = write(&mut col, candidate)?;
                (write(&mut col, PREDICTION_WRITE_BATCH_ROWS)?, candidate)
            };
            println!(
                "{pair},{:.2},{:.2},{:.2},{:.2}",
                current.0, candidate.0, current.1, candidate.1
            );
        }
        Ok(())
    }

    /// How long the pass holds the collection while it deletes the rows of
    /// stale presets, on a copy of a real collection
    /// (`ANKI_STALE_DELETE_BENCH_COL`): the presets of
    /// `ANKI_STALE_DELETE_BENCH_PRESETS` (comma-separated ids) are marked,
    /// as a save that moves a deck between them marks them, and deleted
    /// part by part; the rows are put back between rounds. One CSV line per
    /// round and preset: `round,preset,parts,rows,longest_hold_ms,
    /// total_hold_ms,wall_ms`.
    #[test]
    #[ignore]
    fn bench_stale_delete_holds() -> Result<()> {
        use std::time::Instant;

        let path = std::env::var("ANKI_STALE_DELETE_BENCH_COL")
            .expect("set ANKI_STALE_DELETE_BENCH_COL to a copy of a collection");
        let presets: Vec<DeckConfigId> = std::env::var("ANKI_STALE_DELETE_BENCH_PRESETS")
            .expect("set ANKI_STALE_DELETE_BENCH_PRESETS")
            .split(',')
            .map(|id| DeckConfigId(id.trim().parse().unwrap()))
            .collect();
        let rounds: usize =
            std::env::var("ANKI_STALE_DELETE_BENCH_ROUNDS").map_or(10, |n| n.parse().unwrap());
        let mut col = crate::collection::CollectionBuilder::new(path).build()?;
        let ms = |duration: std::time::Duration| duration.as_secs_f64() * 1000.0;
        let decks = col.decks_of_presets(&presets)?;
        let mut ids = String::new();
        crate::storage::write_comma_separated_ids(&mut ids, decks.iter().map(|deck| deck.0));
        col.storage.db.execute_batch(&format!(
            "drop table if exists retrievability_cache.bench_stale_rows;
             create table retrievability_cache.bench_stale_rows as
                 select * from retrievability_cache.search_stats_fsrs_review_retrievability
                 where revlog_id in (select r.id from revlog r join cards c on c.id = r.cid
                                     where c.did in ({ids}) or c.odid in ({ids}));"
        ))?;
        println!("round,preset,parts,rows,longest_hold_ms,total_hold_ms,wall_ms");
        for round in 0..rounds {
            col.storage.db.execute_batch(
                "insert or ignore into retrievability_cache.search_stats_fsrs_review_retrievability
                     select * from retrievability_cache.bench_stale_rows;
                 pragma retrievability_cache.wal_checkpoint(truncate);",
            )?;
            col.mark_fsrs_predictions_stale(&presets)?;
            for preset in &presets {
                let before = fold_rows(&col);
                let (mut parts, mut longest, mut total) = (0, 0f64, 0f64);
                let mut holds = vec![];
                let at = Instant::now();
                delete_stale_fsrs_predictions_in_parts(
                    *preset,
                    PREDICTION_WRITE_BATCH_ROWS,
                    &mut |step| {
                        let held = Instant::now();
                        let result = step(&mut col);
                        let hold = ms(held.elapsed());
                        parts += 1;
                        holds.push(hold);
                        longest = longest.max(hold);
                        total += hold;
                        result
                    },
                )?;
                let wall = ms(at.elapsed());
                if std::env::var("ANKI_STALE_DELETE_BENCH_HOLDS").is_ok() {
                    let list: Vec<String> = holds.iter().map(|hold| format!("{hold:.0}")).collect();
                    println!("holds {}", list.join(" "));
                }
                println!(
                    "{round},{},{parts},{},{longest:.2},{total:.2},{wall:.2}",
                    preset.0,
                    before - fold_rows(&col)
                );
            }
        }
        Ok(())
    }

    /// The fields of a read of a preset, for comparing two reads.
    type ReadFields<'a> = (
        &'a FsrsReviewPredictionJobKey,
        &'a FsrsReviewPredictionJobKey,
        &'a str,
        i64,
        &'a [f32],
        &'a [RevlogEntry],
        &'a Option<HashSet<RevlogId>>,
        TimestampMillis,
        usize,
    );

    fn read_fields(read: &FsrsReviewPredictionRead) -> ReadFields<'_> {
        (
            &read.key,
            &read.coverage.key,
            read.coverage.selection.as_str(),
            read.coverage.newest_review,
            &read.params,
            &read.revlogs,
            &read.own_reviews,
            read.ignore_revlogs_before,
            read.num_relearning_steps,
        )
    }

    /// A preset's default decks and a second deck of it, and a preset whose
    /// search reaches cards of the first one: 9 cards in all.
    fn collection_for_reads_in_parts() -> Result<(Collection, DeckConfigId)> {
        let mut col = Collection::new();
        let second = DeckAdder::new("second").add(&mut col);
        let searching = DeckAdder::new("searching")
            .with_config(|config| config.name = "Searching".to_string())
            .add(&mut col);
        for later in 0..4 {
            card_with_reviews_days_later(&mut col, DeckId(1), later);
            card_with_reviews_days_later(&mut col, second.id, later);
        }
        card_with_reviews_in(&mut col, searching.id);
        let searching_preset = searching.config_id().unwrap();
        let mut config = col.storage.get_deck_config(searching_preset)?.unwrap();
        config.inner.param_search = "deck:*".to_string();
        col.storage.update_deck_conf(&config)?;
        Ok((col, searching_preset))
    }

    /// The collection is free between the parts of a preset's read, and the
    /// parts give the read of one piece, whatever their size: the same
    /// reviews in the same order, the same own reviews, key and coverage.
    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready
    #[test]
    fn a_preset_read_in_parts_is_the_read_in_one_piece() -> Result<()> {
        let (mut col, searching) = collection_for_reads_in_parts()?;
        for preset in [DeckConfigId(1), searching] {
            let whole = col.fsrs_review_prediction_read(preset)?.unwrap();
            assert!(!whole.revlogs.is_empty());
            let cards = col
                .cards_for_srs(
                    fsrs_optimizer_search(&col.storage.get_deck_config(preset)?.unwrap())?.as_str(),
                )?
                .unwrap()
                .len();
            for part_cards in [1, 2, 3, 7, 1_000] {
                let mut holds = 0;
                let in_parts =
                    fsrs_review_prediction_read_in_parts(preset, part_cards, &mut |step| {
                        holds += 1;
                        step(&mut col)
                    })?
                    .unwrap();
                assert_eq!(
                    read_fields(&in_parts),
                    read_fields(&whole),
                    "preset={preset:?} part_cards={part_cards}"
                );
                // the search, the parts, the finish: never one hold for all
                assert_eq!(holds, 1 + cards.div_ceil(part_cards) + 1);
            }
        }
        assert!(
            fsrs_review_prediction_read_in_parts(DeckConfigId(999), 2, &mut |step| step(&mut col))?
                .is_none()
        );
        Ok(())
    }

    /// A write between two parts would mix two collections in one read, so
    /// the read starts over; a collection that keeps changing is read in one
    /// piece. Either way the read is one read of the collection as it is at
    /// the end.
    #[test]
    fn a_write_between_the_parts_makes_the_preset_read_again() -> Result<()> {
        let (mut col, _) = collection_for_reads_in_parts()?;
        let preset = DeckConfigId(1);
        let mut holds = 0;
        let read = fsrs_review_prediction_read_in_parts(preset, 2, &mut |step| {
            holds += 1;
            if holds == 2 {
                // a card's new review, in a part the read has passed
                card_with_reviews_days_later(&mut col, DeckId(1), 10);
            }
            step(&mut col)
        })?
        .unwrap();
        let whole = col.fsrs_review_prediction_read(preset)?.unwrap();
        assert_eq!(read_fields(&read), read_fields(&whole));
        // the first read stopped at its first part; the second is whole:
        // the search, 9 cards in parts of 2, the finish
        assert_eq!(holds, 2 + (1 + 5 + 1));

        let mut holds = 0;
        let read = fsrs_review_prediction_read_in_parts(preset, 2, &mut |step| {
            holds += 1;
            rated_card(&mut col, 5 + holds);
            step(&mut col)
        })?
        .unwrap();
        let whole = col.fsrs_review_prediction_read(preset)?.unwrap();
        assert_eq!(read_fields(&read), read_fields(&whole));
        // three reads that stopped at their first part, then one piece
        assert_eq!(holds, 3 * 2 + 1);
        Ok(())
    }

    /// The coverage recorded in parts is the coverage recorded in one piece,
    /// whatever the size of the parts, and the collection is free between
    /// them.
    // Pins spec/ui.md#ui.stats-fsrs-predictions-ready
    #[test]
    fn coverage_recorded_in_parts_is_the_coverage_of_one_piece() -> Result<()> {
        let (mut col, other, _) = collection_with_three_presets()?;
        let second = DeckAdder::new("second").add(&mut col);
        for days_ago in [45, 35, 25] {
            rated_card_in(&mut col, second.id, days_ago);
        }
        for preset in [DeckConfigId(1), other.config_id().unwrap()] {
            let coverage = col.fsrs_review_prediction_read(preset)?.unwrap().coverage;
            col.record_fsrs_prediction_coverage(&coverage)?;
            let whole = col.storage.fsrs_prediction_coverage()?;
            assert!(!whole.is_empty());
            let cards: usize = coverage
                .key
                .decks
                .iter()
                .map(|deck| col.storage.all_cards_in_single_deck(*deck).unwrap().len())
                .sum();
            for part_cards in [1, 2, 3, 7, 1_000] {
                col.storage
                    .set_fsrs_prediction_coverage(&coverage.key.decks, preset, "", &[])?;
                assert_ne!(col.storage.fsrs_prediction_coverage()?, whole);
                let mut holds = 0;
                record_fsrs_prediction_coverage_in_parts(&coverage, part_cards, &mut |step| {
                    holds += 1;
                    step(&mut col)
                })?;
                assert_eq!(
                    col.storage.fsrs_prediction_coverage()?,
                    whole,
                    "preset={preset:?} part_cards={part_cards}"
                );
                // the check, the parts (one more when the last is full),
                // the record
                assert_eq!(holds, 1 + (cards / part_cards + 1) + 1);
            }
        }
        Ok(())
    }

    /// A write between two parts of the coverage count starts it over; a
    /// collection that keeps changing is counted in one piece. A preset
    /// saved since the pass read it records nothing.
    #[test]
    fn a_write_between_the_parts_makes_the_coverage_count_again() -> Result<()> {
        let (mut col, _, _) = collection_with_three_presets()?;
        let preset = DeckConfigId(1);
        let coverage = col.fsrs_review_prediction_read(preset)?.unwrap().coverage;
        let days_ago = std::cell::Cell::new(100);
        let review_now = |col: &mut Collection| {
            days_ago.set(days_ago.get() + 1);
            rated_card(col, days_ago.get());
        };

        let mut holds = 0;
        record_fsrs_prediction_coverage_in_parts(&coverage, 2, &mut |step| {
            holds += 1;
            if holds == 2 {
                review_now(&mut col);
            }
            step(&mut col)
        })?;
        let in_parts = col.storage.fsrs_prediction_coverage()?;
        col.record_fsrs_prediction_coverage(&coverage)?;
        assert_eq!(in_parts, col.storage.fsrs_prediction_coverage()?);
        // the first count stopped at its first part; the second is whole:
        // 6 cards in parts of 2 (one more, the last being full), the record
        assert_eq!(holds, 2 + (1 + 4 + 1));

        let mut holds = 0;
        record_fsrs_prediction_coverage_in_parts(&coverage, 2, &mut |step| {
            holds += 1;
            review_now(&mut col);
            step(&mut col)
        })?;
        let in_parts = col.storage.fsrs_prediction_coverage()?;
        col.record_fsrs_prediction_coverage(&coverage)?;
        assert_eq!(in_parts, col.storage.fsrs_prediction_coverage()?);
        assert_eq!(holds, 3 * 2 + 1);

        // saved since the read: nothing is recorded, in one hold
        col.storage
            .set_fsrs_prediction_coverage(&coverage.key.decks, preset, "", &[])?;
        let mut config = col.storage.get_deck_config(preset)?.unwrap();
        config.mtime_secs = TimestampSecs(config.mtime_secs.0 + 10);
        col.storage.update_deck_conf(&config)?;
        let mut holds = 0;
        record_fsrs_prediction_coverage_in_parts(&coverage, 2, &mut |step| {
            holds += 1;
            step(&mut col)
        })?;
        assert_eq!(holds, 1);
        assert!(col.storage.fsrs_prediction_coverage()?.is_empty());
        Ok(())
    }

    /// A measurement harness, not a test: every hold of one preset's pass
    /// (`refresh_fsrs_review_predictions_of_preset`) on the preset with the
    /// most reviews, in order. Prints the holds over 5 ms and the longest
    /// ones. Point `ANKI_STALE_PRESETS_BENCH_COL` at a COPY of a collection
    /// and run `cargo test -p anki --release bench_prediction_pass_holds --
    /// --ignored --nocapture`.
    #[test]
    #[ignore]
    fn bench_prediction_pass_holds() -> Result<()> {
        use std::time::Instant;

        let path = std::env::var("ANKI_STALE_PRESETS_BENCH_COL")
            .expect("set ANKI_STALE_PRESETS_BENCH_COL to a copy of a collection");
        let mut col = crate::collection::CollectionBuilder::new(path).build()?;
        let preset = match std::env::var("ANKI_BENCH_PRESET") {
            Ok(id) => DeckConfigId(id.parse().unwrap()),
            Err(_) => {
                let mut biggest = (0, DeckConfigId(1));
                for config in col.storage.all_deck_config()? {
                    let reviews = col
                        .revlog_for_srs(preset_search(&config.name).as_str())?
                        .len();
                    biggest = biggest.max((reviews, config.id));
                }
                biggest.1
            }
        };
        for round in 0..3 {
            let mut holds: Vec<f64> = vec![];
            let at = Instant::now();
            let written = refresh_fsrs_review_predictions_of_preset(
                preset,
                PREDICTION_WRITE_BATCH_ROWS,
                &mut |step| {
                    let held = Instant::now();
                    let result = step(&mut col);
                    holds.push(held.elapsed().as_secs_f64() * 1000.0);
                    result
                },
            )?;
            let over: Vec<String> = holds
                .iter()
                .enumerate()
                .filter(|(_, ms)| **ms > 5.0)
                .map(|(i, ms)| format!("{i}:{ms:.1}"))
                .collect();
            println!(
                "round {round} preset {} rows {written} holds {} total {:.0} ms; over 5 ms: {}",
                preset.0,
                holds.len(),
                at.elapsed().as_secs_f64() * 1000.0,
                over.join(" ")
            );
        }
        Ok(())
    }
}
