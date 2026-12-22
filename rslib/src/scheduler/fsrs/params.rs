// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use std::collections::HashMap;
use std::collections::HashSet;
use std::iter;
use std::path::Path;
use std::sync::atomic::AtomicBool;
use std::sync::atomic::AtomicUsize;
use std::sync::atomic::Ordering;
use std::sync::Arc;
use std::sync::Mutex;
use std::thread;
use std::time::Duration;

use anki_io::write_file;
use anki_proto::scheduler::ComputeFsrsParamsResponse;
use anki_proto::stats::revlog_entry;
use anki_proto::stats::Dataset;
use anki_proto::stats::DeckEntry;
use chrono::NaiveDate;
use chrono::NaiveTime;
use fsrs::compute_parameters;
use fsrs::evaluate_with_time_series_splits;
use fsrs::CombinedProgressState;
use fsrs::ComputeParametersInput;
use fsrs::ComputeParametersVersion;
use fsrs::FSRSItem;
use fsrs::FSRSReview;
use fsrs::ModelEvaluation;
use fsrs::FSRS;
use itertools::Itertools;
use prost::Message;
use rayon::prelude::*;

use crate::deckconfig::effective_fsrs7_params;
use crate::deckconfig::DeckConfigInner;
use crate::decks::immediate_parent_name;
use crate::prelude::*;
use crate::revlog::RevlogEntry;
use crate::revlog::RevlogReviewKind;
use crate::scheduler::fsrs::curve::Fsrs7Curve;
use crate::search::JoinSearches;
use crate::search::Negated;
use crate::search::Node;
use crate::search::SearchNode;
use crate::search::SortMode;
use crate::search::StateKind;
use crate::storage::FsrsReviewRetrievabilityCacheRow;
use crate::storage::FsrsReviewRetrievabilitySampleRole;

pub(crate) type Params = Vec<f32>;

const FSRS_VALIDATION_FOLDS: usize = 5;
/// Cards per call when the memory states of a replay are computed together.
/// The same size as the Total Knowledge replay uses.
const FSRS_MEMORY_STATE_BATCH: usize = 256;
const FSRS_CALIBRATION_PROGRESS_SCALE: usize = 1000;

pub(crate) fn ignore_revlogs_before_date_to_ms(
    ignore_revlogs_before_date: &String,
) -> Result<TimestampMillis> {
    Ok(match ignore_revlogs_before_date {
        s if s.is_empty() => 0,
        s => NaiveDate::parse_from_str(s.as_str(), "%Y-%m-%d")
            .or_else(|err| invalid_input!(err, "Error parsing date: {s}"))?
            .and_time(NaiveTime::from_hms_milli_opt(0, 0, 0, 0).unwrap())
            .and_utc()
            .timestamp_millis(),
    }
    .into())
}

pub(crate) fn ignore_revlogs_before_ms_from_config(config: &DeckConfig) -> Result<TimestampMillis> {
    ignore_revlogs_before_date_to_ms(&config.inner.ignore_revlogs_before_date)
}

/// The value a malformed "ignore reviews before" date is repaired to: the
/// Unix epoch. It is 0 ms, so it ignores no review, as an empty date does,
/// and it is the value the deck-options date field shows for an empty date
/// (spec sched.fsrs7-bad-ignore-before-date).
pub(crate) const IGNORE_NOTHING_DATE: &str = "1970-01-01";

/// Replaces an "ignore reviews before" date that is not empty and not a
/// valid `YYYY-MM-DD` date with [`IGNORE_NOTHING_DATE`], and logs it. True
/// if it changed the preset (spec sched.fsrs7-bad-ignore-before-date).
pub(crate) fn repair_ignore_revlogs_before_date(
    inner: &mut DeckConfigInner,
    preset_name: &str,
) -> bool {
    let Err(err) = ignore_revlogs_before_date_to_ms(&inner.ignore_revlogs_before_date) else {
        return false;
    };
    tracing::warn!(
        preset = preset_name,
        date = %inner.ignore_revlogs_before_date,
        ?err,
        "malformed \"ignore reviews before\" date repaired to {IGNORE_NOTHING_DATE}"
    );
    inner.ignore_revlogs_before_date = IGNORE_NOTHING_DATE.into();
    true
}

/// The "ignore reviews before" date of a card's preset for its memory state
/// (card info, answering a card without one): a malformed date that no
/// repair has reached yet reads as [`IGNORE_NOTHING_DATE`], the value the
/// repair writes, and is logged, so one bad preset field cannot fail the
/// card (spec sched.fsrs7-bad-ignore-before-date).
pub(crate) fn ignore_revlogs_before_ms_or_none(
    ignore_revlogs_before_date: &String,
    preset_name: &str,
) -> TimestampMillis {
    ignore_revlogs_before_date_to_ms(ignore_revlogs_before_date).unwrap_or_else(|err| {
        tracing::warn!(
            preset = preset_name,
            date = %ignore_revlogs_before_date,
            ?err,
            "malformed \"ignore reviews before\" date read as {IGNORE_NOTHING_DATE}"
        );
        ignore_revlogs_before_date_to_ms(&IGNORE_NOTHING_DATE.to_string())
            .expect("the epoch parses")
    })
}

/// The search a preset's FSRS-7 parameters are trained on: its search
/// filter when it has one, otherwise the preset's cards that are not
/// suspended. "Optimize All Presets", the automatic optimization and the
/// Stats validation folds all read their reviews with it.
pub(crate) fn fsrs_optimizer_search(config: &DeckConfig) -> Result<String> {
    Ok(if config.inner.param_search.trim().is_empty() {
        SearchNode::Preset(config.name.clone())
            .and(SearchNode::State(StateKind::Suspended).negated())
            .try_into_search()?
            .to_string()
    } else {
        config.inner.param_search.clone()
    })
}

pub struct ComputeParamsRequest<'t> {
    pub search: &'t str,
    pub ignore_revlogs_before_ms: TimestampMillis,
    pub current_preset: u32,
    pub total_presets: u32,
    pub current_params: &'t Params,
    pub num_of_relearning_steps: usize,
    pub health_check: bool,
    pub enable_scheduling_penalties: bool,
}

pub(crate) struct PreparedComputeParams {
    pub current_params: Params,
    pub num_of_relearning_steps: usize,
    pub enable_scheduling_penalties: bool,
    pub items: Vec<FSRSItem>,
    pub item_card_ids: Vec<i64>,
    pub item_revlog_ids: Vec<RevlogId>,
    pub fsrs_prediction_sources: Vec<FsrsReviewPredictionSource>,
    pub target_counts: TrainingTargetCounts,
}

pub(crate) struct PrepareComputeParamsInput<'a> {
    pub search: &'a str,
    pub ignore_revlogs_before: TimestampMillis,
    pub current_params: &'a [f32],
    pub num_of_relearning_steps: usize,
    pub enable_scheduling_penalties: bool,
}

#[derive(Default, Clone, Copy, Debug, PartialEq, Eq)]
pub enum ComputeParamsProgressPhase {
    #[default]
    OptimizingFsrsParams = 0,
}

pub(crate) struct FsrsReviewRetrievabilityProgress {
    training_progress: Arc<Mutex<CombinedProgressState>>,
    completed_validation_folds: Arc<AtomicUsize>,
}

/// r: retention
///
/// Fitted for FSRS-7 with same-day reviews included in `r` and `c`
/// (spec `sched.health-check-fsrs7-fit`):
/// <https://github.com/ankitects/anki/pull/5687#issuecomment-5821785780>
fn log_loss_adjustment(r: f32) -> f32 {
    0.5988 * (4. * r * (1. - r)).powf(0.7303)
}

/// r: retention
///
/// c: review count
///
/// Fitted for FSRS-7 with same-day reviews included in `r` and `c`
/// (spec `sched.health-check-fsrs7-fit`):
/// <https://github.com/ankitects/anki/pull/5687#issuecomment-5821785780>
fn rmse_adjustment(r: f32, c: u32) -> f32 {
    0.0072 / (r.powf(0.9034) - 1.1) + 0.1578 / ((c as f32 / 1000.).powf(0.6513) + 1.6275) + 0.0711
}

#[derive(Clone)]
struct TrainingItemsForFsrs {
    items: Vec<FSRSItem>,
    card_ids: Option<Vec<i64>>,
    revlog_ids: Option<Vec<RevlogId>>,
    prediction_sources: Vec<FsrsReviewPredictionSource>,
}

impl TrainingItemsForFsrs {
    fn with_card_and_revlog_ids(
        items: Vec<FSRSItem>,
        card_ids: Vec<i64>,
        revlog_ids: Vec<RevlogId>,
        prediction_sources: Vec<FsrsReviewPredictionSource>,
    ) -> Self {
        debug_assert_eq!(items.len(), card_ids.len());
        debug_assert_eq!(items.len(), revlog_ids.len());
        Self {
            items,
            card_ids: Some(card_ids),
            revlog_ids: Some(revlog_ids),
            prediction_sources,
        }
    }

    fn slice(&self, start: usize, end: usize) -> Self {
        Self {
            items: self.items[start..end].to_vec(),
            card_ids: self.card_ids.as_ref().map(|ids| ids[start..end].to_vec()),
            revlog_ids: self.revlog_ids.as_ref().map(|ids| ids[start..end].to_vec()),
            prediction_sources: Vec::new(),
        }
    }

    fn target_counts(&self) -> TrainingTargetCounts {
        training_target_counts_from_items(&self.items)
    }
}

#[derive(Clone)]
#[cfg_attr(test, derive(PartialEq, Debug))]
pub(crate) struct FsrsReviewPredictionSource {
    reviews: Vec<FSRSReview>,
    targets: Vec<(RevlogId, usize)>,
}

#[derive(Clone)]
#[cfg_attr(test, derive(PartialEq, Debug))]
pub(crate) struct FsrsReviewPredictionContext {
    items: Vec<FSRSItem>,
    card_ids: Vec<i64>,
    revlog_ids: Vec<RevlogId>,
    sources: Vec<FsrsReviewPredictionSource>,
    num_relearning_steps: usize,
    enable_scheduling_penalties: bool,
}

impl FsrsReviewPredictionContext {
    pub(crate) fn from_prepared(prepared: &PreparedComputeParams) -> Self {
        Self {
            items: prepared.items.clone(),
            card_ids: prepared.item_card_ids.clone(),
            revlog_ids: prepared.item_revlog_ids.clone(),
            sources: prepared.fsrs_prediction_sources.clone(),
            num_relearning_steps: prepared.num_of_relearning_steps,
            enable_scheduling_penalties: prepared.enable_scheduling_penalties,
        }
    }

    /// The context `from_prepared` gives for the same reviews, made from
    /// reviews `Collection::revlog_for_srs` has already read: the part of a
    /// recompute that needs no collection, and nothing cloned. None when no
    /// review gives an item.
    pub(crate) fn from_revlogs(
        revlogs: Vec<RevlogEntry>,
        ignore_revlogs_before: TimestampMillis,
        num_relearning_steps: usize,
        enable_scheduling_penalties: bool,
    ) -> Option<Self> {
        let TrainingItemsForFsrs {
            items,
            card_ids,
            revlog_ids,
            prediction_sources,
        } = fsrs_items_for_training(revlogs, ignore_revlogs_before);
        (!items.is_empty()).then(|| Self {
            items,
            card_ids: card_ids.unwrap_or_default(),
            revlog_ids: revlog_ids.unwrap_or_default(),
            sources: prediction_sources,
            num_relearning_steps,
            enable_scheduling_penalties,
        })
    }
}

fn has_long_term_target(item: &FSRSItem) -> bool {
    item.reviews
        .last()
        .is_some_and(|review| review.delta_t >= 1.0)
}

