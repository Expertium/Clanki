// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

use std::mem;
use std::sync::LazyLock;

use regex::Regex;

use crate::notetype::NotetypeId as NotetypeIdType;
use crate::prelude::*;
use crate::search::parser::parse;
use crate::search::parser::FieldSearchMode;
use crate::search::parser::Node;
use crate::search::parser::PropertyKind;
use crate::search::parser::RatingKind;
use crate::search::parser::SearchNode;
use crate::search::parser::StateKind;
use crate::search::parser::TemplateKind;
use crate::text::escape_anki_wildcards;

/// Given an existing parsed search, if the provided `replacement` is a single
/// search node such as a deck:xxx search, replace any instances of that search
/// in `existing` with the new value. Then return the possibly modified first
/// search as a string.
pub fn replace_search_node(mut existing: Vec<Node>, replacement: Node) -> String {
    if let Node::Search(search_node) = replacement {
        fn update_node_vec(old_nodes: &mut [Node], new_node: &SearchNode) {
            fn update_node(old_node: &mut Node, new_node: &SearchNode) {
                match old_node {
                    Node::Not(n) => update_node(n, new_node),
                    Node::Group(ns) => update_node_vec(ns, new_node),
                    Node::Search(n) if mem::discriminant(n) == mem::discriminant(new_node) => {
                        *n = new_node.clone();
                    }
                    _ => (),
                }
            }
            old_nodes.iter_mut().for_each(|n| update_node(n, new_node));
        }
        update_node_vec(&mut existing, &search_node);
    }
    write_nodes(&existing)
}

pub(super) fn write_nodes(nodes: &[Node]) -> String {
    nodes.iter().map(write_node).collect()
}

#[allow(clippy::to_string_trait_impl)]
impl ToString for Node {
    fn to_string(&self) -> String {
        write_node(self)
    }
}

fn write_node(node: &Node) -> String {
    use Node::*;
    match node {
        And => " ".to_string(),
        Or => " OR ".to_string(),
        Not(n) => format!("-{}", write_node(n)),
        Group(ns) => format!("({})", write_nodes(ns)),
        Search(n) => write_search_node(n),
    }
}

fn write_search_node(node: &SearchNode) -> String {
    use SearchNode::*;
    match node {
        UnqualifiedText(s) => maybe_quote(&s.replace(':', "\\:")),
        SingleField { field, text, mode } => write_single_field(field, text, *mode),
        NumericField {
            field,
            operator,
            value,
        } => maybe_quote(&format!("{}{operator}{value}", field.replace(':', "\\:"))),
        NumericFieldRange {
            field,
            min,
            max,
            min_inclusive,
            max_inclusive,
        } => {
            let left = if *min_inclusive { "[" } else { "]" };
            let right = if *max_inclusive { "]" } else { "[" };
            maybe_quote(&format!(
                "{}:{left}{min},{max}{right}",
                field.replace(':', "\\:")
            ))
        }
        AddedInDays(u) => format!("added:{u}"),
        EditedInDays(u) => format!("edited:{u}"),
        IntroducedInDays(u) => format!("introduced:{u}"),
        CardTemplate(TemplateKind::Ordinal(u)) => format!("card:{}", u + 1),
        CardTemplate(TemplateKind::Name(s)) => maybe_quote(&format!("card:{s}")),
        Deck(s) => maybe_quote(&format!("deck:{s}")),
        DeckIdsWithoutChildren(s) => format!("did:{s}"),
        NotetypeId(NotetypeIdType(i)) => format!("mid:{i}"),
        Notetype(s) => maybe_quote(&format!("note:{s}")),
        Rated { days, ease } => write_rated(days, ease),
        FirstGrade(button) => format!("firstgrade:{button}"),
        Tag { tag, mode } => write_single_field("tag", tag, *mode),
        Duplicates { notetype_id, text } => {
            let escaped = text.replace('\\', r"\\");
            maybe_quote(&format!("dupe:{notetype_id},{escaped}"))
        }
        State(k) => write_state(k),
        Flag(u) => format!("flag:{u}"),
        NoteIds(s) => format!("nid:{s}"),
        CardIds(s) => format!("cid:{s}"),
        Property { operator, kind } => write_property(operator, kind),
        WholeCollection => "deck:*".to_string(),
        Regex(s) => maybe_quote(&format!("re:{s}")),
        NoCombining(s) => maybe_quote(&format!("nc:{s}")),
        StripClozes(s) => maybe_quote(&format!("sc:{s}")),
        WordBoundary(s) => maybe_quote(&format!("w:{s}")),
        CustomData(k) => maybe_quote(&format!("has-cd:{k}")),
        Preset(s) => maybe_quote(&format!("preset:{s}")),

        // not exposed on the GUI end
        DeckIdWithChildren(_) => "".to_string(),
        HasMemoryState => "".to_string(),
    }
}

