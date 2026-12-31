# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType, SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
COVERAGE_DIR = ROOT / "tools/coverage"


def load_tool(name: str, filename: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, COVERAGE_DIR / filename)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


coverage_parallel = load_tool("coverage_parallel", "coverage-parallel.py")
coverage_pytest = load_tool("coverage_pytest", "coverage_pytest.py")


def test_partition_runs_each_test_once() -> None:
    node_ids = [
        "qt/tests/test_a.py::test_one",
        "qt/tests/test_b.py::test_two",
        "qt/tests/test_i18n.py::test_language",
        "qt/tests/test_c.py::test_three",
    ]
    groups = coverage_parallel.partition(node_ids, jobs=2)

    assert sorted(node_id for group in groups for node_id in group) == sorted(node_ids)
    assert all(group for group in groups)
    i18n_group = next(
        group for group in groups if any("test_i18n.py" in item for item in group)
    )
    assert "test_i18n.py::test_language" in i18n_group[-1]


def test_partition_balances_slow_tests() -> None:
    heavy_tests = [
        "qt/tests/test_installer.py::test_build_and_package",
        "qt/tests/test_installer.py::test_compile_fails_loudly",
        "pylib/tests/test_schedv2.py::test_the_backends_replay_runs_the_day_loop_as_pythons_does[instant]",
    ]
    light_tests = [f"qt/tests/test_many.py::test_{index}" for index in range(30)]
    groups = coverage_parallel.partition(heavy_tests + light_tests, jobs=3)

    groups_with_heavy = [
        index
        for index, group in enumerate(groups)
        if any(item in heavy_tests for item in group)
    ]
    assert len(groups_with_heavy) == 3
    assert len(set(groups_with_heavy)) == 3
    assert coverage_parallel.test_weight(heavy_tests[0]) == 1450
    assert coverage_parallel.test_weight(heavy_tests[1]) == 30
    assert coverage_parallel.test_weight(light_tests[0]) == 1


def test_partition_spreads_early_tests_across_workers() -> None:
    heavy = "pylib/tests/test_schedv2.py::test_the_backends_replay_runs_the_day_loop_as_pythons_does[instant]"
    node_ids = [heavy] + [
        f"qt/tests/test_many.py::test_{index}" for index in range(400)
    ]
    groups = coverage_parallel.partition(node_ids, jobs=4)

    assert sorted(node_id for group in groups for node_id in group) == sorted(node_ids)
    early = {f"test_{index}" for index in range(10)}
    assert all(
        any(item.rsplit("::", 1)[-1] in early for item in group) for group in groups
    )


def test_exclude_tests_removes_parameterized_match() -> None:
    node_ids = [
        "qt/tests/test_a.py::test_keep",
        "qt/tests/test_installer.py::test_build_and_package",
        "qt/tests/test_a.py::test_build_and_package[slow]",
    ]
    assert coverage_parallel.exclude_tests(node_ids, ["test_build_and_package"]) == [
        "qt/tests/test_a.py::test_keep"
    ]


def test_collect_node_ids_filters_pytest_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stdout = "qt/tests/test_a.py::test_one\nqt/tests/test_a.py::test_two\n====== 2 passed ======\n"
    calls: list[list[str]] = []

    def fake_run(command: list[str], **kwargs: object) -> SimpleNamespace:
        calls.append(command)
        return SimpleNamespace(returncode=0, stdout=stdout, stderr="")

    monkeypatch.setattr(coverage_parallel.subprocess, "run", fake_run)
    node_ids = coverage_parallel.collect_node_ids(Path("qt/tests/test_a.py"))

    assert node_ids == ["qt/tests/test_a.py::test_one", "qt/tests/test_a.py::test_two"]
    assert calls and "--collect-only" in calls[0]
    assert calls[0][1] == str(COVERAGE_DIR / "coverage_pytest.py")


def test_collect_node_ids_rejects_empty_collection(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        coverage_parallel.subprocess,
        "run",
        lambda command, **kwargs: SimpleNamespace(
            returncode=0, stdout="no tests ran\n", stderr=""
        ),
    )
    with pytest.raises(SystemExit, match="pytest collected no tests"):
        coverage_parallel.collect_node_ids(Path("missing"))


def test_coverage_pytest_reads_json_payload(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    node_ids = ["qt/tests/test_a.py::test_one"]
    payload = tmp_path / "payload.json"
    payload.write_text(json.dumps(node_ids), encoding="utf-8")
    imported: list[str] = []
    recorded: list[list[str]] = []
    monkeypatch.setattr(coverage_pytest.importlib, "import_module", imported.append)

    def record_pytest_args(args: list[str]) -> int:
        recorded.append(args)
        return 3

    monkeypatch.setattr(coverage_pytest.pytest, "main", record_pytest_args)
    monkeypatch.setattr(sys, "argv", ["coverage_pytest.py", str(payload)])

    assert coverage_pytest.main() == 3
    assert imported == ["anki.collection"]
    assert recorded == [["-p", "no:cacheprovider", "qt/tests/test_a.py::test_one"]]


def run_merge(output_dir: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            sys.executable,
            str(COVERAGE_DIR / "merge-rust-lcov.py"),
            str(output_dir),
            *args,
        ],
        capture_output=True,
        check=False,
        text=True,
    )


