// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

mod filtered;
mod learning;
mod new;
mod normal;
mod preview;
mod relearning;
mod rescheduling;
mod review;

use anki_proto::scheduler::scheduling_state::Kind;
use anki_proto::scheduler::SchedulingState as ProtoState;
use anki_proto::scheduler::SchedulingStates as ProtoStates;

use crate::scheduler::states::CardState;
use crate::scheduler::states::NewState;
use crate::scheduler::states::NormalState;
use crate::scheduler::states::SchedulingStates;

impl From<SchedulingStates> for ProtoStates {
    fn from(choices: SchedulingStates) -> Self {
        ProtoStates {
            current: Some(choices.current.into()),
            again: Some(choices.again.into()),
            hard: Some(choices.hard.into()),
            good: Some(choices.good.into()),
            easy: Some(choices.easy.into()),
        }
    }
}

impl From<ProtoStates> for SchedulingStates {
    fn from(choices: ProtoStates) -> Self {
        SchedulingStates {
            current: choices.current.unwrap_or_default().into(),
            again: choices.again.unwrap_or_default().into(),
            hard: choices.hard.unwrap_or_default().into(),
            good: choices.good.unwrap_or_default().into(),
            easy: choices.easy.unwrap_or_default().into(),
        }
    }
}

impl From<CardState> for ProtoState {
    fn from(state: CardState) -> Self {
        ProtoState {
            kind: Some(match state {
                CardState::Normal(state) => Kind::Normal(state.into()),
                CardState::Filtered(state) => Kind::Filtered(state.into()),
            }),
            custom_data: None,
        }
    }
}

impl From<ProtoState> for CardState {
    fn from(state: ProtoState) -> Self {
        match state.kind {
            Some(Kind::Normal(normal)) => CardState::Normal(normal.into()),
            Some(Kind::Filtered(filtered)) => CardState::Filtered(filtered.into()),
            None => CardState::Normal(NormalState::New(NewState::default())),
        }
    }
}