fn training_search<'a>(search: &'a str, search_for_training: Option<&'a str>) -> &'a str {
    match search_for_training.map(str::trim) {
        Some(non_empty) if !non_empty.is_empty() => non_empty,
        _ => search,
    }
}

fn uses_external_evaluation(training_search: &str, evaluation_search: &str) -> bool {
    training_search != evaluation_search
}

fn training_target_counts_from_items(items: &[FSRSItem]) -> TrainingTargetCounts {
    let total_targets = items.len();
    let long_term_targets = items
        .iter()
        .filter(|item| has_long_term_target(item))
        .count();
    let short_term_targets = total_targets.saturating_sub(long_term_targets);
    TrainingTargetCounts {
        total_targets,
        long_term_targets,
        short_term_targets,
    }
}

fn health_check_passed_for_evaluated_targets(eval: ModelEvaluation, items: &[FSRSItem]) -> bool {
    let fsrs_items = items.len() as u32;
    if fsrs_items == 0 {
        return false;
    }
    let passed = items
        .iter()
        .filter(|item| item.reviews.last().is_some_and(|review| review.rating > 1))
        .count() as f32;
    let r = passed / fsrs_items as f32;
    let adjusted_log_loss = eval.log_loss / log_loss_adjustment(r);
    let adjusted_rmse = eval.rmse_bins / rmse_adjustment(r, fsrs_items);
    // Thresholds fitted alongside the coefficients above (spec
    // `sched.health-check-fsrs7-fit`): ~5% of users are warned.
    adjusted_log_loss <= 1.08 || adjusted_rmse <= 1.34
}

fn time_series_split_items(
    sorted_items: TrainingItemsForFsrs,
    n_splits: usize,
) -> Vec<(TrainingItemsForFsrs, TrainingItemsForFsrs)> {
    let total_items = sorted_items.items.len();
    let segment_size = total_items / (n_splits + 1);
    if segment_size == 0 {
        return vec![];
    }
    (0..n_splits)
        .map(|i| {
            let test_start = (i + 1) * segment_size;
            let test_end = if i == n_splits - 1 {
                total_items
            } else {
                (i + 2) * segment_size
            };
            (
                sorted_items.slice(0, test_start),
                sorted_items.slice(test_start, test_end),
            )
        })
        .collect()
}

fn evaluate_from_training_to_external_targets(
    input: ComputeParametersInput,
    evaluation_set: Vec<FSRSItem>,
) -> Result<ModelEvaluation> {
    if input.train_set.is_empty() || evaluation_set.is_empty() {
        return Err(fsrs::FSRSError::NotEnoughData.into());
    }
    let parameters = compute_parameters(ComputeParametersInput {
        progress: None,
        ..input
    })?;
    Ok(FSRS::new(&parameters)?.evaluate(evaluation_set, |_| true)?)
}

/// Below this many items fsrs-rs does not train FSRS-7: it returns the
/// defaults (`training.rs`; FSRS-7 has no pre-training since fsrs-rs #462).
const FSRS_MIN_TRAINED_ITEMS: usize = 64;

/// Whether fsrs-rs returns values it did not train for these items: too few
/// of them, or every one a card's first long-term review. fsrs-rs trains
/// FSRS-7 on every item (no outlier filter since fsrs-rs #463), so this is
/// the crate's own test; the log-loss check of `params_to_keep` stays as a
/// guard.
fn fsrs_leaves_untrained(items: &[FSRSItem]) -> bool {
    items.len() < FSRS_MIN_TRAINED_ITEMS
        || items.iter().all(|item| item.long_term_review_cnt() == 1)
}

/// The parameters an optimize keeps (spec
/// deck-options.fsrs-optimize-keeps-better-params): the new ones only when
/// they predict the training reviews better, by log loss on the same items,
/// than the current ones. Trained parameters are never replaced by values
/// fsrs-rs did not train (a tiny training set), whatever their log loss on
/// that set.
fn params_to_keep(current: &[f32], new: Params, items: &[FSRSItem], card_ids: &[i64]) -> Params {
    let current = effective_fsrs7_params(current);
    if new == current || items.is_empty() {
        return current.to_vec();
    }
    if current != fsrs::DEFAULT_PARAMETERS.as_slice() && fsrs_leaves_untrained(items) {
        return current.to_vec();
    }
    let log_loss = |params: &[f32]| -> Option<f32> {
        let fsrs = FSRS::new(params).ok()?;
        let eval = if card_ids.len() == items.len() {
            fsrs.evaluate_with_card_ids(items.to_vec(), card_ids.to_vec(), |_| true)
        } else {
            fsrs.evaluate(items.to_vec(), |_| true)
        };
        eval.ok().map(|eval| eval.log_loss)
    };
    match (log_loss(current), log_loss(&new)) {
        (Some(current_loss), Some(new_loss)) if new_loss < current_loss => new,
        (None, Some(_)) => new,
        _ => current.to_vec(),
    }
}

fn fsrs7_compute_input(
    train_set: Vec<FSRSItem>,
    card_ids: Option<Vec<i64>>,
    progress: Option<Arc<Mutex<CombinedProgressState>>>,
    enable_scheduling_penalties: bool,
    num_relearning_steps: usize,
) -> ComputeParametersInput {
    ComputeParametersInput {
        training_config: None,
        train_set,
        card_ids,
        progress,
        enable_short_term: true,
        enable_sched_penalties: enable_scheduling_penalties,
        model_version: ComputeParametersVersion::Fsrs7,
        num_relearning_steps: Some(num_relearning_steps),
    }
}

pub(crate) fn compute_params_from_prepared(
    PreparedComputeParams {
        current_params,
        num_of_relearning_steps,
        enable_scheduling_penalties,
        items,
        item_card_ids,
        item_revlog_ids,
        fsrs_prediction_sources: _,
        target_counts: _,
    }: PreparedComputeParams,
    progress: Option<Arc<Mutex<CombinedProgressState>>>,
    health_check: bool,
) -> Result<ComputeFsrsParamsResponse> {
    let fsrs_items = items.len() as u32;
    if fsrs_items == 0 {
        return Ok(ComputeFsrsParamsResponse {
            params: current_params,
            fsrs_items,
            health_check_passed: None,
        });
    }

    let input = fsrs7_compute_input(
        items.clone(),
        Some(item_card_ids.clone()),
        progress.clone(),
        enable_scheduling_penalties,
        num_of_relearning_steps,
    );
    let params = params_to_keep(
        &current_params,
        compute_parameters(input)?,
        &items,
        &item_card_ids,
    );

    let health_check_items = TrainingItemsForFsrs::with_card_and_revlog_ids(
        items.clone(),
        item_card_ids.clone(),
        item_revlog_ids.clone(),
        Vec::new(),
    );
    let health_check_passed = if health_check && health_check_items.items.len() > 300 {
        evaluate_with_time_series_splits(
            fsrs7_compute_input(
                health_check_items.items.clone(),
                health_check_items.card_ids.clone(),
                None,
                enable_scheduling_penalties,
                num_of_relearning_steps,
            ),
            |_| true,
        )
        .ok()
        .map(|eval| health_check_passed_for_evaluated_targets(eval, &health_check_items.items))
    } else {
        None
    };

    Ok(ComputeFsrsParamsResponse {
        params,
        fsrs_items,
        health_check_passed,
    })
}

fn calibration_progress_total(total_validation_folds: usize) -> usize {
    (total_validation_folds * FSRS_CALIBRATION_PROGRESS_SCALE).max(1)
}

fn calibration_progress_current(
    completed_validation_folds: usize,
    total_validation_folds: usize,
    training_progress: &CombinedProgressState,
) -> usize {
    if total_validation_folds == 0 {
        return 0;
    }

    let completed = completed_validation_folds.min(total_validation_folds);
    let fold_current = training_progress.current();
    let fold_total = training_progress.total();
    let current_fold_progress = if completed == total_validation_folds || fold_total == 0 {
        0
    } else {
        (fold_current * FSRS_CALIBRATION_PROGRESS_SCALE / fold_total)
            .min(FSRS_CALIBRATION_PROGRESS_SCALE.saturating_sub(1))
    };
    completed * FSRS_CALIBRATION_PROGRESS_SCALE + current_fold_progress
}

impl Collection {
    /// Note this does not return an error if there are less than 400 items -
    /// the caller should instead check the fsrs_items count in the return
    /// value.
    pub fn compute_params(
        &mut self,
        request: ComputeParamsRequest,
    ) -> Result<ComputeFsrsParamsResponse> {
        let ComputeParamsRequest {
            search,
            ignore_revlogs_before_ms: ignore_revlogs_before,
            current_preset,
            total_presets,
            current_params,
            num_of_relearning_steps,
            health_check,
            enable_scheduling_penalties,
        } = request;

        self.clear_progress();
        let prepared = self.prepare_compute_params(PrepareComputeParamsInput {
            search,
            ignore_revlogs_before,
            current_params,
            num_of_relearning_steps,
            enable_scheduling_penalties,
        })?;

        if prepared.items.is_empty() {
            return Ok(ComputeFsrsParamsResponse {
                params: current_params.to_vec(),
                fsrs_items: 0,
                health_check_passed: None,
            });
        }
        // adapt the progress handler to our built-in progress handling

        let create_progress_thread = || -> Result<_> {
            let mut anki_progress = self.new_progress_handler::<ComputeParamsProgress>();
            anki_progress.update(false, |p| {
                p.current_preset = current_preset;
                p.total_presets = total_presets;
            })?;
            let progress = CombinedProgressState::new_shared();
            let progress2 = progress.clone();
            let progress_thread = thread::spawn(move || {
                let mut finished = false;
                while !finished {
                    thread::sleep(Duration::from_millis(100));
                    let mut guard = progress.lock().unwrap();
                    if let Err(_err) = anki_progress.update(false, |s| {
                        s.total_iterations = guard.total() as u32;
                        s.current_iteration = guard.current() as u32;
                        s.set_target_counts(prepared.target_counts);
                        finished = guard.finished();
                    }) {
                        guard.want_abort = true;
                        return;
                    }
                }
            });
            Ok((progress2, progress_thread))
        };

        let (progress, progress_thread) = create_progress_thread()?;
        let output = compute_params_from_prepared(prepared, Some(progress.clone()), health_check);
        progress_thread.join().ok();
        output
    }

    pub(crate) fn compute_fsrs_review_retrievability_calibration_cache(
        &mut self,
        params: &[f32],
        context: &FsrsReviewPredictionContext,
        include_validation_folds: bool,
    ) -> Result<u32> {
        self.clear_progress();
        let (progress, done, progress_thread) = self
            .create_fsrs_review_retrievability_progress_thread(context, include_validation_folds)?;
        let rows = fsrs_review_retrievability_cache_rows(
            params,
            context,
            include_validation_folds,
            Some(&progress),
        );
        done.store(true, Ordering::Release);
        progress_thread.join().ok();
        let rows = rows?;
        let stored = self
            .storage
            .set_fsrs_review_retrievability_predictions(&rows, "fsrs_calibration_recompute")?;
        tracing::debug!(
            predictions = stored,
            "stored FSRS review retrievability calibration cache"
        );
        Ok(stored as u32)
    }

