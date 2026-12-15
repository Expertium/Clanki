# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from tests.shared import getEmptyCol


def test_apply_custom_filters_mixed_nodes(monkeypatch):
    from typing import cast

    from anki import hooks
    from anki.template import (
        TemplateRenderContext,
        TemplateReplacement,
        apply_custom_filters,
    )

    def field_filter(text, field_name, filter_name, ctx):
        return f"{text}-{filter_name}"

    def run_filter(name, text, arg1, fields, field_name, arg2):
        return f"{text}!"

    monkeypatch.setattr(hooks, "field_filter", field_filter)
    monkeypatch.setattr(hooks, "runFilter", run_filter)

    class FakeNote:
        def items(self):
            return []

    class FakeContext:
        def note(self):
            return FakeNote()

    front = TemplateReplacement("FrontSide", "unused", [])
    other = TemplateReplacement("Other", "x", ["custom"])
    nodes: list[str | TemplateReplacement] = ["a", front, other, "b"]

    assert (
        apply_custom_filters(
            nodes,
            cast(TemplateRenderContext, FakeContext()),
            front_side="front",
        )
        == "afrontx-custom!b"
    )
    assert front.current_text == "front"


def test_deferred_frontside():
    col = getEmptyCol()
    m = col.models.current()
    m["tmpls"][0]["qfmt"] = "{{custom:Front}}"
    col.models.save(m)

    note = col.newNote()
    note["Front"] = "xxtest"
    note["Back"] = ""
    col.addNote(note)

    assert "xxtest" in note.cards()[0].answer()
