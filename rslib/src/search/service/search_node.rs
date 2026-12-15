// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use anki_proto::search::search_node::CardState as ProtoCardState;
use anki_proto::search::search_node::Rating as ProtoRating;
use itertools::Itertools;

use crate::prelude::*;
use crate::search::parse_search;
use crate::search::FieldSearchMode;
use crate::search::Negated;
use crate::search::Node;
use crate::search::PropertyKind;
use crate::search::RatingKind;
use crate::search::SearchNode;
use crate::search::StateKind;
use crate::search::TemplateKind;
use crate::text::escape_anki_wildcards;
use crate::text::escape_anki_wildcards_for_search_node;

impl TryFrom<anki_proto::search::SearchNode> for Node {
    type Error = AnkiError;

    fn try_from(msg: anki_proto::search::SearchNode) -> std::result::Result<Self, Self::Error> {
        use anki_proto::search::search_node::group::Joiner;
        use anki_proto::search::search_node::Filter;
        use anki_proto::search::search_node::Flag;

        let Some(filter) = msg.filter else {
            return Ok(SearchNode::WholeCollection.into());
        };
        Ok(match filter {
            Filter::Tag(s) => SearchNode::from_tag_name(&s).into(),
            Filter::Deck(s) => SearchNode::from_deck_name(&s).into(),
            Filter::Note(s) => SearchNode::from_notetype_name(&s).into(),
            Filter::Template(u) => SearchNode::CardTemplate(TemplateKind::Ordinal(u as u16)).into(),
            Filter::Nid(nid) => SearchNode::NoteIds(nid.to_string()).into(),
            Filter::Nids(nids) => SearchNode::NoteIds(nids.ids.iter().join(",")).into(),
            Filter::Dupe(dupe) => SearchNode::Duplicates {
                notetype_id: dupe.notetype_id.into(),
                text: dupe.first_field,
            }
            .into(),
            Filter::FieldName(s) => SearchNode::SingleField {
                field: escape_anki_wildcards_for_search_node(&s),
                text: "_*".to_string(),
                mode: FieldSearchMode::Normal,
            }
            .into(),
            Filter::Rated(rated) => SearchNode::Rated {
                days: rated.days,
                ease: rated.rating().into(),
            }
            .into(),
            Filter::AddedInDays(u) => SearchNode::AddedInDays(u).into(),
            Filter::IntroducedInDays(u) => SearchNode::IntroducedInDays(u).into(),
            Filter::DueInDays(i) => SearchNode::Property {
                operator: "<=".to_string(),
                kind: PropertyKind::Due(i),
            }
            .into(),
            Filter::DueOnDay(i) => SearchNode::Property {
                operator: "=".to_string(),
                kind: PropertyKind::Due(i),
            }
            .into(),
            Filter::EditedInDays(u) => SearchNode::EditedInDays(u).into(),
            Filter::CardState(state) => {
                SearchNode::State(ProtoCardState::try_from(state).unwrap_or_default().into()).into()
            }
            Filter::Flag(flag) => match Flag::try_from(flag).unwrap_or(Flag::Any) {
                Flag::None => SearchNode::Flag(0).into(),
                Flag::Any => Node::Not(Box::new(SearchNode::Flag(0).into())),
                Flag::Red => SearchNode::Flag(1).into(),
                Flag::Orange => SearchNode::Flag(2).into(),
                Flag::Green => SearchNode::Flag(3).into(),
                Flag::Blue => SearchNode::Flag(4).into(),
                Flag::Pink => SearchNode::Flag(5).into(),
                Flag::Turquoise => SearchNode::Flag(6).into(),
                Flag::Purple => SearchNode::Flag(7).into(),
            },
            Filter::Negated(term) => Node::try_from(*term)?.negated(),
            Filter::Group(group) => {
                let joiner = match group.joiner() {
                    Joiner::And => Node::And,
                    Joiner::Or => Node::Or,
                };
                let mut nodes: Vec<Node> = group
                    .nodes
                    .into_iter()
                    .map(TryFrom::try_from)
                    .collect::<Result<_>>()?;
                match nodes.len() {
                    0 => invalid_input!("empty group"),
                    // a group of 1 doesn't need to be a group
                    1 => nodes.pop().unwrap(),
                    _ => Node::Group(Itertools::intersperse(nodes.into_iter(), joiner).collect()),
                }
            }
            Filter::ParsableText(text) => {
                let mut nodes = parse_search(&text)?;
                if nodes.len() == 1 {
                    nodes.pop().unwrap()
                } else {
                    Node::Group(nodes)
                }
            }
            Filter::Field(field) => SearchNode::SingleField {
                field: escape_anki_wildcards(&field.field_name),
                text: escape_anki_wildcards(&field.text),
                mode: field.mode().into(),
            }
            .into(),
            Filter::LiteralText(text) => {
                SearchNode::UnqualifiedText(escape_anki_wildcards(&text)).into()
            }
        })
    }
}

