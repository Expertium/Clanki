// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use std::collections::HashMap;

use anki_proto::generic;
use rayon::iter::IntoParallelIterator;
use rayon::iter::ParallelIterator;

use crate::collection::Collection;
use crate::deckconfig::DeckConfSchema11;
use crate::deckconfig::DeckConfig;
use crate::deckconfig::DeckConfigId;
use crate::deckconfig::UpdateDeckConfigsRequest;
use crate::error::Result;
use crate::scheduler::fsrs::params::ignore_revlogs_before_date_to_ms;
use crate::scheduler::fsrs::simulator::is_included_card;
use crate::scheduler::fsrs::simulator::normalized_fsrs_parameters;
use crate::scheduler::fsrs::simulator::SingleTraceStability;
use crate::scheduler::states::fuzz::StoredReviewFuzzConfig;

impl crate::services::DeckConfigService for Collection {
    fn add_or_update_deck_config_legacy(
        &mut self,
        input: generic::Json,
    ) -> Result<anki_proto::deck_config::DeckConfigId> {
        let conf: DeckConfSchema11 = serde_json::from_slice(&input.json)?;
        let mut conf: DeckConfig = conf.into();

        self.transact_no_undo(|col| {
            col.add_or_update_deck_config_legacy(&mut conf)?;
            Ok(anki_proto::deck_config::DeckConfigId { dcid: conf.id.0 })
        })
    }

    fn all_deck_config_legacy(&mut self) -> Result<generic::Json> {
        let conf: Vec<DeckConfSchema11> = self
            .storage
            .all_deck_config()?
            .into_iter()
            .map(Into::into)
            .collect();
        Ok(serde_json::to_vec(&conf)?.into())
    }

    fn get_deck_config(
        &mut self,
        input: anki_proto::deck_config::DeckConfigId,
    ) -> Result<anki_proto::deck_config::DeckConfig> {
        Ok(Collection::get_deck_config(self, input.into(), true)?
            .unwrap()
            .into())
    }

    fn get_deck_config_legacy(
        &mut self,
        input: anki_proto::deck_config::DeckConfigId,
    ) -> Result<generic::Json> {
        let conf = Collection::get_deck_config(self, input.into(), true)?.unwrap();
        Ok(serde_json::to_vec(&DeckConfSchema11::from(conf))?.into())
    }

    fn new_deck_config_legacy(&mut self) -> Result<generic::Json> {
        Ok(serde_json::to_vec(&DeckConfSchema11::default())?.into())
    }

    fn remove_deck_config(&mut self, input: anki_proto::deck_config::DeckConfigId) -> Result<()> {
        self.transact_no_undo(|col| col.remove_deck_config_inner(input.into()))
    }

    fn get_deck_configs_for_update(
        &mut self,
        input: anki_proto::decks::DeckId,
    ) -> Result<anki_proto::deck_config::DeckConfigsForUpdate> {
        self.get_deck_configs_for_update(input.did.into())
    }

    fn update_deck_configs(
        &mut self,
        input: anki_proto::deck_config::UpdateDeckConfigsRequest,
    ) -> Result<anki_proto::collection::OpChanges> {
        let algorithm = input
            .scheduling_algorithm
            .is_some()
            .then(|| input.scheduling_algorithm().into());
        let reschedule_all_cards = input.reschedule_all_cards;
        self.update_deck_configs_and_algorithm(input.into(), algorithm, reschedule_all_cards)
            .map(Into::into)
    }

    fn get_ignored_before_count(
        &mut self,
        input: anki_proto::deck_config::GetIgnoredBeforeCountRequest,
    ) -> Result<anki_proto::deck_config::GetIgnoredBeforeCountResponse> {
        let timestamp = ignore_revlogs_before_date_to_ms(&input.ignore_revlogs_before_date)?;
        let guard = self.search_cards_into_table(
            &format!("{} -is:new", input.search),
            crate::search::SortMode::NoOrder,
        )?;

        Ok(anki_proto::deck_config::GetIgnoredBeforeCountResponse {
            included: guard
                .col
                .storage
                .get_card_count_with_ignore_before(timestamp)?,
            total: guard.cards.try_into().unwrap_or(0),
        })
    }

