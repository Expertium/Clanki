// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use anki_proto::scheduler::SimulateFsrsReviewRequest;
use fsrs::extract_simulator_config;
use fsrs::optimal_retention;
use fsrs::SimulatorConfig;

use crate::prelude::*;
use crate::revlog::RevlogEntry;
use crate::revlog::RevlogReviewKind;

#[derive(Default, Clone, Copy, Debug)]
pub struct ComputeRetentionProgress {
    pub current: u32,
    pub total: u32,
}

impl Collection {
    pub fn compute_optimal_retention(&mut self, mut req: SimulateFsrsReviewRequest) -> Result<f32> {
        // FSRS-7 only (spec sched.fsrs7-only)
        req.params = crate::deckconfig::effective_fsrs7_params(&req.params).to_vec();
        let mut anki_progress = self.new_progress_handler::<ComputeRetentionProgress>();
        if req.days_to_simulate == 0 {
            invalid_input!("no days to simulate")
        }
        let (config, cards) = self.simulate_request_to_config(&req)?;
        Ok(optimal_retention(
            &config,
            &req.params,
            |ip| {
                anki_progress
                    .update(false, |p| {
                        p.current = ip.current as u32;
                    })
                    .is_ok()
            },
            Some(cards),
            None,
        )?
        .clamp(0.1, 0.99))
    }

    pub fn get_optimal_retention_parameters(
        &mut self,
        revlogs: Vec<RevlogEntry>,
    ) -> Result<SimulatorConfig> {
        let fsrs_revlog = revlogs.into_iter().map(Into::into).collect();
        let next_day = self.timing_today()?.next_day_at;
        Ok(extract_simulator_config(fsrs_revlog, next_day.into(), true))
    }
}

impl From<RevlogReviewKind> for fsrs::RevlogReviewKind {
    fn from(kind: RevlogReviewKind) -> Self {
        match kind {
            RevlogReviewKind::Learning => Self::Learning,
            RevlogReviewKind::Review => Self::Review,
            RevlogReviewKind::Relearning => Self::Relearning,
            RevlogReviewKind::Filtered => Self::Filtered,
            RevlogReviewKind::Manual | RevlogReviewKind::Rescheduled => Self::Manual,
        }
    }
}

impl From<RevlogEntry> for fsrs::RevlogEntry {
    fn from(entry: RevlogEntry) -> Self {
        fsrs::RevlogEntry {
            id: entry.id.into(),
            cid: entry.cid.into(),
            usn: entry.usn.into(),
            button_chosen: entry.button_chosen,
            interval: entry.interval,
            last_interval: entry.last_interval,
            ease_factor: entry.ease_factor,
            taken_millis: entry.taken_millis,
            review_kind: entry.review_kind.into(),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn retention_helpers_cover_conversions_and_errors() -> Result<()> {
        let mut col = Collection::new();
        let req = SimulateFsrsReviewRequest {
            days_to_simulate: 0,
            ..Default::default()
        };
        assert!(col.compute_optimal_retention(req).is_err());

        let req = SimulateFsrsReviewRequest {
            days_to_simulate: 1,
            deck_size: 10,
            new_limit: 1,
            review_limit: 1,
            max_interval: 365,
            desired_retention: 0.9,
            historical_retention: 0.9,
            ..Default::default()
        };
        let optimal = col.compute_optimal_retention(req)?;
        assert!((0.1_f32..=0.99).contains(&optimal));
        let _ = col.get_optimal_retention_parameters(vec![]).unwrap();

        for kind in [
            RevlogReviewKind::Learning,
            RevlogReviewKind::Review,
            RevlogReviewKind::Relearning,
            RevlogReviewKind::Filtered,
            RevlogReviewKind::Manual,
            RevlogReviewKind::Rescheduled,
        ] {
            let _: fsrs::RevlogReviewKind = kind.into();
        }
        let entry = RevlogEntry {
            review_kind: RevlogReviewKind::Review,
            ..Default::default()
        };
        let _: fsrs::RevlogEntry = entry.into();
        Ok(())
    }
}