    fn create_fsrs_review_retrievability_progress_thread(
        &self,
        context: &FsrsReviewPredictionContext,
        include_validation_folds: bool,
    ) -> Result<(
        FsrsReviewRetrievabilityProgress,
        Arc<AtomicBool>,
        thread::JoinHandle<()>,
    )> {
        let mut anki_progress = self.new_progress_handler::<ComputeParamsProgress>();
        let total_validation_folds = include_validation_folds as usize * FSRS_VALIDATION_FOLDS;
        let target_counts = training_target_counts_from_items(&context.items);
        let total_iterations = calibration_progress_total(total_validation_folds);
        anki_progress.update(false, |p| {
            p.current_iteration = 0;
            p.total_iterations = total_iterations as u32;
            p.set_target_counts(target_counts);
            p.current_preset = 1;
            p.total_presets = 1;
        })?;

        let progress = FsrsReviewRetrievabilityProgress {
            training_progress: CombinedProgressState::new_shared(),
            completed_validation_folds: Arc::new(AtomicUsize::new(0)),
        };
        let done = Arc::new(AtomicBool::new(false));
        let training_progress = progress.training_progress.clone();
        let completed_validation_folds = progress.completed_validation_folds.clone();
        let done_for_thread = done.clone();
        let progress_thread = thread::spawn(move || {
            while !done_for_thread.load(Ordering::Acquire) {
                thread::sleep(Duration::from_millis(100));
                let mut guard = training_progress.lock().unwrap();
                let current_iterations = calibration_progress_current(
                    completed_validation_folds.load(Ordering::Acquire),
                    total_validation_folds,
                    &guard,
                );
                if anki_progress
                    .update(false, |s| {
                        s.current_iteration = current_iterations as u32;
                        s.total_iterations = total_iterations as u32;
                    })
                    .is_err()
                {
                    guard.want_abort = true;
                    return;
                }
            }
        });
        Ok((progress, done, progress_thread))
    }

    pub(crate) fn prepare_compute_params(
        &mut self,
        input: PrepareComputeParamsInput<'_>,
    ) -> Result<PreparedComputeParams> {
        let PrepareComputeParamsInput {
            search,
            ignore_revlogs_before,
            current_params,
            num_of_relearning_steps,
            enable_scheduling_penalties,
        } = input;
        let revlogs = self.revlog_for_srs(search)?;
        Ok(prepared_compute_params(
            revlogs,
            ignore_revlogs_before,
            current_params,
            num_of_relearning_steps,
            enable_scheduling_penalties,
        ))
    }

    pub(crate) fn revlog_for_srs(
        &mut self,
        search: impl TryIntoSearch,
    ) -> Result<Vec<RevlogEntry>> {
        let search = search.try_into_search()?;
        // a whole-collection search can match revlog entries of deleted cards,
        // too
        if let Node::Group(nodes) = &search {
            if let &[Node::Search(SearchNode::WholeCollection)] = &nodes[..] {
                return self.storage.get_all_revlog_entries_in_card_order();
            }
        }
        self.search_cards_into_table(search, SortMode::NoOrder)?
            .col
            .storage
            .get_revlog_entries_for_searched_cards_in_card_order()
    }

    /// The cards whose reviews `revlog_for_srs` reads for `search`, in
    /// ascending order: their entries, card after card, are its result. None
    /// for a whole-collection search, which also reads the entries of
    /// deleted cards.
    pub(crate) fn cards_for_srs(
        &mut self,
        search: impl TryIntoSearch,
    ) -> Result<Option<Vec<CardId>>> {
        let search = search.try_into_search()?;
        if let Node::Group(nodes) = &search {
            if let &[Node::Search(SearchNode::WholeCollection)] = &nodes[..] {
                return Ok(None);
            }
        }
        let mut cards = self.search_cards(search, SortMode::NoOrder)?;
        cards.sort_unstable();
        Ok(Some(cards))
    }

    /// Used for exporting revlogs for algorithm research.
    pub fn export_dataset(&mut self, min_entries: usize, target_path: &Path) -> Result<()> {
        let revlog_entries = self.storage.get_revlog_entries_for_export_dataset()?;
        if revlog_entries.len() < min_entries {
            return Err(AnkiError::FsrsInsufficientData);
        }
        let revlogs = revlog_entries
            .into_iter()
            .map(revlog_entry_to_proto)
            .collect_vec();
        let cards = self.storage.get_all_card_entries()?;

        let decks_map = self.storage.get_decks_map()?;
        let deck_name_to_id: HashMap<String, DeckId> = decks_map
            .into_iter()
            .map(|(id, deck)| (deck.name.to_string(), id))
            .collect();

        let decks = self
            .storage
            .get_all_decks()?
            .into_iter()
            .filter_map(|deck| {
                if let Some(preset_id) = deck.config_id().map(|id| id.0) {
                    let parent_id = immediate_parent_name(&deck.name.to_string())
                        .and_then(|parent_name| deck_name_to_id.get(parent_name))
                        .map(|id| id.0)
                        .unwrap_or(0);
                    Some(DeckEntry {
                        id: deck.id.0,
                        parent_id,
                        preset_id,
                    })
                } else {
                    None
                }
            })
            .collect_vec();
        let next_day_at = self.timing_today()?.next_day_at.0;
        let dataset = Dataset {
            revlogs,
            cards,
            decks,
            next_day_at,
        };
        let data = dataset.encode_to_vec();
        write_file(target_path, data)?;
        Ok(())
    }

    #[allow(clippy::too_many_arguments)]
    pub fn evaluate_params(
        &mut self,
        search: &str,
        search_for_training: Option<&str>,
        ignore_revlogs_before: TimestampMillis,
        num_of_relearning_steps: usize,
        enable_scheduling_penalties: bool,
    ) -> Result<ModelEvaluation> {
        let training_search = training_search(search, search_for_training);
        let training_revlogs = self.revlog_for_srs(training_search)?;
        let evaluation_revlogs = if training_search == search {
            training_revlogs.clone()
        } else {
            self.revlog_for_srs(search)?
        };
        let training_items = fsrs_items_for_training(training_revlogs, ignore_revlogs_before);
        let evaluation_items = fsrs_items_for_training(evaluation_revlogs, ignore_revlogs_before);
        let target_counts = evaluation_items.target_counts();
        let mut anki_progress = self.new_progress_handler::<ComputeParamsProgress>();
        anki_progress.state.set_target_counts(target_counts);
        // Ensure UI receives review counts even in paths that don't emit
        // per-fold progress.
        let _ = anki_progress.update(false, |_| {});

        let eval = if uses_external_evaluation(training_search, search) {
            evaluate_from_training_to_external_targets(
                fsrs7_compute_input(
                    training_items.items,
                    training_items.card_ids,
                    None,
                    enable_scheduling_penalties,
                    num_of_relearning_steps,
                ),
                evaluation_items.items,
            )?
        } else {
            evaluate_with_time_series_splits(
                fsrs7_compute_input(
                    evaluation_items.items,
                    evaluation_items.card_ids,
                    None,
                    enable_scheduling_penalties,
                    num_of_relearning_steps,
                ),
                |ip| {
                    anki_progress
                        .update(false, |p| {
                            p.total_iterations = ip.total as u32;
                            p.current_iteration = ip.current as u32;
                        })
                        .is_ok()
                },
            )?
        };
        Ok(eval)
    }

    pub fn evaluate_params_legacy(
        &mut self,
        params: &Params,
        search: &str,
        ignore_revlogs_before: TimestampMillis,
    ) -> Result<ModelEvaluation> {
        let mut anki_progress = self.new_progress_handler::<ComputeParamsProgress>();
        let guard = self.search_cards_into_table(search, SortMode::NoOrder)?;
        let revlogs: Vec<RevlogEntry> = guard
            .col
            .storage
            .get_revlog_entries_for_searched_cards_in_card_order()?;
        let items = fsrs_items_for_training(revlogs, ignore_revlogs_before);
        let target_counts = items.target_counts();
        anki_progress.state.set_target_counts(target_counts);
        let fsrs = FSRS::new(effective_fsrs7_params(params))?;
        Ok(fsrs.evaluate(items.items, |ip| {
            anki_progress
                .update(false, |p| {
                    p.total_iterations = ip.total as u32;
                    p.current_iteration = ip.current as u32;
                })
                .is_ok()
        })?)
    }
}

#[derive(Default, Clone, Copy, Debug)]
pub struct ComputeParamsProgress {
    pub current_iteration: u32,
    pub total_iterations: u32,
    /// Total training targets used by optimizer (long-term + same-day)
    pub reviews: u32,
    /// Targets where delta_t >= 1 day
    pub long_term_reviews: u32,
    /// Targets where delta_t < 1 day
    pub short_term_reviews: u32,
    /// Only used in 'compute all params' case
    pub current_preset: u32,
    /// Only used in 'compute all params' case
    pub total_presets: u32,
    pub phase: ComputeParamsProgressPhase,
}

impl ComputeParamsProgress {
    fn set_target_counts(&mut self, counts: TrainingTargetCounts) {
        self.reviews = counts.total_targets as u32;
        self.long_term_reviews = counts.long_term_targets as u32;
        self.short_term_reviews = counts.short_term_targets as u32;
    }
}

#[derive(Default, Clone, Debug)]
pub struct ComputeAllParamsProgress {
    pub current_iteration: u32,
    pub total_iterations: u32,
    pub presets: Vec<ComputeAllParamsPresetProgress>,
}

#[derive(Default, Clone, Debug)]
pub struct ComputeAllParamsPresetProgress {
    pub name: String,
    pub current_iteration: u32,
    pub total_iterations: u32,
    pub reviews: u32,
    pub long_term_reviews: u32,
    pub short_term_reviews: u32,
    pub finished: bool,
    pub skipped: bool,
    pub phase: ComputeParamsProgressPhase,
}

/// [`Collection::prepare_compute_params`] from the reviews its search has
/// read: needs no collection.
pub(crate) fn prepared_compute_params(
    revlogs: Vec<RevlogEntry>,
    ignore_revlogs_before: TimestampMillis,
    current_params: &[f32],
    num_of_relearning_steps: usize,
    enable_scheduling_penalties: bool,
) -> PreparedComputeParams {
    let training_items = fsrs_items_for_training(revlogs, ignore_revlogs_before);
    let target_counts = training_items.target_counts();
    let TrainingItemsForFsrs {
        items,
        card_ids,
        revlog_ids,
        prediction_sources,
    } = training_items;
    PreparedComputeParams {
        current_params: current_params.to_vec(),
        num_of_relearning_steps,
        enable_scheduling_penalties,
        items,
        item_card_ids: card_ids.unwrap_or_default(),
        item_revlog_ids: revlog_ids.unwrap_or_default(),
        fsrs_prediction_sources: prediction_sources,
        target_counts,
    }
}

#[derive(Default, Clone, Copy, Debug)]
pub(crate) struct TrainingTargetCounts {
    pub total_targets: usize,
    pub long_term_targets: usize,
    pub short_term_targets: usize,
}

/// Convert a series of revlog entries sorted by card id into FSRS items.
fn fsrs_items_for_training(
    revlogs: Vec<RevlogEntry>,
    review_revlogs_before: TimestampMillis,
) -> TrainingItemsForFsrs {
    let mut prediction_sources = Vec::new();
    let mut revlogs = revlogs
        .into_iter()
        .chunk_by(|r| r.cid)
        .into_iter()
        .filter_map(|(cid, entries)| {
            reviews_for_fsrs(entries.collect(), true, review_revlogs_before).map(|reviews| {
                if let Some(source) =
                    fsrs_prediction_source_from_filtered_revlogs(&reviews.filtered_revlogs)
                {
                    prediction_sources.push(source);
                }
                reviews
                    .fsrs_items
                    .into_iter()
                    .map(move |(revlog_id, item)| (revlog_id, cid, item))
            })
        })
        .flatten()
        .collect_vec();
    // Sort by RevlogId
    revlogs.sort_by_key(|(revlog_id, _, _)| revlog_id.0);
    let (revlog_ids, card_items): (Vec<_>, Vec<_>) = revlogs
        .into_iter()
        .map(|(revlog_id, card_id, item)| (revlog_id, (card_id.0, item)))
        .unzip();
    let (card_ids, items) = card_items.into_iter().unzip();
    TrainingItemsForFsrs::with_card_and_revlog_ids(items, card_ids, revlog_ids, prediction_sources)
}

