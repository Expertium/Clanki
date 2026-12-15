# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import pytest

from anki.collection import Collection
from anki.notes import Note
from tests.shared import getEmptyCol


@pytest.fixture
def col() -> Collection:
    return getEmptyCol()


@pytest.fixture
def basic_note(col: Collection) -> Note:
    model = col.models.by_name("Basic")
    note = col.new_note(model)
    note["Front"] = "f"
    note["Back"] = "b"
    return note