    fn get_retention_workload(
        &mut self,
        input: anki_proto::deck_config::GetRetentionWorkloadRequest,
    ) -> Result<anki_proto::deck_config::GetRetentionWorkloadResponse> {
        let days_elapsed = self.timing_today().unwrap().days_elapsed as i32;
        let guard =
            self.search_cards_into_table(&input.search, crate::search::SortMode::NoOrder)?;

        let revlogs = guard
            .col
            .storage
            .get_revlog_entries_for_searched_cards_in_card_order()?;

        let mut config = guard.col.get_optimal_retention_parameters(revlogs)?;
        let fsrs_card_params = std::sync::Arc::new(normalized_fsrs_parameters(&input.w)?);
        let params = fsrs_card_params.clone();
        let mut single_trace = SingleTraceStability::default();
        let cards = guard
            .col
            .storage
            .all_searched_cards()?
            .into_iter()
            .filter(is_included_card)
            .filter_map(|c| {
                let desired_retention = c.desired_retention.unwrap_or(0.9);
                crate::card::Card::convert(
                    c.clone(),
                    days_elapsed,
                    c.memory_state?,
                    desired_retention,
                    fsrs_card_params.clone(),
                    &mut single_trace,
                )
            })
            .collect::<Vec<fsrs::Card>>();

        config.deck_size = guard.cards;

        let costs = (10u32..=99u32)
            .into_par_iter()
            .map(|dr| {
                Ok((
                    dr,
                    fsrs::expected_workload_with_existing_cards(
                        &params,
                        dr as f32 / 100.,
                        &config,
                        &cards,
                    )?,
                ))
            })
            .collect::<Result<HashMap<_, _>>>()?;

        Ok(anki_proto::deck_config::GetRetentionWorkloadResponse { costs })
    }
}

impl From<DeckConfig> for anki_proto::deck_config::DeckConfig {
    fn from(c: DeckConfig) -> Self {
        anki_proto::deck_config::DeckConfig {
            id: c.id.0,
            name: c.name,
            mtime_secs: c.mtime_secs.0,
            usn: c.usn.0,
            config: Some(c.inner),
        }
    }
}

impl From<anki_proto::deck_config::UpdateDeckConfigsRequest> for UpdateDeckConfigsRequest {
    fn from(c: anki_proto::deck_config::UpdateDeckConfigsRequest) -> Self {
        let mode = c.mode();
        UpdateDeckConfigsRequest {
            target_deck_id: c.target_deck_id.into(),
            configs: c.configs.into_iter().map(Into::into).collect(),
            removed_config_ids: c.removed_config_ids.into_iter().map(Into::into).collect(),
            mode,
            limits: c.limits.unwrap_or_default(),
            new_cards_ignore_review_limit: c.new_cards_ignore_review_limit,
            load_balancer_enabled: c.load_balancer_enabled,
            fsrs_short_term_with_steps_enabled: c.fsrs_short_term_with_steps_enabled,
            fsrs: c.fsrs,
            review_fuzz_config: {
                let defaults = StoredReviewFuzzConfig::default();
                StoredReviewFuzzConfig {
                    enabled: c.review_fuzz_enabled.unwrap_or(defaults.enabled),
                    base: c.review_fuzz_base.unwrap_or(defaults.base),
                    factor_short: c.review_fuzz_factor_short.unwrap_or(defaults.factor_short),
                    factor_mid: c.review_fuzz_factor_mid.unwrap_or(defaults.factor_mid),
                    factor_long: c.review_fuzz_factor_long.unwrap_or(defaults.factor_long),
                }
            },
        }
    }
}

impl From<anki_proto::deck_config::DeckConfig> for DeckConfig {
    fn from(c: anki_proto::deck_config::DeckConfig) -> Self {
        DeckConfig {
            id: c.id.into(),
            name: c.name,
            mtime_secs: c.mtime_secs.into(),
            usn: c.usn.into(),
            inner: c.config.unwrap_or_default(),
        }
    }
}

