# Card template parsing

## template.conditional-depth-limit

Given a card template whose conditional tags (`{{#...}}` / `{{^...}}`) nest
more than 100 levels deep, parsing returns `TemplateError::ConditionalsTooDeep`
("Conditional tags are nested too deeply."). A template nested exactly 100
levels deep still parses.
**Why:** template parsing recursed once per nesting level, so a crafted or
corrupted template could overflow the stack.
**Pinned by:** `rejects_deeply_nested_conditionals` (`rslib/src/template.rs`),
`template_parser_survives_deep_nesting` (`rslib/src/properties.rs`)
