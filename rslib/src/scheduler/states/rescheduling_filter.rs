// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use super::interval_kind::IntervalKind;
use super::normal::NormalState;
use super::CardState;
use super::SchedulingStates;
use super::StateContext;
use crate::revlog::RevlogReviewKind;

#[derive(Debug, Clone, Copy, PartialEq)]
pub struct ReschedulingFilterState {
    pub original_state: NormalState,
}

impl ReschedulingFilterState {
    pub(crate) fn interval_kind(self) -> IntervalKind {
        self.original_state.interval_kind()
    }

    pub(crate) fn revlog_kind(self) -> RevlogReviewKind {
        self.original_state.revlog_kind()
    }

    pub(crate) fn next_states(self, ctx: &StateContext) -> SchedulingStates {
        let normal = self.original_state.next_states(ctx);
        if ctx.in_filtered_deck {
            SchedulingStates {
                current: self.into(),
                again: maybe_wrap(normal.again),
                hard: maybe_wrap(normal.hard),
                good: maybe_wrap(normal.good),
                easy: maybe_wrap(normal.easy),
            }
        } else {
            // card is marked as filtered, but not in a filtered deck; convert
            // to normal
            normal
        }
    }
}

/// The review state is returned unchanged because cards are returned to
/// their original deck in that state; other normal states are wrapped
/// in the filtered state. Providing a filtered state is an error.
fn maybe_wrap(state: CardState) -> CardState {
    match state {
        CardState::Normal(normal @ NormalState::Review(_)) => normal.into(),
        CardState::Normal(original_state) => ReschedulingFilterState { original_state }.into(),
        CardState::Filtered(_) => unreachable!(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::scheduler::states::NewState;

    #[test]
    fn rescheduling_filter_wraps_and_unwraps_states() {
        let filtered_ctx = StateContext {
            in_filtered_deck: true,
            ..StateContext::defaults_for_testing()
        };
        let normal_ctx = StateContext {
            in_filtered_deck: false,
            ..StateContext::defaults_for_testing()
        };
        let new_state = ReschedulingFilterState {
            original_state: NormalState::New(NewState::default()),
        };
        let _ = new_state.interval_kind();
        let _ = new_state.revlog_kind();
        let states = new_state.next_states(&filtered_ctx);
        assert!(matches!(states.current, CardState::Filtered(_)));
        assert!(matches!(states.good, CardState::Filtered(_)));
        let _ = new_state.next_states(&normal_ctx);
        let next = NormalState::New(NewState::default()).next_states(&normal_ctx);
        let review_state = [next.again, next.hard, next.good, next.easy]
            .into_iter()
            .find_map(|state| match state {
                CardState::Normal(normal @ NormalState::Review(_)) => Some(normal),
                _ => None,
            })
            .expect("expected new card to graduate to review");
        let review_filter = ReschedulingFilterState {
            original_state: review_state,
        };
        let states = review_filter.next_states(&filtered_ctx);
        assert!(matches!(
            states.good,
            CardState::Normal(NormalState::Review(_))
        ));
    }
}