impl From<ProtoRating> for RatingKind {
    fn from(r: ProtoRating) -> Self {
        match r {
            ProtoRating::Again => RatingKind::AnswerButton(1),
            ProtoRating::Hard => RatingKind::AnswerButton(2),
            ProtoRating::Good => RatingKind::AnswerButton(3),
            ProtoRating::Easy => RatingKind::AnswerButton(4),
            ProtoRating::Any => RatingKind::AnyAnswerButton,
            ProtoRating::ByReschedule => RatingKind::ManualReschedule,
        }
    }
}

impl From<ProtoCardState> for StateKind {
    fn from(k: ProtoCardState) -> Self {
        match k {
            ProtoCardState::New => StateKind::New,
            ProtoCardState::Learn => StateKind::Learning,
            ProtoCardState::Review => StateKind::Review,
            ProtoCardState::Due => StateKind::Due,
            ProtoCardState::Suspended => StateKind::Suspended,
            ProtoCardState::Buried => StateKind::Buried,
        }
    }
}

#[cfg(test)]
mod tests {
    use anki_proto::search::search_node::group::Joiner;
    use anki_proto::search::search_node::CardState;
    use anki_proto::search::search_node::Dupe;
    use anki_proto::search::search_node::Field;
    use anki_proto::search::search_node::FieldSearchMode as ProtoFieldSearchMode;
    use anki_proto::search::search_node::Filter;
    use anki_proto::search::search_node::Flag;
    use anki_proto::search::search_node::Group;
    use anki_proto::search::search_node::IdList;
    use anki_proto::search::search_node::Rated;
    use anki_proto::search::search_node::Rating;
    use anki_proto::search::SearchNode as ProtoSearchNode;

    use super::*;

    fn try_node(filter: Option<Filter>) -> Result<Node, AnkiError> {
        Node::try_from(ProtoSearchNode { filter })
    }

    fn node(filter: Filter) -> Node {
        try_node(Some(filter)).unwrap()
    }

    fn tag_filter(name: &str) -> Filter {
        Filter::Tag(name.to_string())
    }

    fn tag_node(name: &str) -> Node {
        Node::Search(SearchNode::Tag {
            tag: name.to_string(),
            mode: FieldSearchMode::Normal,
        })
    }

    fn proto_tag(name: &str) -> ProtoSearchNode {
        ProtoSearchNode {
            filter: Some(tag_filter(name)),
        }
    }

    fn group_filter(joiner: Joiner, nodes: Vec<ProtoSearchNode>) -> Filter {
        Filter::Group(Group {
            joiner: joiner as i32,
            nodes,
        })
    }

    #[test]
    fn whole_collection_when_filter_is_none() {
        assert_eq!(
            try_node(None).unwrap(),
            Node::Search(SearchNode::WholeCollection)
        );
    }

    #[test]
    fn name_and_id_filters_convert_to_expected_nodes() {
        assert_eq!(node(tag_filter("mytag")), tag_node("mytag"));
        assert_eq!(
            node(Filter::Deck("MyDeck".into())),
            Node::Search(SearchNode::Deck("MyDeck".into()))
        );
        assert_eq!(
            node(Filter::Note("Basic".into())),
            Node::Search(SearchNode::Notetype("Basic".into()))
        );
        assert_eq!(
            node(Filter::Template(2)),
            Node::Search(SearchNode::CardTemplate(TemplateKind::Ordinal(2)))
        );
        assert_eq!(
            node(Filter::Nid(12345)),
            Node::Search(SearchNode::NoteIds("12345".into()))
        );
        assert_eq!(
            node(Filter::Nids(IdList { ids: vec![1, 2, 3] })),
            Node::Search(SearchNode::NoteIds("1,2,3".into()))
        );
    }

    #[test]
    fn day_filters_preserve_values() {
        let cases = [
            (Filter::AddedInDays(3), SearchNode::AddedInDays(3)),
            (Filter::IntroducedInDays(5), SearchNode::IntroducedInDays(5)),
            (Filter::EditedInDays(2), SearchNode::EditedInDays(2)),
            (
                Filter::DueInDays(7),
                SearchNode::Property {
                    operator: "<=".into(),
                    kind: PropertyKind::Due(7),
                },
            ),
            (
                Filter::DueOnDay(1),
                SearchNode::Property {
                    operator: "=".into(),
                    kind: PropertyKind::Due(1),
                },
            ),
        ];
        for (filter, expected) in cases {
            assert_eq!(node(filter), Node::Search(expected));
        }
    }

    #[test]
    fn field_filters_produce_single_field_nodes() {
        assert_eq!(
            node(Filter::Field(Field {
                field_name: "Front".into(),
                text: "hello".into(),
                mode: ProtoFieldSearchMode::Normal as i32,
            })),
            Node::Search(SearchNode::SingleField {
                field: "Front".into(),
                text: "hello".into(),
                mode: FieldSearchMode::Normal,
            })
        );
        // FieldName checks whether a field has any content, so text is always "_*".
        assert_eq!(
            node(Filter::FieldName("Back".into())),
            Node::Search(SearchNode::SingleField {
                field: "Back".into(),
                text: "_*".into(),
                mode: FieldSearchMode::Normal,
            })
        );
    }

