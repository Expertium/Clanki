// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

mod browser_table;
mod search_node;

use std::collections::HashMap;
use std::str::FromStr;
use std::sync::Arc;

use anki_proto::generic;
use anki_proto::search::search_node::group::Joiner;
use anki_proto::search::search_node::Filter;
use anki_proto::search::search_node::Group as ProtoGroup;
use anki_proto::search::sort_order::Value as SortOrderProto;
use anki_proto::search::SearchNode as ProtoSearchNode;

use crate::browser_table::Column;
use crate::notes::service::to_note_ids;
use crate::prelude::*;
use crate::search::replace_search_node;
use crate::search::service::browser_table::string_list_to_browser_columns;
use crate::search::JoinSearches;
use crate::search::Node;
use crate::search::SortMode;
use crate::text::strip_html_preserving_media_filenames;

impl crate::services::SearchService for Collection {
    fn build_search_string(
        &mut self,
        input: anki_proto::search::SearchNode,
    ) -> Result<generic::String> {
        let node: Node = input.try_into()?;
        Ok(SearchBuilder::from_root(node).write().into())
    }

    fn search_cards(
        &mut self,
        input: anki_proto::search::SearchRequest,
    ) -> Result<anki_proto::search::SearchResponse> {
        let order = input.order.unwrap_or_default().value.into();
        let cids = self.search_cards(&input.search, order)?;
        Ok(anki_proto::search::SearchResponse {
            ids: cids.into_iter().map(|v| v.0).collect(),
        })
    }

    fn search_notes(
        &mut self,
        input: anki_proto::search::SearchRequest,
    ) -> Result<anki_proto::search::SearchResponse> {
        let order = input.order.unwrap_or_default().value.into();
        let nids = self.search_notes(&input.search, order)?;
        Ok(anki_proto::search::SearchResponse {
            ids: nids.into_iter().map(|v| v.0).collect(),
        })
    }

    fn find_duplicates(
        &mut self,
        input: anki_proto::search::FindDuplicatesRequest,
    ) -> Result<anki_proto::search::FindDuplicatesResponse> {
        let field_name = input.field_name;
        let node = Node::try_from(ProtoSearchNode {
            filter: Some(Filter::Group(ProtoGroup {
                nodes: vec![
                    ProtoSearchNode {
                        filter: Some(Filter::ParsableText(input.search)),
                    },
                    ProtoSearchNode {
                        filter: Some(Filter::FieldName(field_name.clone())),
                    },
                ],
                joiner: Joiner::And as i32,
            })),
        })?;
        let search = SearchBuilder::from_root(node).write();
        let nids = self.search_notes(&search, SortMode::NoOrder)?;
        if nids.is_empty() {
            return Ok(Default::default());
        }

        let mut ids_buf = String::new();
        crate::storage::ids_to_string(&mut ids_buf, nids.iter().map(|nid| nid.0));
        let rows: Vec<(i64, i64, String)> = {
            let sql = format!("select id, mid, flds from notes where id in {ids_buf} order by id");
            let mut stmt = self.storage.db.prepare(&sql)?;
            let rows = stmt
                .query_map([], |row| {
                    Ok((
                        row.get::<_, i64>(0)?,
                        row.get::<_, i64>(1)?,
                        row.get::<_, String>(2)?,
                    ))
                })?
                .collect::<rusqlite::Result<_>>()?;
            rows
        };

        let field_name_lower = field_name.to_lowercase();
        let mut field_ordinals: HashMap<i64, Option<usize>> = HashMap::new();
        let mut grouped: HashMap<String, Vec<i64>> = HashMap::new();
        let mut duplicate_order: Vec<String> = Vec::new();

        for (nid, mid, flds) in rows {
            let ordinal = match field_ordinals.get(&mid) {
                Some(ordinal) => *ordinal,
                None => {
                    let Some(notetype) = self.get_notetype(NotetypeId(mid))? else {
                        return Ok(anki_proto::search::FindDuplicatesResponse {
                            missing_notetype_id: mid,
                            ..Default::default()
                        });
                    };
                    let ordinal = notetype
                        .fields
                        .iter()
                        .position(|field| field.name.to_lowercase() == field_name_lower);
                    field_ordinals.insert(mid, ordinal);
                    ordinal
                }
            };
            let Some(ordinal) = ordinal else {
                return Ok(anki_proto::search::FindDuplicatesResponse {
                    missing_field_notetype_id: mid,
                    ..Default::default()
                });
            };
            let Some(raw_value) = flds.split('\x1f').nth(ordinal) else {
                return Ok(anki_proto::search::FindDuplicatesResponse {
                    missing_field_notetype_id: mid,
                    ..Default::default()
                });
            };
            let value = strip_html_preserving_media_filenames(raw_value).into_owned();
            if value.is_empty() {
                continue;
            }
            let note_ids = grouped.entry(value.clone()).or_default();
            note_ids.push(nid);
            if note_ids.len() == 2 {
                duplicate_order.push(value);
            }
        }

        let duplicates = duplicate_order
            .into_iter()
            .map(|value| {
                let note_ids = grouped.remove(&value).unwrap_or_default();
                anki_proto::search::find_duplicates_response::Duplicate { value, note_ids }
            })
            .collect();
        Ok(anki_proto::search::FindDuplicatesResponse {
            duplicates,
            ..Default::default()
        })
    }

