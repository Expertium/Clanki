#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Run pytest after priming the anki package import order.

Some test modules import `anki.decks` first, which hits a pre-existing circular
import between `anki.cards`, `anki.collection` and `anki.hooks_gen`. Importing
`anki.collection` first avoids it when tests run in a fresh process.
"""

from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path

import pytest


def main() -> int:
    importlib.import_module("anki.collection")
    if len(sys.argv) == 2 and sys.argv[1].endswith(".json"):
        args = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    else:
        args = sys.argv[1:]
    return int(pytest.main(["-p", "no:cacheprovider", *args]))


if __name__ == "__main__":
    raise SystemExit(main())
