// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::config::config_key::Bool as BoolKeyProto;
use anki_proto::config::config_key::String as StringKeyProto;
use anki_proto::generic;
use serde_json::Value;

use crate::config::BoolKey;
use crate::config::StringKey;
use crate::prelude::*;

impl From<BoolKeyProto> for BoolKey {
    fn from(k: BoolKeyProto) -> Self {
        match k {
            BoolKeyProto::BrowserTableShowNotesMode => BoolKey::BrowserTableShowNotesMode,
            BoolKeyProto::PreviewBothSides => BoolKey::PreviewBothSides,
            BoolKeyProto::CollapseTags => BoolKey::CollapseTags,
            BoolKeyProto::CollapseNotetypes => BoolKey::CollapseNotetypes,
            BoolKeyProto::CollapseDecks => BoolKey::CollapseDecks,
            BoolKeyProto::CollapseSavedSearches => BoolKey::CollapseSavedSearches,
            BoolKeyProto::CollapseToday => BoolKey::CollapseToday,
            BoolKeyProto::CollapseCardState => BoolKey::CollapseCardState,
            BoolKeyProto::CollapseFlags => BoolKey::CollapseFlags,
            BoolKeyProto::Sched2021 => BoolKey::Sched2021,
            BoolKeyProto::AddingDefaultsToCurrentDeck => BoolKey::AddingDefaultsToCurrentDeck,
            BoolKeyProto::HideAudioPlayButtons => BoolKey::HideAudioPlayButtons,
            BoolKeyProto::InterruptAudioWhenAnswering => BoolKey::InterruptAudioWhenAnswering,
            BoolKeyProto::PasteImagesAsPng => BoolKey::PasteImagesAsPng,
            BoolKeyProto::PasteStripsFormatting => BoolKey::PasteStripsFormatting,
            BoolKeyProto::NormalizeNoteText => BoolKey::NormalizeNoteText,
            BoolKeyProto::IgnoreAccentsInSearch => BoolKey::IgnoreAccentsInSearch,
            BoolKeyProto::RestorePositionBrowser => BoolKey::RestorePositionBrowser,
            BoolKeyProto::RestorePositionReviewer => BoolKey::RestorePositionReviewer,
            BoolKeyProto::ResetCountsBrowser => BoolKey::ResetCountsBrowser,
            BoolKeyProto::ResetCountsReviewer => BoolKey::ResetCountsReviewer,
            BoolKeyProto::RandomOrderReposition => BoolKey::RandomOrderReposition,
            BoolKeyProto::ShiftPositionOfExistingCards => BoolKey::ShiftPositionOfExistingCards,
            BoolKeyProto::RenderLatex => BoolKey::RenderLatex,
            BoolKeyProto::LoadBalancerEnabled => BoolKey::LoadBalancerEnabled,
            BoolKeyProto::FsrsShortTermWithStepsEnabled => BoolKey::FsrsShortTermWithStepsEnabled,
            BoolKeyProto::FsrsLearningQueuesDisabled => BoolKey::FsrsLearningQueuesDisabled,
            BoolKeyProto::FsrsLegacyEvaluate => BoolKey::FsrsLegacyEvaluate,
            BoolKeyProto::AdvancedUi => BoolKey::AdvancedUi,
            BoolKeyProto::ShowColoredButtons => BoolKey::ShowColoredButtons,
            BoolKeyProto::TwoButtonMode => BoolKey::TwoButtonMode,
            BoolKeyProto::ReviewHeatmapEnabled => BoolKey::ReviewHeatmapEnabled,
            BoolKeyProto::ShowFuzzDeltaAboveAnswerButtons => {
                BoolKey::ShowFuzzDeltaAboveAnswerButtons
            }
        }
    }
}

impl From<StringKeyProto> for StringKey {
    fn from(k: StringKeyProto) -> Self {
        match k {
            StringKeyProto::SetDueBrowser => StringKey::SetDueBrowser,
            StringKeyProto::SetDueReviewer => StringKey::SetDueReviewer,
            StringKeyProto::DefaultSearchText => StringKey::DefaultSearchText,
            StringKeyProto::CardStateCustomizer => StringKey::CardStateCustomizer,
        }
    }
}

impl crate::services::ConfigService for Collection {
    fn get_config_json(&mut self, input: generic::String) -> Result<generic::Json> {
        let val: Value = self
            .get_config_optional(input.val.as_str())
            .or_not_found(input.val)?;
        Ok(serde_json::to_vec(&val)?.into())
    }

    fn set_config_json(
        &mut self,
        input: anki_proto::config::SetConfigJsonRequest,
    ) -> Result<anki_proto::collection::OpChanges> {
        let val: Value = serde_json::from_slice(&input.value_json)?;
        self.set_config_json(input.key.as_str(), &val, input.undoable)
            .map(Into::into)
    }

