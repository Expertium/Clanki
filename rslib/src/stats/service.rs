// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
use crate::backend::Backend;
use crate::collection::Collection;
use crate::error;
use crate::revlog::RevlogReviewKind;

impl crate::services::StatsService for Collection {
    fn card_stats(
        &mut self,
        input: anki_proto::cards::CardId,
    ) -> error::Result<anki_proto::stats::CardStatsResponse> {
        self.card_stats(input.cid.into())
    }

    fn get_review_logs(
        &mut self,
        input: anki_proto::cards::CardId,
    ) -> error::Result<anki_proto::stats::ReviewLogs> {
        self.get_review_logs(input.cid.into())
    }

    fn graphs(
        &mut self,
        input: anki_proto::stats::GraphsRequest,
    ) -> error::Result<anki_proto::stats::GraphsResponse> {
        self.graph_data_for_graphs(&input.search, input.days, &input.graphs)
    }

    fn get_graph_preferences(&mut self) -> error::Result<anki_proto::stats::GraphPreferences> {
        Ok(Collection::get_graph_preferences(self))
    }

    fn set_graph_preferences(
        &mut self,
        input: anki_proto::stats::GraphPreferences,
    ) -> error::Result<()> {
        self.set_graph_preferences(input)
    }
}

impl crate::services::BackendStatsService for Backend {
    fn fsrs_curve_recall(
        &self,
        input: anki_proto::stats::FsrsCurveRecallRequest,
    ) -> error::Result<anki_proto::stats::FsrsCurveRecallResponse> {
        super::card::fsrs_curve_recall(input)
    }

    /// Reads the collection under its lock, then computes with the
    /// collection free (spec ui.stats-total-knowledge).
    fn total_knowledge(
        &self,
        input: anki_proto::stats::TotalKnowledgeRequest,
    ) -> error::Result<anki_proto::stats::TotalKnowledgeResponse> {
        let start = std::time::Instant::now();
        let data = self.with_col(|col| col.total_knowledge_input(&input.search))?;
        let read_ms = start.elapsed().as_secs_f64() * 1000.0;
        let response = data.compute()?;
        tracing::debug!(
            days = response.reviewed_cards.len(),
            read_ms,
            elapsed_ms = start.elapsed().as_secs_f64() * 1000.0,
            "computed Total Knowledge"
        );
        Ok(response)
    }

    /// Total Knowledge's RWKV replay: the review log read in parts, the rest
    /// built with the collection free (spec ui.stats-total-knowledge).
    fn total_knowledge_rwkv_replay(
        &self,
        input: anki_proto::stats::TotalKnowledgeRwkvReplayRequest,
    ) -> error::Result<anki_proto::stats::TotalKnowledgeRwkvReplayResponse> {
        super::total_knowledge_rwkv::total_knowledge_rwkv_replay(
            input,
            crate::scheduler::rwkv::RWKV_FINGERPRINT_PART_ROWS,
            &mut |step| self.with_col(|col| step(col)),
        )
    }

    /// Reads both models' cached per-review predictions (spec
    /// ui.stats-model-metrics).
    fn review_predictions(
        &self,
        input: anki_proto::stats::ReviewPredictionsRequest,
    ) -> error::Result<anki_proto::stats::ReviewPredictionsResponse> {
        let start = std::time::Instant::now();
        let response = self.with_col(|col| col.review_predictions(&input.search, input.days))?;
        tracing::debug!(
            reviews = response.scored,
            roles = ?response
                .series
                .iter()
                .map(|series| series.sample_role.as_str())
                .collect::<Vec<_>>(),
            elapsed_ms = start.elapsed().as_secs_f64() * 1000.0,
            "read the model-quality graphs' predictions"
        );
        Ok(response)
    }
}

impl From<RevlogReviewKind> for i32 {
    fn from(kind: RevlogReviewKind) -> Self {
        use anki_proto::stats::revlog_entry::ReviewKind;
        (match kind {
            RevlogReviewKind::Learning => ReviewKind::Learning,
            RevlogReviewKind::Review => ReviewKind::Review,
            RevlogReviewKind::Relearning => ReviewKind::Relearning,
            RevlogReviewKind::Filtered => ReviewKind::Filtered,
            RevlogReviewKind::Manual => ReviewKind::Manual,
            RevlogReviewKind::Rescheduled => ReviewKind::Rescheduled,
        }) as i32
    }
}

#[allow(unused_must_use)]
#[cfg(test)]
mod tests {
    use anki_proto::stats::GraphPreferences;
    use anki_proto::stats::GraphsRequest;

    use super::*;
    use crate::services::StatsService;
    use crate::tests::NoteAdder;

    #[test]
    fn service_stats_wrappers() -> error::Result<()> {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).fields(&["a", "b"]).add(&mut col);
        let card = col.get_first_card();

        let card_id = anki_proto::cards::CardId { cid: card.id.0 };
        StatsService::card_stats(&mut col, card_id)?;
        StatsService::get_review_logs(&mut col, card_id)?;
        StatsService::graphs(
            &mut col,
            GraphsRequest {
                search: "".into(),
                days: 30,
                graphs: vec![],
                rwkv_retrievability_later: false,
            },
        )?;
        let preferences = StatsService::get_graph_preferences(&mut col)?;
        StatsService::set_graph_preferences(&mut col, preferences)?;
        StatsService::set_graph_preferences(&mut col, GraphPreferences::default())?;

        for kind in [
            RevlogReviewKind::Learning,
            RevlogReviewKind::Review,
            RevlogReviewKind::Relearning,
            RevlogReviewKind::Filtered,
            RevlogReviewKind::Manual,
            RevlogReviewKind::Rescheduled,
        ] {
            let _: i32 = kind.into();
        }
        Ok(())
    }

    #[test]
    fn backend_stats_wrappers_cover() -> error::Result<()> {
        use anki_proto::stats as proto_stats;

        use crate::backend::Backend;
        use crate::services::BackendCollectionService;
        use crate::services::BackendStatsService;

        let dir = tempfile::tempdir()?;
        let col_path = dir.path().join("stats.anki2");
        let media_folder = dir.path().join("media");
        let media_db = media_folder.join("media.db2");
        let backend = Backend::new(anki_i18n::I18n::template_only(), false);
        BackendCollectionService::open_collection(
            &backend,
            anki_proto::collection::OpenCollectionRequest {
                collection_path: col_path.to_string_lossy().into_owned(),
                media_folder_path: media_folder.to_string_lossy().into_owned(),
                media_db_path: media_db.to_string_lossy().into_owned(),
            },
        )?;

        BackendStatsService::fsrs_curve_recall(
            &backend,
            proto_stats::FsrsCurveRecallRequest {
                params: fsrs::DEFAULT_PARAMETERS.to_vec(),
                curves: vec![proto_stats::fsrs_curve_recall_request::Curve {
                    memory_state: Some(anki_proto::cards::FsrsMemoryState {
                        stability: 5.0,
                        difficulty: 5.0,
                        ..Default::default()
                    }),
                    elapsed_days: vec![1.0, 5.5],
                }],
            },
        )?;
        BackendStatsService::total_knowledge(
            &backend,
            proto_stats::TotalKnowledgeRequest {
                search: "deck:*".into(),
            },
        )?;
        BackendStatsService::review_predictions(
            &backend,
            proto_stats::ReviewPredictionsRequest {
                search: "deck:*".into(),
                days: 30,
            },
        )?;
        BackendCollectionService::close_collection(
            &backend,
            anki_proto::collection::CloseCollectionRequest {
                downgrade_to_schema11: false,
            },
        )?;
        Ok(())
    }
}