/// Escape double quotes and wrap in double quotes if necessary.
fn maybe_quote(txt: &str) -> String {
    if needs_quotation(txt) {
        format!("\"{}\"", txt.replace('\"', "\\\""))
    } else {
        txt.replace('\"', "\\\"")
    }
}

/// Checks for the reserved keywords "and" and "or", a prepended hyphen,
/// whitespace and brackets.
fn needs_quotation(txt: &str) -> bool {
    static RE: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?i)^and$|^or$|^-.|[\s()]").unwrap());
    RE.is_match(txt)
}

/// Also used by tag search, which has the same syntax.
fn write_single_field(field: &str, text: &str, mode: FieldSearchMode) -> String {
    let prefix = match mode {
        FieldSearchMode::Normal => "",
        FieldSearchMode::Regex => "re:",
        FieldSearchMode::NoCombining => "nc:",
    };
    let text = if mode == FieldSearchMode::Normal
        && (text.starts_with("re:") || text.starts_with("nc:"))
    {
        text.replacen(':', "\\:", 1)
    } else {
        text.to_string()
    };
    maybe_quote(&format!("{}:{}{}", field.replace(':', "\\:"), prefix, text))
}

fn write_rated(days: &u32, ease: &RatingKind) -> String {
    use RatingKind::*;
    match ease {
        AnswerButton(n) => format!("rated:{days}:{n}"),
        AnyAnswerButton => format!("rated:{days}"),
        ManualReschedule => format!("resched:{days}"),
    }
}

fn write_state(kind: &StateKind) -> String {
    use StateKind::*;
    format!(
        "is:{}",
        match kind {
            New => "new",
            Review => "review",
            Learning => "learn",
            Due => "due",
            RwkvDue => "rwkv:due",
            RwkvCurveDue => "rwkv-curve:due",
            Buried => "buried",
            UserBuried => "buried-manually",
            SchedBuried => "buried-sibling",
            Suspended => "suspended",
        }
    )
}

fn write_property(operator: &str, kind: &PropertyKind) -> String {
    use PropertyKind::*;
    match kind {
        Due(i) => format!("prop:due{operator}{i}"),
        Interval(u) => format!("prop:ivl{operator}{u}"),
        Reps(u) => format!("prop:reps{operator}{u}"),
        Lapses(u) => format!("prop:lapses{operator}{u}"),
        Ease(f) => format!("prop:ease{operator}{f}"),
        Position(u) => format!("prop:pos{operator}{u}"),
        Stability(u) => format!("prop:s{operator}{u}"),
        Difficulty(u) => format!("prop:d{operator}{u}"),
        Retrievability(u) => format!("prop:r{operator}{u}"),
        RwkvRetrievability(u) => format!("prop:rwkv:r{operator}{u}"),
        RwkvCurveRetrievability(u) => format!("prop:rwkv-curve:r{operator}{u}"),
        Rated(u, ease) => match ease {
            RatingKind::AnswerButton(val) => format!("prop:rated{operator}{u}:{val}"),
            RatingKind::AnyAnswerButton => format!("prop:rated{operator}{u}"),
            RatingKind::ManualReschedule => format!("prop:resched{operator}{u}"),
        },
        CustomDataNumber { key, value } => format!("prop:cdn:{key}{operator}{value}"),
        CustomDataString { key, value } => maybe_quote(&format!("prop:cds:{key}{operator}{value}")),
    }
}

