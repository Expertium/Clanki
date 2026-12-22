// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use crate::decks::FilteredSearchOrder;
use crate::decks::FilteredSearchTerm;
use crate::scheduler::timing::SchedTimingToday;

pub(crate) fn order_and_limit_for_search(
    term: &FilteredSearchTerm,
    timing: SchedTimingToday,
) -> String {
    let temp_string;
    let today = timing.days_elapsed;
    let now = timing.now.0;
    let order = match term.order() {
        FilteredSearchOrder::OldestReviewedFirst => "(select max(id) from revlog where cid=c.id)",
        FilteredSearchOrder::Random => "random()",
        FilteredSearchOrder::IntervalsAscending => "ivl",
        FilteredSearchOrder::IntervalsDescending => "ivl desc",
        FilteredSearchOrder::Lapses => "lapses desc",
        FilteredSearchOrder::Added => "n.id, c.ord",
        FilteredSearchOrder::ReverseAdded => "n.id desc, c.ord asc",
        FilteredSearchOrder::Due => {
            temp_string = format!(
                "(case when c.due > 1000000000 then due else (due - {today}) * 86400 + {now} end), c.ord");
            &temp_string
        }
        FilteredSearchOrder::RetrievabilityAscending
        | FilteredSearchOrder::RetrievabilityDescending
        | FilteredSearchOrder::RelativeOverdueness => {
            unreachable!("retrievability orders use the exact scheduling path")
        }
    };

    format!("{}, fnvhash(c.id, c.mod) limit {}", order, term.limit)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::prelude::*;

    #[test]
    fn filtered_search_orders_build_expected_sql() {
        let timing = SchedTimingToday {
            days_elapsed: 5,
            now: TimestampSecs(1000),
            next_day_at: TimestampSecs(86_400),
        };
        let orders = [
            FilteredSearchOrder::OldestReviewedFirst,
            FilteredSearchOrder::Random,
            FilteredSearchOrder::IntervalsAscending,
            FilteredSearchOrder::IntervalsDescending,
            FilteredSearchOrder::Lapses,
            FilteredSearchOrder::Added,
            FilteredSearchOrder::ReverseAdded,
            FilteredSearchOrder::Due,
        ];
        for order in orders {
            let term = FilteredSearchTerm {
                search: String::new(),
                limit: 10,
                order: order as i32,
            };
            let sql = order_and_limit_for_search(&term, timing);
            assert!(sql.contains("fnvhash(c.id, c.mod) limit 10"));
        }
    }
}
