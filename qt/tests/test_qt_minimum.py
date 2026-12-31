# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import os
import subprocess
import sys


def _env() -> dict[str, str]:
    return {
        **os.environ,
        "PYTHONPATH": os.pathsep.join(p for p in sys.path if isinstance(p, str) and p),
    }


def _import_qt_with_minor(minor: int) -> str:
    code = (
        "from PyQt6 import QtCore\n"
        f"QtCore.QLibraryInfo.version = staticmethod(lambda: QtCore.QVersionNumber(6, {minor}))\n"
        "try:\n"
        "    import aqt.qt\n"
        "except Exception as err:\n"
        "    print(str(err))\n"
        "else:\n"
        "    print('ok')\n"
    )
    out = subprocess.run(
        [sys.executable, "-c", code],
        check=True,
        capture_output=True,
        text=True,
        env=_env(),
    )
    return out.stdout.strip()


def test_minimum_qt_version_is_enforced_on_import() -> None:
    assert _import_qt_with_minor(3) == "Anki does not support your Qt version."
    assert _import_qt_with_minor(4) == "ok"
