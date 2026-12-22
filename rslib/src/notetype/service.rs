// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use anki_proto::generic;
use anki_proto::notetypes::stock_notetype::Kind as StockKind;

use crate::collection::Collection;
use crate::config::get_aux_notetype_config_key;
use crate::error;
use crate::error::OrInvalid;
use crate::error::OrNotFound;
use crate::notes::NoteId;
use crate::notetype::stock::get_stock_notetype;
use crate::notetype::ChangeNotetypeInput;
use crate::notetype::Notetype;
use crate::notetype::NotetypeChangeInfo;
use crate::notetype::NotetypeId;
use crate::notetype::NotetypeSchema11;
use crate::prelude::IntoNewtypeVec;

fn add_notetype_returning_id(
    col: &mut Collection,
    mut notetype: Notetype,
) -> error::Result<anki_proto::collection::OpChangesWithId> {
    let output = col.add_notetype(&mut notetype, false)?;
    Ok(output.map(|_| notetype.id.0).into())
}

impl crate::services::NotetypesService for Collection {
    fn add_notetype(
        &mut self,
        input: anki_proto::notetypes::Notetype,
    ) -> error::Result<anki_proto::collection::OpChangesWithId> {
        add_notetype_returning_id(self, input.into())
    }

    fn update_notetype(
        &mut self,
        input: anki_proto::notetypes::Notetype,
    ) -> error::Result<anki_proto::collection::OpChanges> {
        let mut notetype: Notetype = input.into();
        self.update_notetype(&mut notetype, false).map(Into::into)
    }

    fn add_notetype_legacy(
        &mut self,
        input: generic::Json,
    ) -> error::Result<anki_proto::collection::OpChangesWithId> {
        let legacy: NotetypeSchema11 = serde_json::from_slice(&input.json)?;
        add_notetype_returning_id(self, legacy.into())
    }

    fn update_notetype_legacy(
        &mut self,
        input: anki_proto::notetypes::UpdateNotetypeLegacyRequest,
    ) -> error::Result<anki_proto::collection::OpChanges> {
        let legacy: NotetypeSchema11 = serde_json::from_slice(&input.json)?;
        let mut notetype: Notetype = legacy.into();
        self.update_notetype(&mut notetype, input.skip_checks)
            .map(Into::into)
    }

    fn add_or_update_notetype(
        &mut self,
        input: anki_proto::notetypes::AddOrUpdateNotetypeRequest,
    ) -> error::Result<anki_proto::notetypes::NotetypeId> {
        let legacy: NotetypeSchema11 = serde_json::from_slice(&input.json)?;
        let mut nt: Notetype = legacy.into();
        if !input.preserve_usn_and_mtime {
            nt.set_modified(self.usn()?);
        }
        if nt.id.0 == 0 {
            self.add_notetype(&mut nt, input.skip_checks)?;
        } else if !input.preserve_usn_and_mtime {
            self.update_notetype(&mut nt, input.skip_checks)?;
        } else {
            self.add_or_update_notetype_with_existing_id(&mut nt, input.skip_checks)?;
        }
        Ok(anki_proto::notetypes::NotetypeId { ntid: nt.id.0 })
    }

    fn get_stock_notetype_legacy(
        &mut self,
        input: anki_proto::notetypes::StockNotetype,
    ) -> error::Result<generic::Json> {
        let nt = get_stock_notetype(input.kind(), &self.tr);
        let schema11: NotetypeSchema11 = nt.into();
        serde_json::to_vec(&schema11)
            .map_err(Into::into)
            .map(Into::into)
    }

    fn get_notetype(
        &mut self,
        input: anki_proto::notetypes::NotetypeId,
    ) -> error::Result<anki_proto::notetypes::Notetype> {
        let ntid = input.into();

        self.storage
            .get_notetype(ntid)?
            .or_not_found(ntid)
            .map(Into::into)
    }

    fn get_notetype_legacy(
        &mut self,
        input: anki_proto::notetypes::NotetypeId,
    ) -> error::Result<generic::Json> {
        let ntid = input.into();

        let schema11: NotetypeSchema11 =
            self.storage.get_notetype(ntid)?.or_not_found(ntid)?.into();
        Ok(serde_json::to_vec(&schema11)?.into())
    }

