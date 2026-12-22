// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use std::collections::HashMap;
use std::collections::HashSet;
use std::sync::Arc;
use std::sync::Mutex;
use std::time::Instant;

use anki_proto::deck_config::deck_config::config::ReviewCardOrder;
use anki_proto::scheduler::SimulateFsrsPresetWorkload;
use anki_proto::scheduler::SimulateFsrsReviewRequest;
use anki_proto::scheduler::SimulateFsrsReviewResponse;
use anki_proto::scheduler::SimulateFsrsWorkloadResponse;
use fsrs::simulate;
use fsrs::simulate_summary;
use fsrs::simulate_summary_with_card_update_and_event_fn;
use fsrs::simulate_summary_with_card_update_fn;
use fsrs::simulate_with_card_update_fn;
use fsrs::SimulationEvent;
use fsrs::SimulatorCardUpdateFn;
use fsrs::SimulatorCardUpdatePhase;
use fsrs::SimulatorConfig;
use fsrs::SimulatorEventFn;
use fsrs::FSRS;
use itertools::Itertools;
use rayon::prelude::*;

use crate::card::CardQueue;
use crate::card::CardType;
use crate::card::FsrsMemoryState;
use crate::prelude::*;
use crate::scheduler::fsrs::memory_state::memory_state_from_sm2_with_params;
use crate::scheduler::fsrs::preset::FsrsPreset;
use crate::scheduler::fsrs::preset::FsrsPresetId;
use crate::scheduler::fsrs::preset::FsrsPresetSimulatorRule;
use crate::scheduler::fsrs::review_time_model::build_help_me_decide_review_time_model_from_revlogs;
use crate::scheduler::fsrs::review_time_model::install_review_time_cost_fn;
use crate::scheduler::fsrs::review_time_model::HelpMeDecideReviewTimeModel;
use crate::scheduler::fsrs::review_time_model::R_BUCKET_COUNT;
use crate::scheduler::fsrs::review_time_model::S_BUCKET_COUNT_FOR_UI;
use crate::scheduler::fsrs::HISTORICAL_RETENTION;
use crate::scheduler::rwkv::relative_overdueness;
use crate::scheduler::states::load_balancer::parse_easy_days_percentages;
use crate::search::SortMode;

const WORKLOAD_MIN_DR: u32 = 30;
const WORKLOAD_MAX_DR: u32 = 99;

fn review_priority_fn(
    priority: impl Fn(&fsrs::Card) -> i32 + Send + Sync + 'static,
) -> Option<fsrs::ReviewPriorityFn> {
    Some(fsrs::ReviewPriorityFn::new(priority))
}

fn create_review_priority_fn(review_order: ReviewCardOrder) -> Option<fsrs::ReviewPriorityFn> {
    match review_order {
        ReviewCardOrder::Day
        | ReviewCardOrder::DayThenDeck
        | ReviewCardOrder::DeckThenDay
        | ReviewCardOrder::Random => review_priority_fn(|card| stable_card_hash(card.id)),
        ReviewCardOrder::IntervalsAscending => {
            review_priority_fn(|card| scaled_i32(card.interval, 100.0))
        }
        ReviewCardOrder::IntervalsDescending => {
            review_priority_fn(|card| -scaled_i32(card.interval, 100.0))
        }
        ReviewCardOrder::EaseAscending => {
            review_priority_fn(|card| -scaled_i32(card.difficulty, 100.0))
        }
        ReviewCardOrder::EaseDescending => {
            review_priority_fn(|card| scaled_i32(card.difficulty, 100.0))
        }
        ReviewCardOrder::RetrievabilityAscending => {
            review_priority_fn(|card| scaled_i32(card.retrievability(), 1000.0))
        }
        ReviewCardOrder::RetrievabilityDescending => {
            review_priority_fn(|card| -scaled_i32(card.retrievability(), 1000.0))
        }
        ReviewCardOrder::RelativeOverdueness => review_priority_fn(|card| {
            scaled_i32(
                relative_overdueness(card.retrievability(), card.desired_retention),
                1000.0,
            )
        }),
        ReviewCardOrder::Added => {
            review_priority_fn(|card| card.id.clamp(i32::MIN as i64, i32::MAX as i64) as i32)
        }
        ReviewCardOrder::ReverseAdded => {
            review_priority_fn(|card| -(card.id.clamp(i32::MIN as i64, i32::MAX as i64) as i32))
        }
    }
}

fn scaled_i32(value: f32, scale: f32) -> i32 {
    if value.is_finite() {
        (value * scale)
            .round()
            .clamp(i32::MIN as f32, i32::MAX as f32) as i32
    } else {
        0
    }
}

fn stable_card_hash(id: i64) -> i32 {
    let mut value = id as u64;
    value ^= value >> 33;
    value = value.wrapping_mul(0xff51afd7ed558ccd);
    value ^= value >> 33;
    value = value.wrapping_mul(0xc4ceb9fe1a85ec53);
    value ^= value >> 33;
    (value >> 32) as i32
}

pub(crate) fn is_included_card(c: &Card) -> bool {
    c.queue != CardQueue::Suspended
        && c.queue != CardQueue::PreviewRepeat
        && c.ctype != CardType::New
}

fn help_me_decide_timing_line(
    total_elapsed_ms: u128,
    review_time_model_elapsed_ms: u128,
    workload_sweep_elapsed_ms: u128,
) -> String {
    format!(
        "[help-me-decide timing] total={}ms review_time_model={}ms workload_sweep={}ms",
        total_elapsed_ms, review_time_model_elapsed_ms, workload_sweep_elapsed_ms
    )
}

#[derive(Clone)]
struct SimulationPreset {
    name: String,
    parameters: Option<Arc<Vec<f32>>>,
}

#[derive(Clone)]
struct SimulationPresetRoute {
    card_ids: Option<HashSet<i64>>,
    min_reps: Option<u32>,
    max_reps: Option<u32>,
    min_interval_days: Option<f32>,
    max_interval_days: Option<f32>,
    preset: SimulationPreset,
}

#[derive(Clone)]
struct SimulationPresetRouter {
    fallback: SimulationPreset,
    presets_by_card: HashMap<i64, SimulationPreset>,
    routes: Vec<SimulationPresetRoute>,
}

impl SimulationPreset {
    fn apply_to_card(&self, card: &mut fsrs::Card, desired_retention: f32) {
        if let Some(parameters) = &self.parameters {
            card.parameters = parameters.clone();
        }
        card.desired_retention = desired_retention;
    }
}

impl SimulationPresetRoute {
    fn matches_card(&self, card_id: i64) -> bool {
        self.card_ids
            .as_ref()
            .map_or(true, |card_ids| card_ids.contains(&card_id))
    }

    fn matches_reps(&self, reps: u32) -> bool {
        self.min_reps.map_or(true, |min| reps >= min)
            && self.max_reps.map_or(true, |max| reps <= max)
    }

    fn matches_interval(&self, interval: f32) -> bool {
        if (self.min_interval_days.is_some() || self.max_interval_days.is_some())
            && !interval.is_finite()
        {
            return false;
        }
        self.min_interval_days.map_or(true, |min| interval >= min)
            && self.max_interval_days.map_or(true, |max| interval <= max)
    }

    fn matches_state(&self, card_id: i64, reps: u32, interval: f32) -> bool {
        self.matches_card(card_id) && self.matches_reps(reps) && self.matches_interval(interval)
    }
}

impl SimulationPresetRouter {
    fn preset_for_card_state(&self, card_id: i64, reps: u32, interval: f32) -> &SimulationPreset {
        self.routes
            .iter()
            .find(|route| route.matches_state(card_id, reps, interval))
            .map(|route| &route.preset)
            .or_else(|| self.presets_by_card.get(&card_id))
            .unwrap_or(&self.fallback)
    }

    fn parameters_for_card_state(
        &self,
        card_id: i64,
        reps: u32,
        interval: f32,
    ) -> Option<Arc<Vec<f32>>> {
        self.preset_for_card_state(card_id, reps, interval)
            .parameters
            .clone()
    }

    fn active_preset_name_for_card(&self, card: &fsrs::Card) -> &str {
        &self
            .preset_for_card_state(card.id, card.reps, card.interval)
            .name
    }

    fn card_update_fn(&self, desired_retention: f32) -> Result<SimulatorCardUpdateFn> {
        let router = self.clone();
        Ok(SimulatorCardUpdateFn::new(move |card, phase| {
            let preset = router.preset_for_card_state(card.id, card.reps, card.interval);
            match phase {
                SimulatorCardUpdatePhase::BeforeMemoryUpdate
                | SimulatorCardUpdatePhase::AfterMemoryUpdate => {
                    preset.apply_to_card(card, desired_retention);
                }
            }
        }))
    }

    fn card_update_fn_for_simulation(
        &self,
        desired_retention: f32,
    ) -> Result<Option<SimulatorCardUpdateFn>> {
        if self.routes.is_empty() {
            Ok(None)
        } else {
            self.card_update_fn(desired_retention).map(Some)
        }
    }
}

fn simulation_fallback_preset(req: &SimulateFsrsReviewRequest) -> SimulationPreset {
    SimulationPreset {
        name: workload_preset_label(req),
        parameters: None,
    }
}

fn simulation_preset_from_fsrs_preset(preset: FsrsPreset) -> Result<SimulationPreset> {
    Ok(SimulationPreset {
        name: preset.name,
        parameters: Some(Arc::new(normalized_fsrs_parameters(&preset.params)?)),
    })
}

fn simulation_preset_route(
    rule: FsrsPresetSimulatorRule,
    preset: FsrsPreset,
    card_ids: Option<HashSet<i64>>,
) -> Result<SimulationPresetRoute> {
    Ok(SimulationPresetRoute {
        card_ids,
        min_reps: rule.min_reps,
        max_reps: rule.max_reps,
        min_interval_days: rule.min_interval_days,
        max_interval_days: rule.max_interval_days,
        preset: simulation_preset_from_fsrs_preset(preset)?,
    })
}

fn simulation_addon_preset_for_card(
    card_id: CardId,
    preset: FsrsPreset,
) -> Result<Option<(i64, SimulationPreset)>> {
    if !matches!(preset.id, FsrsPresetId::Addon(_)) {
        return Ok(None);
    }

    Ok(Some((
        card_id.0,
        simulation_preset_from_fsrs_preset(preset)?,
    )))
}

impl Collection {
    fn simulation_route_card_ids(
        &mut self,
        rule: &FsrsPresetSimulatorRule,
        included_card_ids: &HashSet<CardId>,
        search_cache: &mut HashMap<String, HashSet<i64>>,
    ) -> Result<Option<HashSet<i64>>> {
        let Some(search) = rule.search.as_ref() else {
            return Ok(None);
        };
        if let Some(card_ids) = search_cache.get(search) {
            return Ok(Some(card_ids.clone()));
        }

        let card_ids = self
            .search_cards(search, SortMode::NoOrder)?
            .into_iter()
            .filter(|card_id| included_card_ids.contains(card_id))
            .map(|card_id| card_id.0)
            .collect::<HashSet<_>>();
        search_cache.insert(search.clone(), card_ids.clone());
        Ok(Some(card_ids))
    }

