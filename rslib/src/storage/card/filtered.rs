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
