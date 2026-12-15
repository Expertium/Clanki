// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use std::collections::HashMap;

use anki_proto::stats::graphs_response::true_retention_stats::TrueRetention;
use anki_proto::stats::graphs_response::TrueRetentionStats;

use super::GraphsContext;
use super::TimestampSecs;
use crate::revlog::RevlogEntry;
use crate::revlog::RevlogReviewKind;

impl GraphsContext {
    pub fn calculate_true_retention(&self) -> TrueRetentionStats {
        let next_day_start = self.next_day_start;
        // The periods overlap: each review counts in every period containing it.
        let periods = [
            (self.days_ago_start(1), next_day_start),
            (self.days_ago_start(2), self.days_ago_start(1)),
            (self.days_ago_start(7), next_day_start),
            (self.days_ago_start(30), next_day_start),
            (self.days_ago_start(365), next_day_start),
            (TimestampSecs(0), next_day_start),
        ];
        let mut period_stats: [TrueRetention; 6] =
            std::array::from_fn(|_| TrueRetention::default());

        for review in first_retention_reviews_by_card_day(&self.revlog, next_day_start) {
            let secs = review.id.as_secs();
            let young = review.last_interval < 21;
            for ((start, end), stats) in periods.iter().zip(&mut period_stats) {
                if secs >= *start && secs < *end {
                    match (young, review.button_chosen) {
                        (true, 1) => stats.young_failed += 1,
                        (true, _) => stats.young_passed += 1,
                        (false, 1) => stats.mature_failed += 1,
                        (false, _) => stats.mature_passed += 1,
                    }
                }
            }
        }

        let [today, yesterday, week, month, year, all_time] = period_stats;
        TrueRetentionStats {
            today: Some(today),
            yesterday: Some(yesterday),
            week: Some(week),
            month: Some(month),
            year: Some(year),
            all_time: Some(all_time),
        }
    }
}

fn first_retention_reviews_by_card_day(
    revlog: &[RevlogEntry],
    next_day_start: TimestampSecs,
) -> Vec<&RevlogEntry> {
    let mut reviews_by_card_day = HashMap::new();
    for review in revlog.iter().filter(|review| is_retention_review(review)) {
        let day = retention_day(review.id.as_secs(), next_day_start);
        reviews_by_card_day
            .entry((review.cid, day))
            .and_modify(|first: &mut &RevlogEntry| {
                if review.id < first.id {
                    *first = review;
                }
            })
            .or_insert(review);
    }
    reviews_by_card_day.into_values().collect()
}

fn is_retention_review(review: &RevlogEntry) -> bool {
    review.has_rating_and_affects_scheduling()
        // cards with an interval ≥ 1 day
        && (review.review_kind == RevlogReviewKind::Review
            || review.last_interval <= -86400
            || review.last_interval >= 1)
}

fn retention_day(review_secs: TimestampSecs, next_day_start: TimestampSecs) -> i64 {
    review_secs.elapsed_secs_since(next_day_start) / 86_400
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::prelude::*;

    const DAY: i64 = 86_400;
    const NEXT_DAY_START: TimestampSecs = TimestampSecs(10 * DAY);

    #[test]
    fn true_retention_counts_first_review_per_card_day() {
        let ctx = context_with_revlog(vec![
            review(1, DAY - 60, 3),
            review(1, DAY - 30, 1),
            review(2, DAY - 30, 3),
        ]);

        let stats = ctx.calculate_true_retention();
        let today = stats.today.unwrap();
        assert_eq!(today.young_failed, 1);
        assert_eq!(today.young_passed, 1);
    }

    #[test]
    fn true_retention_counts_the_same_card_on_different_days() {
        let ctx = context_with_revlog(vec![review(1, DAY + 60, 1), review(1, DAY - 60, 3)]);

        let stats = ctx.calculate_true_retention();
        assert_eq!(stats.today.unwrap().young_passed, 1);
        let week = stats.week.unwrap();
        assert_eq!(week.young_failed, 1);
        assert_eq!(week.young_passed, 1);
    }

    fn context_with_revlog(revlog: Vec<RevlogEntry>) -> GraphsContext {
        GraphsContext {
            revlog,
            cards: vec![],
            fsrs_by_preset: Default::default(),
            fsrs_curve_by_preset: Default::default(),
            fsrs_preset_by_card: Default::default(),
            rwkv_retrievability_scores: None,
            rwkv_retrievability_notes: None,
            rwkv_curve_s90s: None,
            algorithm: crate::deckconfig::algorithm::SchedulingAlgorithm::Fsrs7,
            next_day_start: NEXT_DAY_START,
            days_elapsed: 10,
            local_offset_secs: 0,
        }
    }

    fn review(cid: i64, seconds_before_next_day: i64, button_chosen: u8) -> RevlogEntry {
        RevlogEntry {
            id: RevlogId((NEXT_DAY_START.0 - seconds_before_next_day) * 1000),
            cid: CardId(cid),
            usn: Usn(0),
            button_chosen,
            interval: 10,
            last_interval: 10,
            review_kind: RevlogReviewKind::Review,
            ..Default::default()
        }
    }
}
