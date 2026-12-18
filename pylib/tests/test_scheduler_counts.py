# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from anki.decks import DEFAULT_DECK_ID


def test_counts_does_not_compute_answer_states(col, basic_note, monkeypatch):
    assert col.sched._is_finished() is True

    col.add_note(basic_note, DEFAULT_DECK_ID)

    def fail_answer_states():
        # Stands in for a backend failure while computing answer states, such
        # as broken FSRS parameters for the top card.
        raise RuntimeError("answer states cannot be computed")

    monkeypatch.setattr(col.sched, "get_queued_cards", fail_answer_states)

    assert col.sched.counts() == (1, 0, 0)
    assert col.sched._is_finished() is False