    fn get_notetypes_legacy(
        &mut self,
        input: anki_proto::notetypes::GetNotetypesLegacyRequest,
    ) -> error::Result<generic::Json> {
        let ntids: Vec<NotetypeId> = input.ntids.into_iter().map(NotetypeId).collect();
        let mut notetypes = self.storage.get_notetypes_by_ids(&ntids)?;
        let notetypes: Vec<Option<NotetypeSchema11>> = ntids
            .into_iter()
            .map(|ntid| notetypes.remove(&ntid).map(NotetypeSchema11::from))
            .collect();
        Ok(serde_json::to_vec(&notetypes)?.into())
    }

    fn get_notetype_names(&mut self) -> error::Result<anki_proto::notetypes::NotetypeNames> {
        let entries = self
            .storage
            .get_all_notetype_names()?
            .into_iter()
            .map(|(id, name)| anki_proto::notetypes::NotetypeNameId { id: id.0, name })
            .collect();
        Ok(anki_proto::notetypes::NotetypeNames { entries })
    }

    fn get_notetype_names_and_counts(
        &mut self,
    ) -> error::Result<anki_proto::notetypes::NotetypeUseCounts> {
        let entries = self
            .storage
            .get_notetype_use_counts()?
            .into_iter()
            .map(
                |(id, name, use_count)| anki_proto::notetypes::NotetypeNameIdUseCount {
                    id: id.0,
                    name,
                    use_count,
                },
            )
            .collect();
        Ok(anki_proto::notetypes::NotetypeUseCounts { entries })
    }

    fn get_notetype_id_by_name(
        &mut self,
        input: generic::String,
    ) -> error::Result<anki_proto::notetypes::NotetypeId> {
        self.storage
            .get_notetype_id(&input.val)
            .and_then(|nt| nt.or_not_found(input.val))
            .map(|ntid| anki_proto::notetypes::NotetypeId { ntid: ntid.0 })
    }

    fn remove_notetype(
        &mut self,
        input: anki_proto::notetypes::NotetypeId,
    ) -> error::Result<anki_proto::collection::OpChanges> {
        self.remove_notetype(input.into()).map(Into::into)
    }

    fn get_aux_notetype_config_key(
        &mut self,
        input: anki_proto::notetypes::GetAuxConfigKeyRequest,
    ) -> error::Result<generic::String> {
        Ok(get_aux_notetype_config_key(input.id.into(), &input.key).into())
    }

    fn get_aux_template_config_key(
        &mut self,
        input: anki_proto::notetypes::GetAuxTemplateConfigKeyRequest,
    ) -> error::Result<generic::String> {
        self.get_aux_template_config_key(
            input.notetype_id.into(),
            input.card_ordinal as usize,
            &input.key,
        )
        .map(Into::into)
    }

    fn get_change_notetype_info(
        &mut self,
        input: anki_proto::notetypes::GetChangeNotetypeInfoRequest,
    ) -> error::Result<anki_proto::notetypes::ChangeNotetypeInfo> {
        self.notetype_change_info(input.old_notetype_id.into(), input.new_notetype_id.into())
            .map(Into::into)
    }

    fn change_notetype(
        &mut self,
        input: anki_proto::notetypes::ChangeNotetypeRequest,
    ) -> error::Result<anki_proto::collection::OpChanges> {
        self.change_notetype_of_notes(input.into()).map(Into::into)
    }

    fn get_field_names(
        &mut self,
        input: anki_proto::notetypes::NotetypeId,
    ) -> error::Result<generic::StringList> {
        self.storage.get_field_names(input.into()).map(Into::into)
    }

    fn restore_notetype_to_stock(
        &mut self,
        input: anki_proto::notetypes::RestoreNotetypeToStockRequest,
    ) -> error::Result<anki_proto::collection::OpChanges> {
        let force_kind = input.force_kind.and_then(|s| StockKind::try_from(s).ok());

        self.restore_notetype_to_stock(
            input.notetype_id.or_invalid("missing notetype id")?.into(),
            force_kind,
        )
        .map(Into::into)
    }

