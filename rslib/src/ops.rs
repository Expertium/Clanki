// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use crate::prelude::*;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum Op {
    Custom(String),
    AddDeck,
    AddNote,
    AddNotetype,
    AdvanceCards,
    AnswerCard,
    BuildFilteredDeck,
    Bury,
    ChangeNotetype,
    ClearUnusedTags,
    CreateCustomStudy,
    EmptyCards,
    EmptyFilteredDeck,
    FindAndReplace,
    ImageOcclusion,
    Import,
    PostponeCards,
    RebuildFilteredDeck,
    RemoveDeck,
    RemoveNote,
    RemoveNotetype,
    RemoveTag,
    RenameDeck,
    ReparentDeck,
    RenameTag,
    ReparentTag,
    ScheduleAsNew,
    SetCardDeck,
    SetDueDate,
    GradeNow,
    SetFlag,
    SortCards,
    Suspend,
    ToggleLoadBalancer,
    UnburyUnsuspend,
    UpdateCard,
    UpdateConfig,
    UpdateDeck,
    UpdateDeckConfig,
    UpdateNote,
    UpdatePreferences,
    UpdateTag,
    UpdateNotetype,
    SetCurrentDeck,
    /// Does not register changes in undo queue, but does not clear the current
    /// queue either.
    SkipUndo,
}

impl Op {
    pub fn describe(&self, tr: &I18n) -> String {
        match self {
            Op::AddDeck => tr.actions_add_deck(),
            Op::AddNote => tr.actions_add_note(),
            Op::AdvanceCards => tr.actions_advance_cards(),
            Op::PostponeCards => tr.actions_postpone_cards(),
            Op::AnswerCard => tr.actions_answer_card(),
            Op::Bury => tr.studying_bury(),
            Op::CreateCustomStudy => tr.actions_custom_study(),
            Op::EmptyCards => tr.actions_empty_cards(),
            Op::Import => tr.actions_import(),
            Op::RemoveDeck => tr.decks_delete_deck(),
            Op::RemoveNote => tr.studying_delete_note(),
            Op::RenameDeck | Op::ReparentDeck => tr.actions_rename_deck(),
            Op::ScheduleAsNew => tr.actions_forget_card(),
            Op::SetDueDate => tr.actions_set_due_date(),
            Op::ToggleLoadBalancer => tr.actions_toggle_load_balancer(),
            Op::GradeNow => tr.actions_grade_now(),
            Op::Suspend => tr.studying_suspend(),
            Op::UnburyUnsuspend => tr.actions_unbury_unsuspend(),
            Op::UpdateCard => tr.actions_update_card(),
            Op::UpdateDeck => tr.actions_update_deck(),
            Op::UpdateNote => tr.actions_update_note(),
            Op::UpdatePreferences => tr.preferences_preferences(),
            Op::UpdateTag => tr.actions_update_tag(),
            Op::SetCardDeck => tr.browsing_change_deck(),
            Op::SetFlag => tr.actions_set_flag(),
            Op::FindAndReplace => tr.browsing_find_and_replace(),
            Op::ClearUnusedTags => tr.browsing_clear_unused_tags(),
            Op::SortCards => tr.actions_reposition(),
            Op::RenameTag | Op::ReparentTag => tr.actions_rename_tag(),
            Op::RemoveTag => tr.actions_remove_tag(),
            Op::BuildFilteredDeck | Op::RebuildFilteredDeck => tr.actions_build_filtered_deck(),
            Op::EmptyFilteredDeck => tr.studying_empty(),
            Op::SetCurrentDeck => tr.browsing_select_deck(),
            Op::UpdateDeckConfig => tr.deck_config_title(),
            Op::AddNotetype => tr.actions_add_notetype(),
            Op::RemoveNotetype => tr.actions_remove_notetype(),
            Op::UpdateNotetype => tr.actions_update_notetype(),
            Op::UpdateConfig => tr.actions_update_config(),
            Op::Custom(name) => name.into(),
            Op::ChangeNotetype => tr.browsing_change_notetype(),
            Op::SkipUndo => return "".to_string(),
            Op::ImageOcclusion => tr.notetypes_image_occlusion_name(),
        }
        .into()
    }
}

#[derive(Debug, PartialEq, Eq, Default, Clone, Copy)]
pub struct StateChanges {
    pub card: bool,
    pub note: bool,
    pub deck: bool,
    pub tag: bool,
    pub notetype: bool,
    pub config: bool,
    pub deck_config: bool,
    pub mtime: bool,
}

#[derive(Debug, PartialEq, Eq, Clone)]
pub struct OpChanges {
    pub op: Op,
    pub changes: StateChanges,
}

#[derive(Debug, PartialEq, Eq)]
pub struct OpOutput<T> {
    pub output: T,
    pub changes: OpChanges,
}

impl<T> OpOutput<T> {
    pub(crate) fn map<F, N>(self, func: F) -> OpOutput<N>
    where
        F: FnOnce(T) -> N,
    {
        OpOutput {
            output: func(self.output),
            changes: self.changes,
        }
    }
}

impl OpChanges {
    #[cfg(test)]
    pub fn had_change(&self) -> bool {
        let c = &self.changes;
        c.card || c.config || c.deck || c.deck_config || c.note || c.notetype || c.tag || c.mtime
    }
    // These routines should return true even if the GUI may have
    // special handling for an action, since we need to do the right
    // thing when undoing, and if multiple windows of the same type are
    // open.

    pub fn requires_browser_table_redraw(&self) -> bool {
        let c = &self.changes;
        c.card || c.notetype || c.config || (c.note && self.op != Op::AddNote) || c.deck
    }

    pub fn requires_browser_sidebar_redraw(&self) -> bool {
        let c = &self.changes;
        c.tag || c.deck || c.notetype || c.config
    }