    #[test]
    fn literal_text_escapes_wildcards() {
        for (input, expected) in [
            ("hello*world", "hello\\*world"),
            ("a_b", "a\\_b"),
            ("x\\y", "x\\\\y"),
        ] {
            assert_eq!(
                node(Filter::LiteralText(input.into())),
                Node::Search(SearchNode::UnqualifiedText(expected.into())),
                "input: {input:?}"
            );
        }
    }

    #[test]
    fn dupe_and_rated_filters_convert_to_expected_nodes() {
        assert_eq!(
            node(Filter::Dupe(Dupe {
                notetype_id: 42,
                first_field: "hello".into(),
            })),
            Node::Search(SearchNode::Duplicates {
                notetype_id: NotetypeId(42),
                text: "hello".into(),
            })
        );
        assert_eq!(
            node(Filter::Rated(Rated {
                days: 7,
                rating: Rating::Good as i32,
            })),
            Node::Search(SearchNode::Rated {
                days: 7,
                ease: RatingKind::AnswerButton(3),
            })
        );
    }

    #[test]
    fn parsable_text_wraps_only_multiple_nodes() {
        assert_eq!(
            node(Filter::ParsableText("tag:foo".into())),
            tag_node("foo")
        );
        assert!(matches!(
            node(Filter::ParsableText("tag:a tag:b".into())),
            Node::Group(_)
        ));
        assert!(try_node(Some(Filter::ParsableText(":".into()))).is_err());
    }

    #[test]
    fn negated_and_group_filters_preserve_tree_structure() {
        assert_eq!(
            node(Filter::Negated(Box::new(proto_tag("foo")))),
            Node::Not(Box::new(tag_node("foo")))
        );
        assert_eq!(
            node(group_filter(Joiner::And, vec![proto_tag("foo")])),
            tag_node("foo")
        );
        let two_tags = vec![proto_tag("a"), proto_tag("b")];
        assert_eq!(
            node(group_filter(Joiner::And, two_tags.clone())),
            Node::Group(vec![tag_node("a"), Node::And, tag_node("b")])
        );
        assert_eq!(
            node(group_filter(Joiner::Or, two_tags)),
            Node::Group(vec![tag_node("a"), Node::Or, tag_node("b")])
        );
    }

    #[test]
    fn empty_group_returns_error() {
        assert!(try_node(Some(group_filter(Joiner::And, vec![]))).is_err());
    }

    #[test]
    fn flag_filters_convert_all_variants_and_unknown_values() {
        let cases: [(i32, Node); 10] = [
            (Flag::None as i32, SearchNode::Flag(0).into()),
            (
                Flag::Any as i32,
                Node::Not(Box::new(SearchNode::Flag(0).into())),
            ),
            (Flag::Red as i32, SearchNode::Flag(1).into()),
            (Flag::Orange as i32, SearchNode::Flag(2).into()),
            (Flag::Green as i32, SearchNode::Flag(3).into()),
            (Flag::Blue as i32, SearchNode::Flag(4).into()),
            (Flag::Pink as i32, SearchNode::Flag(5).into()),
            (Flag::Turquoise as i32, SearchNode::Flag(6).into()),
            (Flag::Purple as i32, SearchNode::Flag(7).into()),
            (999, Node::Not(Box::new(SearchNode::Flag(0).into()))),
        ];
        for (raw, expected) in cases {
            assert_eq!(node(Filter::Flag(raw)), expected);
        }
    }

    #[test]
    fn card_state_filters_convert_all_variants_and_unknown_values() {
        let cases = [
            (CardState::New as i32, StateKind::New),
            (CardState::Learn as i32, StateKind::Learning),
            (CardState::Review as i32, StateKind::Review),
            (CardState::Due as i32, StateKind::Due),
            (CardState::Suspended as i32, StateKind::Suspended),
            (CardState::Buried as i32, StateKind::Buried),
            // Unknown values fall back to the default variant.
            (999, StateKind::New),
        ];
        for (raw, expected) in cases {
            assert_eq!(
                node(Filter::CardState(raw)),
                Node::Search(SearchNode::State(expected))
            );
        }
    }

    #[test]
    fn rating_all_variants_convert_to_rating_kind() {
        let cases = [
            (Rating::Again, RatingKind::AnswerButton(1)),
            (Rating::Hard, RatingKind::AnswerButton(2)),
            (Rating::Good, RatingKind::AnswerButton(3)),
            (Rating::Easy, RatingKind::AnswerButton(4)),
            (Rating::Any, RatingKind::AnyAnswerButton),
            (Rating::ByReschedule, RatingKind::ManualReschedule),
        ];
        for (rating, expected) in cases {
            assert_eq!(RatingKind::from(rating), expected);
        }
    }
}
