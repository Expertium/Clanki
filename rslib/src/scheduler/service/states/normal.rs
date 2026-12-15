// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::scheduler::scheduling_state::normal::Kind as NormalKind;
use anki_proto::scheduler::scheduling_state::Normal as ProtoNormal;

use crate::scheduler::states::NormalState;

impl From<NormalState> for ProtoNormal {
    fn from(state: NormalState) -> Self {
        ProtoNormal {
            kind: Some(match state {
                NormalState::New(state) => NormalKind::New(state.into()),
                NormalState::Learning(state) => NormalKind::Learning(state.into()),
                NormalState::Review(state) => NormalKind::Review(state.into()),
                NormalState::Relearning(state) => NormalKind::Relearning(state.into()),
            }),
        }
    }
}

impl From<ProtoNormal> for NormalState {
    fn from(state: ProtoNormal) -> Self {
        match state
            .kind
            .unwrap_or_else(|| NormalKind::New(Default::default()))
        {
            NormalKind::New(state) => NormalState::New(state.into()),
            NormalKind::Learning(state) => NormalState::Learning(state.into()),
            NormalKind::Review(state) => NormalState::Review(state.into()),
            NormalKind::Relearning(state) => NormalState::Relearning(state.into()),
        }
    }
}