fn fsrs_review(entry: &RevlogEntry, delta_t: f32) -> FSRSReview {
    FSRSReview {
        rating: entry.button_chosen as u32,
        delta_t,
    }
}

fn fsrs_prediction_source_from_filtered_revlogs(
    entries: &[RevlogEntry],
) -> Option<FsrsReviewPredictionSource> {
    let delta_ts = fsrs_review_delta_ts(entries);
    let reviews = entries
        .iter()
        .zip(delta_ts.iter())
        .map(|(entry, &delta_t)| fsrs_review(entry, delta_t))
        .collect_vec();
    let targets = entries
        .iter()
        .enumerate()
        .skip(1)
        .map(|(idx, entry)| (entry.id, idx))
        .collect_vec();

    (!targets.is_empty()).then_some(FsrsReviewPredictionSource { reviews, targets })
}

pub(crate) fn fsrs_review_retrievability_cache_rows(
    params: &[f32],
    context: &FsrsReviewPredictionContext,
    include_validation_folds: bool,
    progress: Option<&FsrsReviewRetrievabilityProgress>,
) -> Result<Vec<FsrsReviewRetrievabilityCacheRow>> {
    let mut rows =
        fsrs_review_retrievability_predictions_for_targets(params, &context.sources, None)?
            .into_iter()
            .map(|(revlog_id, prediction)| FsrsReviewRetrievabilityCacheRow {
                revlog_id,
                prediction,
                sample_role: FsrsReviewRetrievabilitySampleRole::FinalFit,
                fold_index: -1,
            })
            .collect_vec();
    if fsrs_review_retrievability_progress_wants_abort(progress) {
        return Err(AnkiError::Interrupted);
    }
    if include_validation_folds {
        match fsrs_validation_retrievability_cache_rows(context, progress) {
            Ok(validation_rows) => rows.extend(validation_rows),
            Err(AnkiError::Interrupted) => return Err(AnkiError::Interrupted),
            Err(err) => tracing::debug!(?err, "failed to compute FSRS validation cache rows"),
        }
    }
    Ok(rows)
}

fn fsrs_review_retrievability_predictions_for_targets(
    params: &[f32],
    sources: &[FsrsReviewPredictionSource],
    target_revlog_ids: Option<&HashSet<RevlogId>>,
) -> Result<Vec<(RevlogId, f32)>> {
    if sources.is_empty() {
        return Ok(Vec::new());
    }

    // FSRS-7 only (spec sched.fsrs7-only): the fsrs crate runs FSRS-6 for 0,
    // 17, 19 or 21 values
    let params = effective_fsrs7_params(params);
    // one model for every review (see `Fsrs7Curve`); FSRS-7 parameters only,
    // anything else goes through `FSRS::new` below
    let curve = Fsrs7Curve::new(params);
    // Only the cards that hold a wanted rating are replayed, shortest
    // history first so that a batch pads little.
    let mut wanted: Vec<&FsrsReviewPredictionSource> = sources
        .iter()
        .filter(|source| {
            target_revlog_ids.map_or(true, |ids| {
                source
                    .targets
                    .iter()
                    .any(|(revlog_id, _)| ids.contains(revlog_id))
            })
        })
        .collect();
    wanted.sort_unstable_by_key(|source| source.reviews.len());

    // Cards are independent, so the batches run in parallel; each worker
    // builds its own model, as the Total Knowledge replay does.
    let per_batch: Vec<Vec<(RevlogId, f32)>> = wanted
        .par_chunks(FSRS_MEMORY_STATE_BATCH)
        .map_init(
            || FSRS::new(params).ok(),
            |fsrs, batch| {
                let Some(fsrs) = fsrs.as_ref() else {
                    return Ok(Vec::new());
                };
                let items = batch
                    .iter()
                    .map(|source| FSRSItem {
                        reviews: source.reviews.clone(),
                    })
                    .collect();
                let states = fsrs.historical_memory_state_batch(items, None)?;
                let mut predictions = Vec::new();
                for (source, memory_states) in batch.iter().zip(states) {
                    for &(revlog_id, review_index) in &source.targets {
                        if target_revlog_ids.is_some_and(|ids| !ids.contains(&revlog_id)) {
                            continue;
                        }
                        let Some(previous_state) = review_index
                            .checked_sub(1)
                            .and_then(|index| memory_states.get(index))
                        else {
                            continue;
                        };
                        let Some(review) = source.reviews.get(review_index) else {
                            continue;
                        };
                        let prediction = curve
                            .as_ref()
                            .and_then(|curve| curve.retrievability(*previous_state, review.delta_t))
                            .unwrap_or_else(|| {
                                fsrs.current_retrievability(*previous_state, review.delta_t)
                            });
                        if prediction.is_finite() && (0.0..=1.0).contains(&prediction) {
                            predictions.push((revlog_id, prediction));
                        }
                    }
                }
                Ok(predictions)
            },
        )
        .collect::<Result<Vec<_>>>()?;

    Ok(per_batch.into_iter().flatten().collect())
}

fn fsrs_review_retrievability_progress_wants_abort(
    progress: Option<&FsrsReviewRetrievabilityProgress>,
) -> bool {
    progress.is_some_and(|progress| progress.training_progress.lock().unwrap().want_abort)
}

fn fsrs_validation_retrievability_cache_rows(
    context: &FsrsReviewPredictionContext,
    progress: Option<&FsrsReviewRetrievabilityProgress>,
) -> Result<Vec<FsrsReviewRetrievabilityCacheRow>> {
    if context.items.is_empty() || context.sources.is_empty() {
        return Ok(Vec::new());
    }
    let splits = time_series_split_items(
        TrainingItemsForFsrs::with_card_and_revlog_ids(
            context.items.clone(),
            context.card_ids.clone(),
            context.revlog_ids.clone(),
            Vec::new(),
        ),
        FSRS_VALIDATION_FOLDS,
    );
    if splits.is_empty() {
        return Ok(Vec::new());
    }

    let mut rows = Vec::new();
    for (fold_index, (train_items, test_items)) in splits.into_iter().enumerate() {
        if let Some(progress) = progress {
            progress
                .completed_validation_folds
                .store(fold_index, Ordering::Release);
        }
        if fsrs_review_retrievability_progress_wants_abort(progress) {
            return Err(AnkiError::Interrupted);
        }
        let Some(test_revlog_ids) = test_items.revlog_ids else {
            continue;
        };
        let parameters = match compute_parameters(fsrs7_compute_input(
            train_items.items,
            train_items.card_ids,
            progress.map(|progress| progress.training_progress.clone()),
            context.enable_scheduling_penalties,
            context.num_relearning_steps,
        )) {
            Ok(parameters) => parameters,
            Err(fsrs::FSRSError::Interrupted) => return Err(AnkiError::Interrupted),
            Err(err) => {
                tracing::debug!(?err, fold_index, "skipping FSRS validation cache fold");
                continue;
            }
        };
        let target_revlog_ids = test_revlog_ids.into_iter().collect::<HashSet<_>>();
        let predictions = match fsrs_review_retrievability_predictions_for_targets(
            &parameters,
            &context.sources,
            Some(&target_revlog_ids),
        ) {
            Ok(predictions) => predictions,
            Err(err) => {
                tracing::debug!(
                    ?err,
                    fold_index,
                    "skipping FSRS validation cache fold predictions"
                );
                continue;
            }
        };
        rows.extend(predictions.into_iter().map(|(revlog_id, prediction)| {
            FsrsReviewRetrievabilityCacheRow {
                revlog_id,
                prediction,
                sample_role: FsrsReviewRetrievabilitySampleRole::ValidationFold,
                fold_index: fold_index as i32,
            }
        }));
        if let Some(progress) = progress {
            progress
                .completed_validation_folds
                .store(fold_index + 1, Ordering::Release);
        }
    }
    Ok(rows)
}

pub(crate) struct ReviewsForFsrs {
    /// The revlog entries that remain after filtering (e.g. excluding
    /// review entries prior to a card being reset).
    pub filtered_revlogs: Vec<RevlogEntry>,
    /// FSRS items derived from the filtered revlogs.
    pub fsrs_items: Vec<(RevlogId, FSRSItem)>,
    /// True if there is enough history to derive memory state from history
    /// alone. If false, memory state will be derived from SM2.
    pub revlogs_complete: bool,
}

/// Filter out unwanted revlog entries, then create a series of FSRS items for
/// training/memory state calculation.
///
/// Filtering consists of removing revlog entries before the supplied timestamp,
/// and removing items such as reviews that happened prior to a card being reset
/// to new.
pub(crate) fn reviews_for_fsrs(
    mut entries: Vec<RevlogEntry>,
    training: bool,
    ignore_revlogs_before: TimestampMillis,
) -> Option<ReviewsForFsrs> {
    let mut first_of_last_learn_entries = None;
    let mut first_user_grade_idx = None;
    let mut revlogs_complete = false;
    // Working backwards from the latest review...
    for (index, entry) in entries.iter().enumerate().rev() {
        if entry.is_cramming() {
            continue;
        }
        // For incomplete review histories, initial memory state is based on the
        // first user-graded review after the cutoff date with interval
        // >= 1d.
        let within_cutoff = entry.id.0 > ignore_revlogs_before.0;
        let user_graded = entry.has_rating();
        let interday = entry.interval >= 1 || entry.interval <= -86400;
        if user_graded && within_cutoff && interday {
            first_user_grade_idx = Some(index);
        }

        if user_graded && entry.review_kind == RevlogReviewKind::Learning {
            first_of_last_learn_entries = Some(index);
            revlogs_complete = true;
        } else if entry.is_reset() {
            // Ignore entries prior to a `Reset` if a learning step has come
            // after, but consider revlogs complete.
            if first_of_last_learn_entries.is_some() {
                revlogs_complete = true;
                break;
            // Ignore entries prior to a `Reset` if the user has graded a card
            // after the reset.
            } else if first_user_grade_idx.is_some() {
                revlogs_complete = false;
                break;
            // User has not graded the card since it was reset, so all history
            // filtered out.
            } else {
                return None;
            }
        // Previous versions of Anki didn't add a revlog entry when the card was
        // reset.
        } else if first_of_last_learn_entries.is_some() {
            break;
        }
    }
    if training {
        // While training, ignore the entire card if the first learning step of
        // the last group of learning steps is before the
        // ignore_revlogs_before date
        if let Some(idx) = first_of_last_learn_entries {
            if entries[idx].id.0 < ignore_revlogs_before.0 {
                return None;
            }
        }
    } else {
        // While reviewing, if the first learning step is before the ignore
        // date, we ignore it, and will fall back on SM2 info and the
        // last user grade below.
        if let Some(idx) = first_of_last_learn_entries {
            if entries[idx].id.0 < ignore_revlogs_before.0 && idx < entries.len() - 1 {
                revlogs_complete = false;
                first_of_last_learn_entries = None;
            }
        }
    }
    let start = if let Some(idx) = first_of_last_learn_entries {
        idx
    } else if training {
        // when training, we ignore cards that don't have any learning steps
        return None;
    } else {
        // if no valid user grades were found, ignore the card.
        first_user_grade_idx?
    };
    if start > 0 {
        entries.drain(..start);
    }

    // Filter out unwanted entries
    entries.retain(|entry| entry.has_rating_and_affects_scheduling());

    let delta_ts = fsrs_review_delta_ts(&entries);

    let items = if training {
        // Convert the remaining entries into separate FSRSItems, where each
        // item contains all reviews done until then.
        let mut items = Vec::with_capacity(entries.len());
        let mut current_reviews = Vec::with_capacity(entries.len());
        for (idx, (entry, &delta_t)) in entries.iter().zip(delta_ts.iter()).enumerate() {
            current_reviews.push(fsrs_review(entry, delta_t));
            // FSRS-7 trains on same-day reviews too (spec sched.fsrs7-only)
            if idx >= 1 {
                items.push((
                    entry.id,
                    FSRSItem {
                        reviews: current_reviews.clone(),
                    },
                ));
            }
        }
        items
    } else {
        // When not training, we only need the final FSRS item, which represents
        // the complete history of the card. This avoids expensive clones in a
        // loop.
        let reviews = entries
            .iter()
            .zip(delta_ts.iter())
            .map(|(entry, &delta_t)| fsrs_review(entry, delta_t))
            .collect();
        let last_entry = entries.last().unwrap();

        vec![(last_entry.id, FSRSItem { reviews })]
    };

    if items.is_empty() {
        None
    } else {
        Some(ReviewsForFsrs {
            fsrs_items: items,
            revlogs_complete,
            filtered_revlogs: entries,
        })
    }
}

