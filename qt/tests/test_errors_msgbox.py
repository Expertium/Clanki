# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import gc
import weakref

from aqt import errors
from aqt.qt import QMessageBox


def test_init_message_box_keeps_module_global_reference(qapp) -> None:
    previous = errors._mbox
    errors._mbox = None
    try:
        mbox = errors._init_message_box("error text", "debug info")
        assert errors._mbox is mbox
        assert isinstance(mbox, QMessageBox)

        # The non-modal dialog must stay alive through the module global, even
        # after the caller drops its local reference.
        ref = weakref.ref(mbox)
        del mbox
        gc.collect()
        assert ref() is errors._mbox
    finally:
        current = errors._mbox
        errors._mbox = previous
        if current is not None:
            current.close()
            current.deleteLater()