    fn simulation_preset_router(
        &mut self,
        req: &SimulateFsrsReviewRequest,
        cards: &[Card],
    ) -> Result<Option<SimulationPresetRouter>> {
        let mut fallback = simulation_fallback_preset(req);
        let presets = self.fsrs_presets_for_cards(cards)?;
        let presets_by_card = presets
            .iter()
            .filter_map(|(card_id, preset)| {
                simulation_addon_preset_for_card(card_id, preset.clone()).transpose()
            })
            .collect::<Result<HashMap<_, _>>>()?;
        let included_card_ids = cards.iter().map(|card| card.id).collect::<HashSet<_>>();
        let mut search_cache = HashMap::new();
        let mut routes = Vec::new();
        for (rule, preset) in self.fsrs_preset_simulator_rules()? {
            let card_ids =
                self.simulation_route_card_ids(&rule, &included_card_ids, &mut search_cache)?;
            routes.push(simulation_preset_route(rule, preset, card_ids)?);
        }
        if presets_by_card.is_empty() && routes.is_empty() {
            return Ok(None);
        }
        fallback.parameters = Some(Arc::new(normalized_fsrs_parameters(&req.params)?));

        Ok(Some(SimulationPresetRouter {
            fallback,
            presets_by_card,
            routes,
        }))
    }

    fn build_help_me_decide_review_time_model(
        &mut self,
        req: &SimulateFsrsReviewRequest,
        default_review_costs: [f32; 4],
    ) -> Result<HelpMeDecideReviewTimeModel> {
        let guard = self.search_cards_into_table(&req.search, SortMode::NoOrder)?;
        let revlogs = guard
            .col
            .storage
            .get_revlog_entries_for_searched_cards_in_card_order()?;
        drop(guard);
        build_help_me_decide_review_time_model_from_revlogs(
            &revlogs,
            &req.params,
            req.help_me_decide_enforce_monotonic_success_grade_probs
                .unwrap_or(false),
            default_review_costs,
        )
    }

    pub fn simulate_request_to_config(
        &mut self,
        req: &SimulateFsrsReviewRequest,
    ) -> Result<(SimulatorConfig, Vec<fsrs::Card>)> {
        let (config, cards, _) = self.simulate_request_to_config_inner(req, false)?;
        Ok((config, cards))
    }

    fn simulate_request_to_config_inner(
        &mut self,
        req: &SimulateFsrsReviewRequest,
        with_preset_router: bool,
    ) -> Result<(
        SimulatorConfig,
        Vec<fsrs::Card>,
        Option<SimulationPresetRouter>,
    )> {
        let guard = self.search_cards_into_table(&req.search, SortMode::NoOrder)?;
        let revlogs = guard
            .col
            .storage
            .get_revlog_entries_for_searched_cards_in_card_order()?;
        let mut cards = guard.col.storage.all_searched_cards()?;
        drop(guard);
        // calculate any missing memory state
        for c in &mut cards {
            if is_included_card(c) && c.memory_state.is_none() {
                self.compute_and_update_memory_state(c)?;
            }
        }
        let preset_router = if with_preset_router {
            let included_cards = cards
                .iter()
                .filter(|card| is_included_card(card))
                .cloned()
                .collect_vec();
            self.simulation_preset_router(req, &included_cards)?
        } else {
            None
        };
        let days_elapsed = self.timing_today().unwrap().days_elapsed as i32;
        let new_cards = cards
            .iter()
            .filter(|c| c.ctype == CardType::New && c.queue != CardQueue::Suspended)
            .count()
            + req.deck_size as usize;
        let filled_params = normalized_fsrs_parameters(&req.params)?;
        let shared_parameters = Arc::new(filled_params);
        let mut single_trace = SingleTraceStability::default();
        let mut converted_cards = cards
            .into_iter()
            .filter(is_included_card)
            .filter_map(|mut c| {
                let card_parameters = preset_router
                    .as_ref()
                    .and_then(|router| {
                        router.parameters_for_card_state(c.id.0, c.reps, c.interval as f32)
                    })
                    .unwrap_or_else(|| shared_parameters.clone());
                let memory_state = match c.memory_state {
                    Some(state) => state,
                    // cards that lack memory states after compute_memory_state have no FSRS items,
                    // implying a truncated or ignored revlog
                    None => {
                        let fsrs = FSRS::new(&card_parameters).ok()?;
                        memory_state_from_sm2_with_params(
                            &fsrs,
                            &card_parameters,
                            c.ease_factor(),
                            c.interval as f32,
                            HISTORICAL_RETENTION,
                        )
                        .ok()?
                        .into()
                    }
                };
                // Simulator DR should reflect the request, regardless of any
                // stale per-card desired retention persisted on cards.
                apply_simulation_desired_retention(&mut c, req.desired_retention);
                Card::convert_with_options(
                    c,
                    days_elapsed,
                    memory_state,
                    req.desired_retention,
                    &card_parameters,
                    &mut single_trace,
                )
            })
            .collect_vec();
        let introduced_today_count = self
            .search_cards(&format!("{} introduced:1", req.search), SortMode::NoOrder)?
            .len()
            .min(req.new_limit as usize);
        if req.new_limit > 0 {
            let new_cards = (0..new_cards).map(|i| fsrs::Card {
                id: -(i as i64),
                difficulty: f32::NEG_INFINITY,
                stability: 1e-8,              // Not filtered by fsrs-rs
                last_date: f32::NEG_INFINITY, // Treated as a new card in simulation
                due: ((introduced_today_count + i) / req.new_limit as usize) as f32,
                interval: f32::NEG_INFINITY,
                reps: 0,
                lapses: 0,
                desired_retention: req.desired_retention,
                parameters: shared_parameters.clone(),
            });
            converted_cards.extend(new_cards);
        }
        let deck_size = converted_cards.len();
        let p = self.get_optimal_retention_parameters(revlogs)?;

        // load balancing and review fuzz are not applied by the simulator
        let _ = parse_easy_days_percentages(&req.easy_days_percentages)?;
        let _ = self.timing_today()?.next_day_at;
        let _ = self.get_config_bool(BoolKey::LoadBalancerEnabled);

        let review_priority_fn = req
            .review_order
            .try_into()
            .ok()
            .and_then(create_review_priority_fn);

        let config = SimulatorConfig {
            deck_size,
            learn_span: req.days_to_simulate as usize,
            max_cost_perday: f32::MAX,
            max_ivl: req.max_interval as f32,
            first_rating_prob: p.first_rating_prob,
            review_rating_prob: p.review_rating_prob,
            learn_limit: req.new_limit as usize,
            review_limit: req.review_limit as usize,
            // always false (spec sched.new-cards-never-ignore-review-limit);
            // the request field is kept for wire compatibility and ignored
            new_cards_ignore_review_limit: false,
            suspend_after_lapses: req.suspend_after_lapse_count,
            post_scheduling_fn: None,
            review_priority_fn,
            review_rating_cost_fn: None,
            learning_step_transitions: p.learning_step_transitions,
            relearning_step_transitions: p.relearning_step_transitions,
            state_rating_costs: p.state_rating_costs,
            learning_step_count: req.learning_step_count as usize,
            relearning_step_count: req.relearning_step_count as usize,
        };

        Ok((config, converted_cards, preset_router))
    }

    pub fn simulate_review(
        &mut self,
        mut req: SimulateFsrsReviewRequest,
    ) -> Result<SimulateFsrsReviewResponse> {
        req.params = normalized_fsrs_parameters(&req.params)?;
        let (config, cards, preset_router) = self.simulate_request_to_config_inner(&req, true)?;
        let result = simulate_workload_for_desired_retention(
            &config,
            &req.params,
            &cards,
            req.desired_retention,
            preset_router.as_ref(),
        )?;
        Ok(SimulateFsrsReviewResponse {
            accumulated_knowledge_acquisition: result.memorized_cnt_per_day,
            daily_review_count: result
                .review_cnt_per_day
                .iter()
                .map(|x| *x as u32)
                .collect_vec(),
            daily_new_count: result
                .learn_cnt_per_day
                .iter()
                .map(|x| *x as u32)
                .collect_vec(),
            daily_time_cost: result.cost_per_day,
        })
    }

    pub fn simulate_workload(
        &mut self,
        mut req: SimulateFsrsReviewRequest,
    ) -> Result<SimulateFsrsWorkloadResponse> {
        req.params = normalized_fsrs_parameters(&req.params)?;
        let total_start = Instant::now();
        let (mut config, cards, preset_router) =
            self.simulate_request_to_config_inner(&req, true)?;
        let default_review_costs = config.state_rating_costs[1];
        let review_time_model_start = Instant::now();
        let model = self.build_help_me_decide_review_time_model(&req, default_review_costs)?;
        let review_time_model_elapsed_ms = review_time_model_start.elapsed().as_millis();
        let [review_time_again_seconds, review_time_hard_seconds, review_time_good_seconds, review_time_easy_seconds] =
            model.grade_flattened();
        let review_time_sample_counts = model.sample_counts_flattened();
        let model = Arc::new(model);
        install_review_time_cost_fn(&mut config, model.clone());
        let fallback_preset_name = workload_preset_label(&req);
        let workload_sweep_start = Instant::now();
        let sweep_context = WorkloadSweepContext {
            params: &req.params,
            cards: &cards,
            preset_router: preset_router.as_ref(),
            model: model.as_ref(),
            blend_alpha_override: req.help_me_decide_transition_blend_alpha,
            days_to_simulate: req.days_to_simulate as usize,
            split_workload_by_preset: req.split_workload_by_preset,
            fallback_preset_name: &fallback_preset_name,
        };
        let dr_workload = simulate_workload_sweep(&mut config, &sweep_context)?;
        let workload_sweep_elapsed_ms = workload_sweep_start.elapsed().as_millis();
        let reviewless_end_memorized = cards
            .iter()
            .fold(0., |p, c| p + c.retention_on(req.days_to_simulate as f32));
        let reviewless_end_weighted_memorized =
            weighted_memorized_for_cards(&cards, req.days_to_simulate as f32);
        let total_elapsed_ms = total_start.elapsed().as_millis();
        eprintln!(
            "{}",
            help_me_decide_timing_line(
                total_elapsed_ms,
                review_time_model_elapsed_ms,
                workload_sweep_elapsed_ms,
            )
        );
        Ok(SimulateFsrsWorkloadResponse {
            reviewless_end_memorized,
            reviewless_end_weighted_memorized,
            memorized: dr_workload.iter().map(|(k, v)| (*k, v.memorized)).collect(),
            cost: dr_workload.iter().map(|(k, v)| (*k, v.cost)).collect(),
            review_count: dr_workload
                .iter()
                .map(|(k, v)| (*k, v.review_count))
                .collect(),
            weighted_memorized: dr_workload
                .iter()
                .map(|(k, v)| (*k, v.weighted_memorized))
                .collect(),
            review_time_r_bucket_count: R_BUCKET_COUNT as u32,
            review_time_s_bucket_count: S_BUCKET_COUNT_FOR_UI as u32,
            review_time_again_seconds,
            review_time_hard_seconds,
            review_time_good_seconds,
            review_time_easy_seconds,
            review_time_sample_counts,
            review_time_again_coeffs: model
                .coeffs_for_group(HelpMeDecideReviewTimeModel::AGAIN_GROUP)
                .to_vec(),
            review_time_hard_coeffs: model
                .coeffs_for_group(HelpMeDecideReviewTimeModel::HARD_GROUP)
                .to_vec(),
            review_time_good_coeffs: model
                .coeffs_for_group(HelpMeDecideReviewTimeModel::GOOD_GROUP)
                .to_vec(),
            review_time_easy_coeffs: model
                .coeffs_for_group(HelpMeDecideReviewTimeModel::EASY_GROUP)
                .to_vec(),
            review_time_grade_weights: model.grade_weights().to_vec(),
            review_time_transition_probs: model.transition_probs_flattened(),
            review_time_transition_counts: model.transition_counts_flattened(),
            review_time_success_grade_probs: model.success_grade_probs_flattened(),
            review_time_success_grade_counts: model.success_grade_counts_flattened(),
            preset_workload: preset_workload_response(&dr_workload),
        })
    }
}

