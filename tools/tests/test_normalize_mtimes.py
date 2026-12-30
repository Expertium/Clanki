# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import importlib.util
import json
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


def test_stage_manifest_writes_pending_only(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(normalize_mtimes, "tracked_tree", lambda: {"a.py": "1"})

    normalize_mtimes.stage_manifest()

    assert (
        normalize_mtimes.PENDING_MANIFEST.read_text(encoding="utf-8") == '{"a.py":"1"}'
    )
    assert not normalize_mtimes.MANIFEST.exists()


def test_change_flags_only_marks_python_and_docs_changes_as_output_neutral() -> None:
    python_change = normalize_mtimes.change_flags(
        {"pylib/anki/collection.py", "tools/ci/normalize_mtimes.py"}, True
    )
    assert python_change == {"source-changed": True, "outputs-changed": False}

    unchanged = normalize_mtimes.change_flags(set(), True)
    assert unchanged == {"source-changed": False, "outputs-changed": False}

    for path in (
        "rslib/src/lib.rs",
        "proto/anki/scheduler.proto",
        "ftl/core/collection.ftl",
        "ts/lib/components/Foo.svelte",
        "qt/aqt/data/web/index.html",
        "Cargo.lock",
        "pyproject.toml",
    ):
        flags = normalize_mtimes.change_flags({path}, True)
        assert flags == {"source-changed": True, "outputs-changed": True}, path

    no_previous = normalize_mtimes.change_flags(set(), False)
    assert no_previous == {"source-changed": True, "outputs-changed": True}


def test_load_previous_prefers_manifest_restored_with_build_outputs(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    visible = tmp_path / "out/source-tree-manifest.json"
    legacy = tmp_path / "out/.source-tree-manifest.json"
    ci_manifest = tmp_path / "ci-manifest/source-tree-manifest.json"
    for path, value in (
        (visible, '{"visible":1}'),
        (legacy, '{"legacy":1}'),
        (ci_manifest, '{"ci":1}'),
    ):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")

    assert normalize_mtimes.load_previous() == ({"visible": 1}, "visible")

    visible.unlink()
    assert normalize_mtimes.load_previous() == ({"legacy": 1}, "legacy")

    legacy.unlink()
    assert normalize_mtimes.load_previous() == ({"ci": 1}, "ci")


def test_stage_manifest_writes_pending_tree_without_mtimes(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    tree = {"pylib/anki/collection.py": "123"}
    monkeypatch.setattr(normalize_mtimes, "tracked_tree", lambda: tree)

    normalize_mtimes.stage_manifest()

    assert (
        json.loads(normalize_mtimes.PENDING_MANIFEST.read_text(encoding="utf-8"))
        == tree
    )
    assert not normalize_mtimes.MANIFEST.exists()


def test_classify_writes_outputs_changed_and_source_changed(
    monkeypatch: MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    previous = {"pylib/anki/collection.py": "old"}
    current = {"pylib/anki/collection.py": "new"}
    monkeypatch.setattr(normalize_mtimes, "tracked_tree", lambda: current)
    monkeypatch.setattr(
        normalize_mtimes, "load_previous", lambda: (previous, "visible")
    )
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    normalize_mtimes.classify()

    assert output.read_text(encoding="utf-8") == (
        "source-changed=true\noutputs-changed=false\n"
    )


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
