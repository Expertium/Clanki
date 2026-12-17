# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Qt form modules, imported the first time a caller touches them."""

from __future__ import annotations

import importlib
from typing import TYPE_CHECKING, Any

__all__ = [
    "about",
    "addcards",
    "addfield",
    "addmodel",
    "addonconf",
    "addons",
    "browser",
    "browserdisp",
    "browseropts",
    "changemodel",
    "clayout_top",
    "customstudy",
    "dconf",
    "debug",
    "editcurrent",
    "edithtml",
    "emptycards",
    "exporting",
    "fields",
    "filtered_deck",
    "finddupes",
    "findreplace",
    "forget",
    "getaddons",
    "main",
    "modelopts",
    "models",
    "preferences",
    "preview",
    "profiles",
    "progress",
    "reposition",
    "setgroup",
    "setlang",
    "stats",
    "studydeck",
    "synclog",
    "taglimit",
    "template",
    "widgets",
]

if TYPE_CHECKING:
    from . import (
        about,
        addcards,
        addfield,
        addmodel,
        addonconf,
        addons,
        browser,
        browserdisp,
        browseropts,
        changemodel,
        clayout_top,
        customstudy,
        dconf,
        debug,
        editcurrent,
        edithtml,
        emptycards,
        exporting,
        fields,
        filtered_deck,
        finddupes,
        findreplace,
        forget,
        getaddons,
        main,
        modelopts,
        models,
        preferences,
        preview,
        profiles,
        progress,
        reposition,
        setgroup,
        setlang,
        stats,
        studydeck,
        synclog,
        taglimit,
        template,
        widgets,
    )


def __getattr__(name: str) -> Any:
    if name in __all__:
        module = importlib.import_module(f"{__name__}.{name}")
        globals()[name] = module
        return module
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
