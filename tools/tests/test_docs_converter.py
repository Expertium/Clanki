# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
from __future__ import annotations

from tools.docs_converter import (
    escape_text_preserve_html,
    format_page,
)

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def fmt(src: str, lang: str = "") -> str:
    """Wrap format_page with a minimal title so tests don't trip the WARN path."""
    return format_page(f"# T\n\n{src}", lang)


def body(result: str) -> str:
    """Strip the frontmatter block so assertions are less brittle."""
    # frontmatter ends at the first blank line after '---'
    lines = result.splitlines()
    for i, line in enumerate(lines):
        if i > 0 and line == "---":
            return "\n".join(lines[i + 1 :]).lstrip("\n")
    return result


# ===========================================================================
# escape_text_preserve_html
# ===========================================================================


class TestEscapeBracesAndDollars:
    def test_braces_escaped_in_plain_text(self) -> None:
        assert "\\{world\\}" in escape_text_preserve_html("Hello {world}!")

    def test_double_braced_field_still_escaped(self) -> None:
        assert "\\{\\{#field\\}\\}" in escape_text_preserve_html("{{#field}}")

    def test_anchor_braces_not_escaped(self) -> None:
        result = escape_text_preserve_html("## My Section {#my-anchor}")
        assert "{#my-anchor}" in result
        assert "\\{" not in result

    def test_anchor_braces_not_escaped_with_complex_name(self) -> None:
        result = escape_text_preserve_html(
            "Some text {#complex-anchor_name:extra-part}"
        )
        assert "{#complex-anchor_name:extra-part}" in result
        assert "\\{" not in result

    def test_dollar_escaped_in_plain_text(self) -> None:
        assert "\\$5" in escape_text_preserve_html("Price is $5")

    def test_double_dollar_not_escaped(self) -> None:
        # $$ is a LaTeX display-math delimiter and must pass through unchanged.
        assert "$$x^2$$" in escape_text_preserve_html("Use $$x^2$$ here")

    def test_braces_not_escaped_inside_fenced_code(self) -> None:
        result = escape_text_preserve_html("```text\n{{field}}\n```")
        assert "{{field}}" in result
        assert "\\{" not in result

    def test_dollars_not_escaped_inside_fenced_code(self) -> None:
        result = escape_text_preserve_html("```text\n$1.00\n```")
        assert "$1.00" in result
        assert "\\$" not in result

    def test_braces_not_escaped_inside_inline_code(self) -> None:
        assert "`{field}`" in escape_text_preserve_html("See `{field}` here")

    def test_dollars_not_escaped_inside_inline_code(self) -> None:
        assert "`$var`" in escape_text_preserve_html("Use `$var` in code")


class TestHtmlCommentConversion:
    def test_html_comment_converted_to_mdx(self) -> None:
        result = escape_text_preserve_html("<!-- note -->")
        assert "{/*" in result
        assert "*/" in result
        assert "<!--" not in result

    def test_comment_inside_fenced_code_untouched(self) -> None:
        assert "<!-- comment -->" in escape_text_preserve_html(
            "```html\n<!-- comment -->\n```"
        )


class TestAngleBracketEscaping:
    def test_angle_brackets_escaped_in_plain_text(self) -> None:
        result = escape_text_preserve_html("a < b and b > a")
        assert "&lt;" in result
        assert "&gt;" in result

    def test_angle_brackets_not_escaped_inside_fenced_code(self) -> None:
        assert "<" in escape_text_preserve_html("```text\na < b\n```")

    def test_angle_brackets_not_escaped_inside_inline_code(self) -> None:
        assert "`a < b`" in escape_text_preserve_html("See `a < b`")


class TestVoidElementNormalization:
    def test_br_becomes_self_closing(self) -> None:
        assert "<br />" in escape_text_preserve_html("line<br>end")

    def test_br_closing_tag_dropped(self) -> None:
        assert "</br>" not in escape_text_preserve_html("line<br></br>end")

    def test_img_becomes_self_closing(self) -> None:
        assert "/>" in escape_text_preserve_html('<img src="x.png">')

    def test_source_becomes_self_closing(self) -> None:
        assert 'type="video/mp4" />' in escape_text_preserve_html(
            "<video controls autoplay loop muted>"
            '<source src="../img/autocomplete.mp4" type="video/mp4">'
            "</video>"
        )

    def test_hr_becomes_self_closing(self) -> None:
        assert "<hr />" in escape_text_preserve_html("<hr>")