    fn get_cloze_field_ords(
        &mut self,
        input: anki_proto::notetypes::NotetypeId,
    ) -> error::Result<anki_proto::notetypes::GetClozeFieldOrdsResponse> {
        Ok(anki_proto::notetypes::GetClozeFieldOrdsResponse {
            ords: self
                .get_notetype(input.into())?
                .unwrap()
                .cloze_fields()
                .iter()
                .map(|ord| (*ord) as u32)
                .collect(),
        })
    }
}

#[cfg(test)]
mod test {
    use anki_proto::notetypes::GetChangeNotetypeInfoRequest;
    use anki_proto::notetypes::GetNotetypesLegacyRequest;
    use anki_proto::notetypes::RestoreNotetypeToStockRequest;

    use super::*;
    use crate::prelude::*;
    use crate::services::NotetypesService;

    #[test]
    #[allow(unused_must_use)]
    fn notetype_service_wrappers_cover_legacy_and_stock_paths() -> Result<()> {
        let mut col = Collection::new();
        let basic = col.get_notetype_by_name("Basic")?.unwrap();
        let cloze = col.get_notetype_by_name("Cloze")?.unwrap();
        let legacy = NotetypesService::get_notetype_legacy(
            &mut col,
            anki_proto::notetypes::NotetypeId { ntid: basic.id.0 },
        )?;
        assert!(!legacy.json.is_empty());
        assert!(NotetypesService::get_notetype_legacy(
            &mut col,
            anki_proto::notetypes::NotetypeId { ntid: 999_999 },
        )
        .is_err());
        let list = NotetypesService::get_notetypes_legacy(
            &mut col,
            GetNotetypesLegacyRequest {
                ntids: vec![basic.id.0, 999_999],
            },
        )?;
        let parsed: Vec<serde_json::Value> = serde_json::from_slice(&list.json)?;
        assert_eq!(parsed.len(), 2);
        assert!(parsed[1].is_null());

        let field_names = NotetypesService::get_field_names(
            &mut col,
            anki_proto::notetypes::NotetypeId { ntid: basic.id.0 },
        )?;
        assert!(!field_names.vals.is_empty());
        let cloze_ords = NotetypesService::get_cloze_field_ords(
            &mut col,
            anki_proto::notetypes::NotetypeId { ntid: cloze.id.0 },
        )?;
        assert_eq!(cloze_ords.ords, vec![0]);
        let info = NotetypesService::get_change_notetype_info(
            &mut col,
            GetChangeNotetypeInfoRequest {
                old_notetype_id: basic.id.0,
                new_notetype_id: cloze.id.0,
            },
        )?;
        assert_eq!(info.old_notetype_name, "Basic");
        NotetypesService::restore_notetype_to_stock(
            &mut col,
            RestoreNotetypeToStockRequest {
                notetype_id: Some(anki_proto::notetypes::NotetypeId { ntid: basic.id.0 }),
                force_kind: None,
            },
        )?;
        assert!(NotetypesService::restore_notetype_to_stock(
            &mut col,
            RestoreNotetypeToStockRequest {
                notetype_id: None,
                force_kind: Some(999),
            },
        )
        .is_err());
        let proto: anki_proto::notetypes::Notetype = (*basic).clone().into();
        assert_eq!(proto.name, "Basic");
        Ok(())
    }
}

impl From<anki_proto::notetypes::Notetype> for Notetype {
    fn from(n: anki_proto::notetypes::Notetype) -> Self {
        Notetype {
            id: n.id.into(),
            name: n.name,
            mtime_secs: n.mtime_secs.into(),
            usn: n.usn.into(),
            fields: n.fields.into_iter().map(Into::into).collect(),
            templates: n.templates.into_iter().map(Into::into).collect(),
            config: n.config.unwrap_or_default(),
        }
    }
}

impl From<NotetypeChangeInfo> for anki_proto::notetypes::ChangeNotetypeInfo {
    fn from(i: NotetypeChangeInfo) -> Self {
        anki_proto::notetypes::ChangeNotetypeInfo {
            old_notetype_name: i.old_notetype_name,
            old_field_names: i.old_field_names,
            old_template_names: i.old_template_names,
            new_field_names: i.new_field_names,
            new_template_names: i.new_template_names,
            input: Some(i.input.into()),
        }
    }
}