fn workload_preset_label(req: &SimulateFsrsReviewRequest) -> String {
    if req.workload_preset_label.is_empty() {
        "Preset".to_string()
    } else {
        req.workload_preset_label.clone()
    }
}

fn preset_workload_response(
    dr_workload: &HashMap<u32, WorkloadSweepPoint>,
) -> Vec<SimulateFsrsPresetWorkload> {
    let mut names = dr_workload
        .values()
        .flat_map(|point| point.preset_workload.keys().cloned())
        .collect::<HashSet<_>>()
        .into_iter()
        .collect_vec();
    names.sort();

    names
        .into_iter()
        .map(|name| {
            let mut point = SimulateFsrsPresetWorkload::default();
            for (dr, workload) in dr_workload {
                if let Some(workload_point) = workload.preset_workload.get(&name) {
                    point.cost.insert(*dr, workload_point.cost);
                    point.review_count.insert(*dr, workload_point.review_count);
                    point.learn_count.insert(*dr, workload_point.learn_count);
                    point.memorized.insert(*dr, workload_point.memorized);
                    point
                        .weighted_memorized
                        .insert(*dr, workload_point.weighted_memorized);
                }
                if let Some(workload_point) = workload.preset_reviewless_workload.get(&name) {
                    point
                        .reviewless_end_memorized
                        .insert(*dr, workload_point.memorized);
                    point
                        .reviewless_end_weighted_memorized
                        .insert(*dr, workload_point.weighted_memorized);
                }
            }
            point.name = name;
            point
        })
        .collect()
}

#[derive(Debug, PartialEq)]
struct WorkloadSweepPoint {
    memorized: f32,
    weighted_memorized: f32,
    cost: f32,
    review_count: u32,
    preset_workload: HashMap<String, PresetWorkloadPoint>,
    preset_reviewless_workload: HashMap<String, PresetWorkloadPoint>,
}

#[derive(Clone, Debug, Default, PartialEq)]
struct PresetWorkloadPoint {
    memorized: f32,
    weighted_memorized: f32,
    cost: f32,
    review_count: u32,
    learn_count: u32,
}

struct WorkloadSweepContext<'a> {
    params: &'a [f32],
    cards: &'a [fsrs::Card],
    preset_router: Option<&'a SimulationPresetRouter>,
    model: &'a HelpMeDecideReviewTimeModel,
    blend_alpha_override: Option<f32>,
    days_to_simulate: usize,
    split_workload_by_preset: bool,
    fallback_preset_name: &'a str,
}

fn simulate_workload_sweep(
    config: &mut SimulatorConfig,
    context: &WorkloadSweepContext,
) -> Result<HashMap<u32, WorkloadSweepPoint>> {
    if config.post_scheduling_fn.is_some() {
        simulate_workload_sweep_sequential(config, context)
    } else {
        simulate_workload_sweep_parallel(config, context)
    }
}

fn simulate_workload_sweep_sequential(
    config: &mut SimulatorConfig,
    context: &WorkloadSweepContext,
) -> Result<HashMap<u32, WorkloadSweepPoint>> {
    let mut dr_workload = HashMap::with_capacity(workload_dr_count());
    let base_review_rating_prob = config.review_rating_prob;
    for dr in WORKLOAD_MIN_DR..=WORKLOAD_MAX_DR {
        let desired_retention = dr as f32 / 100.;
        config.review_rating_prob = context.model.success_review_rating_prob_for_retrievability(
            desired_retention,
            base_review_rating_prob,
            context.blend_alpha_override,
        );
        dr_workload.insert(
            dr,
            simulate_workload_sweep_point(config, context, desired_retention)?,
        );
    }
    Ok(dr_workload)
}

fn simulate_workload_sweep_parallel(
    config: &SimulatorConfig,
    context: &WorkloadSweepContext,
) -> Result<HashMap<u32, WorkloadSweepPoint>> {
    let base_review_rating_prob = config.review_rating_prob;
    (WORKLOAD_MIN_DR..=WORKLOAD_MAX_DR)
        .into_par_iter()
        .map(|dr| {
            let desired_retention = dr as f32 / 100.;
            let review_rating_prob = context.model.success_review_rating_prob_for_retrievability(
                desired_retention,
                base_review_rating_prob,
                context.blend_alpha_override,
            );
            let config = simulator_config_for_review_rating_prob(config, review_rating_prob);
            Ok((
                dr,
                simulate_workload_sweep_point(&config, context, desired_retention)?,
            ))
        })
        .collect()
}

fn workload_dr_count() -> usize {
    (WORKLOAD_MAX_DR - WORKLOAD_MIN_DR + 1) as usize
}

fn simulator_config_for_review_rating_prob(
    config: &SimulatorConfig,
    review_rating_prob: [f32; 3],
) -> SimulatorConfig {
    SimulatorConfig {
        deck_size: config.deck_size,
        learn_span: config.learn_span,
        max_cost_perday: config.max_cost_perday,
        max_ivl: config.max_ivl,
        first_rating_prob: config.first_rating_prob,
        review_rating_prob,
        learn_limit: config.learn_limit,
        review_limit: config.review_limit,
        new_cards_ignore_review_limit: config.new_cards_ignore_review_limit,
        suspend_after_lapses: config.suspend_after_lapses,
        post_scheduling_fn: None,
        review_priority_fn: config.review_priority_fn.clone(),
        review_rating_cost_fn: config.review_rating_cost_fn.clone(),
        learning_step_transitions: config.learning_step_transitions,
        relearning_step_transitions: config.relearning_step_transitions,
        state_rating_costs: config.state_rating_costs,
        learning_step_count: config.learning_step_count,
        relearning_step_count: config.relearning_step_count,
    }
}

fn simulate_workload_sweep_point(
    config: &SimulatorConfig,
    context: &WorkloadSweepContext,
    desired_retention: f32,
) -> Result<WorkloadSweepPoint> {
    let (result, preset_workload) = if context.split_workload_by_preset {
        simulate_workload_split_summary_for_desired_retention(
            config,
            context.params,
            context.cards,
            desired_retention,
            context.preset_router,
            context.days_to_simulate,
            context.fallback_preset_name,
        )?
    } else {
        (
            simulate_workload_summary_for_desired_retention(
                config,
                context.params,
                context.cards,
                desired_retention,
                context.preset_router,
            )?,
            HashMap::new(),
        )
    };
    Ok(WorkloadSweepPoint {
        memorized: result.memorized,
        weighted_memorized: weighted_memorized_for_cards(
            &result.cards,
            simulation_end_date(context.days_to_simulate),
        ),
        cost: result.cost,
        review_count: result.review_count as u32 + result.learn_count as u32,
        preset_workload,
        preset_reviewless_workload: preset_reviewless_workload_for_cards(
            context.cards,
            context.preset_router,
            context.fallback_preset_name,
            simulation_end_date(context.days_to_simulate),
        ),
    })
}

fn apply_simulation_desired_retention(card: &mut Card, desired_retention: f32) {
    card.desired_retention = Some(desired_retention);
}

fn apply_simulation_desired_retention_to_cards(cards: &mut [fsrs::Card], desired_retention: f32) {
    for card in cards {
        card.desired_retention = desired_retention;
    }
}

fn simulation_cards_for_desired_retention(
    cards: &[fsrs::Card],
    desired_retention: f32,
) -> Vec<fsrs::Card> {
    let mut cards_for_dr = cards.to_vec();
    apply_simulation_desired_retention_to_cards(&mut cards_for_dr, desired_retention);
    cards_for_dr
}

fn simulation_card_update_fn(
    preset_router: Option<&SimulationPresetRouter>,
    desired_retention: f32,
) -> Result<Option<SimulatorCardUpdateFn>> {
    match preset_router {
        Some(router) => router.card_update_fn_for_simulation(desired_retention),
        None => Ok(None),
    }
}

fn simulate_workload_for_desired_retention(
    config: &SimulatorConfig,
    params: &[f32],
    cards: &[fsrs::Card],
    desired_retention: f32,
    preset_router: Option<&SimulationPresetRouter>,
) -> Result<fsrs::SimulationResult> {
    let cards_for_dr = simulation_cards_for_desired_retention(cards, desired_retention);
    if let Some(card_update_fn) = simulation_card_update_fn(preset_router, desired_retention)? {
        return Ok(simulate_with_card_update_fn(
            config,
            params,
            desired_retention,
            None,
            Some(cards_for_dr),
            &card_update_fn,
        )?);
    }
    Ok(simulate(
        config,
        params,
        desired_retention,
        None,
        Some(cards_for_dr),
    )?)
}

fn simulate_workload_summary_for_desired_retention(
    config: &SimulatorConfig,
    params: &[f32],
    cards: &[fsrs::Card],
    desired_retention: f32,
    preset_router: Option<&SimulationPresetRouter>,
) -> Result<fsrs::SimulationSummaryResult> {
    let cards_for_dr = simulation_cards_for_desired_retention(cards, desired_retention);
    if let Some(card_update_fn) = simulation_card_update_fn(preset_router, desired_retention)? {
        return Ok(simulate_summary_with_card_update_fn(
            config,
            params,
            desired_retention,
            None,
            Some(cards_for_dr),
            &card_update_fn,
        )?);
    }
    Ok(simulate_summary(
        config,
        params,
        desired_retention,
        None,
        Some(cards_for_dr),
    )?)
}

fn simulate_workload_split_summary_for_desired_retention(
    config: &SimulatorConfig,
    params: &[f32],
    cards: &[fsrs::Card],
    desired_retention: f32,
    preset_router: Option<&SimulationPresetRouter>,
    days_to_simulate: usize,
    fallback_preset_name: &str,
) -> Result<(
    fsrs::SimulationSummaryResult,
    HashMap<String, PresetWorkloadPoint>,
)> {
    let cards_for_dr = simulation_cards_for_desired_retention(cards, desired_retention);
    let preset_workload = Arc::new(Mutex::new(HashMap::<String, PresetWorkloadPoint>::new()));
    let event_fn =
        preset_workload_event_fn(preset_router, fallback_preset_name, preset_workload.clone())?;
    let card_update_fn = simulation_card_update_fn(preset_router, desired_retention)?;
    let result = simulate_summary_with_card_update_and_event_fn(
        config,
        params,
        desired_retention,
        None,
        Some(cards_for_dr),
        card_update_fn.as_ref(),
        &event_fn,
    )?;
    drop(event_fn);

    let mut preset_workload = Arc::try_unwrap(preset_workload)
        .unwrap_or_else(|_| unreachable!("simulation event recorder should not be shared"))
        .into_inner()
        .unwrap_or_else(|err| err.into_inner());
    accumulate_preset_memorized(
        &mut preset_workload,
        &result.cards,
        preset_router,
        fallback_preset_name,
        simulation_end_date(days_to_simulate),
    );

    Ok((result, preset_workload))
}

