// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::scheduler::scheduling_state::filtered::Kind as FilteredKind;
use anki_proto::scheduler::scheduling_state::Filtered as ProtoFiltered;

use crate::scheduler::states::FilteredState;

impl From<FilteredState> for ProtoFiltered {
    fn from(state: FilteredState) -> Self {
        ProtoFiltered {
            kind: Some(match state {
                FilteredState::Preview(state) => FilteredKind::Preview(state.into()),
                FilteredState::Rescheduling(state) => FilteredKind::Rescheduling(state.into()),
            }),
        }
    }
}

impl From<ProtoFiltered> for FilteredState {
    fn from(state: ProtoFiltered) -> Self {
        match state
            .kind
            .unwrap_or_else(|| FilteredKind::Preview(Default::default()))
        {
            FilteredKind::Preview(state) => FilteredState::Preview(state.into()),
            FilteredKind::Rescheduling(state) => FilteredState::Rescheduling(state.into()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn filtered_state_proto_round_trips_both_kinds() {
        for proto in [
            ProtoFiltered {
                kind: Some(FilteredKind::Preview(Default::default())),
            },
            ProtoFiltered {
                kind: Some(FilteredKind::Rescheduling(Default::default())),
            },
            ProtoFiltered { kind: None },
        ] {
            let internal: FilteredState = proto.into();
            let _: ProtoFiltered = internal.into();
        }
    }
}