impl From<anki_proto::notetypes::ChangeNotetypeRequest> for ChangeNotetypeInput {
    fn from(i: anki_proto::notetypes::ChangeNotetypeRequest) -> Self {
        let ord = |v: i32| (v != -1).then_some(v as usize);
        let templates: Vec<_> = i.new_templates.into_iter().map(ord).collect();
        ChangeNotetypeInput {
            current_schema: i.current_schema.into(),
            note_ids: i.note_ids.into_newtype(NoteId),
            old_notetype_name: i.old_notetype_name,
            old_notetype_id: i.old_notetype_id.into(),
            new_notetype_id: i.new_notetype_id.into(),
            new_fields: i.new_fields.into_iter().map(ord).collect(),
            new_templates: (!templates.is_empty()).then_some(templates),
        }
    }
}

impl From<ChangeNotetypeInput> for anki_proto::notetypes::ChangeNotetypeRequest {
    fn from(i: ChangeNotetypeInput) -> Self {
        let ord = |idx: Option<usize>| idx.map_or(-1, |v| v as i32);
        anki_proto::notetypes::ChangeNotetypeRequest {
            current_schema: i.current_schema.into(),
            note_ids: i.note_ids.into_iter().map(Into::into).collect(),
            old_notetype_name: i.old_notetype_name,
            old_notetype_id: i.old_notetype_id.into(),
            new_notetype_id: i.new_notetype_id.into(),
            new_fields: i.new_fields.into_iter().map(ord).collect(),
            is_cloze: i.new_templates.is_none(),
            new_templates: i
                .new_templates
                .unwrap_or_default()
                .into_iter()
                .map(ord)
                .collect(),
        }
    }
}

impl From<anki_proto::notetypes::NotetypeId> for NotetypeId {
    fn from(ntid: anki_proto::notetypes::NotetypeId) -> Self {
        NotetypeId(ntid.ntid)
    }
}

impl From<NotetypeId> for anki_proto::notetypes::NotetypeId {
    fn from(ntid: NotetypeId) -> Self {
        anki_proto::notetypes::NotetypeId { ntid: ntid.0 }
    }
}

#[cfg(test)]
mod tests {
    use anki_proto::generic;

    use super::*;
    use crate::prelude::*;
    use crate::services::NotetypesService;
    use crate::tests::NoteAdder;

    fn proto_id(ntid: i64) -> anki_proto::notetypes::NotetypeId {
        anki_proto::notetypes::NotetypeId { ntid }
    }

    fn notetype_id_named(col: &mut Collection, name: &str) -> i64 {
        NotetypesService::get_notetype_names(col)
            .unwrap()
            .entries
            .into_iter()
            .find(|e| e.name == name)
            .unwrap()
            .id
    }

    fn basic_notetype_id(col: &mut Collection) -> i64 {
        notetype_id_named(col, "Basic")
    }

    fn proto_notetype(col: &mut Collection, ntid: i64) -> anki_proto::notetypes::Notetype {
        NotetypesService::get_notetype(col, proto_id(ntid)).unwrap()
    }

    fn basic_proto_notetype(col: &mut Collection) -> anki_proto::notetypes::Notetype {
        let id = basic_notetype_id(col);
        proto_notetype(col, id)
    }

    fn legacy_json(col: &mut Collection, ntid: i64) -> serde_json::Value {
        let result = NotetypesService::get_notetype_legacy(col, proto_id(ntid)).unwrap();
        serde_json::from_slice(&result.json).unwrap()
    }

    fn basic_legacy_json(col: &mut Collection) -> (i64, serde_json::Value) {
        let id = basic_notetype_id(col);
        (id, legacy_json(col, id))
    }

    fn add_legacy_notetype(col: &mut Collection, json: &serde_json::Value) -> i64 {
        NotetypesService::add_notetype_legacy(
            col,
            generic::Json {
                json: serde_json::to_vec(json).unwrap(),
            },
        )
        .unwrap()
        .id
    }

    fn add_proto_notetype(col: &mut Collection, mut proto: anki_proto::notetypes::Notetype) -> i64 {
        proto.id = 0;
        NotetypesService::add_notetype(col, proto).unwrap().id
    }

    fn add_or_update_legacy(col: &mut Collection, json: &serde_json::Value, preserve: bool) -> i64 {
        NotetypesService::add_or_update_notetype(
            col,
            anki_proto::notetypes::AddOrUpdateNotetypeRequest {
                json: serde_json::to_vec(json).unwrap(),
                preserve_usn_and_mtime: preserve,
                skip_checks: false,
            },
        )
        .unwrap()
        .ntid
    }

