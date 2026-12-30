# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from types import ModuleType

import pytest
from pytest import MonkeyPatch

ROOT = Path(__file__).resolve().parents[2]


def load_normalize_module() -> ModuleType:
    path = ROOT / "tools/ci/normalize_mtimes.py"
    spec = importlib.util.spec_from_file_location("normalize_mtimes", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


normalize_mtimes = load_normalize_module()


def test_pin_node_modules_outputs_uses_out_paths(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    runner = tmp_path / "out/rust/ci/runner.exe"
    runner.parent.mkdir(parents=True)
    runner.write_text("runner", encoding="utf-8")
    os.utime(runner, (1000, 1000))

    marker = tmp_path / "out/node_modules/.marker"
    marker.parent.mkdir(parents=True)
    marker.write_text("marker", encoding="utf-8")
    bin_tool = tmp_path / "out/node_modules/.bin/dprint.cmd"
    bin_tool.parent.mkdir(parents=True)
    bin_tool.write_text("tool", encoding="utf-8")

    root_marker = tmp_path / "node_modules/marker"
    root_marker.parent.mkdir(parents=True)
    root_marker.write_text("root marker", encoding="utf-8")
    os.utime(root_marker, (1, 1))

    (tmp_path / "out/build.ninja").write_text(
        "build $builddir\\node_modules\\.marker: YarnInstall "
        "$builddir\\rust\\ci\\runner.exe\n",
        encoding="utf-8",
    )

    normalize_mtimes.pin_node_modules_outputs()

    expected = 1001
    assert marker.stat().st_mtime == expected
    assert bin_tool.stat().st_mtime == expected
    assert root_marker.stat().st_mtime == 1


def test_pending_manifest_promotes_only_on_request(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    pending = tmp_path / "out/source-tree-manifest.pending.json"
    manifest = tmp_path / "out/source-tree-manifest.json"
    legacy_manifest = tmp_path / "out/.source-tree-manifest.json"
    pending.parent.mkdir(parents=True)
    pending.write_text('{"a.rs":"123"}', encoding="utf-8")

    normalize_mtimes.promote_manifest()

    assert not pending.exists()
    assert manifest.read_text(encoding="utf-8") == '{"a.rs":"123"}'
    assert legacy_manifest.read_text(encoding="utf-8") == '{"a.rs":"123"}'


def test_clean_working_tree_check_accepts_clean_and_rejects_dirty(
    monkeypatch: MonkeyPatch,
) -> None:
    monkeypatch.setattr(normalize_mtimes, "git", lambda *args, **kwargs: b"")
    normalize_mtimes.ensure_clean_working_tree()

    monkeypatch.setattr(
        normalize_mtimes, "git", lambda *args, **kwargs: b" M file.py\n"
    )
    with pytest.raises(SystemExit, match="clean working tree"):
        normalize_mtimes.ensure_clean_working_tree()