fn preset_workload_event_fn(
    preset_router: Option<&SimulationPresetRouter>,
    fallback_preset_name: &str,
    preset_workload: Arc<Mutex<HashMap<String, PresetWorkloadPoint>>>,
) -> Result<SimulatorEventFn> {
    let router = preset_router.cloned();
    let fallback_name = fallback_preset_name.to_string();

    Ok(SimulatorEventFn::new(
        move |card, event: SimulationEvent| {
            let preset_name = router
                .as_ref()
                .map(|router| router.active_preset_name_for_card(card))
                .unwrap_or(&fallback_name);
            let mut preset_workload = preset_workload
                .lock()
                .unwrap_or_else(|err| err.into_inner());
            let point = preset_workload.entry(preset_name.to_string()).or_default();
            point.cost += event.cost;
            if event.is_learn {
                point.learn_count += 1;
            } else {
                point.review_count += 1;
            }
        },
    ))
}

fn accumulate_preset_memorized(
    workload: &mut HashMap<String, PresetWorkloadPoint>,
    cards: &[fsrs::Card],
    preset_router: Option<&SimulationPresetRouter>,
    fallback_preset_name: &str,
    date: f32,
) {
    let mut s90 = SimulatedS90::default();
    for card in cards {
        if !(card.stability.is_finite() && card.stability > 0.0) {
            continue;
        }
        let preset_name = preset_router
            .map(|router| router.active_preset_name_for_card(card))
            .unwrap_or(fallback_preset_name);
        let point = workload.entry(preset_name.to_string()).or_default();
        let retrievability = card.retention_on(date);
        point.memorized += retrievability;
        point.weighted_memorized += retrievability * stability_weight(s90.of(card));
    }
}

fn preset_reviewless_workload_for_cards(
    cards: &[fsrs::Card],
    preset_router: Option<&SimulationPresetRouter>,
    fallback_preset_name: &str,
    date: f32,
) -> HashMap<String, PresetWorkloadPoint> {
    let mut workload = HashMap::new();
    accumulate_preset_memorized(
        &mut workload,
        cards,
        preset_router,
        fallback_preset_name,
        date,
    );
    workload
}

/// The weight of a card's S90 in the R*f(S) graph.
fn stability_weight(s90: f32) -> f32 {
    1.0 - ((-8.0 / 365.0) * s90).exp()
}

/// The S90 of simulated cards, for the R*f(S) weights (spec
/// deck-options.simulator-fsrs-only: every stability the graphs use is the
/// S90). A simulated FSRS-7 card has one stability (difficulty 5, fast
/// stability equal to it), and its S90 grows smoothly with it: the S90 is
/// solved exactly on a log grid once per parameter set and interpolated in
/// log space between grid points. The weight it gives is within 0.00005 of
/// the exact S90's weight (the S90 within 0.2% from one day up); solving it
/// for every card of every desired-retention point of a sweep would take
/// seconds.
#[derive(Default)]
struct SimulatedS90 {
    grids: HashMap<*const Vec<f32>, Option<S90Grid>>,
}

impl SimulatedS90 {
    fn of(&mut self, card: &fsrs::Card) -> f32 {
        self.grids
            .entry(Arc::as_ptr(&card.parameters))
            .or_insert_with(|| S90Grid::new(&card.parameters))
            .as_ref()
            .map_or(card.stability, |grid| grid.s90(card.stability))
    }
}

struct S90Grid {
    log_s90: Vec<f32>,
}

impl S90Grid {
    const POINTS: usize = 400;
    const LOW: f32 = 0.0001;
    const HIGH: f32 = 36_500.0;

    fn step() -> f32 {
        (Self::HIGH.ln() - Self::LOW.ln()) / (Self::POINTS - 1) as f32
    }

    fn new(params: &[f32]) -> Option<Self> {
        Some(Self::with_model(&FSRS::new(params).ok()?))
    }

    fn with_model(fsrs: &FSRS) -> Self {
        let log_s90 = (0..Self::POINTS)
            .map(|i| single_trace_s90(fsrs, Self::log_stability(i).exp()).ln())
            .collect();
        Self { log_s90 }
    }

    fn log_stability(index: usize) -> f32 {
        Self::LOW.ln() + Self::step() * index as f32
    }

    /// The single-trace stability whose S90 is `s90`, to f32 precision:
    /// interpolated in log space between the two grid points around it,
    /// then corrected with the exact S90 along the slope between them (the
    /// log S90 is nearly linear there, so each step cuts the error about a
    /// hundredfold). Clamped to the grid's ends.
    fn stability_for_s90(&self, fsrs: &FSRS, s90: f32) -> f32 {
        let target = s90.ln();
        let upper = self.log_s90.partition_point(|&log_s90| log_s90 < target);
        if upper == 0 {
            return Self::LOW;
        }
        if upper == Self::POINTS {
            return Self::HIGH;
        }
        let (low, high) = (self.log_s90[upper - 1], self.log_s90[upper]);
        let slope = (high - low) / Self::step();
        let mut log_stability = Self::log_stability(upper - 1) + (target - low) / slope;
        for _ in 0..4 {
            let error = single_trace_s90(fsrs, log_stability.exp()).ln() - target;
            if error.abs() < 1e-6 {
                break;
            }
            log_stability -= error / slope;
        }
        log_stability.exp()
    }

    fn s90(&self, stability: f32) -> f32 {
        let position =
            (stability.clamp(Self::LOW, Self::HIGH).ln() - Self::LOW.ln()) / Self::step();
        let index = (position.floor() as usize).min(Self::POINTS - 2);
        let fraction = position - index as f32;
        (self.log_s90[index] + (self.log_s90[index + 1] - self.log_s90[index]) * fraction).exp()
    }
}

/// The S90 of the one trace fsrs-rs simulates: difficulty 5 and a fast
/// stability equal to the stability, in the curve (`SimulatedFsrs7`).
fn single_trace_s90(fsrs: &FSRS, stability: f32) -> f32 {
    fsrs.interval_at_retrievability(
        fsrs::MemoryState {
            stability,
            difficulty: 5.0,
            stability_fast: stability,
        },
        0.9,
    )
}

/// The stability an existing card starts a simulation with (spec
/// deck-options.simulator-fsrs-only). fsrs-rs simulates one trace, so a card
/// starts with the single-trace stability whose S90 equals the S90 of its
/// whole FSRS-7 state (stability, fast stability, difficulty); passing its
/// internal stability gave another S90 and so another first interval. One
/// model and one grid per parameter set.
#[derive(Default)]
pub(crate) struct SingleTraceStability {
    models: HashMap<*const Vec<f32>, Option<(FSRS, S90Grid)>>,
}

impl SingleTraceStability {
    fn of(&mut self, parameters: &Arc<Vec<f32>>, memory_state: FsrsMemoryState) -> f32 {
        let Some((fsrs, grid)) = self
            .models
            .entry(Arc::as_ptr(parameters))
            .or_insert_with(|| {
                let fsrs = FSRS::new(parameters).ok()?;
                let grid = S90Grid::with_model(&fsrs);
                Some((fsrs, grid))
            })
            .as_ref()
        else {
            return memory_state.stability_internal;
        };
        let s90 = fsrs.interval_at_retrievability(memory_state.into(), 0.9);
        if !(s90.is_finite() && s90 > 0.0) {
            return memory_state.stability_internal;
        }
        grid.stability_for_s90(fsrs, s90)
    }
}

fn simulation_end_date(learn_span: usize) -> f32 {
    learn_span.saturating_sub(1) as f32
}

fn weighted_memorized_for_cards(cards: &[fsrs::Card], date: f32) -> f32 {
    let mut s90 = SimulatedS90::default();
    cards
        .iter()
        .filter(|card| card.stability.is_finite() && card.stability > 0.0)
        .map(|card| card.retention_on(date) * stability_weight(s90.of(card)))
        .sum()
}

impl Card {
    pub(crate) fn convert(
        card: Card,
        days_elapsed: i32,
        memory_state: FsrsMemoryState,
        desired_retention: f32,
        parameters: Arc<Vec<f32>>,
        single_trace: &mut SingleTraceStability,
    ) -> Option<fsrs::Card> {
        Self::convert_with_options(
            card,
            days_elapsed,
            memory_state,
            desired_retention,
            &parameters,
            single_trace,
        )
    }

    pub(crate) fn convert_with_options(
        card: Card,
        days_elapsed: i32,
        memory_state: FsrsMemoryState,
        default_desired_retention: f32,
        parameters: &Arc<Vec<f32>>,
        single_trace: &mut SingleTraceStability,
    ) -> Option<fsrs::Card> {
        let (last_date, due) = match card.queue {
            CardQueue::DayLearn | CardQueue::Review => {
                let relative_due = card.original_or_current_due() - days_elapsed;
                (
                    (relative_due - card.interval as i32).min(0) as f32,
                    relative_due as f32,
                )
            }
            CardQueue::Learn | CardQueue::SchedBuried | CardQueue::UserBuried => (0.0, 0.0),
            CardQueue::New | CardQueue::PreviewRepeat | CardQueue::Suspended => return None,
        };
        let stability = single_trace.of(parameters, memory_state);
        Some(fsrs::Card {
            id: card.id.0,
            difficulty: memory_state.difficulty,
            stability,
            last_date,
            due,
            interval: card.interval as f32,
            reps: card.reps,
            lapses: card.lapses,
            desired_retention: card.desired_retention.unwrap_or(default_desired_retention),
            parameters: parameters.clone(),
        })
    }
}

/// The FSRS-7 parameters a simulation runs with (spec sched.fsrs7-only):
/// anything but 34 finite values means the FSRS-7 defaults.
pub(crate) fn normalized_fsrs_parameters(params: &[f32]) -> Result<Vec<f32>> {
    Ok(crate::deckconfig::effective_fsrs7_params(params).to_vec())
}

#[cfg(test)]
mod tests {
    use std::collections::HashMap;
    use std::sync::Arc;

    use anki_proto::scheduler::SimulateFsrsReviewRequest;
    use fsrs::Card as SimCard;
    use fsrs::SimulatorCardUpdatePhase;
    use fsrs::SimulatorConfig;
    use fsrs::DEFAULT_PARAMETERS;

    use super::apply_simulation_desired_retention;
    use super::apply_simulation_desired_retention_to_cards;
    use super::create_review_priority_fn;
    use super::simulate_workload_for_desired_retention;
    use super::SimulationPreset;
    use super::SimulationPresetRoute;
    use super::SimulationPresetRouter;
    use crate::card::Card;
    use crate::deckconfig::ReviewCardOrder;
    use crate::prelude::*;
    use crate::scheduler::fsrs::preset::AddonFsrsPreset;
    use crate::scheduler::fsrs::preset::AddonFsrsVersion;
    use crate::scheduler::fsrs::preset::FsrsPresetOverlay;
    use crate::scheduler::fsrs::preset::FsrsPresetRule;
    use crate::scheduler::fsrs::preset::FsrsPresetSimulatorRule;
    use crate::scheduler::fsrs::preset::FSRS_PRESET_OVERLAY_CONFIG_KEY;
    use crate::scheduler::fsrs::review_time_model::consume_review_repetition;
    use crate::scheduler::fsrs::review_time_model::include_repetitions_in_regression;
    use crate::scheduler::fsrs::review_time_model::install_review_time_cost_fn;
    use crate::scheduler::fsrs::review_time_model::HelpMeDecideReviewTimeModel;
    use crate::scheduler::fsrs::review_time_model::R_BUCKET_COUNT;
    use crate::tests::NoteAdder;

