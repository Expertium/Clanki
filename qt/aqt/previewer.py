# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Legacy alias for aqt.browser.previewer."""

from __future__ import annotations

import importlib
import sys

sys.modules[__name__] = importlib.import_module("aqt.browser.previewer")