def test_merge_rust_lcov_combines_shards(tmp_path: Path) -> None:
    shard_one = tmp_path / "shard-1.info"
    shard_two = tmp_path / "shard-2.info"
    shard_one.write_text(
        "SF:lib/foo.rs\nFN:1,foo\nFNDA:1,foo\nDA:1,1\nDA:2,0\n"
        "BRDA:2,0,0,1\nBRDA:2,0,1,-\nend_of_record\n",
        encoding="utf-8",
    )
    shard_two.write_text(
        "SF:lib/foo.rs\nFN:1,foo\nFNDA:0,foo\nDA:1,0\nDA:2,1\n"
        "BRDA:2,0,0,0\nBRDA:2,0,1,1\nend_of_record\n",
        encoding="utf-8",
    )
    result = run_merge(tmp_path / "out", str(shard_one), str(shard_two))
    assert result.returncode == 0, result.stderr
    lcov = (tmp_path / "out/lcov.info").read_text(encoding="utf-8")
    assert "DA:1,1" in lcov and "DA:2,1" in lcov
    assert "FNDA:1,foo" in lcov and "FNH:1" in lcov
    assert "BRDA:2,0,0,1" in lcov and "BRDA:2,0,1,1" in lcov
    summary = json.loads((tmp_path / "out/coverage-summary.json").read_text())
    lines = summary["data"][0]["totals"]["lines"]
    assert lines == {"count": 2, "covered": 2, "percent": 100.0}


def test_merge_rust_lcov_accumulates_repeated_file_sections(
    tmp_path: Path,
) -> None:
    shard = tmp_path / "shard-1.info"
    shard.write_text(
        "SF:lib/foo.rs\nFN:1,foo\nFNDA:1,foo\nDA:1,1\n"
        "BRDA:1,0,0,1\nend_of_record\n"
        "SF:lib/foo.rs\nFN:1,foo\nFNDA:2,foo\nDA:1,3\n"
        "BRDA:1,0,0,2\nend_of_record\n",
        encoding="utf-8",
    )
    result = run_merge(tmp_path / "out", str(shard))
    assert result.returncode == 0, result.stderr
    lcov = (tmp_path / "out/lcov.info").read_text(encoding="utf-8")
    assert lcov.count("SF:lib/foo.rs") == 1
    assert "DA:1,4" in lcov
    assert "FNDA:3,foo" in lcov
    assert "BRDA:1,0,0,3" in lcov


@pytest.mark.parametrize(
    "covered,total,fail_under,expected_code",
    [(32, 50, 64.0, 0), (31, 50, 64.0, 1), (1, 2, 50.0, 0)],
)
def test_merge_rust_lcov_enforces_threshold(
    tmp_path: Path, covered: int, total: int, fail_under: float, expected_code: int
) -> None:
    records = [
        f"DA:{line},{1 if line <= covered else 0}" for line in range(1, total + 1)
    ]
    shard_one = tmp_path / "shard-1.info"
    shard_one.write_text(
        "SF:lib/foo.rs\n" + "\n".join(records) + "\nend_of_record\n", encoding="utf-8"
    )
    result = run_merge(
        tmp_path / "out", str(shard_one), "--fail-under-lines", str(fail_under)
    )
    assert result.returncode == expected_code, result.stderr
    assert (tmp_path / "out/coverage-summary.json").exists()
    if expected_code:
        assert "below" in result.stderr


def test_briefcase_seed_is_cloned_and_updated(tmp_path: Path) -> None:
    seed = tmp_path / "seed"
    (seed / "stub").mkdir(parents=True)
    (seed / "stub/stub.zip").write_text("cached", encoding="utf-8")
    home = tmp_path / "home"
    home.mkdir()

    coverage_parallel.clone_briefcase_seed(seed, home)
    assert (home / "stub/stub.zip").read_text(encoding="utf-8") == "cached"
    (home / "support").mkdir()
    (home / "support/new.zip").write_text("new", encoding="utf-8")
    coverage_parallel.merge_briefcase_seed(home, seed)
    assert (seed / "support/new.zip").read_text(encoding="utf-8") == "new"


def test_briefcase_seed_missing_directory_is_ignored(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()
    coverage_parallel.clone_briefcase_seed(tmp_path / "missing", home)
    assert list(home.iterdir()) == []