    fn join_search_nodes(
        &mut self,
        input: anki_proto::search::JoinSearchNodesRequest,
    ) -> Result<generic::String> {
        let existing_node: Node = input.existing_node.unwrap_or_default().try_into()?;
        let additional_node: Node = input.additional_node.unwrap_or_default().try_into()?;
        let builder = match Joiner::try_from(input.joiner).unwrap_or_default() {
            Joiner::And => existing_node.and_flat(additional_node),
            Joiner::Or => existing_node.or_flat(additional_node),
        };
        Ok(builder.write().into())
    }

    fn replace_search_node(
        &mut self,
        input: anki_proto::search::ReplaceSearchNodeRequest,
    ) -> Result<generic::String> {
        let existing: Node = input.existing_node.unwrap_or_default().try_into()?;
        let existing = match existing {
            Node::Group(nodes) => nodes,
            node => vec![node],
        };
        let replacement: Node = input.replacement_node.unwrap_or_default().try_into()?;
        Ok(replace_search_node(existing, replacement).into())
    }

    fn find_and_replace(
        &mut self,
        input: anki_proto::search::FindAndReplaceRequest,
    ) -> Result<anki_proto::collection::OpChangesWithCount> {
        let mut search = if input.regex {
            input.search
        } else {
            regex::escape(&input.search)
        };
        if !input.match_case {
            search.insert_str(0, "(?i)");
        }
        let nids = to_note_ids(input.nids);
        let nids = if nids.is_empty() {
            self.search_notes_unordered("")?
        } else {
            nids
        };
        let field_name = (!input.field_name.is_empty()).then_some(input.field_name);
        let repl = if input.regex {
            input.replacement
        } else {
            // In a non-regex replacement, `$` is a literal character; escape it
            // so the regex engine doesn't treat e.g. `$1`/`$name` as a capture
            // group reference (which would drop or corrupt the text).
            input.replacement.replace('$', "$$")
        };
        self.find_and_replace(nids, &search, &repl, field_name)
            .map(Into::into)
    }

    fn all_browser_columns(&mut self) -> Result<anki_proto::search::BrowserColumns> {
        Ok(Collection::all_browser_columns(self))
    }

    fn set_active_browser_columns(&mut self, input: generic::StringList) -> Result<()> {
        self.state.active_browser_columns = Some(Arc::new(string_list_to_browser_columns(input)));
        Ok(())
    }

    fn browser_row_for_id(
        &mut self,
        input: generic::Int64,
    ) -> Result<anki_proto::search::BrowserRow> {
        self.browser_row_for_id(input.val)
    }
}