    pub fn requires_note_text_redraw(&self) -> bool {
        let c = &self.changes;
        c.note || c.notetype
    }

    pub fn requires_study_queue_rebuild(&self) -> bool {
        let c = &self.changes;
        (c.card && self.op != Op::SetFlag)
            || c.deck
            || (c.config
                && matches!(
                    self.op,
                    Op::SetCurrentDeck
                        | Op::UpdatePreferences
                        | Op::UpdateDeckConfig
                        | Op::ToggleLoadBalancer
                ))
            || c.deck_config
    }
}

#[cfg(test)]
mod test {
    use super::*;

    /// Every `Op`. The match does not compile while a variant is missing
    /// from the list, so a new operation cannot stay out of the test below.
    macro_rules! every_op {
        ($($variant:ident),* $(,)?) => {{
            let _every_variant_is_listed = |op: &Op| match op {
                Op::Custom(_) => (),
                $(Op::$variant => ()),*
            };
            vec![Op::Custom("an add-on's operation".into()), $(Op::$variant),*]
        }};
    }

    fn every_op() -> Vec<Op> {
        every_op![
            AddDeck,
            AddNote,
            AddNotetype,
            AdvanceCards,
            AnswerCard,
            BuildFilteredDeck,
            Bury,
            ChangeNotetype,
            ClearUnusedTags,
            CreateCustomStudy,
            EmptyCards,
            EmptyFilteredDeck,
            FindAndReplace,
            ImageOcclusion,
            Import,
            PostponeCards,
            RebuildFilteredDeck,
            RemoveDeck,
            RemoveNote,
            RemoveNotetype,
            RemoveTag,
            RenameDeck,
            ReparentDeck,
            RenameTag,
            ReparentTag,
            ScheduleAsNew,
            SetCardDeck,
            SetDueDate,
            GradeNow,
            SetFlag,
            SortCards,
            Suspend,
            ToggleLoadBalancer,
            UnburyUnsuspend,
            UpdateCard,
            UpdateConfig,
            UpdateDeck,
            UpdateDeckConfig,
            UpdateNote,
            UpdatePreferences,
            UpdateTag,
            UpdateNotetype,
            SetCurrentDeck,
            SkipUndo,
        ]
    }

    /// The desktop keeps the resident RWKV state after an operation that
    /// rebuilds the study queues and changed settings only (the config
    /// flag and no other; `study_queues_did_change` in
    /// qt/aqt/rwkv_scheduler.py, spec sched.rwkv-curve-buttons-wait). It can
    /// tell what changed only from these flags, and a change of the review
    /// log sets none of them (`UndoableChange::Revlog` in undo/mod.rs). So
    /// the keep is safe only while every operation that reaches it writes
    /// settings and nothing the RWKV replay reads: no review-log row, card,
    /// note, deck or preset.
    ///
    /// When this test fails because an operation joined the list: make sure
    /// that it cannot write a review-log row while its only flag is the
    /// config flag, then add it here and to the comment in
    /// `study_queues_did_change`.
    #[test]
    fn only_four_operations_rebuild_the_study_queues_after_a_settings_only_change() {
        let settings_only = StateChanges {
            config: true,
            // the collection's modification time moves with every change
            mtime: true,
            ..Default::default()
        };
        let rebuilding: Vec<Op> = every_op()
            .into_iter()
            .filter(|op| {
                OpChanges {
                    op: op.clone(),
                    changes: settings_only,
                }
                .requires_study_queue_rebuild()
            })
            .collect();
        assert_eq!(
            rebuilding,
            vec![
                Op::ToggleLoadBalancer,
                Op::UpdateDeckConfig,
                Op::UpdatePreferences,
                Op::SetCurrentDeck,
            ]
        );

        // a change without the config flag never counts as settings only
        for op in every_op() {
            let nothing = OpChanges {
                op,
                changes: StateChanges {
                    mtime: true,
                    ..Default::default()
                },
            };
            assert!(!nothing.requires_study_queue_rebuild());
        }
    }

    #[test]
    fn every_operation_description_and_redraw_flag_is_exercised() {
        let tr = anki_i18n::I18n::template_only();
        for op in every_op() {
            let _ = op.describe(&tr);
        }

        let nothing = OpChanges {
            op: Op::Custom("none".into()),
            changes: StateChanges {
                mtime: true,
                ..Default::default()
            },
        };
        assert!(!nothing.requires_browser_table_redraw());
        assert!(!nothing.requires_browser_sidebar_redraw());
        assert!(!nothing.requires_note_text_redraw());
        assert!(!nothing.requires_study_queue_rebuild());

        let everything = OpChanges {
            op: Op::UpdateConfig,
            changes: StateChanges {
                card: true,
                note: true,
                deck: true,
                tag: true,
                notetype: true,
                config: true,
                deck_config: true,
                mtime: true,
            },
        };
        assert!(everything.requires_browser_table_redraw());
        assert!(everything.requires_browser_sidebar_redraw());
        assert!(everything.requires_note_text_redraw());
        assert!(everything.requires_study_queue_rebuild());

        let add_note = OpChanges {
            op: Op::AddNote,
            changes: StateChanges {
                note: true,
                ..Default::default()
            },
        };
        assert!(!add_note.requires_browser_table_redraw());
        assert!(add_note.requires_note_text_redraw());

        let set_flag = OpChanges {
            op: Op::SetFlag,
            changes: StateChanges {
                card: true,
                ..Default::default()
            },
        };
        assert!(!set_flag.requires_study_queue_rebuild());
        assert!(set_flag.requires_browser_table_redraw());

        let mapped = OpOutput {
            output: 1,
            changes: nothing,
        }
        .map(|value| value + 1);
        assert_eq!(mapped.output, 2);
    }
}