impl From<anki_proto::deck_config::DeckConfigId> for DeckConfigId {
    fn from(dcid: anki_proto::deck_config::DeckConfigId) -> Self {
        DeckConfigId(dcid.dcid)
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn update_deck_configs_request_defaults_missing_review_fuzz() {
        let request = anki_proto::deck_config::UpdateDeckConfigsRequest::default();

        let converted = UpdateDeckConfigsRequest::from(request);

        assert_eq!(
            converted.review_fuzz_config,
            StoredReviewFuzzConfig::default()
        );
    }

    #[test]
    fn update_deck_configs_request_preserves_review_fuzz() {
        let expected = StoredReviewFuzzConfig {
            enabled: false,
            base: 2.0,
            factor_short: 0.3,
            factor_mid: 0.2,
            factor_long: 0.1,
        };
        let request = anki_proto::deck_config::UpdateDeckConfigsRequest {
            review_fuzz_enabled: Some(expected.enabled),
            review_fuzz_base: Some(expected.base),
            review_fuzz_factor_short: Some(expected.factor_short),
            review_fuzz_factor_mid: Some(expected.factor_mid),
            review_fuzz_factor_long: Some(expected.factor_long),
            ..Default::default()
        };

        let converted = UpdateDeckConfigsRequest::from(request);

        assert_eq!(converted.review_fuzz_config, expected);
    }

    #[test]
    fn retention_workload_wrapper_returns_costs() -> Result<()> {
        use crate::revlog::RevlogEntry;
        use crate::revlog::RevlogId;
        use crate::revlog::RevlogReviewKind;
        use crate::services::DeckConfigService;
        use crate::timestamp::TimestampMillis;

        let mut col = Collection::new();
        let note = crate::tests::NoteAdder::basic(&mut col).add(&mut col);
        let cid = col.storage.card_ids_of_notes(&[note.id])?[0];
        let now = TimestampMillis::now().0;
        for (index, days) in [30i64, 15, 3].into_iter().enumerate() {
            col.storage.add_revlog_entry(
                &RevlogEntry {
                    id: RevlogId(now - days * 86_400_000 - index as i64),
                    cid,
                    button_chosen: 3,
                    ease_factor: 2500,
                    interval: if index == 0 {
                        0
                    } else {
                        5 * (index as i32 + 1)
                    },
                    last_interval: if index == 0 { 0 } else { 5 * index as i32 },
                    taken_millis: 5000,
                    review_kind: if index == 0 {
                        RevlogReviewKind::Learning
                    } else {
                        RevlogReviewKind::Review
                    },
                    ..Default::default()
                },
                false,
            )?;
        }
        let response = DeckConfigService::get_retention_workload(
            &mut col,
            anki_proto::deck_config::GetRetentionWorkloadRequest {
                w: fsrs::DEFAULT_PARAMETERS.to_vec(),
                search: "deck:*".into(),
            },
        )?;
        assert!(!response.costs.is_empty());
        Ok(())
    }

    #[test]
    fn deckconfig_service_wrappers_and_conversions() -> Result<()> {
        use crate::services::DeckConfigService;

        let mut col = Collection::new();
        let new_json = DeckConfigService::new_deck_config_legacy(&mut col)?;
        let all_json = DeckConfigService::all_deck_config_legacy(&mut col)?;
        assert!(!all_json.json.is_empty());
        let config = DeckConfigService::get_deck_config(
            &mut col,
            anki_proto::deck_config::DeckConfigId { dcid: 1 },
        )?;
        assert_eq!(config.id, 1);
        let legacy = DeckConfigService::get_deck_config_legacy(
            &mut col,
            anki_proto::deck_config::DeckConfigId { dcid: 1 },
        )?;
        assert!(!legacy.json.is_empty());
        let for_update = DeckConfigService::get_deck_configs_for_update(
            &mut col,
            anki_proto::decks::DeckId { did: 1 },
        )?;
        assert!(!for_update.all_config.is_empty());
        let mut schema: serde_json::Value = serde_json::from_slice(&new_json.json)?;
        schema["id"] = serde_json::Value::from(1234);
        let added = DeckConfigService::add_or_update_deck_config_legacy(
            &mut col,
            generic::Json {
                json: serde_json::to_vec(&schema)?,
            },
        )?;
        assert_eq!(added.dcid, 1234);
        DeckConfigService::remove_deck_config(
            &mut col,
            anki_proto::deck_config::DeckConfigId { dcid: 1234 },
        )?;
        let ignored = DeckConfigService::get_ignored_before_count(
            &mut col,
            anki_proto::deck_config::GetIgnoredBeforeCountRequest {
                search: String::new(),
                ignore_revlogs_before_date: "2020-01-01".into(),
            },
        )?;
        assert_eq!(ignored.total, 0);

        let internal: DeckConfig = anki_proto::deck_config::DeckConfig::default().into();
        let _: anki_proto::deck_config::DeckConfig = internal.into();
        let id: DeckConfigId = anki_proto::deck_config::DeckConfigId { dcid: 7 }.into();
        assert_eq!(id.0, 7);
        Ok(())
    }
}