    fn no_transitions() -> [[u32; 4]; 4] {
        [[0u32; 4]; 4]
    }

    fn synthetic_fail_model() -> HelpMeDecideReviewTimeModel {
        HelpMeDecideReviewTimeModel::from_samples(
            &[
                (0.9, 5.0, 1.0, 5.0, 1, 27.3),
                (0.8, 7.0, 2.0, 6.0, 1, 40.6),
                (0.7, 9.0, 3.0, 7.0, 1, 53.9),
                (0.6, 6.0, 4.0, 6.5, 1, 47.2),
                (0.5, 8.0, 1.0, 5.5, 1, 40.5),
                (0.85, 10.0, 2.0, 7.5, 1, 52.45),
            ],
            no_transitions(),
            false,
            [20.0, 18.0, 12.0, 9.0],
        )
    }

    #[test]
    fn review_time_model_uses_five_percent_r_buckets() {
        assert_eq!(HelpMeDecideReviewTimeModel::r_bucket(1.0), 0);
        assert_eq!(HelpMeDecideReviewTimeModel::r_bucket(0.95), 0);
        assert_eq!(HelpMeDecideReviewTimeModel::r_bucket(0.949), 1);
        assert_eq!(HelpMeDecideReviewTimeModel::r_bucket(0.90), 1);
    }

    #[test]
    fn review_time_model_uses_linear_regression_on_retrievability() {
        let model = synthetic_fail_model();
        let high_r = model.cost_for(0.9, 7.0, 2.0, 6.0, 1);
        let low_r = model.cost_for(0.7, 7.0, 2.0, 6.0, 1);
        assert!(low_r > high_r);
    }

    #[test]
    fn help_me_decide_timing_line_includes_expected_fields() {
        assert_eq!(
            super::help_me_decide_timing_line(123, 45, 67),
            "[help-me-decide timing] total=123ms review_time_model=45ms workload_sweep=67ms"
        );
    }

    #[test]
    fn weighted_memorized_for_cards_uses_retrievability_times_stability_weight() {
        let parameters = Arc::new(DEFAULT_PARAMETERS.to_vec());
        let high_stability = SimCard {
            id: 1,
            stability: 365.0,
            last_date: 0.0,
            parameters: parameters.clone(),
            ..Default::default()
        };
        let low_stability = SimCard {
            id: 2,
            stability: 1.0,
            last_date: 0.0,
            parameters,
            ..Default::default()
        };
        let never_learned = SimCard {
            id: 3,
            stability: f32::NEG_INFINITY,
            ..Default::default()
        };
        let result = fsrs::SimulationResult {
            memorized_cnt_per_day: Vec::new(),
            review_cnt_per_day: Vec::new(),
            learn_cnt_per_day: Vec::new(),
            cost_per_day: Vec::new(),
            correct_cnt_per_day: Vec::new(),
            introduced_cnt_per_day: Vec::new(),
            cards: vec![high_stability, low_stability, never_learned],
        };

        // each card is weighted by its S90, not by the simulator's internal
        // stability (spec deck-options.simulator-fsrs-only)
        let fsrs = fsrs::FSRS::new(&DEFAULT_PARAMETERS).unwrap();
        let exact_s90 = |stability: f32| {
            fsrs.interval_at_retrievability(
                fsrs::MemoryState {
                    stability,
                    difficulty: 5.0,
                    stability_fast: stability,
                },
                0.9,
            )
        };
        let end_date = 9.0;
        let expected = result.cards[0].retention_on(end_date)
            * super::stability_weight(exact_s90(result.cards[0].stability))
            + result.cards[1].retention_on(end_date)
                * super::stability_weight(exact_s90(result.cards[1].stability));
        let weighted_memorized =
            super::weighted_memorized_for_cards(&result.cards, super::simulation_end_date(10));

        assert!((weighted_memorized - expected).abs() < 1e-4 * expected);
        assert!(super::stability_weight(365.0) > 0.99);
        assert!(super::stability_weight(1.0) < 0.03);
    }

    // Pins spec/deck-options.md#deck-options.simulator-fsrs-only: fsrs-rs
    // simulates one trace, so an existing card starts with the single-trace
    // stability whose S90 is the S90 of its whole state, and its first
    // simulated interval at 90% is its real one.
    #[test]
    fn an_existing_card_starts_the_simulation_with_its_own_s90() {
        use crate::card::CardQueue;
        use crate::card::FsrsMemoryState;

        let parameters = Arc::new(DEFAULT_PARAMETERS.to_vec());
        let fsrs = fsrs::FSRS::new(&parameters).unwrap();
        let mut single_trace = super::SingleTraceStability::default();
        // (stability, fast stability, difficulty) from the FSRS-7 review
        for (stability, fast, difficulty, real_s90) in
            [(10.0, 3.0, 8.0, 4.11), (30.0, 5.0, 3.0, 94.38)]
        {
            let state = fsrs::MemoryState {
                stability,
                difficulty,
                stability_fast: fast,
            };
            let s90 = fsrs.interval_at_retrievability(state, 0.9);
            assert!((s90 - real_s90).abs() < 0.01, "{s90}");
            let memory_state = FsrsMemoryState {
                stability: s90,
                stability_internal: stability,
                stability_fast: Some(fast),
                difficulty,
            };
            for queue in [CardQueue::Review, CardQueue::Learn] {
                let card = Card {
                    queue,
                    interval: 5,
                    ..Default::default()
                };
                let simulated = Card::convert_with_options(
                    card,
                    100,
                    memory_state,
                    0.9,
                    &parameters,
                    &mut single_trace,
                )
                .unwrap();
                let simulated_s90 = super::single_trace_s90(&fsrs, simulated.stability);
                assert!(
                    (simulated_s90 / s90 - 1.0).abs() < 1e-5,
                    "{queue:?}: {simulated_s90} against {s90}"
                );
                assert_eq!(simulated.difficulty, difficulty);
            }
        }
        // and over the whole range of states a card can hold
        for i in 0..400 {
            let stability = 0.01 * 1.04f32.powi(i);
            for (fast_ratio, difficulty) in [(0.1, 1.0), (0.5, 5.0), (1.0, 10.0)] {
                let memory_state = FsrsMemoryState {
                    stability: 0.0,
                    stability_internal: stability,
                    stability_fast: Some(stability * fast_ratio),
                    difficulty,
                };
                let s90 = fsrs.interval_at_retrievability(memory_state.into(), 0.9);
                let simulated = single_trace.of(&parameters, memory_state);
                let simulated_s90 = super::single_trace_s90(&fsrs, simulated);
                if s90 > 0.01 && s90 < 30_000.0 {
                    assert!(
                        (simulated_s90 / s90 - 1.0).abs() < 1e-4,
                        "{stability} {fast_ratio} {difficulty}: {simulated_s90} against {s90}"
                    );
                }
            }
        }
    }

    #[test]
    fn simulated_s90_weights_match_the_exact_s90_weights() {
        let fsrs = fsrs::FSRS::new(&DEFAULT_PARAMETERS).unwrap();
        let grid = super::S90Grid::new(&DEFAULT_PARAMETERS).unwrap();
        let mut stability = 0.0001_f32;
        let (mut max_relative, mut max_weight) = (0.0_f32, 0.0_f32);
        while stability < 36_500.0 {
            let exact = fsrs.interval_at_retrievability(
                fsrs::MemoryState {
                    stability,
                    difficulty: 5.0,
                    stability_fast: stability,
                },
                0.9,
            );
            let approx = grid.s90(stability);
            if stability >= 1.0 {
                max_relative = max_relative.max((approx / exact - 1.0).abs());
            }
            max_weight = max_weight
                .max((super::stability_weight(approx) - super::stability_weight(exact)).abs());
            stability *= 1.07;
        }
        // measured: 0.10% and 0.00002; the S90 errs most below one day,
        // where the model's clamps bend its curve and the weight is near 0
        assert!(max_relative < 2e-3, "{max_relative}");
        assert!(max_weight < 5e-5, "{max_weight}");
    }

    #[test]
    fn parallel_workload_sweep_matches_sequential_sweep() {
        let model = Arc::new(synthetic_fail_model());
        let cards = vec![SimCard {
            id: 1,
            difficulty: 5.0,
            stability: 10.0,
            last_date: -1.0,
            due: 0.0,
            interval: 1.0,
            reps: 2,
            lapses: 0,
            desired_retention: 0.85,
            parameters: Arc::new(DEFAULT_PARAMETERS.to_vec()),
        }];
        let config = || {
            let mut config = SimulatorConfig {
                deck_size: 1,
                learn_span: 7,
                learn_limit: 0,
                review_limit: 9999,
                review_rating_prob: [0.0, 1.0, 0.0],
                ..Default::default()
            };
            install_review_time_cost_fn(&mut config, model.clone());
            config
        };
        let mut sequential_config = config();
        let parallel_config = config();
        let context = super::WorkloadSweepContext {
            params: &DEFAULT_PARAMETERS,
            cards: &cards,
            preset_router: None,
            model: model.as_ref(),
            blend_alpha_override: None,
            days_to_simulate: 7,
            split_workload_by_preset: false,
            fallback_preset_name: "Preset",
        };

        let sequential =
            super::simulate_workload_sweep_sequential(&mut sequential_config, &context).unwrap();
        let parallel = super::simulate_workload_sweep_parallel(&parallel_config, &context).unwrap();

        assert_eq!(parallel, sequential);
        assert_eq!(parallel.len(), super::workload_dr_count());
        assert!(!parallel.contains_key(&(super::WORKLOAD_MIN_DR - 1)));
        assert!(parallel.contains_key(&super::WORKLOAD_MIN_DR));
        assert!(parallel.contains_key(&super::WORKLOAD_MAX_DR));
    }

