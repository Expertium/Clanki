# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import pytest

from aqt import qt


def test_minimum_qt_version_boundary() -> None:
    with pytest.raises(Exception) as exc_info:
        qt.require_supported_qt_version(6, 3)
    assert str(exc_info.value) == "Anki does not support your Qt version."
    qt.require_supported_qt_version(6, 4)