/// The elapsed time before each review, in fractional days from the revlog
/// millisecond ids: FSRS-7's input (spec sched.fsrs7-fractional-elapsed-time).
fn fsrs_review_delta_ts(entries: &[RevlogEntry]) -> Vec<f32> {
    iter::once(0.0f32)
        .chain(entries.iter().tuple_windows().map(|(previous, current)| {
            current.id.0.saturating_sub(previous.id.0).max(1) as f32 / 86_400_000.0
        }))
        .collect_vec()
}

fn revlog_entry_to_proto(e: RevlogEntry) -> anki_proto::stats::RevlogEntry {
    anki_proto::stats::RevlogEntry {
        id: e.id.0,
        cid: e.cid.0,
        usn: 0,
        button_chosen: e.button_chosen as u32,
        interval: e.interval,
        last_interval: e.last_interval,
        ease_factor: e.ease_factor,
        taken_millis: e.taken_millis,
        review_kind: match e.review_kind {
            RevlogReviewKind::Learning => revlog_entry::ReviewKind::Learning,
            RevlogReviewKind::Review => revlog_entry::ReviewKind::Review,
            RevlogReviewKind::Relearning => revlog_entry::ReviewKind::Relearning,
            RevlogReviewKind::Filtered => revlog_entry::ReviewKind::Filtered,
            RevlogReviewKind::Manual => revlog_entry::ReviewKind::Manual,
            RevlogReviewKind::Rescheduled => revlog_entry::ReviewKind::Rescheduled,
        } as i32,
    }
}

#[cfg(test)]
pub(crate) mod tests {
    use std::path::Path;
    use std::path::PathBuf;
    use std::time::Instant;

    use rusqlite::params;
    use tempfile::tempdir;
    use tempfile::TempDir;

    use super::*;
    use crate::collection::Collection;
    use crate::collection::CollectionBuilder;

    const FSRS_REVIEW_RETRIEVABILITY_CACHE_TABLE_FOR_BENCH: &str =
        "search_stats_fsrs_review_retrievability";

    const NEXT_DAY_AT: TimestampSecs = TimestampSecs(86400 * 1000);

    fn days_ago_ms(days_ago: i64) -> TimestampMillis {
        ((NEXT_DAY_AT.0 - days_ago * 86400) * 1000).into()
    }

    pub(crate) fn revlog(review_kind: RevlogReviewKind, days_ago: i64) -> RevlogEntry {
        let button_chosen = match review_kind {
            RevlogReviewKind::Manual | RevlogReviewKind::Rescheduled => 0,
            _ => 3,
        };
        RevlogEntry {
            review_kind,
            id: days_ago_ms(days_ago).into(),
            button_chosen,
            interval: 1,
            ..Default::default()
        }
    }

    fn revlog_for_card(cid: i64, review_kind: RevlogReviewKind, days_ago: i64) -> RevlogEntry {
        RevlogEntry {
            cid: CardId(cid),
            ..revlog(review_kind, days_ago)
        }
    }

    pub(crate) fn review(delta_t: u32) -> FSRSReview {
        FSRSReview {
            rating: 3,
            delta_t: delta_t as f32,
        }
    }

    fn review_f(delta_t: f32) -> FSRSReview {
        FSRSReview { rating: 3, delta_t }
    }

    pub(crate) fn convert_ignore_before(
        revlog: &[RevlogEntry],
        training: bool,
        ignore_before: TimestampMillis,
    ) -> Option<Vec<FSRSItem>> {
        reviews_for_fsrs(revlog.to_vec(), training, ignore_before)
            .map(|i| i.fsrs_items.into_iter().map(|(_, item)| item).collect_vec())
    }

    pub(crate) fn convert(revlog: &[RevlogEntry], training: bool) -> Option<Vec<FSRSItem>> {
        convert_ignore_before(revlog, training, 0.into())
    }

    /// Items of `cards` synthetic cards, reviewed with growing intervals and
    /// failed now and then: every prefix of two reviews or more is an item,
    /// as `fsrs_items_for_training` makes them. Deterministic.
    pub(crate) fn synthetic_items(cards: usize, reviews: usize) -> (Vec<FSRSItem>, Vec<i64>) {
        let mut seed = 0x2545_f491_4f6c_dd1du64;
        let mut next = || {
            seed ^= seed << 13;
            seed ^= seed >> 7;
            seed ^= seed << 17;
            (seed % 1000) as f32 / 1000.0
        };
        let mut items = vec![];
        let mut card_ids = vec![];
        for card in 0..cards {
            let mut history = vec![FSRSReview {
                rating: 3,
                delta_t: 0.0,
            }];
            let mut interval = 1.0f32;
            let mut stability = 2.0f32;
            for _ in 1..reviews {
                let recall = 0.9f32.powf(interval / stability);
                let passed = next() < recall;
                history.push(FSRSReview {
                    rating: if passed { 3 } else { 1 },
                    delta_t: interval,
                });
                items.push(FSRSItem {
                    reviews: history.clone(),
                });
                card_ids.push(card as i64);
                if passed {
                    stability *= 2.5;
                    interval = (stability * 1.1).round().max(1.0);
                } else {
                    stability = (stability * 0.4).max(0.5);
                    interval = 1.0;
                }
            }
        }
        (items, card_ids)
    }

    fn prepared_from_items(
        current_params: Vec<f32>,
        (items, card_ids): (Vec<FSRSItem>, Vec<i64>),
    ) -> PreparedComputeParams {
        let item_revlog_ids = (1..=items.len() as i64).map(RevlogId).collect();
        PreparedComputeParams {
            current_params,
            num_of_relearning_steps: 1,
            enable_scheduling_penalties: true,
            target_counts: training_target_counts_from_items(&items),
            items,
            item_card_ids: card_ids,
            item_revlog_ids,
            fsrs_prediction_sources: vec![],
        }
    }

    fn items_log_loss(params: &[f32], items: &[FSRSItem]) -> f32 {
        FSRS::new(params)
            .unwrap()
            .evaluate(items.to_vec(), |_| true)
            .unwrap()
            .log_loss
    }

    /// Parameters that are not the defaults, as a trained preset holds.
    fn trained_looking_params() -> Vec<f32> {
        let mut params = fsrs::DEFAULT_PARAMETERS.to_vec();
        params[0] *= 1.5;
        params[2] *= 1.2;
        params
    }

    // Pins spec/deck-options.md#deck-options.fsrs-optimize-keeps-better-params
    #[test]
    fn an_optimize_keeps_the_current_params_when_the_new_ones_fit_worse() {
        let (items, card_ids) = synthetic_items(60, 8);
        let trained = compute_parameters(fsrs7_compute_input(
            items.clone(),
            Some(card_ids.clone()),
            None,
            true,
            1,
        ))
        .unwrap();
        let defaults = fsrs::DEFAULT_PARAMETERS.to_vec();
        assert!(items_log_loss(&trained, &items) < items_log_loss(&defaults, &items));

        // the new parameters fit worse: the current ones stay
        assert_eq!(
            params_to_keep(&trained, defaults.clone(), &items, &card_ids),
            trained
        );
        // the new parameters fit better: they replace the current ones
        assert_eq!(
            params_to_keep(&defaults, trained.clone(), &items, &card_ids),
            trained
        );
        // parameters the preset cannot run count as the defaults
        assert_eq!(
            params_to_keep(&[], trained.clone(), &items, &card_ids),
            trained
        );
    }

    // Pins spec/deck-options.md#deck-options.fsrs-optimize-keeps-better-params:
    // fsrs-rs returns untrained values for a tiny training set, such as the
    // one left after "Ignore reviews before" moves to last week.
    #[test]
    fn a_tiny_training_set_never_replaces_trained_params() -> Result<()> {
        let current = trained_looking_params();
        for items in [synthetic_items(2, 3), synthetic_items(5, 4)] {
            assert!(items.0.len() >= 4 && items.0.len() < FSRS_MIN_TRAINED_ITEMS);
            let output = compute_params_from_prepared(
                prepared_from_items(current.clone(), items),
                None,
                false,
            )?;
            assert_eq!(output.params, current);
        }
        // a real training set is not tiny
        assert!(!fsrs_leaves_untrained(&synthetic_items(60, 8).0));
        Ok(())
    }

    #[test]
    fn compute_params_from_prepared_returns_current_params_without_items() -> Result<()> {
        let current_params = fsrs::DEFAULT_PARAMETERS.to_vec();
        let output = compute_params_from_prepared(
            PreparedComputeParams {
                current_params: current_params.clone(),
                num_of_relearning_steps: 1,
                enable_scheduling_penalties: true,
                items: vec![],
                item_card_ids: vec![],
                item_revlog_ids: vec![],
                fsrs_prediction_sources: vec![],
                target_counts: TrainingTargetCounts::default(),
            },
            None,
            false,
        )?;

        assert_eq!(output.params, current_params);
        assert_eq!(output.fsrs_items, 0);
        assert_eq!(output.health_check_passed, None);
        Ok(())
    }

    fn benchmark_collection_from_env(var: &str) -> Result<Option<(Collection, TempDir, PathBuf)>> {
        let Ok(source) = std::env::var(var) else {
            eprintln!("set {var} to a copied collection.anki2 path to run this benchmark");
            return Ok(None);
        };

        let tempdir = tempdir()?;
        let col_path = tempdir.path().join("feature-bench.anki2");
        std::fs::copy(source, &col_path)?;
        let mut builder = CollectionBuilder::new(&col_path);
        builder.with_desktop_media_paths();
        Ok(Some((builder.build()?, tempdir, col_path)))
    }

    fn benchmark_wal_path(path: &Path) -> PathBuf {
        let mut wal = path.as_os_str().to_os_string();
        wal.push("-wal");
        wal.into()
    }

    fn benchmark_file_size(path: &Path) -> u64 {
        std::fs::metadata(path)
            .map(|metadata| metadata.len())
            .unwrap_or(0)
    }

    fn benchmark_checkpoint_truncate(col: &mut Collection) -> Result<()> {
        col.storage
            .db
            .execute_batch("PRAGMA wal_checkpoint(TRUNCATE);")?;
        Ok(())
    }

    fn benchmark_clear_fsrs_cache_rows(col: &mut Collection) -> Result<()> {
        col.storage.db.execute_batch(&format!(
            "DELETE FROM {FSRS_REVIEW_RETRIEVABILITY_CACHE_TABLE_FOR_BENCH};"
        ))?;
        Ok(())
    }