    #[test]
    fn simulator_preset_router_uses_addon_params_for_matching_cards() -> Result<()> {
        let mut col = Collection::new();
        let tagged_note = NoteAdder::basic(&mut col).add(&mut col);
        NoteAdder::basic(&mut col)
            .fields(&["other", "back"])
            .add(&mut col);
        col.add_tags_to_notes(&[tagged_note.id], "fixed")?;
        let addon_params = vec![1.0; DEFAULT_PARAMETERS.len()];
        col.set_config(
            FSRS_PRESET_OVERLAY_CONFIG_KEY,
            &FsrsPresetOverlay {
                presets: vec![AddonFsrsPreset {
                    id: "addon:test:fixed".into(),
                    name: "Fixed".into(),
                    fsrs_version: AddonFsrsVersion::Seven,
                    params: addon_params.clone(),
                    desired_retention: 0.85,
                    historical_retention: 0.9,
                    ignore_revlogs_before_date: String::new(),
                }],
                rules: vec![FsrsPresetRule {
                    search: "tag:fixed".into(),
                    preset_id: "addon:test:fixed".into(),
                }],
                simulator_rules: Vec::new(),
            },
        )?;
        let cards = col.all_cards_for_search("")?;
        let request = SimulateFsrsReviewRequest {
            params: DEFAULT_PARAMETERS.to_vec(),
            max_interval: 36500,
            ..Default::default()
        };

        let router = col.simulation_preset_router(&request, &cards)?.unwrap();
        let tagged_card_id = cards
            .iter()
            .find(|card| card.note_id == tagged_note.id)
            .unwrap()
            .id
            .0;

        let preset = router.presets_by_card.get(&tagged_card_id).unwrap();
        assert_eq!(preset.parameters.as_ref().unwrap().as_slice(), addon_params);

        let update_fn = router.card_update_fn(0.9)?;
        let mut card = SimCard {
            id: tagged_card_id,
            difficulty: 5.0,
            stability: 10.0,
            interval: 10.0,
            desired_retention: 0.75,
            parameters: Arc::new(DEFAULT_PARAMETERS.to_vec()),
            ..Default::default()
        };

        update_fn(&mut card, SimulatorCardUpdatePhase::BeforeMemoryUpdate);
        assert_eq!(card.parameters.as_slice(), addon_params);

        update_fn(&mut card, SimulatorCardUpdatePhase::AfterMemoryUpdate);
        assert_eq!(card.parameters.as_slice(), addon_params);
        assert_eq!(card.desired_retention, 0.9);

        Ok(())
    }

    #[test]
    fn simulator_preset_router_scopes_simulator_rule_search() -> Result<()> {
        let mut col = Collection::new();
        let tagged_note = NoteAdder::basic(&mut col).add(&mut col);
        NoteAdder::basic(&mut col)
            .fields(&["other", "back"])
            .add(&mut col);
        col.add_tags_to_notes(&[tagged_note.id], "route")?;
        col.set_config(
            FSRS_PRESET_OVERLAY_CONFIG_KEY,
            &FsrsPresetOverlay {
                presets: vec![AddonFsrsPreset {
                    id: "addon:test:route".into(),
                    name: "Route".into(),
                    fsrs_version: AddonFsrsVersion::Seven,
                    params: vec![1.0; 34],
                    desired_retention: 0.85,
                    historical_retention: 0.9,
                    ignore_revlogs_before_date: String::new(),
                }],
                rules: Vec::new(),
                simulator_rules: vec![FsrsPresetSimulatorRule {
                    preset_id: "addon:test:route".into(),
                    search: Some("tag:route".into()),
                    min_interval_days: Some(30.0),
                    ..Default::default()
                }],
            },
        )?;
        let cards = col.all_cards_for_search("")?;
        let request = SimulateFsrsReviewRequest {
            params: DEFAULT_PARAMETERS.to_vec(),
            max_interval: 36500,
            ..Default::default()
        };

        let router = col.simulation_preset_router(&request, &cards)?.unwrap();
        let tagged_card_id = cards
            .iter()
            .find(|card| card.note_id == tagged_note.id)
            .unwrap()
            .id
            .0;
        let untagged_card_id = cards
            .iter()
            .find(|card| card.note_id != tagged_note.id)
            .unwrap()
            .id
            .0;

        let tagged_young = router
            .parameters_for_card_state(tagged_card_id, 0, 10.0)
            .unwrap();
        let tagged_mature = router
            .parameters_for_card_state(tagged_card_id, 0, 30.0)
            .unwrap();
        let untagged_mature = router
            .parameters_for_card_state(untagged_card_id, 0, 30.0)
            .unwrap();

        assert_eq!(tagged_young.as_slice(), DEFAULT_PARAMETERS.as_slice());
        assert_eq!(tagged_mature.as_slice(), vec![1.0; 34].as_slice());
        assert_eq!(untagged_mature.as_slice(), DEFAULT_PARAMETERS.as_slice());

        Ok(())
    }

    #[test]
    fn simulator_preset_router_applies_rule_by_reps_and_interval() {
        let fallback_parameters = Arc::new(vec![0.0; DEFAULT_PARAMETERS.len()]);
        let routed_parameters = Arc::new(DEFAULT_PARAMETERS.to_vec());
        let router = SimulationPresetRouter {
            fallback: SimulationPreset {
                name: "Fallback".into(),
                parameters: Some(fallback_parameters.clone()),
            },
            presets_by_card: HashMap::new(),
            routes: vec![SimulationPresetRoute {
                card_ids: None,
                min_reps: Some(1),
                max_reps: None,
                min_interval_days: Some(5.0),
                max_interval_days: Some(20.0),
                preset: SimulationPreset {
                    name: "Routed".into(),
                    parameters: Some(routed_parameters.clone()),
                },
            }],
        };
        let update_fn = router.card_update_fn(0.85).unwrap();
        let mut card = SimCard {
            difficulty: 5.0,
            stability: 10.0,
            reps: 0,
            interval: 10.0,
            ..Default::default()
        };

        update_fn(&mut card, SimulatorCardUpdatePhase::AfterMemoryUpdate);
        assert_eq!(card.desired_retention, 0.85);
        assert!(Arc::ptr_eq(&card.parameters, &fallback_parameters));

        card.reps = 1;
        update_fn(&mut card, SimulatorCardUpdatePhase::BeforeMemoryUpdate);
        assert!(Arc::ptr_eq(&card.parameters, &routed_parameters));

        update_fn(&mut card, SimulatorCardUpdatePhase::AfterMemoryUpdate);
        assert!(Arc::ptr_eq(&card.parameters, &routed_parameters));
        assert_eq!(card.desired_retention, 0.85);

        card.interval = 30.0;
        update_fn(&mut card, SimulatorCardUpdatePhase::BeforeMemoryUpdate);
        assert!(Arc::ptr_eq(&card.parameters, &fallback_parameters));
        update_fn(&mut card, SimulatorCardUpdatePhase::AfterMemoryUpdate);
        assert_eq!(card.desired_retention, 0.85);
    }

    #[test]
    fn review_priority_fn_reflects_review_order() {
        let short_low_r = SimCard {
            id: 1,
            difficulty: 3.0,
            stability: 5.0,
            last_date: -5.0,
            due: -1.0,
            interval: 5.0,
            reps: 0,
            lapses: 0,
            desired_retention: 0.9,
            parameters: std::sync::Arc::new(DEFAULT_PARAMETERS.to_vec()),
        };
        let long_high_r = SimCard {
            id: 2,
            difficulty: 7.0,
            stability: 50.0,
            last_date: -5.0,
            due: -5.0,
            interval: 50.0,
            reps: 0,
            lapses: 0,
            desired_retention: 0.9,
            parameters: std::sync::Arc::new(DEFAULT_PARAMETERS.to_vec()),
        };

        let interval_ascending =
            create_review_priority_fn(ReviewCardOrder::IntervalsAscending).unwrap();
        assert!(interval_ascending(&short_low_r) < interval_ascending(&long_high_r));

        let interval_descending =
            create_review_priority_fn(ReviewCardOrder::IntervalsDescending).unwrap();
        assert!(interval_descending(&short_low_r) > interval_descending(&long_high_r));

        let retrievability_ascending =
            create_review_priority_fn(ReviewCardOrder::RetrievabilityAscending).unwrap();
        assert!(retrievability_ascending(&short_low_r) < retrievability_ascending(&long_high_r));

        let retrievability_descending =
            create_review_priority_fn(ReviewCardOrder::RetrievabilityDescending).unwrap();
        assert!(retrievability_descending(&short_low_r) > retrievability_descending(&long_high_r));
    }

    #[test]
    fn review_priority_changes_limited_workload_simulation() {
        let short = SimCard {
            id: 1,
            difficulty: 5.0,
            stability: 10.0,
            last_date: -10.0,
            due: -1.0,
            interval: 10.0,
            reps: 0,
            lapses: 0,
            desired_retention: 0.9,
            parameters: std::sync::Arc::new(DEFAULT_PARAMETERS.to_vec()),
        };
        let long = SimCard {
            id: 2,
            difficulty: 5.0,
            stability: 50.0,
            last_date: -50.0,
            due: -5.0,
            interval: 50.0,
            reps: 0,
            lapses: 0,
            desired_retention: 0.9,
            parameters: std::sync::Arc::new(DEFAULT_PARAMETERS.to_vec()),
        };
        let cards = vec![short, long];
        let mut ascending_config = SimulatorConfig {
            deck_size: cards.len(),
            learn_span: 1,
            learn_limit: 0,
            review_limit: 1,
            review_rating_prob: [0.0, 1.0, 0.0],
            ..Default::default()
        };
        ascending_config.review_priority_fn =
            create_review_priority_fn(ReviewCardOrder::IntervalsAscending);
        let mut descending_config = SimulatorConfig {
            deck_size: cards.len(),
            learn_span: 1,
            learn_limit: 0,
            review_limit: 1,
            review_rating_prob: [0.0, 1.0, 0.0],
            ..Default::default()
        };
        descending_config.review_priority_fn =
            create_review_priority_fn(ReviewCardOrder::IntervalsDescending);

        let ascending = simulate_workload_for_desired_retention(
            &ascending_config,
            &DEFAULT_PARAMETERS,
            &cards,
            0.9,
            None,
        )
        .unwrap();
        let descending = simulate_workload_for_desired_retention(
            &descending_config,
            &DEFAULT_PARAMETERS,
            &cards,
            0.9,
            None,
        )
        .unwrap();

        assert_eq!(ascending.cards[0].last_date, 0.0);
        assert_eq!(ascending.cards[1].last_date, -50.0);
        assert_eq!(descending.cards[0].last_date, -10.0);
        assert_eq!(descending.cards[1].last_date, 0.0);
    }

