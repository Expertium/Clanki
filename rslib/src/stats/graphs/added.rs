// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::stats::graphs_response::Added;

use super::GraphsContext;

impl GraphsContext {
    pub(super) fn added_days(&self) -> Added {
        let mut data = Added::default();
        for card in &self.cards {
            let seconds = card.id.as_secs().elapsed_secs_since(self.next_day_start);
            let day = (seconds as f64 / 86_400.0).ceil() as i32;
            *data.added.entry(day).or_default() += 1;
        }
        data
    }
}