class TestUnquotedAttributeQuoting:
    def test_unquoted_attr_gets_quoted(self) -> None:
        result = escape_text_preserve_html("<span style=color:red>")
        assert 'style="color:red"' in result


# ===========================================================================
# format_page — frontmatter
# ===========================================================================


class TestFrontmatter:
    def test_title_extracted(self) -> None:
        assert 'title: "My Page"' in format_page("# My Page\n\nBody.\n")

    def test_title_quotes_escaped(self) -> None:
        assert 'title: "Say \\"hello\\""' in format_page('# Say "hello"\n\nBody.\n')

    def test_original_heading_removed(self) -> None:
        result = format_page("# My Page\n\nBody.\n")
        assert not any(line.startswith("# My Page") for line in result.splitlines())


# ===========================================================================
# format_page — .md link stripping
# ===========================================================================


class TestMdLinkStripping:
    def test_md_extension_removed(self) -> None:
        result = body(fmt("[link](foo.md)"))
        assert "[link](./foo)" in result
        assert ".md" not in result

    def test_html_extension_removed(self) -> None:
        result = body(fmt("[link](foo.html)"))
        assert "[link](./foo)" in result
        assert ".html" not in result

    def test_md_extension_removed_with_anchor(self) -> None:
        assert "[link](./foo#bar)" in body(fmt("[link](foo.md#bar)"))

    def test_md_extension_removed_with_query(self) -> None:
        assert "[link](foo?x=1)" in body(fmt("[link](foo.md?x=1)"))

    def test_non_md_link_unchanged(self) -> None:
        assert "[link](foo.pdf)" in body(fmt("[link](foo.pdf)"))

    def test_relative_nested_link_gets_dot_slash_prefix(self) -> None:
        assert "[link](./foo/bar)" in body(fmt("[link](foo/bar)"))

    def test_dot_slash_link_is_not_double_prefixed(self) -> None:
        assert "[link](./foo/bar)" in body(fmt("[link](./foo/bar)"))

    def test_root_relative_link_is_not_prefixed(self) -> None:
        assert "[link](/foo/bar)" in body(fmt("[link](/foo/bar)"))

    def test_root_relative_html_extension_removed_with_query_and_anchor(self) -> None:
        result = body(fmt("[FSRS](/manual/deck-options.html?highlight=FSRS#fsrs)"))
        assert "[FSRS](/manual/deck-options?highlight=FSRS#fsrs)" in result

    def test_absolute_html_extension_removed_with_query_and_anchor(self) -> None:
        result = body(
            fmt(
                "[FSRS](https://docs.ankiweb.net/deck-options.html?highlight=FSRS#fsrs)"
            )
        )
        assert "[FSRS](/manual/deck-options?highlight=FSRS#fsrs)" in result


# ===========================================================================
# format_page — heading anchors
# ===========================================================================


class TestHeadingAnchors:
    def test_heading_anchor_not_escaped(self) -> None:
        result = body(fmt("## My Section {#my-anchor}"))
        assert "{#my-anchor}" in result
        assert "\\{" not in result


# ===========================================================================
# format_page — quicklinks
# ===========================================================================


class TestQuicklinks:
    def test_url_autolink_expanded(self) -> None:
        result = body(fmt("<https://example.com>"))
        assert "[https://example.com](https://example.com)" in result

    def test_email_autolink_gets_mailto(self) -> None:
        assert "mailto:" in body(fmt("<user@example.com>"))


# ===========================================================================
# format_page — admonish → callout
# ===========================================================================


