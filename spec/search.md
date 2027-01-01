# Search parsing

## search.malformed-input-does-not-panic

Given any search string, parsing returns either a parsed query or a search
error; a lone bracket after a field key (`field:]`, including a non-ASCII key)
is parsed as the literal text of that field, and a lone opening `"` is reported
as `UnclosedQuote`. No arbitrary input makes the parser panic or overflow the
stack.
**Why:** property tests over arbitrary and syntax-heavy inputs found a byte-range
panic in numeric-range parsing for a single bracket character, an unwrap panic
for a lone quote, and a stack overflow on deeply nested groups.
**Pinned by:** `parse_edge_forms_cover_modes_ranges_and_fallbacks` (`rslib/src/search/parser.rs`),
`errors` (`rslib/src/search/parser.rs`), `rejects_deeply_nested_groups` (`rslib/src/search/parser.rs`),
`search_parse_survives_arbitrary_text` (`rslib/src/properties.rs`),
`search_parse_survives_syntax_text` (`rslib/src/properties.rs`),
`search_parse_survives_token_queries` (`rslib/src/properties.rs`),
`search_parse_survives_deep_grouping` (`rslib/src/properties.rs`)

## search.group-depth-limit

Given more than 100 unescaped `(` groups nested outside double quotes, parsing
returns the `GroupTooDeep` search error. Parentheses inside quotes or escaped as
`\(` do not count toward the limit, and exactly 100 levels still parse.
**Why:** a pasted search query with a few hundred opening brackets recursed until
the stack overflowed and aborted the process.
**Pinned by:** `rejects_deeply_nested_groups` (`rslib/src/search/parser.rs`),
`search_parse_survives_deep_grouping` (`rslib/src/properties.rs`)