    fn set_config_json_no_undo(
        &mut self,
        input: anki_proto::config::SetConfigJsonRequest,
    ) -> Result<()> {
        let val: Value = serde_json::from_slice(&input.value_json)?;
        self.transact_no_undo(|col| col.set_config(input.key.as_str(), &val).map(|_| ()))
    }

    fn remove_config(
        &mut self,
        input: generic::String,
    ) -> Result<anki_proto::collection::OpChanges> {
        self.remove_config(input.val.as_str()).map(Into::into)
    }

    fn get_all_config(&mut self) -> Result<generic::Json> {
        Ok(serde_json::to_vec(&self.storage.get_all_config()?)?.into())
    }

    fn get_config_bool(
        &mut self,
        input: anki_proto::config::GetConfigBoolRequest,
    ) -> Result<generic::Bool> {
        Ok(generic::Bool {
            val: Collection::get_config_bool(self, input.key().into()),
        })
    }

    fn set_config_bool(
        &mut self,
        input: anki_proto::config::SetConfigBoolRequest,
    ) -> Result<anki_proto::collection::OpChanges> {
        self.set_config_bool(input.key().into(), input.value, input.undoable)
            .map(Into::into)
    }

    fn get_config_string(
        &mut self,
        input: anki_proto::config::GetConfigStringRequest,
    ) -> Result<generic::String> {
        Ok(generic::String {
            val: Collection::get_config_string(self, input.key().into()),
        })
    }

    fn set_config_string(
        &mut self,
        input: anki_proto::config::SetConfigStringRequest,
    ) -> Result<anki_proto::collection::OpChanges> {
        self.set_config_string(input.key().into(), &input.value, input.undoable)
            .map(Into::into)
    }

    fn get_preferences(&mut self) -> Result<anki_proto::config::Preferences> {
        Collection::get_preferences(self)
    }

    fn set_preferences(
        &mut self,
        input: anki_proto::config::Preferences,
    ) -> Result<anki_proto::collection::OpChanges> {
        self.set_preferences(input).map(Into::into)
    }
}

#[cfg(test)]
#[allow(unused_must_use)]
mod tests {
    use anki_proto::config::GetConfigBoolRequest;
    use anki_proto::config::GetConfigStringRequest;
    use anki_proto::config::SetConfigBoolRequest;
    use anki_proto::config::SetConfigJsonRequest;
    use anki_proto::config::SetConfigStringRequest;

    use super::*;
    use crate::services::ConfigService;

    #[test]
    fn config_service_and_key_conversions_cover_wrappers() {
        let mut col = Collection::new();
        for i in 0..=64 {
            if let Ok(k) = BoolKeyProto::try_from(i) {
                let _: BoolKey = k.into();
            }
            if let Ok(k) = StringKeyProto::try_from(i) {
                let _: StringKey = k.into();
            }
        }

        assert!(ConfigService::get_config_json(
            &mut col,
            generic::String {
                val: "missing".into()
            }
        )
        .is_err());
        ConfigService::set_config_json(
            &mut col,
            SetConfigJsonRequest {
                key: "k".into(),
                value_json: b"42".to_vec(),
                undoable: false,
            },
        )
        .unwrap();
        let got =
            ConfigService::get_config_json(&mut col, generic::String { val: "k".into() }).unwrap();
        assert_eq!(got.json, b"42");
        ConfigService::set_config_json_no_undo(
            &mut col,
            SetConfigJsonRequest {
                key: "k2".into(),
                value_json: b"true".to_vec(),
                undoable: false,
            },
        )
        .unwrap();
        ConfigService::get_all_config(&mut col).unwrap();
        ConfigService::remove_config(&mut col, generic::String { val: "k".into() }).unwrap();

        let bool_key = BoolKeyProto::AdvancedUi as i32;
        let before =
            ConfigService::get_config_bool(&mut col, GetConfigBoolRequest { key: bool_key })
                .unwrap();
        ConfigService::set_config_bool(
            &mut col,
            SetConfigBoolRequest {
                key: bool_key,
                value: !before.val,
                undoable: false,
            },
        )
        .unwrap();

        let string_key = StringKeyProto::DefaultSearchText as i32;
        ConfigService::get_config_string(&mut col, GetConfigStringRequest { key: string_key })
            .unwrap();
        ConfigService::set_config_string(
            &mut col,
            SetConfigStringRequest {
                key: string_key,
                value: "deck:current".into(),
                undoable: false,
            },
        )
        .unwrap();

        let prefs = ConfigService::get_preferences(&mut col).unwrap();
        ConfigService::set_preferences(&mut col, prefs).unwrap();
    }
}
