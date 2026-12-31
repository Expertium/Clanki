# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

from pathlib import Path

import pytest

from aqt import profiles
from aqt.profiles import VideoDriver


def test_default_video_driver_is_software_on_windows(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(profiles, "is_win", True)

    assert VideoDriver.default_for_platform() == VideoDriver.Software


def test_saved_video_driver_overrides_windows_default(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(profiles, "is_win", True)
    manager = profiles.ProfileManager.__new__(profiles.ProfileManager)
    manager.base = str(tmp_path)
    (tmp_path / "gldriver6").write_text(VideoDriver.Direct3D.value, encoding="utf8")

    assert manager.video_driver() == VideoDriver.Direct3D
