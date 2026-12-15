# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
from __future__ import annotations

# ruff: noqa: F401
import copy
import time
from collections.abc import Generator, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Union

import aqt
import aqt.browser
from anki.cards import CardId
from anki.collection import BrowserColumns as Columns
from anki.collection import BrowserRow
from anki.notes import NoteId
from aqt import colors
from aqt.qt import QColor
from aqt.utils import tr

Column = Columns.Column
ItemId = Union[CardId, NoteId]
ItemList = Union[Sequence[CardId], Sequence[NoteId]]


@dataclass
class SearchContext:
    search: str
    browser: aqt.browser.Browser
    order: bool | str | Column = True
    reverse: bool = False
    addon_metadata: dict | None = None
    # if set, provided ids will be used instead of the regular search
    ids: Sequence[ItemId] | None = None


class Cell:
    def __init__(
        self, text: str, is_rtl: bool, elide_mode: BrowserRow.Cell.TextElideMode.V
    ) -> None:
        self.text: str = text
        self.is_rtl: bool = is_rtl
        self.elide_mode: aqt.Qt.TextElideMode = backend_elide_mode_to_aqt_elide_mode(
            elide_mode
        )


class CellRow:
    is_disabled: bool = False

    def __init__(
        self,
        cells: Generator[tuple[str, bool, BrowserRow.Cell.TextElideMode.V], None, None],
        color: BrowserRow.Color.V,
        font_name: str,
        font_size: int,
    ) -> None:
        self.refreshed_at: float = time.time()
        self.cells: tuple[Cell, ...] = tuple(Cell(*cell) for cell in cells)
        self.color: dict[str, str] | None = backend_color_to_aqt_color(color)
        self.font_name: str = font_name or "arial"
        self.font_size: int = font_size if font_size > 0 else 12

    def is_stale(self, threshold: float) -> bool:
        return self.refreshed_at < threshold

    @staticmethod
    def generic(length: int, cell_text: str) -> CellRow:
        return CellRow(
            ((cell_text, False, BrowserRow.Cell.ElideRight) for cell in range(length)),
            BrowserRow.COLOR_DEFAULT,
            "arial",
            12,
        )

    @staticmethod
    def placeholder(length: int) -> CellRow:
        return CellRow.generic(length, "...")

    @staticmethod
    def disabled(length: int, cell_text: str) -> CellRow:
        row = CellRow.generic(length, cell_text)
        row.is_disabled = True
        return row


_ELIDE_MODES = {
    BrowserRow.Cell.ElideLeft: aqt.Qt.TextElideMode.ElideLeft,
    BrowserRow.Cell.ElideMiddle: aqt.Qt.TextElideMode.ElideMiddle,
    BrowserRow.Cell.ElideNone: aqt.Qt.TextElideMode.ElideNone,
}

_BROWSER_COLORS = {
    BrowserRow.COLOR_MARKED: colors.STATE_MARKED,
    BrowserRow.COLOR_SUSPENDED: colors.STATE_SUSPENDED,
    BrowserRow.COLOR_BURIED: colors.STATE_BURIED,
    BrowserRow.COLOR_FLAG_RED: colors.FLAG_1,
    BrowserRow.COLOR_FLAG_ORANGE: colors.FLAG_2,
    BrowserRow.COLOR_FLAG_GREEN: colors.FLAG_3,
    BrowserRow.COLOR_FLAG_BLUE: colors.FLAG_4,
    BrowserRow.COLOR_FLAG_PINK: colors.FLAG_5,
    BrowserRow.COLOR_FLAG_TURQUOISE: colors.FLAG_6,
    BrowserRow.COLOR_FLAG_PURPLE: colors.FLAG_7,
}


def backend_elide_mode_to_aqt_elide_mode(
    elide_mode: BrowserRow.Cell.TextElideMode.V,
) -> aqt.Qt.TextElideMode:
    return _ELIDE_MODES.get(elide_mode, aqt.Qt.TextElideMode.ElideRight)


def backend_color_to_aqt_color(color: BrowserRow.Color.V) -> dict[str, str] | None:
    return adjusted_bg_color(_BROWSER_COLORS.get(color))


def adjusted_bg_color(color: dict[str, str] | None) -> dict[str, str] | None:
    if not color:
        return None
    adjusted_color = copy.copy(color)
    adjusted_color["light"] = QColor(color["light"]).lighter(150).name()
    adjusted_color["dark"] = QColor(color["dark"]).darker(150).name()
    return adjusted_color


from .model import DataModel
from .state import CardState, ItemState, NoteState
from .table import StatusDelegate, Table
