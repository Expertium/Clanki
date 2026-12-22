// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::stats::graphs_response::Today;

use crate::revlog::RevlogReviewKind;
use crate::stats::graphs::GraphsContext;

impl GraphsContext {
    pub(super) fn today(&self) -> Today {
        let mut today = Today::default();
        let start_of_today_ms = self.days_ago_start(1).as_millis().0;
        for review in self.revlog.iter().rev() {
            if review.id.0 < start_of_today_ms {
                continue;
            }
            match review.review_kind {
                RevlogReviewKind::Manual | RevlogReviewKind::Rescheduled => continue,
                RevlogReviewKind::Learning => today.learn_count += 1,
                RevlogReviewKind::Review => today.review_count += 1,
                RevlogReviewKind::Relearning => today.relearn_count += 1,
                RevlogReviewKind::Filtered => today.early_review_count += 1,
            }
            today.answer_count += 1;
            today.answer_millis += review.taken_millis;
            let correct = review.button_chosen > 1;
            if correct {
                today.correct_count += 1;
            }
            if review.last_interval >= 21 {
                today.mature_count += 1;
                if correct {
                    today.mature_correct += 1;
                }
            }
        }
        today
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::deckconfig::algorithm::SchedulingAlgorithm;
    use crate::prelude::*;
    use crate::revlog::RevlogEntry;
    use crate::revlog::RevlogReviewKind;

    fn context(revlog: Vec<RevlogEntry>) -> GraphsContext {
        GraphsContext {
            revlog,
            cards: vec![],
            fsrs_by_preset: Default::default(),
            fsrs_curve_by_preset: Default::default(),
            fsrs_preset_by_card: Default::default(),
            rwkv_retrievability_scores: None,
            rwkv_retrievability_notes: None,
            rwkv_curve_s90s: None,
            algorithm: SchedulingAlgorithm::Fsrs7,
            next_day_start: TimestampSecs(20 * 86_400),
            days_elapsed: 20,
            local_offset_secs: 0,
        }
    }

    fn review(id_ms: i64, kind: RevlogReviewKind, button: u8, last_interval: i32) -> RevlogEntry {
        RevlogEntry {
            id: RevlogId(id_ms),
            cid: CardId(1),
            review_kind: kind,
            button_chosen: button,
            last_interval,
            taken_millis: 1000,
            ..Default::default()
        }
    }

    #[test]
    fn today_counts_every_review_kind_and_skips_old_or_manual() {
        let start_today_ms = 19 * 86_400 * 1000;
        let revlog = vec![
            review(start_today_ms - 1, RevlogReviewKind::Review, 3, 30),
            review(start_today_ms + 1, RevlogReviewKind::Manual, 3, 30),
            review(start_today_ms + 2, RevlogReviewKind::Rescheduled, 3, 30),
            review(start_today_ms + 3, RevlogReviewKind::Learning, 3, 1),
            review(start_today_ms + 4, RevlogReviewKind::Review, 1, 30),
            review(start_today_ms + 5, RevlogReviewKind::Relearning, 3, 5),
            review(start_today_ms + 6, RevlogReviewKind::Filtered, 3, 25),
        ];
        let today = context(revlog).today();
        assert_eq!(today.learn_count, 1);
        assert_eq!(today.review_count, 1);
        assert_eq!(today.relearn_count, 1);
        assert_eq!(today.early_review_count, 1);
        assert_eq!(today.answer_count, 4);
        assert_eq!(today.correct_count, 3);
        assert_eq!(today.mature_count, 2);
        assert_eq!(today.mature_correct, 1);
    }
}