/// The search that selects every card of a preset, by its name.
#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn search_writer_covers_all_node_variants() {
        let nodes = vec![
            SearchNode::UnqualifiedText("a:b".into()),
            SearchNode::SingleField {
                field: "f".into(),
                text: "re:x".into(),
                mode: FieldSearchMode::Normal,
            },
            SearchNode::SingleField {
                field: "f".into(),
                text: "x".into(),
                mode: FieldSearchMode::Regex,
            },
            SearchNode::SingleField {
                field: "f".into(),
                text: "x".into(),
                mode: FieldSearchMode::NoCombining,
            },
            SearchNode::NumericField {
                field: "f".into(),
                operator: ">".into(),
                value: 1.0,
            },
            SearchNode::NumericFieldRange {
                field: "f".into(),
                min: 1.0,
                max: 2.0,
                min_inclusive: true,
                max_inclusive: false,
            },
            SearchNode::AddedInDays(1),
            SearchNode::EditedInDays(2),
            SearchNode::IntroducedInDays(3),
            SearchNode::CardTemplate(TemplateKind::Ordinal(1)),
            SearchNode::CardTemplate(TemplateKind::Name("c".into())),
            SearchNode::Deck("d".into()),
            SearchNode::DeckIdsWithoutChildren("1,2".into()),
            SearchNode::NotetypeId(NotetypeId(1)),
            SearchNode::Notetype("n".into()),
            SearchNode::Rated {
                days: 1,
                ease: RatingKind::AnswerButton(2),
            },
            SearchNode::Rated {
                days: 1,
                ease: RatingKind::AnyAnswerButton,
            },
            SearchNode::Rated {
                days: 1,
                ease: RatingKind::ManualReschedule,
            },
            SearchNode::FirstGrade(3),
            SearchNode::Tag {
                tag: "t".into(),
                mode: FieldSearchMode::Normal,
            },
            SearchNode::Duplicates {
                notetype_id: NotetypeId(1),
                text: "a\\b".into(),
            },
            SearchNode::State(StateKind::New),
            SearchNode::State(StateKind::Review),
            SearchNode::State(StateKind::Learning),
            SearchNode::State(StateKind::Due),
            SearchNode::State(StateKind::Buried),
            SearchNode::State(StateKind::UserBuried),
            SearchNode::State(StateKind::SchedBuried),
            SearchNode::State(StateKind::Suspended),
            SearchNode::Flag(1),
            SearchNode::NoteIds("1,2".into()),
            SearchNode::CardIds("3,4".into()),
            SearchNode::WholeCollection,
            SearchNode::Regex("x".into()),
            SearchNode::NoCombining("x".into()),
            SearchNode::StripClozes("x".into()),
            SearchNode::WordBoundary("x".into()),
            SearchNode::CustomData("k".into()),
            SearchNode::Preset("p".into()),
            SearchNode::DeckIdWithChildren(DeckId(1)),
            SearchNode::HasMemoryState,
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Due(1),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Interval(1),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Reps(1),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Lapses(1),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Ease(2.0),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Position(1),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Stability(2.0),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Difficulty(2.0),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Retrievability(0.9),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Rated(1, RatingKind::AnswerButton(2)),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Rated(1, RatingKind::AnyAnswerButton),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::Rated(1, RatingKind::ManualReschedule),
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::CustomDataNumber {
                    key: "k".into(),
                    value: 1.0,
                },
            },
            SearchNode::Property {
                operator: "<".into(),
                kind: PropertyKind::CustomDataString {
                    key: "k".into(),
                    value: "v".into(),
                },
            },
        ];
        for node in nodes {
            assert!(
                !write_search_node(&node).is_empty()
                    || matches!(
                        node,
                        SearchNode::DeckIdWithChildren(_) | SearchNode::HasMemoryState
                    )
            );
        }
        assert!(needs_quotation("and"));
        assert!(!needs_quotation("foo"));
        assert_eq!(maybe_quote("a\"b"), "a\\\"b");
    }
}

pub(crate) fn preset_search(name: &str) -> String {
    write_nodes(&[Node::Search(SearchNode::Preset(escape_anki_wildcards(
        name,
    )))])
}

pub(crate) fn deck_search(name: &str) -> String {
    write_nodes(&[Node::Search(SearchNode::Deck(escape_anki_wildcards(name)))])
}

