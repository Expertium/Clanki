# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from aqt import qt


def test_minimum_qt_version_boundary() -> None:
    assert not qt.qt_version_supported(6, 3)
    assert qt.qt_version_supported(6, 4)
    assert qt.qt_version_supported(6, 9)
