# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import os

import pytest

from aqt import LOW_MEMORY_WEBENGINE_FLAGS, add_webengine_chromium_flags


def test_low_memory_webengine_flags() -> None:
    assert set(LOW_MEMORY_WEBENGINE_FLAGS) == {
        "--disable-gpu",
        "--process-per-site",
    }


@pytest.mark.parametrize(
    "existing, expected",
    [
        (None, "--process-per-site --disable-gpu"),
        (
            "--remote-debugging-port=40001",
            "--remote-debugging-port=40001 --process-per-site --disable-gpu",
        ),
        ("--disable-gpu", "--disable-gpu --process-per-site"),
    ],
)
def test_add_webengine_chromium_flags(
    monkeypatch: pytest.MonkeyPatch, existing: str | None, expected: str
) -> None:
    if existing is None:
        # Record the absence so teardown removes the variable the test sets.
        monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", "")
        monkeypatch.delenv("QTWEBENGINE_CHROMIUM_FLAGS")
    else:
        monkeypatch.setenv("QTWEBENGINE_CHROMIUM_FLAGS", existing)

    add_webengine_chromium_flags(*LOW_MEMORY_WEBENGINE_FLAGS)

    assert os.environ["QTWEBENGINE_CHROMIUM_FLAGS"] == expected