impl From<Option<SortOrderProto>> for SortMode {
    fn from(order: Option<SortOrderProto>) -> Self {
        use anki_proto::search::sort_order::Value as V;
        match order {
            Some(V::Custom(s)) => SortMode::Custom(s),
            Some(V::Builtin(b)) => SortMode::Builtin {
                column: Column::from_str(&b.column).unwrap_or_default(),
                reverse: b.reverse,
            },
            None | Some(V::None(_)) => SortMode::NoOrder,
        }
    }
}

#[cfg(test)]
mod tests {
    use anki_proto::generic::StringList;
    use anki_proto::search::search_node::group::Joiner;
    use anki_proto::search::search_node::Filter;
    use anki_proto::search::search_node::Group as ProtoGroup;
    use anki_proto::search::sort_order::Builtin;
    use anki_proto::search::FindAndReplaceRequest;
    use anki_proto::search::JoinSearchNodesRequest;
    use anki_proto::search::ReplaceSearchNodeRequest;
    use anki_proto::search::SearchNode as ProtoSearchNode;
    use anki_proto::search::SearchRequest;

    use crate::browser_table::Column;
    use crate::collection::Collection;
    use crate::error::AnkiError;
    use crate::prelude::DeckId;
    use crate::search::service::SortOrderProto;
    use crate::search::SortMode;
    use crate::services::SearchService;
    use crate::tests::DeckAdder;
    use crate::tests::NoteAdder;

    fn proto_tag(name: &str) -> ProtoSearchNode {
        ProtoSearchNode {
            filter: Some(Filter::Tag(name.to_string())),
        }
    }

    fn proto_group(joiner: Joiner, nodes: Vec<ProtoSearchNode>) -> ProtoSearchNode {
        ProtoSearchNode {
            filter: Some(Filter::Group(ProtoGroup {
                joiner: joiner as i32,
                nodes,
            })),
        }
    }

    fn search_request(search: &str) -> SearchRequest {
        SearchRequest {
            search: search.to_string(),
            order: None,
        }
    }

    fn search_card_ids(col: &mut Collection, search: &str) -> Vec<i64> {
        SearchService::search_cards(col, search_request(search))
            .unwrap()
            .ids
    }

    fn find_and_replace(
        col: &mut Collection,
        nids: Vec<i64>,
        search: &str,
        replacement: &str,
    ) -> u32 {
        SearchService::find_and_replace(
            col,
            FindAndReplaceRequest {
                nids,
                search: search.to_string(),
                replacement: replacement.to_string(),
                regex: false,
                match_case: false,
                field_name: String::new(),
            },
        )
        .unwrap()
        .count
    }

    fn string_list(vals: &[&str]) -> StringList {
        StringList {
            vals: vals.iter().map(|v| v.to_string()).collect(),
        }
    }

    #[test]
    fn build_search_string_converts_tag_node_to_anki_syntax() {
        let mut col = Collection::new();
        let result = col.build_search_string(proto_tag("mytag")).unwrap();
        assert_eq!(result.val, "tag:mytag");
    }

    #[test]
    fn build_search_string_returns_invalid_input_for_empty_group() {
        let mut col = Collection::new();
        let err = col
            .build_search_string(proto_group(Joiner::And, vec![]))
            .unwrap_err();
        match err {
            AnkiError::InvalidInput { source } => assert_eq!(source.message(), "empty group"),
            other => panic!("expected InvalidInput, got {other:?}"),
        }
    }

