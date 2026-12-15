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
