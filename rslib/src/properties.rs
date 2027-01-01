// Copyright: Ankitects Pty Ltd and contributors
// License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

//! Property tests for parsers that read user-supplied or untrusted text.
//!
//! Arbitrary strings and structured malformed input must return normally from
//! these functions instead of panicking. Run them with
//! `cargo test -p anki --lib properties`.

use proptest::prelude::*;

fn syntax_text(alphabet: &str) -> impl Strategy<Value = String> {
    let chars: Vec<char> = alphabet.chars().collect();
    prop::collection::vec(prop::sample::select(chars), 0..64)
        .prop_map(|chars| chars.into_iter().collect())
}

fn token_sequence(tokens: &'static [&'static str]) -> impl Strategy<Value = String> {
    prop::collection::vec(prop::sample::select(tokens.to_vec()), 0..24)
        .prop_map(|parts| parts.concat())
}

const SEARCH_TOKENS: &[&str] = &[
    "(",
    ")",
    "-",
    " ",
    "\"",
    "\\",
    "and",
    "or",
    "prop:due",
    "prop:ivl",
    "prop:rwkv",
    "prop:",
    "prop:due=1",
    "prop:due>1",
    "prop:lapses>0",
    "prop:stability<1e5",
    "due:",
    "rated:",
    "rated:1",
    "rated:1:2",
    "tag:",
    "tag:x",
    "deck:",
    "note:",
    "card:",
    "nid:",
    "nid:1",
    "is:",
    "is:new",
    "is:due",
    "is:review",
    "flag:",
    "flag:9",
    "introduced:",
    "edited:",
    "added:",
    "again",
    "hard",
    "good",
    "easy",
    "preset:",
    "custom-data:",
    ":",
    ">",
    "<",
    "=",
    "1",
    "0",
    "100",
    "[",
    "]",
    "1,2",
    ",",
    "re:",
    "re:(",
    "foo",
    "\u{d00}",
];

proptest! {
    #[test]
    fn search_parse_survives_arbitrary_text(input in any::<String>()) {
        let _ = crate::search::parse_search(&input);
    }

    #[test]
    fn search_parse_survives_syntax_text(
        input in syntax_text("()[]\"\\:-+_.0123456789 abcdeorand%*/!<>nidptgfcolsz")
    ) {
        let _ = crate::search::parse_search(&input);
    }

    #[test]
    fn search_parse_survives_token_queries(input in token_sequence(SEARCH_TOKENS)) {
        let _ = crate::search::parse_search(&input);
    }

    #[test]
    fn search_parse_survives_deep_grouping(depth in 0usize..40, leaf in "[a-z]{1,8}") {
        let query = format!("{} {leaf} {}", "(".repeat(depth), ")".repeat(depth));
        let _ = crate::search::parse_search(&query);
    }

    #[test]
    fn text_parsers_survive_arbitrary_html(input in any::<String>()) {
        let _ = crate::text::is_html(&input);
        let _ = crate::text::html_to_text_line(&input, false);
        let _ = crate::text::html_to_text_line(&input, true);
        let _ = crate::text::strip_html(&input);
        let _ = crate::text::strip_html_preserving_entities(&input);
        let _ = crate::text::decode_entities(&input);
        let _ = crate::text::strip_html_for_tts(&input);
        let _ = crate::text::strip_html_preserving_media_filenames(&input);
    }

    #[test]
    fn cloze_parsers_survive_arbitrary_text(input in any::<String>(), ord in 0u16..100) {
        let _ = crate::cloze::cloze_numbers_in_string(&input);
        let _ = crate::cloze::reveal_cloze_text(&input, ord, true);
        let _ = crate::cloze::reveal_cloze_text(&input, ord, false);
        let _ = crate::cloze::reveal_cloze_text_only(&input, ord, true);
        let _ = crate::cloze::extract_cloze_for_typing(&input, ord);
        let _ = crate::cloze::expand_clozes_to_reveal_latex(&input);
    }

    #[test]
    fn cloze_parsers_survive_syntax_text(
        input in syntax_text("{}[]\\:0123456789abcdef_ \n<>&;hintcloze"),
        ord in 0u16..100,
    ) {
        let _ = crate::cloze::cloze_numbers_in_string(&input);
        let _ = crate::cloze::reveal_cloze_text(&input, ord, true);
        let _ = crate::cloze::reveal_cloze_text(&input, ord, false);
        let _ = crate::cloze::reveal_cloze_text_only(&input, ord, true);
        let _ = crate::cloze::extract_cloze_for_typing(&input, ord);
        let _ = crate::cloze::expand_clozes_to_reveal_latex(&input);
    }

    #[test]
    fn formula_and_occlusion_parsers_survive_arbitrary_text(input in any::<String>()) {
        let _ = crate::latex::extract_latex(&input, false);
        let _ = crate::latex::extract_latex(&input, true);
        let _ = crate::cloze::parse_image_occlusions(&input);
    }

    #[test]
    fn formula_and_occlusion_parsers_survive_syntax_text(
        input in syntax_text("\\[\\](){}:$0123456789abcdef_ \n<>; lateximageocclusion")
    ) {
        let _ = crate::latex::extract_latex(&input, false);
        let _ = crate::latex::extract_latex(&input, true);
        let _ = crate::cloze::parse_image_occlusions(&input);
    }

    #[test]
    fn template_parser_survives_arbitrary_text(input in any::<String>()) {
        let _ = crate::template::ParsedTemplate::from_text(&input);
    }

    #[test]
    fn template_parser_survives_token_queries(input in token_sequence(&[
        "{{", "}}", "{{#", "{{/", "{{^", "a", "b", ":", "foo", ".", "(", ")", " ", "clip", "text", "tts"
    ])) {
        let _ = crate::template::ParsedTemplate::from_text(&input);
    }

    #[test]
    fn template_parser_survives_deep_nesting(depth in 0usize..40, leaf in "[a-z]{1,8}") {
        let template = format!(
            "{} {leaf} {}",
            "{{#a}}".repeat(depth),
            "{{/a}}".repeat(depth)
        );
        let _ = crate::template::ParsedTemplate::from_text(&template);
    }

    #[test]
    fn typeanswer_compare_answer_survives_arbitrary_text(
        expected in any::<String>(),
        typed in any::<String>(),
        combining in any::<bool>(),
    ) {
        let _ = crate::typeanswer::compare_answer(&expected, &typed, combining);
    }

    #[test]
    fn unicode_normalization_is_idempotent(input in any::<String>()) {
        let once = crate::text::normalize_to_nfc(&input).into_owned();
        let twice = crate::text::normalize_to_nfc(&once).into_owned();
        prop_assert_eq!(once, twice);
    }
}