    #[test]
    fn search_cards_and_notes_return_ids() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        assert!(!search_card_ids(&mut col, "").is_empty());
        let notes = SearchService::search_notes(&mut col, search_request("")).unwrap();
        assert!(!notes.ids.is_empty());
    }

    #[test]
    fn find_and_replace_returns_changed_count_and_keeps_literal_dollar() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col)
            .fields(&["hello world", "back"])
            .add(&mut col);
        assert_eq!(find_and_replace(&mut col, vec![], "hello", "hi"), 1);

        let mut col = Collection::new();
        let note = NoteAdder::basic(&mut col)
            .fields(&["price", "back"])
            .add(&mut col);
        // `$5` must be inserted literally, not expanded as capture group 5.
        assert_eq!(
            find_and_replace(&mut col, vec![note.id.0], "price", "$5"),
            1
        );
        let note = col.storage.get_note(note.id).unwrap().unwrap();
        assert_eq!(note.fields()[0].as_str(), "$5");
    }

    #[test]
    fn all_browser_columns_returns_non_empty_list() {
        let mut col = Collection::new();
        let result = SearchService::all_browser_columns(&mut col).unwrap();
        assert!(!result.columns.is_empty());
    }

    #[test]
    fn set_active_browser_columns_persists_in_state() {
        let mut col = Collection::new();
        SearchService::set_active_browser_columns(&mut col, string_list(&["noteFld", "deck"]))
            .unwrap();
        assert!(col.state.active_browser_columns.is_some());
    }

    #[test]
    fn browser_row_for_id_returns_requested_columns_for_existing_card() {
        let mut col = Collection::new();
        let deck = DeckAdder::new("TargetDeck").add(&mut col);
        let note = NoteAdder::basic(&mut col)
            .fields(&["front value", "back value"])
            .deck(deck.id)
            .add(&mut col);
        SearchService::set_active_browser_columns(
            &mut col,
            string_list(&["noteFld", "deck", "note"]),
        )
        .unwrap();
        let card_id = col.storage.card_ids_of_notes(&[note.id]).unwrap()[0];
        let result = SearchService::browser_row_for_id(
            &mut col,
            anki_proto::generic::Int64 { val: card_id.0 },
        )
        .unwrap();
        let cell_texts: Vec<_> = result.cells.iter().map(|cell| cell.text.as_str()).collect();
        assert_eq!(cell_texts, ["front value", "TargetDeck", "Basic"]);
    }

    #[test]
    fn empty_search_returns_all_cards_in_collection() {
        let mut col = Collection::new();
        NoteAdder::basic(&mut col).add(&mut col);
        NoteAdder::basic(&mut col).fields(&["b", ""]).add(&mut col);
        NoteAdder::cloze(&mut col)
            .fields(&["{{c1::x}}", ""])
            .add(&mut col);
        let total_cards = col.storage.get_all_cards().len();
        assert_eq!(search_card_ids(&mut col, "").len(), total_cards);
    }

    #[test]
    fn search_cards_by_notetype_returns_only_cards_of_that_type() {
        let mut col = Collection::new();
        let basic_note = NoteAdder::basic(&mut col).add(&mut col);
        NoteAdder::cloze(&mut col)
            .fields(&["{{c1::hello}}", ""])
            .add(&mut col);
        let expected = col.storage.card_ids_of_notes(&[basic_note.id]).unwrap();
        assert_eq!(search_card_ids(&mut col, "note:Basic"), vec![expected[0].0]);
    }

    #[test]
    fn search_cards_by_deck_returns_only_cards_in_that_deck() {
        let mut col = Collection::new();
        let deck = DeckAdder::new("TargetDeck").add(&mut col);
        let in_deck = NoteAdder::basic(&mut col).deck(deck.id).add(&mut col);
        NoteAdder::basic(&mut col)
            .fields(&["other", ""])
            .add(&mut col);
        let expected = col.storage.card_ids_of_notes(&[in_deck.id]).unwrap();
        assert_eq!(
            search_card_ids(&mut col, "deck:TargetDeck"),
            vec![expected[0].0]
        );
    }

    #[test]
    fn search_cards_by_tag_returns_only_matching_cards() {
        let mut col = Collection::new();
        let mut tagged = NoteAdder::basic(&mut col).note();
        tagged.tags = vec!["target".to_string()];
        col.add_note(&mut tagged, DeckId(1)).unwrap();
        NoteAdder::basic(&mut col)
            .fields(&["other", ""])
            .add(&mut col);
        let expected = col.storage.card_ids_of_notes(&[tagged.id]).unwrap();
        assert_eq!(search_card_ids(&mut col, "tag:target"), vec![expected[0].0]);
    }

    #[test]
    fn sort_order_conversion() {
        assert_eq!(SortMode::from(None), SortMode::NoOrder);
        assert_eq!(
            SortMode::from(Some(SortOrderProto::None(anki_proto::generic::Empty {}))),
            SortMode::NoOrder
        );
        assert_eq!(
            SortMode::from(Some(SortOrderProto::Custom("due desc".into()))),
            SortMode::Custom("due desc".into())
        );
        assert_eq!(
            SortMode::from(Some(SortOrderProto::Builtin(Builtin {
                column: "noteFld".into(),
                reverse: true,
            }))),
            SortMode::Builtin {
                column: Column::SortField,
                reverse: true,
            }
        );
    }

    #[test]
    fn replace_search_node_replaces_single_node() {
        let mut col = Collection::new();
        let input = ReplaceSearchNodeRequest {
            existing_node: Some(proto_tag("old")),
            replacement_node: Some(proto_tag("new")),
        };
        assert_eq!(col.replace_search_node(input).unwrap().val, "tag:new");
    }

    #[test]
    fn replace_search_node_replaces_inside_group() {
        let mut col = Collection::new();
        let existing = proto_group(
            Joiner::And,
            vec![
                proto_tag("a"),
                ProtoSearchNode {
                    filter: Some(Filter::Deck("myDeck".into())),
                },
            ],
        );
        let input = ReplaceSearchNodeRequest {
            existing_node: Some(existing),
            replacement_node: Some(proto_tag("replaced")),
        };
        let result = col.replace_search_node(input).unwrap();
        assert!(result.val.contains("tag:replaced"));
        assert!(result.val.contains("deck:myDeck"));
    }

    #[test]
    fn join_search_nodes_uses_requested_joiner() {
        for (joiner, expected) in [(Joiner::And, "tag:a tag:b"), (Joiner::Or, "tag:a OR tag:b")] {
            let mut col = Collection::new();
            let input = JoinSearchNodesRequest {
                joiner: joiner as i32,
                existing_node: Some(proto_tag("a")),
                additional_node: Some(proto_tag("b")),
            };
            assert_eq!(col.join_search_nodes(input).unwrap().val, expected);
        }
    }

    #[test]
    fn find_duplicates_groups_ordered_by_second_occurrence() {
        let mut col = Collection::new();
        let n1 = NoteAdder::basic(&mut col)
            .fields(&["front1", "<b>bar</b>"])
            .add(&mut col);
        let n2 = NoteAdder::basic(&mut col)
            .fields(&["front2", "baz"])
            .add(&mut col);
        let n3 = NoteAdder::basic(&mut col)
            .fields(&["front3", "bar"])
            .add(&mut col);
        let n4 = NoteAdder::basic(&mut col)
            .fields(&["front4", "baz"])
            .add(&mut col);
        let n5 = NoteAdder::basic(&mut col)
            .fields(&["front5", "bar"])
            .add(&mut col);
        NoteAdder::basic(&mut col)
            .fields(&["front6", ""])
            .add(&mut col);

        let request = |field_name: &str, search: &str| anki_proto::search::FindDuplicatesRequest {
            field_name: field_name.to_string(),
            search: search.to_string(),
        };
        let response = col.find_duplicates(request("back", "")).unwrap();
        assert_eq!(response.missing_field_notetype_id, 0);
        assert_eq!(response.missing_notetype_id, 0);
        assert_eq!(
            response
                .duplicates
                .iter()
                .map(|d| (d.value.as_str(), d.note_ids.clone()))
                .collect::<Vec<_>>(),
            vec![
                ("bar", vec![n1.id.0, n3.id.0, n5.id.0]),
                ("baz", vec![n2.id.0, n4.id.0]),
            ]
        );

        let filtered = col.find_duplicates(request("Back", "front1")).unwrap();
        assert!(filtered.duplicates.is_empty());

        let unknown = col.find_duplicates(request("Missing", "")).unwrap();
        assert!(unknown.duplicates.is_empty());
        assert_eq!(unknown.missing_field_notetype_id, 0);
    }
}