/// Take an Anki-style search string and convert it into an equivalent
/// search string with normalized syntax.
pub(crate) fn normalize_search(input: &str) -> Result<String> {
    Ok(write_nodes(&parse(input)?))
}

#[cfg(test)]
mod test {
    use super::*;
    use crate::error::Result;
    use crate::search::parse_search as parse;

    #[test]
    fn normalizing() {
        // remove redundant quotes
        assert_eq!(
            r#"foo "b a r""#,
            normalize_search(r#""foo" "b a r""#).unwrap()
        );
        assert_eq!("field:foo", normalize_search(r#"field:"foo""#).unwrap());
        // escape by quoting where possible
        assert_eq!(r#""(" ")""#, normalize_search(r"\( \)").unwrap());
        assert_eq!(r#""-foo""#, normalize_search(r"\-foo").unwrap());
        assert_eq!(r"\*\:\_", normalize_search(r"\*\:\_").unwrap());
        // remove redundant escapes
        assert_eq!("deck::", normalize_search(r"deck:\:").unwrap());
        assert_eq!("-", normalize_search(r"\-").unwrap());
        assert_eq!("--", normalize_search(r"-\-").unwrap());
        // ANDs are implicit, ORs in upper case
        assert_eq!("1 2 OR 3", normalize_search(r"1 and 2 or 3").unwrap());
        assert_eq!(r#""f o o" bar"#, normalize_search(r#""f o o"bar"#).unwrap());
        // AND and OR must be escaped regardless of case
        assert_eq!(r#""aNd" "oR""#, normalize_search(r#""aNd" "oR""#).unwrap());
        // normalize numbers
        assert_eq!("prop:ease>1", normalize_search("prop:ease>1.0").unwrap());
        assert_eq!("prop:r>0.9", normalize_search("prop:r>0.90").unwrap());
        assert_eq!(
            "prop:rwkv:r<0.8",
            normalize_search("prop:rwkv:r<0.80").unwrap()
        );
        assert_eq!(
            "prop:rwkv-curve:r=0.7",
            normalize_search("prop:rwkv-curve:r=0.70").unwrap()
        );
        assert_eq!(
            "Frequency>500",
            normalize_search("Frequency>500.0").unwrap()
        );
        assert_eq!(
            "Frequency:[500,600[",
            normalize_search("Frequency:[500.0,600.0[").unwrap()
        );
        assert_eq!(r"foo\:bar>5", normalize_search(r"foo\:bar>5").unwrap());
    }

    #[test]
    fn normalize_search_collapses_unquoted_whitespace_and_keeps_quoted() {
        assert_eq!(
            "foo bar baz",
            normalize_search("foo\u{a0}bar\u{3000}\nbaz").unwrap()
        );
        assert_eq!("\"a\u{a0}b\"", normalize_search("\"a\u{a0}b\"").unwrap());
    }

    #[test]
    fn deck_search_preserves_names_containing_unicode_whitespace() -> Result<()> {
        for name in ["a\u{3000}b", "a\u{a0}b", "a\tb", "a\u{3000}b::c\u{a0}d"] {
            let search = deck_search(name);
            assert_eq!(search, format!("\"deck:{name}\""), "{name:?}");
            assert_eq!(
                parse(&search)?,
                vec![Node::Search(SearchNode::Deck(name.into()))],
                "{name:?}"
            );
        }

        Ok(())
    }

    #[test]
    fn replacing() -> Result<()> {
        assert_eq!(
            replace_search_node(parse("deck:baz bar")?, parse("deck:foo")?.pop().unwrap()),
            "deck:foo bar",
        );
        assert_eq!(
            replace_search_node(
                parse("tag:foo Or tag:bar")?,
                parse("tag:baz")?.pop().unwrap()
            ),
            "tag:baz OR tag:baz",
        );
        assert_eq!(
            replace_search_node(
                parse("foo or (-foo tag:baz)")?,
                parse("bar")?.pop().unwrap()
            ),
            "bar OR (-bar tag:baz)",
        );
        assert_eq!(
            replace_search_node(parse("is:due")?, parse("-is:new")?.pop().unwrap()),
            "is:due"
        );
        assert_eq!(
            replace_search_node(parse("added:1")?, parse("is:due")?.pop().unwrap()),
            "added:1"
        );

        Ok(())
    }
}