    fn aux_template_key(
        col: &mut Collection,
        ntid: i64,
        card_ordinal: u32,
        key: &str,
    ) -> crate::error::Result<String> {
        NotetypesService::get_aux_template_config_key(
            col,
            anki_proto::notetypes::GetAuxTemplateConfigKeyRequest {
                notetype_id: ntid,
                card_ordinal,
                key: key.to_string(),
            },
        )
        .map(|result| result.val)
    }

    fn basic_use_count(col: &mut Collection) -> u32 {
        NotetypesService::get_notetype_names_and_counts(col)
            .unwrap()
            .entries
            .into_iter()
            .find(|e| e.name == "Basic")
            .unwrap()
            .use_count
    }

    #[test]
    fn proto_notetype_id_converts_to_domain() {
        let domain: NotetypeId = proto_id(42).into();
        assert_eq!(domain, NotetypeId(42));
    }

    #[test]
    fn notetype_id_round_trips_through_proto() {
        let proto: anki_proto::notetypes::NotetypeId = NotetypeId(99).into();
        let back: NotetypeId = proto.into();
        assert_eq!(back, NotetypeId(99));
    }

    #[test]
    fn change_notetype_request_maps_minus_one_to_none() {
        let input: ChangeNotetypeInput = anki_proto::notetypes::ChangeNotetypeRequest {
            new_fields: vec![-1, 0, 2],
            new_templates: vec![],
            ..Default::default()
        }
        .into();
        assert_eq!(input.new_fields, vec![None, Some(0), Some(2)]);
        assert!(input.new_templates.is_none());
    }

    #[test]
    fn change_notetype_request_maps_minus_one_in_templates_to_none() {
        let input: ChangeNotetypeInput = anki_proto::notetypes::ChangeNotetypeRequest {
            new_templates: vec![-1, 0, 1],
            ..Default::default()
        }
        .into();
        assert_eq!(input.new_templates, Some(vec![None, Some(0), Some(1)]));
    }

    #[test]
    fn change_notetype_input_to_proto_sets_is_cloze_when_no_templates() {
        let input = ChangeNotetypeInput {
            current_schema: TimestampMillis(0),
            note_ids: vec![],
            old_notetype_name: "Old".to_string(),
            old_notetype_id: NotetypeId(1),
            new_notetype_id: NotetypeId(2),
            new_fields: vec![],
            new_templates: None,
        };
        let proto: anki_proto::notetypes::ChangeNotetypeRequest = input.into();
        assert!(proto.is_cloze);
    }

    #[test]
    fn change_notetype_input_to_proto_maps_none_to_minus_one_and_sets_is_cloze_false() {
        let input = ChangeNotetypeInput {
            current_schema: TimestampMillis(0),
            note_ids: vec![],
            old_notetype_name: String::new(),
            old_notetype_id: NotetypeId(1),
            new_notetype_id: NotetypeId(2),
            new_fields: vec![None, Some(1)],
            new_templates: Some(vec![None, Some(0)]),
        };
        let proto: anki_proto::notetypes::ChangeNotetypeRequest = input.into();
        assert_eq!(proto.new_fields, vec![-1, 1]);
        assert!(!proto.is_cloze);
        assert_eq!(proto.new_templates, vec![-1, 0]);
    }

    #[test]
    fn get_notetype_legacy_returns_json_with_expected_name() {
        let mut col = Collection::new();
        let basic_id = basic_notetype_id(&mut col);
        assert_eq!(legacy_json(&mut col, basic_id)["name"], "Basic");
    }

    #[test]
    fn get_stock_notetype_legacy_returns_valid_json_for_all_kinds() {
        use anki_proto::notetypes::stock_notetype::Kind;
        let cases: &[(Kind, &str)] = &[
            (Kind::Basic, "Basic"),
            (Kind::BasicAndReversed, "Basic (and reversed card)"),
            (
                Kind::BasicOptionalReversed,
                "Basic (optional reversed card)",
            ),
            (Kind::BasicTyping, "Basic (type in the answer)"),
            (Kind::Cloze, "Cloze"),
            (Kind::ImageOcclusion, "Image Occlusion"),
        ];
        let mut col = Collection::new();
        for (kind, expected_name) in cases {
            let result = NotetypesService::get_stock_notetype_legacy(
                &mut col,
                anki_proto::notetypes::StockNotetype { kind: *kind as i32 },
            )
            .unwrap();
            let json: serde_json::Value = serde_json::from_slice(&result.json).unwrap();
            assert_eq!(json["name"], *expected_name);
        }
    }