class TestAdmonishConversion:
    def test_note_admonish_converted(self) -> None:
        result = body(fmt("```admonish note\nSome note.\n```"))
        assert "<Note>" in result
        assert "Some note." in result
        assert "admonish" not in result

    def test_warning_admonish_converted(self) -> None:
        assert "<Warning>" in body(fmt("```admonish warning\nBe careful.\n```"))

    def test_danger_admonish_converted(self) -> None:
        assert "<Danger>" in body(fmt("```admonish danger\nDangerous!\n```"))

    def test_summary_admonish_gets_heading(self) -> None:
        result = body(fmt("```admonish summary\nContent.\n```"))
        assert "**Summary**" in result
        assert "<Note>" in result

    def test_info_admonish_converted(self) -> None:
        assert "<Info>" in body(fmt("```admonish info\nFYI.\n```"))

    def test_caution_admonish_maps_to_warning(self) -> None:
        assert "<Warning>" in body(fmt("```admonish caution\nWatch out.\n```"))

    def test_example_admonish_maps_to_info(self) -> None:
        assert "<Info>" in body(fmt("```admonish example\nE.g. this.\n```"))


# ===========================================================================
# format_page — relative link replacement
# ===========================================================================


class TestRelativeLinkReplacement:
    def test_docs_ankiweb_net_converted(self) -> None:
        result = body(fmt("[x](https://docs.ankiweb.net/foo.html)"))
        assert "/manual/foo" in result
        assert "docs.ankiweb.net" not in result

    def test_faqs_domain_converted(self) -> None:
        assert "/faqs/bar" in body(fmt("[x](https://faqs.ankiweb.net/bar.html)"))

    def test_sm2_faq_link_converted(self) -> None:
        result = body(
            fmt(
                "SuperMemo algorithm called [SM-2](https://faqs.ankiweb.net/what-spaced-repetition-algorithm)"
            )
        )
        assert (
            "SuperMemo algorithm called [SM-2](/faqs/what-spaced-repetition-algorithm)"
            in result
        )

    def test_ankimobile_domain_converted(self) -> None:
        assert "/ankimobile/intro" in body(
            fmt("[x](https://docs.ankimobile.net/intro.html)")
        )

    def test_addon_docs_domain_converted(self) -> None:
        result = body(fmt("[x](https://addon-docs.ankiweb.net/intro.html)"))
        assert "/addons/intro" in result

    def test_anchor_preserved_after_conversion(self) -> None:
        assert "/manual/foo#section" in body(
            fmt("[x](https://docs.ankiweb.net/foo.html#section)")
        )

    def test_language_prefix_prepended(self) -> None:
        result = body(fmt("[x](https://docs.ankiweb.net/foo.html)", lang="ar"))
        assert "/ar/manual/foo" in result

    def test_autolink_url_also_converted(self) -> None:
        # Regression: suffix regex was eating ](url) and leaving href unconverted.
        result = body(
            fmt(
                "<https://docs.ankiweb.net/templates/fields.html#text-to-speech-for-individual-fields>",
                lang="ar",
            )
        )
        assert (
            "/ar/manual/templates/fields#text-to-speech-for-individual-fields" in result
        )
        assert "docs.ankiweb.net" not in result

    def test_unrecognised_domain_not_converted(self) -> None:
        assert "example.com/foo.html" in body(fmt("[x](https://example.com/foo.html)"))


# ===========================================================================
# format_page — toc comment removal
# ===========================================================================


class TestTocRemoval:
    def test_toc_comment_removed(self) -> None:
        assert "toc" not in body(fmt("<!-- toc -->\n\nBody."))

    def test_toc_comment_case_insensitive(self) -> None:
        assert "TOC" not in body(fmt("<!-- TOC -->\n\nBody."))


# ===========================================================================
# format_page — indented code blocks (angle brackets & braces inside)
# ===========================================================================


class TestIndentedCodeBlocks:
    def test_angle_brackets_not_escaped_in_indented_block(self) -> None:
        assert ">>> text" in body(fmt("\t>>> text"))

    def test_braces_escaped_in_indented_block(self) -> None:
        assert "{{field}}" in body(fmt("    {{field}}"))

    def test_dollars_escaped_in_indented_block(self) -> None:
        assert "$1.00" in body(fmt("    $1.00"))