    fn benchmark_legacy_autocommit_fsrs_store(
        col: &mut Collection,
        rows: &[FsrsReviewRetrievabilityCacheRow],
        source: &str,
    ) -> Result<usize> {
        if let Some(row) = rows.first() {
            col.storage
                .set_fsrs_review_retrievability_predictions(std::slice::from_ref(row), source)?;
            benchmark_clear_fsrs_cache_rows(col)?;
        }

        let updated_at = TimestampMillis::now().0;
        let mut stored = 0;
        let mut stmt = col.storage.db.prepare_cached(&format!(
            "
            INSERT OR REPLACE INTO {FSRS_REVIEW_RETRIEVABILITY_CACHE_TABLE_FOR_BENCH}
                (revlog_id, prediction, source, updated_at, sample_role, fold_index)
            VALUES (?, ?, ?, ?, ?, ?)
            "
        ))?;

        for row in rows {
            if row.revlog_id.0 > 0
                && row.prediction.is_finite()
                && (0.0..=1.0).contains(&row.prediction)
            {
                stmt.execute(params![
                    row.revlog_id,
                    row.prediction,
                    source,
                    updated_at,
                    row.sample_role.as_str(),
                    row.fold_index
                ])?;
                stored += 1;
            }
        }

        Ok(stored)
    }

    #[test]
    fn fsrs_retrievability_cache_rows_can_skip_validation_folds() -> Result<()> {
        let mut items = Vec::new();
        let mut card_ids = Vec::new();
        let mut revlog_ids = Vec::new();
        let mut sources = Vec::new();

        for index in 0..12 {
            let revlog_id = RevlogId(index + 1);
            let reviews = vec![
                FSRSReview {
                    rating: 3,
                    delta_t: 0.0,
                },
                FSRSReview {
                    rating: if index % 2 == 0 { 3 } else { 1 },
                    delta_t: 1.0 + index as f32,
                },
            ];
            items.push(FSRSItem {
                reviews: reviews.clone(),
            });
            card_ids.push(index + 1);
            revlog_ids.push(revlog_id);
            sources.push(FsrsReviewPredictionSource {
                reviews,
                targets: vec![(revlog_id, 1)],
            });
        }

        let context = FsrsReviewPredictionContext {
            items,
            card_ids,
            revlog_ids,
            sources,
            num_relearning_steps: 1,
            enable_scheduling_penalties: false,
        };
        let final_fit_rows = fsrs_review_retrievability_cache_rows(
            &fsrs::DEFAULT_PARAMETERS,
            &context,
            false,
            None,
        )?;
        assert!(!final_fit_rows.is_empty());
        assert!(final_fit_rows
            .iter()
            .all(|row| row.sample_role == FsrsReviewRetrievabilitySampleRole::FinalFit));

        let validation_rows =
            fsrs_review_retrievability_cache_rows(&fsrs::DEFAULT_PARAMETERS, &context, true, None)?;
        assert!(validation_rows
            .iter()
            .any(|row| row.sample_role == FsrsReviewRetrievabilitySampleRole::ValidationFold));
        Ok(())
    }

    // Pins spec/scheduling.md#sched.fsrs7-only: calibration predictions from
    // parameters that are not 34 finite values are the FSRS-7 defaults' ones,
    // never FSRS-6's.
    #[test]
    fn fsrs7_only_calibration_predictions_without_fsrs7_params_use_the_defaults() -> Result<()> {
        let sources = (0..6)
            .map(|index| FsrsReviewPredictionSource {
                reviews: vec![
                    FSRSReview {
                        rating: 3,
                        delta_t: 0.0,
                    },
                    FSRSReview {
                        rating: if index % 2 == 0 { 3 } else { 1 },
                        delta_t: 2.0 + index as f32,
                    },
                ],
                targets: vec![(RevlogId(index + 1), 1)],
            })
            .collect_vec();
        let defaults = fsrs_review_retrievability_predictions_for_targets(
            &fsrs::DEFAULT_PARAMETERS,
            &sources,
            None,
        )?;
        assert_eq!(defaults.len(), sources.len());
        let fsrs6 = fsrs_review_retrievability_predictions_for_targets(
            &fsrs::FSRS6_DEFAULT_PARAMETERS,
            &sources,
            None,
        )?;
        assert_eq!(fsrs6, defaults);
        let empty = fsrs_review_retrievability_predictions_for_targets(&[], &sources, None)?;
        assert_eq!(empty, defaults);
        let preview =
            fsrs_review_retrievability_predictions_for_targets(&[0.5; 35], &sources, None)?;
        assert_eq!(preview, defaults);
        Ok(())
    }

    #[test]
    #[ignore]
    fn fsrs_optimize_cache_store_feature_benchmark() -> Result<()> {
        let Some((mut col, _tempdir, col_path)) =
            benchmark_collection_from_env("ANKI_FEATURE_BENCH_COLLECTION")?
        else {
            return Ok(());
        };
        let search = std::env::var("ANKI_FEATURE_BENCH_SEARCH").unwrap_or_default();
        let wal_path = benchmark_wal_path(&col_path);

        let prepare_started = Instant::now();
        let prepared = col.prepare_compute_params(PrepareComputeParamsInput {
            search: &search,
            ignore_revlogs_before: TimestampMillis(0),
            current_params: &fsrs::DEFAULT_PARAMETERS,
            num_of_relearning_steps: 1,
            enable_scheduling_penalties: false,
        })?;
        let prepared_items = prepared.items.len();
        let prepared_targets = prepared.target_counts.total_targets;
        let eval_items = prepared.items.clone();
        let fsrs_prediction_context = FsrsReviewPredictionContext::from_prepared(&prepared);
        let prepare_ms = prepare_started.elapsed().as_secs_f64() * 1000.0;

        let optimize_started = Instant::now();
        let output = compute_params_from_prepared(prepared, None, false)?;
        let optimize_ms = optimize_started.elapsed().as_secs_f64() * 1000.0;

        let eval_started = Instant::now();
        let eval = FSRS::new(&output.params)?.evaluate(eval_items, |_| true)?;
        let eval_ms = eval_started.elapsed().as_secs_f64() * 1000.0;

        let rows_started = Instant::now();
        let predictions = fsrs_review_retrievability_cache_rows(
            &output.params,
            &fsrs_prediction_context,
            true,
            None,
        )?;
        let rows_ms = rows_started.elapsed().as_secs_f64() * 1000.0;

        if predictions.is_empty() {
            println!(
                "fsrs_optimize_cache_store_feature_benchmark search={search:?} \
                 prepared_items={prepared_items} prepared_targets={prepared_targets} \
                 cache_rows=0 prepare_ms={prepare_ms:.3} optimize_ms={optimize_ms:.3} \
                 eval_ms={eval_ms:.3} log_loss={:.9} rmse_bins={:.9} rows_ms={rows_ms:.3}",
                eval.log_loss, eval.rmse_bins
            );
            return Ok(());
        }

        benchmark_checkpoint_truncate(&mut col)?;
        let legacy_started = Instant::now();
        let legacy_stored =
            benchmark_legacy_autocommit_fsrs_store(&mut col, &predictions, "fsrs_feature_bench")?;
        let legacy_ms = legacy_started.elapsed().as_secs_f64() * 1000.0;
        let legacy_wal_bytes = benchmark_file_size(&wal_path);

        benchmark_clear_fsrs_cache_rows(&mut col)?;
        benchmark_checkpoint_truncate(&mut col)?;
        let batched_started = Instant::now();
        let batched_stored = col
            .storage
            .set_fsrs_review_retrievability_predictions(&predictions, "fsrs_feature_bench")?;
        let batched_ms = batched_started.elapsed().as_secs_f64() * 1000.0;
        let batched_wal_bytes = benchmark_file_size(&wal_path);

        benchmark_checkpoint_truncate(&mut col)?;
        let repeated_started = Instant::now();
        let repeated_stored = col
            .storage
            .set_fsrs_review_retrievability_predictions(&predictions, "fsrs_feature_bench")?;
        let repeated_ms = repeated_started.elapsed().as_secs_f64() * 1000.0;
        let repeated_wal_bytes = benchmark_file_size(&wal_path);

        let legacy_total_ms = prepare_ms + optimize_ms + rows_ms + legacy_ms;
        let batched_total_ms = prepare_ms + optimize_ms + rows_ms + batched_ms;
        let repeated_total_ms = prepare_ms + optimize_ms + rows_ms + repeated_ms;

        println!(
            "fsrs_optimize_cache_store_feature_benchmark search={search:?} \
             prepared_items={prepared_items} prepared_targets={prepared_targets} \
             cache_rows={} prepare_ms={prepare_ms:.3} optimize_ms={optimize_ms:.3} \
             eval_ms={eval_ms:.3} log_loss={:.9} rmse_bins={:.9} rows_ms={rows_ms:.3} \
             legacy_stored={legacy_stored} legacy_store_ms={legacy_ms:.3} \
             legacy_wal_bytes={legacy_wal_bytes} batched_stored={batched_stored} \
             batched_store_ms={batched_ms:.3} batched_wal_bytes={batched_wal_bytes} \
             repeated_stored={repeated_stored} repeated_store_ms={repeated_ms:.3} \
             repeated_wal_bytes={repeated_wal_bytes} legacy_total_ms={legacy_total_ms:.3} \
             batched_total_ms={batched_total_ms:.3} repeated_total_ms={repeated_total_ms:.3}",
            predictions.len(),
            eval.log_loss,
            eval.rmse_bins
        );

        assert_eq!(legacy_stored, predictions.len());
        assert_eq!(batched_stored, predictions.len());
        assert_eq!(repeated_stored, predictions.len());
        Ok(())
    }

    #[macro_export]
    macro_rules! fsrs_items {
        ($($reviews:expr),*) => {
            Some(vec![
                $(
                    FSRSItem {
                        reviews: $reviews.to_vec()
                    }
                ),*
            ])
        };
    }