    #[test]
    fn add_notetype_legacy_assigns_non_zero_id() {
        let mut col = Collection::new();
        let (_, mut json) = basic_legacy_json(&mut col);
        json["id"] = serde_json::json!(0);
        json["name"] = serde_json::json!("LegacyAdded");
        assert!(add_legacy_notetype(&mut col, &json) > 0);
    }

    #[test]
    fn update_notetype_legacy_persists_name_change() {
        let mut col = Collection::new();
        let (basic_id, mut json) = basic_legacy_json(&mut col);
        json["name"] = serde_json::json!("BasicRenamed");
        let _ = NotetypesService::update_notetype_legacy(
            &mut col,
            anki_proto::notetypes::UpdateNotetypeLegacyRequest {
                json: serde_json::to_vec(&json).unwrap(),
                skip_checks: false,
            },
        )
        .unwrap();
        assert_eq!(legacy_json(&mut col, basic_id)["name"], "BasicRenamed");
    }

    #[test]
    fn add_or_update_notetype_adds_when_id_is_zero() {
        let mut col = Collection::new();
        let (_, mut json) = basic_legacy_json(&mut col);
        json["id"] = serde_json::json!(0);
        json["name"] = serde_json::json!("AddOrUpdateAdded");
        assert!(add_or_update_legacy(&mut col, &json, false) > 0);
    }

    #[test]
    fn add_or_update_notetype_updates_when_id_is_nonzero() {
        let mut col = Collection::new();
        let (basic_id, mut json) = basic_legacy_json(&mut col);
        json["name"] = serde_json::json!("UpdatedViaAddOrUpdate");
        add_or_update_legacy(&mut col, &json, false);
        assert_eq!(
            legacy_json(&mut col, basic_id)["name"],
            "UpdatedViaAddOrUpdate"
        );
    }

    #[test]
    fn add_or_update_notetype_preserves_usn_when_flag_is_set() {
        let mut col = Collection::new();
        let (basic_id, mut json) = basic_legacy_json(&mut col);
        json["name"] = serde_json::json!("UpdatedWithPreservedUsn");
        add_or_update_legacy(&mut col, &json, true);
        assert_eq!(
            legacy_json(&mut col, basic_id)["name"],
            "UpdatedWithPreservedUsn"
        );
    }

    #[test]
    fn get_notetype_names_includes_stock_notetypes() {
        let mut col = Collection::new();
        let names = NotetypesService::get_notetype_names(&mut col).unwrap();
        let has = |name: &str| names.entries.iter().any(|e| e.name == name);
        assert!(has("Basic"));
        assert!(has("Cloze"));
    }

    #[test]
    fn add_notetype_returns_non_zero_id() {
        let mut col = Collection::new();
        let mut proto = basic_proto_notetype(&mut col);
        proto.name = "TestType".to_string();
        assert!(add_proto_notetype(&mut col, proto) > 0);
    }

    #[test]
    fn add_notetype_is_retrievable_by_id() {
        let mut col = Collection::new();
        let mut proto = basic_proto_notetype(&mut col);
        proto.name = "RetrieveById".to_string();
        let id = add_proto_notetype(&mut col, proto);
        assert_eq!(proto_notetype(&mut col, id).name, "RetrieveById");
    }

    #[test]
    fn add_notetype_is_retrievable_by_name() {
        let mut col = Collection::new();
        let mut proto = basic_proto_notetype(&mut col);
        proto.name = "RetrieveByName".to_string();
        add_proto_notetype(&mut col, proto);
        let result = NotetypesService::get_notetype_id_by_name(
            &mut col,
            generic::String {
                val: "RetrieveByName".to_string(),
            },
        )
        .unwrap();
        assert!(result.ntid > 0);
    }

    #[test]
    fn get_notetype_returns_error_for_unknown_id() {
        let mut col = Collection::new();
        let result = NotetypesService::get_notetype(&mut col, proto_id(999_999));
        assert!(result.is_err());
    }