    #[test]
    fn grade_matrix_uses_per_grade_regression() {
        let samples = vec![
            (0.9, 5.0, 2.0, 5.0, 1, 30.0),
            (0.9, 5.0, 2.0, 5.0, 2, 20.0),
            (0.9, 5.0, 2.0, 5.0, 3, 10.0),
            (0.9, 5.0, 2.0, 5.0, 4, 5.0),
            (0.8, 5.0, 2.0, 5.0, 1, 33.0),
            (0.8, 5.0, 2.0, 5.0, 2, 23.0),
            (0.8, 5.0, 2.0, 5.0, 3, 13.0),
            (0.8, 5.0, 2.0, 5.0, 4, 8.0),
            (0.7, 5.0, 2.0, 5.0, 1, 36.0),
            (0.7, 5.0, 2.0, 5.0, 2, 26.0),
            (0.7, 5.0, 2.0, 5.0, 3, 16.0),
            (0.7, 5.0, 2.0, 5.0, 4, 11.0),
        ];
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &samples,
            no_transitions(),
            false,
            [1.0, 1.0, 1.0, 1.0],
        );
        let [again, hard, good, easy] = model.grade_flattened();
        let rb = HelpMeDecideReviewTimeModel::r_bucket(0.9);
        let idx = rb;
        assert!(again[idx] > hard[idx]);
        assert!(hard[idx] > good[idx]);
        assert!(good[idx] > easy[idx]);
    }

    #[test]
    fn sample_count_matrix_tracks_observed_samples() {
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &[(0.9, 5.0, 2.0, 5.0, 1, 30.0), (0.9, 5.0, 2.0, 5.0, 3, 10.0)],
            no_transitions(),
            false,
            [1.0, 1.0, 1.0, 1.0],
        );
        let rb = HelpMeDecideReviewTimeModel::r_bucket(0.9);
        let counts = model.sample_counts_flattened();
        assert_eq!(counts[rb], 2);
    }

    #[test]
    fn review_time_model_falls_back_to_constant_with_single_sample() {
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &[(0.7, 12.0, 2.0, 5.0, 2, 9.0)],
            no_transitions(),
            false,
            [1.0, 1.0, 1.0, 1.0],
        );
        assert!((model.cost_for(0.2, 0.0, 2.0, 5.0, 2) - 9.0).abs() < 0.0001);
        assert!((model.cost_for(0.9, 0.0, 2.0, 5.0, 2) - 9.0).abs() < 0.0001);
    }

    #[test]
    fn review_time_model_uses_stability_factor() {
        let model = synthetic_fail_model();
        let low_s = model.cost_for(0.8, 5.0, 2.0, 6.0, 1);
        let high_s = model.cost_for(0.8, 9.0, 2.0, 6.0, 1);
        assert!(high_s > low_s);
    }

    #[test]
    fn review_time_model_uses_repetition_factor() {
        let model = synthetic_fail_model();
        let low_reps = model.cost_for(0.8, 7.0, 1.0, 6.0, 1);
        let high_reps = model.cost_for(0.8, 7.0, 4.0, 6.0, 1);
        assert!(high_reps > low_reps);
    }

    #[test]
    fn review_time_model_review_cost_uses_card_repetitions() {
        let model = synthetic_fail_model();
        let low_reps = model.review_cost_for_rating(0.8, 7.0, 1.0, 6.0, 1);
        let high_reps = model.review_cost_for_rating(0.8, 7.0, 4.0, 6.0, 1);
        assert!(high_reps > low_reps);
    }

    #[test]
    fn review_time_cost_fn_uses_simulated_card_repetitions() {
        let mut config = SimulatorConfig::default();
        install_review_time_cost_fn(&mut config, Arc::new(synthetic_fail_model()));
        let cost_fn = config.review_rating_cost_fn.as_ref().unwrap();
        let low_reps = SimCard {
            stability: 7.0,
            difficulty: 6.0,
            reps: 1,
            ..Default::default()
        };
        let high_reps = SimCard {
            reps: 4,
            ..low_reps.clone()
        };

        assert!(cost_fn(&high_reps, 1, 0.8) > cost_fn(&low_reps, 1, 0.8));
    }

    #[test]
    fn review_time_model_uses_difficulty_factor() {
        let model = synthetic_fail_model();
        let low_d = model.cost_for(0.8, 7.0, 2.0, 5.0, 1);
        let high_d = model.cost_for(0.8, 7.0, 2.0, 8.0, 1);
        assert!(high_d > low_d);
    }

    #[test]
    fn grade_weights_default_to_uniform_without_transitions() {
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &[
                (0.8, 5.0, 2.0, 5.0, 1, 20.0),
                (0.8, 5.0, 2.0, 5.0, 2, 20.0),
                (0.8, 5.0, 2.0, 5.0, 2, 20.0),
                (0.8, 5.0, 2.0, 5.0, 3, 20.0),
            ],
            no_transitions(),
            false,
            [1.0, 1.0, 1.0, 1.0],
        );
        let weights = model.grade_weights();
        assert!((weights[0] - 0.25).abs() < 1e-6);
        assert!((weights[1] - 0.25).abs() < 1e-6);
        assert!((weights[2] - 0.25).abs() < 1e-6);
        assert!((weights[3] - 0.25).abs() < 1e-6);
    }

    #[test]
    fn transition_probabilities_and_weights_follow_observed_chain() {
        let transitions = [
            [0, 0, 0, 0],
            [0, 0, 2, 0], // Hard -> Good
            [0, 0, 0, 3], // Good -> Easy
            [4, 0, 0, 0], /* Easy -> Again
                           * Again row has no outgoing transitions in this synthetic example. */
        ];
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &[(0.8, 5.0, 2.0, 5.0, 2, 20.0)],
            transitions,
            false,
            [1.0, 1.0, 1.0, 1.0],
        );
        let probs = model.transition_probs_flattened();
        // Hard->Good = 1.0
        assert!((probs[6] - 1.0).abs() < 1e-6);
        // Good->Easy = 1.0
        assert!((probs[2 * 4 + 3] - 1.0).abs() < 1e-6);
        // Easy->Again = 1.0
        assert!((probs[3 * 4] - 1.0).abs() < 1e-6);
        let success_probs = model.success_review_rating_prob([0.2, 0.6, 0.2]);
        let sum = success_probs.iter().sum::<f32>();
        assert!((sum - 1.0).abs() < 1e-6);
    }

    #[test]
    fn success_grade_probability_depends_on_r_bucket() {
        let mut samples = Vec::new();
        for _ in 0..20 {
            samples.push((0.95, 5.0, 3.0, 5.0, 4, 8.0));
            samples.push((0.95, 5.0, 3.0, 5.0, 3, 9.0));
            samples.push((0.60, 5.0, 3.0, 5.0, 2, 12.0));
            samples.push((0.60, 5.0, 3.0, 5.0, 3, 10.0));
        }
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &samples,
            no_transitions(),
            false,
            [1.0, 1.0, 1.0, 1.0],
        );
        let p_hi = model.success_review_rating_prob_for_retrievability(0.95, [0.2, 0.6, 0.2], None);
        let p_lo = model.success_review_rating_prob_for_retrievability(0.60, [0.2, 0.6, 0.2], None);
        // Easy at high R should exceed easy at low R.
        assert!(p_hi[2] > p_lo[2]);
        // Hard at low R should exceed hard at high R.
        assert!(p_lo[0] > p_hi[0]);
    }

    #[test]
    fn success_grade_probs_shrink_sparse_buckets_to_neighbor_trend() {
        let mut samples = Vec::new();
        // Neighboring buckets around low-R with stable ~20/80 hard/good split.
        for _ in 0..200 {
            samples.push((0.35, 5.0, 3.0, 5.0, 2, 12.0));
            samples.push((0.35, 5.0, 3.0, 5.0, 3, 10.0));
            samples.push((0.35, 5.0, 3.0, 5.0, 3, 10.0));
            samples.push((0.35, 5.0, 3.0, 5.0, 3, 10.0));
            samples.push((0.45, 5.0, 3.0, 5.0, 2, 12.0));
            samples.push((0.45, 5.0, 3.0, 5.0, 3, 10.0));
            samples.push((0.45, 5.0, 3.0, 5.0, 3, 10.0));
            samples.push((0.45, 5.0, 3.0, 5.0, 3, 10.0));
        }
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &samples,
            no_transitions(),
            false,
            [1.0, 1.0, 1.0, 1.0],
        );
        let rb_sparse = HelpMeDecideReviewTimeModel::r_bucket(0.25);
        let probs = model.success_grade_probs_flattened();
        let p_hard_sparse = probs[rb_sparse * 3];
        let p_good_sparse = probs[rb_sparse * 3 + 1];
        // Should follow neighboring trend instead of defaulting to 1/3,1/3,1/3.
        assert!(p_hard_sparse < 0.30);
        assert!(p_good_sparse > 0.60);
    }

    #[test]
    fn success_grade_blend_alpha_override_works() {
        let transitions = [
            [0, 0, 0, 0],
            [0, 0, 10, 0], // Hard -> Good
            [0, 0, 0, 10], // Good -> Easy
            [10, 0, 0, 0], // Easy -> Again
        ];
        let mut samples = Vec::new();
        for _ in 0..20 {
            // High-R mostly Easy in bucket model
            samples.push((0.95, 5.0, 3.0, 5.0, 4, 8.0));
            samples.push((0.95, 5.0, 3.0, 5.0, 4, 8.0));
            samples.push((0.95, 5.0, 3.0, 5.0, 2, 12.0));
        }
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &samples,
            transitions,
            false,
            [1.0, 1.0, 1.0, 1.0],
        );
        let p_r_only =
            model.success_review_rating_prob_for_retrievability(0.95, [0.2, 0.6, 0.2], Some(0.0));
        let p_t_only =
            model.success_review_rating_prob_for_retrievability(0.95, [0.2, 0.6, 0.2], Some(1.0));
        // R-only should prefer Easy, transition-only prior should lean away
        // from Hard in this setup.
        assert!(p_r_only[2] > p_r_only[0]);
        assert!(p_t_only[1] >= p_t_only[0]);
    }

    #[test]
    fn monotonic_toggle_enforces_hard_and_easy_trends() {
        let mut samples = Vec::new();
        // Intentionally noisy pattern across neighboring buckets.
        for _ in 0..120 {
            samples.push((0.62, 5.0, 3.0, 5.0, 2, 12.0)); // hard
            samples.push((0.62, 5.0, 3.0, 5.0, 3, 10.0)); // good
            samples.push((0.58, 5.0, 3.0, 5.0, 3, 10.0)); // good-heavy lower R
            samples.push((0.58, 5.0, 3.0, 5.0, 4, 8.0)); // easy noise
        }
        let model = HelpMeDecideReviewTimeModel::from_samples(
            &samples,
            no_transitions(),
            true,
            [1.0, 1.0, 1.0, 1.0],
        );
        let probs = model.success_grade_probs_flattened();
        for rb in 1..R_BUCKET_COUNT {
            let hard_prev = probs[(rb - 1) * 3];
            let hard_cur = probs[rb * 3];
            let easy_prev = probs[(rb - 1) * 3 + 2];
            let easy_cur = probs[rb * 3 + 2];
            // As R decreases with rb index, hard should not go down and easy
            // should not go up.
            assert!(hard_cur + 1e-6 >= hard_prev);
            assert!(easy_cur <= easy_prev + 1e-6);
        }
    }

    #[test]
    fn repetition_filter_for_regression_is_2_to_30_inclusive() {
        assert!(!include_repetitions_in_regression(1.0));
        assert!(include_repetitions_in_regression(2.0));
        assert!(include_repetitions_in_regression(30.0));
        assert!(!include_repetitions_in_regression(31.0));
    }

    #[test]
    fn review_repetition_counter_uses_review_events_only() {
        let mut prior_review_repetitions = 0;
        assert_eq!(
            consume_review_repetition(&mut prior_review_repetitions, false),
            None
        );
        assert_eq!(
            consume_review_repetition(&mut prior_review_repetitions, true),
            Some(0.0)
        );
        assert_eq!(
            consume_review_repetition(&mut prior_review_repetitions, false),
            None
        );
        assert_eq!(
            consume_review_repetition(&mut prior_review_repetitions, true),
            Some(1.0)
        );
        assert_eq!(
            consume_review_repetition(&mut prior_review_repetitions, true),
            Some(2.0)
        );
    }

    #[test]
    fn simulation_overrides_card_desired_retention_with_request_value() {
        let mut card = Card {
            desired_retention: Some(0.75),
            ..Default::default()
        };
        apply_simulation_desired_retention(&mut card, 0.9);
        assert_eq!(card.desired_retention, Some(0.9));
    }

    #[test]
    fn simulation_overrides_existing_sim_cards_for_each_workload_dr() {
        let config = SimulatorConfig {
            deck_size: 1,
            learn_span: 365,
            learn_limit: 0,
            review_limit: 9999,
            review_rating_prob: [0.0, 1.0, 0.0],
            ..Default::default()
        };
        let card = SimCard {
            id: 1,
            difficulty: 5.0,
            stability: 100.0,
            last_date: -10.0,
            due: 0.0,
            interval: 10.0,
            reps: 0,
            lapses: 0,
            desired_retention: 0.95,
            parameters: std::sync::Arc::new(DEFAULT_PARAMETERS.to_vec()),
        };
        let cards = vec![card];

        let low_dr = simulate_workload_for_desired_retention(
            &config,
            &DEFAULT_PARAMETERS,
            &cards,
            0.6,
            None,
        )
        .unwrap();
        let high_dr = simulate_workload_for_desired_retention(
            &config,
            &DEFAULT_PARAMETERS,
            &cards,
            0.9,
            None,
        )
        .unwrap();

        let low_reviews = low_dr.review_cnt_per_day.iter().sum::<usize>();
        let high_reviews = high_dr.review_cnt_per_day.iter().sum::<usize>();
        let low_interval = low_dr.cards[0].interval;
        let high_interval = high_dr.cards[0].interval;
        assert!(
            low_reviews <= high_reviews,
            "lower DR should not increase reviews when existing cards are overridden per DR"
        );
        assert!(
            low_interval > high_interval,
            "lower DR should produce longer intervals when existing cards are overridden per DR"
        );
    }

    fn simulate_summary_with_full_router_update_fn(
        config: &SimulatorConfig,
        params: &[f32],
        cards: &[SimCard],
        desired_retention: f32,
        preset_router: &SimulationPresetRouter,
    ) -> fsrs::SimulationSummaryResult {
        let cards_for_dr = super::simulation_cards_for_desired_retention(cards, desired_retention);
        let card_update_fn = preset_router.card_update_fn(desired_retention).unwrap();
        fsrs::simulate_summary_with_card_update_fn(
            config,
            params,
            desired_retention,
            None,
            Some(cards_for_dr),
            &card_update_fn,
        )
        .unwrap()
    }

    fn assert_summary_result_matches(
        left: &fsrs::SimulationSummaryResult,
        right: &fsrs::SimulationSummaryResult,
    ) {
        assert_eq!(left.memorized, right.memorized);
        assert_eq!(left.review_count, right.review_count);
        assert_eq!(left.learn_count, right.learn_count);
        assert_eq!(left.cost, right.cost);
        assert_eq!(left.cards.len(), right.cards.len());
    }

    #[test]
    fn fixed_no_route_preset_router_skips_card_update_fn_without_changing_summary() {
        let config = SimulatorConfig {
            deck_size: 1,
            learn_span: 30,
            learn_limit: 0,
            review_limit: 9999,
            review_rating_prob: [0.0, 1.0, 0.0],
            ..Default::default()
        };
        let parameters = Arc::new(DEFAULT_PARAMETERS.to_vec());
        let card = SimCard {
            id: 1,
            difficulty: 5.0,
            stability: 10.0,
            last_date: -1.0,
            due: 0.0,
            interval: 1.0,
            reps: 1,
            lapses: 0,
            desired_retention: 0.8,
            parameters: parameters.clone(),
        };
        let router = SimulationPresetRouter {
            fallback: SimulationPreset {
                name: "Fallback".into(),
                parameters: Some(Arc::new(DEFAULT_PARAMETERS.to_vec())),
            },
            presets_by_card: HashMap::from([(
                1,
                SimulationPreset {
                    name: "Card preset".into(),
                    parameters: Some(parameters),
                },
            )]),
            routes: Vec::new(),
        };

        assert!(router.card_update_fn_for_simulation(0.9).unwrap().is_none());
        let fast = super::simulate_workload_summary_for_desired_retention(
            &config,
            &DEFAULT_PARAMETERS,
            std::slice::from_ref(&card),
            0.9,
            Some(&router),
        )
        .unwrap();
        let full = simulate_summary_with_full_router_update_fn(
            &config,
            &DEFAULT_PARAMETERS,
            &[card],
            0.9,
            &router,
        );

        assert_summary_result_matches(&fast, &full);
    }

    #[test]
    fn split_workload_attributes_reviews_to_active_preset_at_each_rep() {
        let config = SimulatorConfig {
            deck_size: 1,
            learn_span: 90,
            learn_limit: 0,
            review_limit: 9999,
            review_rating_prob: [0.0, 1.0, 0.0],
            ..Default::default()
        };
        let card = SimCard {
            id: 1,
            difficulty: 5.0,
            stability: 5.0,
            last_date: -1.0,
            due: 0.0,
            interval: 1.0,
            reps: 1,
            lapses: 0,
            desired_retention: 0.9,
            parameters: Arc::new(DEFAULT_PARAMETERS.to_vec()),
        };
        let router = SimulationPresetRouter {
            fallback: SimulationPreset {
                name: "Fallback".into(),
                parameters: Some(Arc::new(DEFAULT_PARAMETERS.to_vec())),
            },
            presets_by_card: HashMap::new(),
            routes: vec![SimulationPresetRoute {
                card_ids: None,
                min_reps: Some(2),
                max_reps: None,
                min_interval_days: None,
                max_interval_days: None,
                preset: SimulationPreset {
                    name: "Routed".into(),
                    parameters: Some(Arc::new(DEFAULT_PARAMETERS.to_vec())),
                },
            }],
        };

        let (result, split) = super::simulate_workload_split_summary_for_desired_retention(
            &config,
            &DEFAULT_PARAMETERS,
            std::slice::from_ref(&card),
            0.9,
            Some(&router),
            90,
            "Fallback",
        )
        .unwrap();

        assert!(split["Fallback"].review_count > 0);
        assert!(split["Routed"].review_count > 0);
        assert_eq!(
            split.values().map(|point| point.review_count).sum::<u32>(),
            result.review_count as u32
        );
        assert_eq!(
            split.values().map(|point| point.learn_count).sum::<u32>(),
            result.learn_count as u32
        );
        assert!((split.values().map(|point| point.cost).sum::<f32>() - result.cost).abs() < 1e-3);

        let reviewless_split = super::preset_reviewless_workload_for_cards(
            std::slice::from_ref(&card),
            Some(&router),
            "Fallback",
            super::simulation_end_date(90),
        );
        let reviewless_total = reviewless_split
            .values()
            .map(|point| point.memorized)
            .sum::<f32>();
        let global_reviewless = card.retention_on(super::simulation_end_date(90));
        assert!((reviewless_total - global_reviewless).abs() < 1e-6);
    }

    #[test]
    fn apply_simulation_desired_retention_overrides_all_sim_cards() {
        let mut cards = vec![
            SimCard {
                desired_retention: 0.8,
                ..Default::default()
            },
            SimCard {
                desired_retention: 0.95,
                ..Default::default()
            },
        ];
        apply_simulation_desired_retention_to_cards(&mut cards, 0.7);
        assert!(cards
            .iter()
            .all(|c| (c.desired_retention - 0.7).abs() < 1e-6));
    }

    #[test]
    fn collection_simulation_api_covers_review_and_workload() -> Result<()> {
        let mut col = Collection::new();
        crate::tests::NoteAdder::basic(&mut col).add(&mut col);
        let card = col.get_first_card();
        let now_ms = crate::timestamp::TimestampMillis::now().0;
        for (index, days) in [20i64, 10, 1].into_iter().enumerate() {
            col.storage.add_revlog_entry(
                &crate::revlog::RevlogEntry {
                    id: crate::revlog::RevlogId(now_ms - days * 86_400_000 - index as i64),
                    cid: card.id,
                    button_chosen: 3,
                    ease_factor: 2500,
                    interval: if index == 0 {
                        0
                    } else {
                        (5 * (index + 1)) as i32
                    },
                    last_interval: if index == 0 { 0 } else { (5 * index) as i32 },
                    taken_millis: 5000 + index as u32 * 500,
                    review_kind: if index == 0 {
                        crate::revlog::RevlogReviewKind::Learning
                    } else {
                        crate::revlog::RevlogReviewKind::Review
                    },
                    ..Default::default()
                },
                false,
            )?;
        }

        let request = SimulateFsrsReviewRequest {
            params: DEFAULT_PARAMETERS.to_vec(),
            desired_retention: 0.9,
            new_limit: 1,
            review_limit: 1,
            days_to_simulate: 2,
            max_interval: 3650,
            search: "deck:*".into(),
            learning_step_count: 1,
            relearning_step_count: 1,
            ..Default::default()
        };
        let review = col.simulate_review(request.clone())?;
        assert!(!review.accumulated_knowledge_acquisition.is_empty());
        for review_order in [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12] {
            let mut ordered = request.clone();
            ordered.review_order = review_order;
            let _ = col.simulate_review(ordered)?;
        }
        let mut split_request = request.clone();
        split_request.split_workload_by_preset = true;
        split_request.workload_preset_label = "Preset".into();
        let _ = col.simulate_workload(split_request)?;
        let workload = col.simulate_workload(request)?;
        assert!(!workload.memorized.is_empty());
        Ok(())
    }

    #[test]
    fn review_cards_without_memory_state_and_s90_bounds_cover_fallbacks() -> Result<()> {
        let mut col = Collection::new();
        let _note = NoteAdder::basic(&mut col)
            .fields(&["front", "back"])
            .add(&mut col);
        let card_id = col.search_cards("", crate::search::SortMode::NoOrder)?[0];
        let mut card = col.storage.get_card(card_id)?.unwrap();
        card.ctype = crate::card::CardType::Review;
        card.queue = crate::card::CardQueue::Review;
        card.interval = 10;
        card.reps = 2;
        card.ease_factor = 2500;
        card.due = 0;
        col.storage.update_card(&card)?;
        let request = SimulateFsrsReviewRequest {
            params: DEFAULT_PARAMETERS.to_vec(),
            desired_retention: 0.9,
            new_limit: 1,
            review_limit: 10,
            days_to_simulate: 10,
            max_interval: 3650,
            search: "is:review".into(),
            learning_step_count: 1,
            relearning_step_count: 1,
            ..Default::default()
        };
        let _ = col.simulate_review(request)?;

        let fsrs = fsrs::FSRS::new(&DEFAULT_PARAMETERS).unwrap();
        let grid = super::S90Grid::with_model(&fsrs);
        assert_eq!(grid.stability_for_s90(&fsrs, 1e-30), super::S90Grid::LOW);
        assert_eq!(grid.stability_for_s90(&fsrs, 1e30), super::S90Grid::HIGH);
        let params = Arc::new(DEFAULT_PARAMETERS.to_vec());
        let mut single_trace = super::SingleTraceStability::default();
        let huge_state = crate::card::FsrsMemoryState {
            stability: f32::NAN,
            stability_internal: 2.0,
            stability_fast: Some(f32::NAN),
            difficulty: f32::NAN,
        };
        assert!(single_trace.of(&params, huge_state) > 0.0);
        let bad_params = Arc::new(vec![0.0; 2]);
        let ok_state = crate::card::FsrsMemoryState {
            stability: 1.0,
            stability_internal: 2.0,
            stability_fast: Some(1.0),
            difficulty: 5.0,
        };
        let mut invalid_model = super::SingleTraceStability::default();
        assert_eq!(invalid_model.of(&bad_params, ok_state), 2.0);
        Ok(())
    }
}