    #[test]
    fn delta_t_is_correct() -> Result<()> {
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Learning, 1),
                    revlog(RevlogReviewKind::Review, 0)
                ],
                true,
            ),
            fsrs_items!([review(0), review(1)])
        );
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Learning, 15),
                    revlog(RevlogReviewKind::Learning, 13),
                    revlog(RevlogReviewKind::Review, 10),
                    revlog(RevlogReviewKind::Review, 5)
                ],
                true,
            ),
            fsrs_items!(
                [review(0), review(2)],
                [review(0), review(2), review(3)],
                [review(0), review(2), review(3), review(5)]
            )
        );
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Learning, 15),
                    revlog(RevlogReviewKind::Learning, 13),
                ],
                true,
            ),
            fsrs_items!([review(0), review(2),])
        );
        Ok(())
    }

    #[test]
    fn card_ids_align_with_sorted_training_items() {
        let training_items = fsrs_items_for_training(
            vec![
                revlog_for_card(1, RevlogReviewKind::Learning, 10),
                revlog_for_card(1, RevlogReviewKind::Review, 7),
                revlog_for_card(1, RevlogReviewKind::Review, 1),
                revlog_for_card(2, RevlogReviewKind::Learning, 9),
                revlog_for_card(2, RevlogReviewKind::Review, 8),
            ],
            0.into(),
        );

        assert_eq!(training_items.card_ids.as_deref(), Some(&[2, 1, 1][..]));
        assert_eq!(
            training_items
                .items
                .iter()
                .map(|item| item.reviews.len())
                .collect_vec(),
            vec![2, 2, 3]
        );
    }

    #[test]
    fn cram_is_filtered() {
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Learning, 10),
                    revlog(RevlogReviewKind::Review, 9),
                    revlog(RevlogReviewKind::Filtered, 7),
                    revlog(RevlogReviewKind::Review, 4),
                ],
                true,
            ),
            fsrs_items!([review(0), review(1)], [review(0), review(1), review(5)])
        );
    }

    #[test]
    fn set_due_date_is_filtered() {
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Learning, 10),
                    revlog(RevlogReviewKind::Review, 9),
                    RevlogEntry {
                        ease_factor: 100,
                        ..revlog(RevlogReviewKind::Manual, 7)
                    },
                    revlog(RevlogReviewKind::Review, 4),
                ],
                true,
            ),
            fsrs_items!([review(0), review(1)], [review(0), review(1), review(5)])
        );
    }

    #[test]
    fn card_reset_drops_all_previous_history() {
        // If Reset comes in between two Learn entries, only the ones after the
        // Reset are used.
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Learning, 10),
                    RevlogEntry {
                        ease_factor: 0,
                        ..revlog(RevlogReviewKind::Manual, 7)
                    },
                    revlog(RevlogReviewKind::Learning, 4),
                    revlog(RevlogReviewKind::Review, 0),
                ],
                true,
            ),
            fsrs_items!([review(0), review(4)])
        );
        // Return None if Reset is the last entry or is followed by only manual
        // entries.
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Learning, 10),
                    revlog(RevlogReviewKind::Review, 9),
                    RevlogEntry {
                        ease_factor: 0,
                        ..revlog(RevlogReviewKind::Manual, 7)
                    },
                    RevlogEntry {
                        ease_factor: 100,
                        ..revlog(RevlogReviewKind::Manual, 7)
                    },
                ],
                false,
            ),
            None,
        );
        // If non-learning user-graded entries are found after Reset, return
        // None during training but return the remaining entries during
        // memory state calculation.
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Learning, 10),
                    revlog(RevlogReviewKind::Review, 9),
                    RevlogEntry {
                        ease_factor: 0,
                        ..revlog(RevlogReviewKind::Manual, 7)
                    },
                    revlog(RevlogReviewKind::Review, 1),
                    revlog(RevlogReviewKind::Relearning, 0),
                ],
                true,
            ),
            None,
        );
        assert_eq!(
            convert(
                &[
                    revlog(RevlogReviewKind::Review, 9),
                    RevlogEntry {
                        ease_factor: 0,
                        ..revlog(RevlogReviewKind::Manual, 7)
                    },
                    revlog(RevlogReviewKind::Review, 1),
                    revlog(RevlogReviewKind::Relearning, 0),
                ],
                false,
            ),
            fsrs_items!([review(0), review(1)])
        );
    }

    #[test]
    fn single_learning_step_skipped_when_training() {
        assert_eq!(
            convert(&[revlog(RevlogReviewKind::Learning, 1),], true),
            None,
        );
        assert_eq!(
            convert(&[revlog(RevlogReviewKind::Learning, 1),], false),
            fsrs_items!([review(0)])
        );
    }

    #[test]
    fn fsrs7_training_includes_same_day_only_targets() {
        let revlogs = &[
            revlog(RevlogReviewKind::Learning, 1),
            revlog(RevlogReviewKind::Review, 1),
            revlog(RevlogReviewKind::Review, 1),
        ];
        // Pins spec/scheduling.md#sched.fsrs7-only: same-day reviews are always
        // training targets.
        assert_eq!(
            convert(revlogs, true),
            Some(vec![
                FSRSItem {
                    reviews: vec![review(0), review_f(1.0 / 86_400_000.0)],
                },
                FSRSItem {
                    reviews: vec![
                        review(0),
                        review_f(1.0 / 86_400_000.0),
                        review_f(1.0 / 86_400_000.0),
                    ],
                },
            ])
        );
    }

    #[test]
    fn empty_dataset_returns_not_enough_data() {
        let err = evaluate_with_time_series_splits(
            fsrs7_compute_input(vec![], None, None, true, 1),
            |_| true,
        )
        .unwrap_err();
        assert!(matches!(err, fsrs::FSRSError::NotEnoughData));
    }

    #[test]
    fn health_check_adjustment_uses_pass_rate_of_evaluated_targets() {
        let mut items = vec![];
        for _ in 0..19 {
            items.push(FSRSItem {
                reviews: vec![review(0), review(2)],
            });
        }
        items.push(FSRSItem {
            reviews: vec![
                review(0),
                FSRSReview {
                    rating: 1,
                    delta_t: 2.0,
                },
            ],
        });
        for _ in 0..4 {
            items.push(FSRSItem {
                reviews: vec![
                    review(0),
                    FSRSReview {
                        rating: 1,
                        delta_t: 0.5,
                    },
                ],
            });
        }

        // The health check evaluates every target, same-day ones included
        // (spec sched.fsrs7-only), so the same-day lapses lower the pass rate
        // the adjustment uses. Without them the same evaluation fails.
        let long_term_only = items
            .iter()
            .filter(|item| has_long_term_target(item))
            .cloned()
            .collect_vec();
        assert_eq!(long_term_only.len(), 20);
        let eval = ModelEvaluation {
            log_loss: 0.3,
            rmse_bins: 1.0,
        };
        assert!(health_check_passed_for_evaluated_targets(eval, &items));
        assert!(!health_check_passed_for_evaluated_targets(
            eval,
            &long_term_only
        ));
    }

    /// spec `sched.health-check-fsrs7-fit`. Values from
    /// <https://github.com/ankitects/anki/pull/5687#issuecomment-5821785780>.
    #[test]
    fn health_check_fsrs7_fit_adjustments_and_thresholds() {
        // log_loss_adjustment(0.9) and rmse_adjustment(0.9, 1000).
        assert!((log_loss_adjustment(0.9) - 0.283_955).abs() < 1e-5);
        assert!((rmse_adjustment(0.9, 1000) - 0.093_420).abs() < 1e-5);

        // r = 0.85 (850 of 1000 items pass their last review), c = 1000.
        // log_loss 0.4 / rmse_bins 0.15 passed under the old FSRS-6 fit
        // (adjusted log loss 1.055 <= 1.11) but fails under the FSRS-7 fit
        // (adjusted log loss 1.092 > 1.08, adjusted RMSE 1.489 > 1.34): this
        // is the same-day-reviews-included recalibration the refit exists
        // for, so the pinning test fails on the old coefficients/thresholds
        // and passes on the new ones.
        let mut items: Vec<FSRSItem> = (0..850)
            .map(|_| FSRSItem {
                reviews: vec![review(0), review(2)],
            })
            .collect();
        items.extend((0..150).map(|_| FSRSItem {
            reviews: vec![
                review(0),
                FSRSReview {
                    rating: 1,
                    delta_t: 2.0,
                },
            ],
        }));
        assert_eq!(items.len(), 1000);

        let eval = ModelEvaluation {
            log_loss: 0.4,
            rmse_bins: 0.15,
        };
        assert!(!health_check_passed_for_evaluated_targets(eval, &items));
    }

    #[test]
    fn fsrs7_training_keeps_same_day_targets_after_long_term_review() {
        let revlogs = &[
            revlog(RevlogReviewKind::Learning, 3),
            revlog(RevlogReviewKind::Review, 2),
            revlog(RevlogReviewKind::Review, 2),
        ];
        assert_eq!(
            convert(revlogs, true),
            Some(vec![
                FSRSItem {
                    reviews: vec![review(0), review(1)],
                },
                FSRSItem {
                    reviews: vec![review(0), review(1), review_f(1.0 / 86_400_000.0)],
                },
            ])
        );
    }

    #[test]
    fn fsrs_items_for_training_keeps_items_without_long_term_review_for_fsrs7() {
        let revlogs = vec![
            RevlogEntry {
                cid: CardId(1),
                ..revlog(RevlogReviewKind::Learning, 1)
            },
            RevlogEntry {
                cid: CardId(1),
                ..revlog(RevlogReviewKind::Review, 1)
            },
            RevlogEntry {
                cid: CardId(1),
                ..revlog(RevlogReviewKind::Review, 1)
            },
        ];
        let items = fsrs_items_for_training(revlogs, TimestampMillis(0));
        assert_eq!(
            items.items,
            vec![
                FSRSItem {
                    reviews: vec![review(0), review_f(1.0 / 86_400_000.0)],
                },
                FSRSItem {
                    reviews: vec![
                        review(0),
                        review_f(1.0 / 86_400_000.0),
                        review_f(1.0 / 86_400_000.0),
                    ],
                },
            ]
        );
        assert_eq!(items.card_ids, Some(vec![1, 1]));
    }

    #[test]
    fn fsrs_items_for_training_reports_long_and_same_day_target_counts() {
        let revlogs = vec![
            RevlogEntry {
                cid: CardId(1),
                ..revlog(RevlogReviewKind::Learning, 3)
            },
            RevlogEntry {
                cid: CardId(1),
                ..revlog(RevlogReviewKind::Review, 2)
            },
            RevlogEntry {
                cid: CardId(1),
                ..revlog(RevlogReviewKind::Review, 2)
            },
        ];
        let fsrs7_items = fsrs_items_for_training(revlogs, TimestampMillis(0));
        let fsrs7_counts = fsrs7_items.target_counts();
        assert_eq!(fsrs7_counts.total_targets, 2);
        assert_eq!(fsrs7_counts.long_term_targets, 1);
        assert_eq!(fsrs7_counts.short_term_targets, 1);
    }

    #[test]
    fn fsrs7_same_day_delta_uses_fractional_elapsed_time() {
        let base = days_ago_ms(1).0 + 3_600_000;
        let revlogs = vec![
            RevlogEntry {
                id: RevlogId(base),
                ..revlog(RevlogReviewKind::Learning, 1)
            },
            RevlogEntry {
                id: RevlogId(base + 3_600_000),
                ..revlog(RevlogReviewKind::Review, 1)
            },
        ];
        let converted = convert(&revlogs, true).unwrap();
        let delta = converted[0].reviews[1].delta_t;
        assert!(delta > 0.0);
        assert!((delta - (1.0 / 24.0)).abs() < 1e-6);
    }

    #[test]
    fn fsrs7_same_day_delta_is_positive_when_timestamps_equal() {
        let base = days_ago_ms(1).0;
        let revlogs = vec![
            RevlogEntry {
                id: RevlogId(base),
                ..revlog(RevlogReviewKind::Learning, 1)
            },
            RevlogEntry {
                id: RevlogId(base),
                ..revlog(RevlogReviewKind::Review, 1)
            },
        ];
        let converted = convert(&revlogs, true).unwrap();
        assert!(converted[0].reviews[1].delta_t > 0.0);
    }

    #[test]
    fn fsrs7_interday_delta_uses_fractional_elapsed_time() {
        let revlogs = vec![
            RevlogEntry {
                id: RevlogId(days_ago_ms(3).0),
                ..revlog(RevlogReviewKind::Learning, 3)
            },
            RevlogEntry {
                // 0.5 day after the D-1 boundary -> elapsed days differs from elapsed timestamp.
                id: RevlogId(days_ago_ms(1).0 + 43_200_000),
                ..revlog(RevlogReviewKind::Review, 1)
            },
        ];
        let converted7 = convert(&revlogs, true).unwrap();
        assert!((converted7[0].reviews[1].delta_t - 2.5).abs() < 1e-6);
    }

    #[test]
    fn ignores_cards_before_ignore_before_date_when_training() {
        let revlogs = &[
            revlog(RevlogReviewKind::Learning, 10),
            revlog(RevlogReviewKind::Learning, 8),
        ];
        // | = Ignore before
        // L = learning step
        // L L |
        assert_eq!(convert_ignore_before(revlogs, true, days_ago_ms(7)), None);
        // L | L
        assert_eq!(convert_ignore_before(revlogs, true, days_ago_ms(9)), None);
        // L (|L) (exact same millisecond)
        assert_eq!(
            convert_ignore_before(revlogs, true, days_ago_ms(10)),
            convert(revlogs, true)
        );
        // | L L
        assert_eq!(
            convert_ignore_before(revlogs, true, days_ago_ms(11)),
            convert(revlogs, true)
        );
    }

    #[test]
    fn partially_ignored_learning_steps_terminate_training() {
        let revlogs = &[
            revlog(RevlogReviewKind::Learning, 10),
            revlog(RevlogReviewKind::Learning, 8),
            revlog(RevlogReviewKind::Review, 6),
        ];
        // | = Ignore before
        // L = learning step
        // L | L R
        assert_eq!(convert_ignore_before(revlogs, true, days_ago_ms(9)), None);
    }

    #[test]
    fn skip_initial_relearning_steps() {
        let revlogs = &[
            revlog(RevlogReviewKind::Review, 10),
            RevlogEntry {
                button_chosen: 1, // Again
                interval: -600,
                ..revlog(RevlogReviewKind::Review, 8)
            },
            revlog(RevlogReviewKind::Relearning, 8),
            revlog(RevlogReviewKind::Review, 6),
        ];
        // | = Ignore before
        // A = Again
        // X = Relearning
        // R | A X R
        assert_eq!(
            convert_ignore_before(revlogs, false, days_ago_ms(9)),
            fsrs_items!([review(0), review(2)])
        );
    }

    #[test]
    fn ignore_before_date_between_learning_steps_when_reviewing() {
        let revlogs = &[
            revlog(RevlogReviewKind::Learning, 10),
            revlog(RevlogReviewKind::Learning, 8),
            revlog(RevlogReviewKind::Review, 2),
        ];
        // L | L R
        assert_ne!(
            convert_ignore_before(revlogs, false, days_ago_ms(9)),
            convert(revlogs, false)
        );
        assert_eq!(
            convert_ignore_before(revlogs, false, days_ago_ms(9))
                .unwrap()
                .last()
                .unwrap()
                .reviews
                .len(),
            2
        );
        // | L L R
        assert_eq!(
            convert_ignore_before(revlogs, false, days_ago_ms(11)),
            convert(revlogs, false)
        );
    }

    #[test]
    fn handle_ignore_before_when_no_learning_steps() {
        let revlogs = &[
            revlog(RevlogReviewKind::Review, 10),
            revlog(RevlogReviewKind::Review, 8),
            revlog(RevlogReviewKind::Review, 6),
        ];
        // R | R R
        assert_eq!(
            convert_ignore_before(revlogs, false, days_ago_ms(9))
                .unwrap()
                .last()
                .unwrap()
                .reviews
                .len(),
            2
        );
    }

    #[test]
    fn ignore_before_after_last_revlog_entry() {
        let revlogs = &[
            revlog(RevlogReviewKind::Learning, 10),
            revlog(RevlogReviewKind::Review, 6),
        ];
        // L R |
        assert_eq!(convert_ignore_before(revlogs, false, days_ago_ms(4)), None);
    }

    #[test]
    fn training_search_uses_override_when_non_empty() {
        assert_eq!(
            super::training_search("deck:train", Some("deck:eval")),
            "deck:eval"
        );
        assert_eq!(
            super::training_search("deck:train", Some("   deck:eval2  ")),
            "deck:eval2"
        );
    }

    #[test]
    fn training_search_falls_back_to_search_when_empty() {
        assert_eq!(super::training_search("deck:train", None), "deck:train");
        assert_eq!(
            super::training_search("deck:train", Some("   ")),
            "deck:train"
        );
    }

    #[test]
    fn external_evaluation_is_enabled_only_for_different_searches() {
        assert!(super::uses_external_evaluation(
            "preset:vocabulary rated:1",
            "preset:vocabulary"
        ));
        assert!(!super::uses_external_evaluation(
            "preset:vocabulary",
            "preset:vocabulary"
        ));
    }

    #[test]
    fn external_target_evaluation_rejects_empty_sets() {
        let err = super::evaluate_from_training_to_external_targets(
            fsrs7_compute_input(vec![], None, None, true, 1),
            vec![FSRSItem {
                reviews: vec![review(0), review(2)],
            }],
        )
        .unwrap_err();
        assert!(matches!(
            err,
            AnkiError::FsrsInsufficientData | AnkiError::FsrsInsufficientReviews { .. }
        ));
    }

    #[test]
    fn external_target_evaluation_rejects_empty_evaluation_set() {
        let err = super::evaluate_from_training_to_external_targets(
            fsrs7_compute_input(
                vec![FSRSItem {
                    reviews: vec![review(0), review(2)],
                }],
                None,
                None,
                true,
                1,
            ),
            vec![],
        )
        .unwrap_err();
        assert!(matches!(
            err,
            AnkiError::FsrsInsufficientData | AnkiError::FsrsInsufficientReviews { .. }
        ));
    }

    #[test]
    #[allow(unused_must_use)]
    fn exact_preset_workflows_cover_compute_export_evaluate() -> Result<()> {
        let mut col = Collection::new();
        crate::tests::NoteAdder::basic(&mut col).add(&mut col);
        let card = col.get_first_card();
        let now_ms = TimestampMillis::now().0;
        for (index, days) in (0..24i64).map(|index| (index, 60 - index * 2)) {
            col.storage.add_revlog_entry(
                &RevlogEntry {
                    id: RevlogId(now_ms - days * 86_400_000 - index),
                    cid: card.id,
                    button_chosen: 3,
                    ease_factor: 2500,
                    interval: if index == 0 { 0 } else { index as i32 * 2 },
                    last_interval: if index == 0 { 0 } else { index as i32 * 2 - 2 },
                    taken_millis: 5000 + index as u32 * 500,
                    review_kind: if index == 0 {
                        RevlogReviewKind::Learning
                    } else {
                        RevlogReviewKind::Review
                    },
                    ..Default::default()
                },
                false,
            )?;
        }

        let current = fsrs::DEFAULT_PARAMETERS.to_vec();
        let request = ComputeParamsRequest {
            search: "deck:*",
            ignore_revlogs_before_ms: 0.into(),
            current_preset: 0,
            total_presets: 1,
            current_params: &current,
            num_of_relearning_steps: 1,
            health_check: false,
            enable_scheduling_penalties: false,
        };
        let response = col.compute_params(request)?;
        assert!(response.fsrs_items > 0);

        let dir = tempfile::tempdir()?;
        let dataset = dir.path().join("dataset.json");
        col.export_dataset(1, &dataset)?;
        assert!(dataset.exists());

        let evaluation = col.evaluate_params("deck:*", None, 0.into(), 1, false)?;
        assert!(evaluation.log_loss.is_finite());
        let legacy = col.evaluate_params_legacy(&current, "deck:*", 0.into())?;
        assert!(legacy.log_loss.is_finite());

        let prepared = col.prepare_compute_params(PrepareComputeParamsInput {
            search: "deck:*",
            ignore_revlogs_before: 0.into(),
            current_params: &current,
            num_of_relearning_steps: 1,
            enable_scheduling_penalties: false,
        })?;
        let context = FsrsReviewPredictionContext::from_prepared(&prepared);
        let stored =
            col.compute_fsrs_review_retrievability_calibration_cache(&current, &context, false)?;
        assert!(stored > 0);
        Ok(())
    }

    #[test]
    fn revlog_entry_to_proto_maps_every_review_kind() {
        for (kind, expected) in [
            (
                RevlogReviewKind::Learning,
                revlog_entry::ReviewKind::Learning,
            ),
            (RevlogReviewKind::Review, revlog_entry::ReviewKind::Review),
            (
                RevlogReviewKind::Relearning,
                revlog_entry::ReviewKind::Relearning,
            ),
            (
                RevlogReviewKind::Filtered,
                revlog_entry::ReviewKind::Filtered,
            ),
            (RevlogReviewKind::Manual, revlog_entry::ReviewKind::Manual),
            (
                RevlogReviewKind::Rescheduled,
                revlog_entry::ReviewKind::Rescheduled,
            ),
        ] {
            let entry = RevlogEntry {
                review_kind: kind,
                ..Default::default()
            };
            assert_eq!(revlog_entry_to_proto(entry).review_kind, expected as i32);
        }
    }

    #[test]
    fn generic_review_predictions_cover_storage_wrappers() -> Result<()> {
        let col = Collection::new();
        let rows = [
            crate::storage::ReviewPredictionRow {
                revlog_id: crate::revlog::RevlogId(1),
                prediction: 0.4,
                sample_role: "a",
                fold_index: 0,
            },
            crate::storage::ReviewPredictionRow {
                revlog_id: crate::revlog::RevlogId(0),
                prediction: 0.4,
                sample_role: "a",
                fold_index: 0,
            },
            crate::storage::ReviewPredictionRow {
                revlog_id: crate::revlog::RevlogId(2),
                prediction: f32::NAN,
                sample_role: "a",
                fold_index: 0,
            },
            crate::storage::ReviewPredictionRow {
                revlog_id: crate::revlog::RevlogId(3),
                prediction: 1.5,
                sample_role: "a",
                fold_index: 0,
            },
        ];
        assert_eq!(col.storage.set_review_predictions(7, &[], "src")?, 0);
        assert_eq!(col.storage.set_review_predictions(7, &rows, "src")?, 1);
        let row_b = [crate::storage::ReviewPredictionRow {
            revlog_id: crate::revlog::RevlogId(2),
            prediction: 0.6,
            sample_role: "b",
            fold_index: -1,
        }];
        assert_eq!(col.storage.set_review_predictions(7, &row_b, "src")?, 1);
        assert!(col.storage.review_prediction_role_exists(7, "a")?);
        assert!(!col.storage.review_prediction_role_exists(8, "a")?);
        assert_eq!(
            col.storage
                .review_predictions_of(7, "a", TimestampMillis(0))?,
            vec![(crate::revlog::RevlogId(1), 0.4)]
        );
        assert!(col
            .storage
            .review_predictions_of(7, "a", TimestampMillis(1))?
            .is_empty());
        assert_eq!(
            col.storage
                .review_predictions_newest_of(7, &["a", "b"], TimestampMillis(0))?,
            vec![
                (crate::revlog::RevlogId(1), 0.4),
                (crate::revlog::RevlogId(2), 0.6)
            ]
        );
        let updated = [crate::storage::ReviewPredictionRow {
            revlog_id: crate::revlog::RevlogId(1),
            prediction: 0.9,
            sample_role: "a",
            fold_index: 0,
        }];
        assert_eq!(col.storage.set_review_predictions(7, &updated, "src")?, 1);
        assert_eq!(
            col.storage
                .review_predictions_newest_of(7, &["a", "b"], TimestampMillis(0))?,
            vec![
                (crate::revlog::RevlogId(1), 0.9),
                (crate::revlog::RevlogId(2), 0.6)
            ]
        );
        Ok(())
    }

    #[test]
    fn fsrs_prediction_cache_storage_helpers_cover_empty_and_stale() -> Result<()> {
        let col = Collection::new();
        let s = &col.storage;
        assert!(s
            .uncovered_fsrs_review_predictions_of_decks(&[], 10)?
            .is_empty());
        assert_eq!(
            s.uncovered_fsrs_review_predictions_of_decks_part(&[], 10, 0, 5)?,
            (vec![], None)
        );
        assert!(s.reviews_of_cards_in_decks(&[])?.is_empty());
        assert_eq!(s.reviews_of_cards_in_decks_part(&[], 0, 5)?, (vec![], None));
        s.mark_fsrs_predictions_stale(&[])?;
        assert!(s.fsrs_prediction_stale_presets()?.is_empty());
        s.mark_fsrs_predictions_stale(&[DeckConfigId(1)])?;
        assert_eq!(s.fsrs_prediction_stale_presets()?, vec![DeckConfigId(1)]);
        s.delete_stale_fsrs_predictions_part(DeckConfigId(1), &[], false)?;
        s.delete_stale_fsrs_predictions_part(DeckConfigId(1), &[1], true)?;
        assert!(s.fsrs_prediction_stale_presets()?.is_empty());
        Ok(())
    }
}