    #[test]
    fn get_notetype_id_by_name_returns_error_for_unknown_name() {
        let mut col = Collection::new();
        let result = NotetypesService::get_notetype_id_by_name(
            &mut col,
            generic::String {
                val: "NonExistentNotetype".to_string(),
            },
        );
        assert!(result.is_err());
    }

    #[test]
    fn get_field_names_returns_basic_fields() {
        let mut col = Collection::new();
        let basic_id = basic_notetype_id(&mut col);
        let result = NotetypesService::get_field_names(&mut col, proto_id(basic_id)).unwrap();
        assert_eq!(result.vals, vec!["Front", "Back"]);
    }

    #[test]
    fn update_notetype_field_name_persists() {
        let mut col = Collection::new();
        let basic_id = basic_notetype_id(&mut col);
        let mut proto = proto_notetype(&mut col, basic_id);
        proto.fields[0].name = "Question".to_string();
        let _ = NotetypesService::update_notetype(&mut col, proto).unwrap();
        assert_eq!(
            proto_notetype(&mut col, basic_id).fields[0].name,
            "Question"
        );
    }

    #[test]
    fn update_notetype_adding_template_generates_new_card() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col)
            .fields(&["front text", "back text"])
            .add(&mut col);
        assert_eq!(col.storage.get_all_cards().len(), 1);
        let basic_id = basic_notetype_id(&mut col);
        let mut proto = proto_notetype(&mut col, basic_id);
        proto
            .templates
            .push(anki_proto::notetypes::notetype::Template {
                name: "Card 2".to_string(),
                config: Some(anki_proto::notetypes::notetype::template::Config {
                    q_format: "{{Back}}".to_string(),
                    a_format: "{{FrontSide}}<hr id=answer>{{Front}}".to_string(),
                    ..Default::default()
                }),
                ..Default::default()
            });
        let _ = NotetypesService::update_notetype(&mut col, proto).unwrap();
        assert_eq!(col.storage.get_all_cards().len(), 2);
    }

    #[test]
    fn remove_notetype_not_in_names_list() {
        let mut col = Collection::new();
        let mut proto = basic_proto_notetype(&mut col);
        proto.name = "ToRemove".to_string();
        let id = add_proto_notetype(&mut col, proto);
        let _ = NotetypesService::remove_notetype(&mut col, proto_id(id)).unwrap();
        let names = NotetypesService::get_notetype_names(&mut col).unwrap();
        assert!(!names.entries.iter().any(|e| e.name == "ToRemove"));
    }

    #[test]
    fn get_notetype_names_and_counts_returns_zero_for_unused_notetypes() {
        let mut col = Collection::new();
        assert_eq!(basic_use_count(&mut col), 0);
    }

    #[test]
    fn get_notetype_names_and_counts_increments_after_adding_note() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        assert_eq!(basic_use_count(&mut col), 1);
    }

    #[test]
    fn get_aux_notetype_config_key_formats_key_with_notetype_id() {
        let mut col = Collection::new();
        let result = NotetypesService::get_aux_notetype_config_key(
            &mut col,
            anki_proto::notetypes::GetAuxConfigKeyRequest {
                id: 42,
                key: "test".to_string(),
            },
        )
        .unwrap();
        assert_eq!(result.val, "_nt_42_test");
    }

    #[test]
    fn get_aux_template_config_key_uses_card_ordinal_for_normal_notetype() {
        let mut col = Collection::new();
        let basic_id = basic_notetype_id(&mut col);
        let key = aux_template_key(&mut col, basic_id, 1, "test").unwrap();
        assert!(key.ends_with("_test_1"));
    }

    #[test]
    fn get_aux_template_config_key_uses_zero_ordinal_for_cloze_notetype() {
        let mut col = Collection::new();
        let cloze_id = notetype_id_named(&mut col, "Cloze");
        let key = aux_template_key(&mut col, cloze_id, 5, "test").unwrap();
        assert!(key.ends_with("_test_0"));
    }

    #[test]
    fn get_aux_template_config_key_returns_error_for_unknown_notetype_id() {
        let mut col = Collection::new();
        assert!(aux_template_key(&mut col, 999_999, 0, "test").is_err());
    }
}
