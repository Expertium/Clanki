#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Run pytest tests in parallel with coverage, then combine the data.

Collects the test node ids, splits them into balanced groups so large test
suites finish faster on CI runners, runs each group in its own coverage
process, and merges the per-process data with `coverage combine`. Every test
still runs exactly once under coverage.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import TextIO

HELPER = Path(__file__).with_name("coverage_pytest.py")


def clone_briefcase_seed(seed: Path, home: Path) -> None:
    if seed.is_dir():
        shutil.copytree(seed, home, dirs_exist_ok=True)


def merge_briefcase_seed(home: Path, seed: Path) -> None:
    if home.is_dir() and any(home.rglob("*")):
        shutil.copytree(home, seed, dirs_exist_ok=True)


# Relative costs of tests that build or package a real installer with
# briefcase. A normal test takes roughly 0.1s, so these get a larger weight to
# keep one worker from dominating the run.
SLOW_TEST_WEIGHTS = {
    "test_build_and_package": 1450,
    "test_compile_fails_loudly": 30,
    "test_the_backends_replay_runs_the_day_loop_as_pythons_does[instant]": 70,
}
DEFAULT_TEST_WEIGHT = 1


def collect_node_ids(tests: Path) -> list[str]:
    env = os.environ.copy()
    env["PYTHONPATH"] = os.pathsep.join([str(HELPER.parent), env.get("PYTHONPATH", "")])
    result = subprocess.run(
        [
            sys.executable,
            str(HELPER),
            "--collect-only",
            "-q",
            "--rootdir",
            os.getcwd(),
            str(tests),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        env=env,
        check=False,
    )
    if result.returncode != 0:
        sys.stdout.write(result.stdout)
        sys.stderr.write(result.stderr)
        raise SystemExit(result.returncode)
    node_ids = [
        line.strip()
        for line in result.stdout.splitlines()
        if "::" in line and not line.startswith((" ", "\t", "="))
    ]
    if not node_ids:
        sys.stderr.write(result.stdout)
        sys.stderr.write(result.stderr)
        raise SystemExit("pytest collected no tests")
    return node_ids


def exclude_tests(node_ids: list[str], excluded: list[str]) -> list[str]:
    excluded_names = set(excluded)
    return [
        node_id
        for node_id in node_ids
        if node_id.rsplit("::", 1)[-1].split("[", 1)[0] not in excluded_names
    ]


def test_weight(node_id: str) -> int:
    leaf = node_id.rsplit("::", 1)[-1]
    return SLOW_TEST_WEIGHTS.get(
        leaf,
        SLOW_TEST_WEIGHTS.get(leaf.split("[", 1)[0], DEFAULT_TEST_WEIGHT),
    )


def partition(node_ids: list[str], jobs: int) -> list[list[str]]:
    count = min(jobs, len(node_ids))
    groups: list[list[tuple[int, str]]] = [[] for _ in range(count)]
    weighted: list[tuple[int, str, int]] = []
    defaults: list[tuple[int, str]] = []
    for index, node_id in enumerate(node_ids):
        weight = test_weight(node_id)
        if weight > DEFAULT_TEST_WEIGHT:
            weighted.append((index, node_id, weight))
        else:
            defaults.append((index, node_id))
    loads = [0] * count
    for index, node_id, weight in sorted(
        weighted, key=lambda item: (-item[2], item[0])
    ):
        target = min(range(count), key=lambda i: (loads[i], i))
        groups[target].append((index, node_id))
        loads[target] += weight
    total_weight = sum(loads) + len(defaults)
    target_weight = total_weight / count
    capacities = [max(0.0, target_weight - load) for load in loads]
    eligible = [i for i in range(count) if capacities[i] > 0]
    if not eligible:
        eligible = list(range(count))
        capacities = [1.0] * count
    assigned = [0] * count
    for index, node_id in defaults:
        target = min(eligible, key=lambda i: (assigned[i] / capacities[i], i))
        groups[target].append((index, node_id))
        assigned[target] += 1
    # test_i18n changes the process language; keep it after tests that assume English.
    return [
        [
            node_id
            for _, node_id in sorted(
                group,
                key=lambda item: ("test_i18n.py::" in item[1], item[0]),
            )
        ]
        for group in groups
    ]


def worker_command(
    node_ids: list[str],
    payload_file: Path,
    source: str,
    data_file: Path,
) -> list[str]:
    payload_file.write_text(json.dumps(node_ids), encoding="utf-8")
    return [
        sys.executable,
        "-m",
        "coverage",
        "run",
        "--parallel-mode",
        f"--source={source}",
        f"--data-file={data_file}",
        str(HELPER),
        str(payload_file),
    ]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tests", type=Path, required=True)
    parser.add_argument("--source", required=True)
    parser.add_argument("--data-file", type=Path, required=True)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("--exclude-test", action="append", default=[])
    args = parser.parse_args()

    base = args.data_file
    base.parent.mkdir(parents=True, exist_ok=True)
    for stale in base.parent.glob(base.name + "*"):
        if stale.is_file():
            stale.unlink()

    node_ids = exclude_tests(collect_node_ids(args.tests), args.exclude_test)
    groups = partition(node_ids, args.jobs)
    base_env = os.environ.copy()
    base_env["PYTHONPATH"] = os.pathsep.join(
        [str(HELPER.parent), base_env.get("PYTHONPATH", "")]
    )

    with tempfile.TemporaryDirectory(dir=base.parent) as tmp:
        tmp_path = Path(tmp)
        handles: list[TextIO] = []
        processes: list[tuple[int, list[str], subprocess.Popen[str], Path, Path]] = []
        seed_env = os.environ.get("BRIEFCASE_CACHE_SEED")
        briefcase_seed = Path(seed_env).resolve() if seed_env else None
        for worker, group in enumerate(groups, start=1):
            payload = tmp_path / f"worker-{worker}.json"
            output_path = tmp_path / f"worker-{worker}.log"
            output_handle: TextIO = output_path.open("w", encoding="utf-8")
            handles.append(output_handle)
            # Briefcase downloads tools and support packages into its home
            # directory. Give each worker its own so parallel installer tests
            # do not race on a shared download, seeded from the restored CI
            # cache when available.
            briefcase_home = tmp_path / f"briefcase-{worker}"
            briefcase_home.mkdir()
            if briefcase_seed is not None:
                clone_briefcase_seed(briefcase_seed, briefcase_home)
            env = base_env.copy()
            env["BRIEFCASE_HOME"] = str(briefcase_home)
            command = worker_command(group, payload, args.source, base)
            process = subprocess.Popen(
                command,
                stdout=output_handle,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            processes.append((worker, group, process, output_path, briefcase_home))

        failed = False
        for worker, group, process, output_path, briefcase_home in processes:
            returncode = process.wait()
            output = output_path.read_text(encoding="utf-8", errors="replace")
            if returncode != 0:
                failed = True
                print(f"=== worker {worker} failed ({len(group)} tests) ===")
                print(output)
            elif output.strip():
                print(
                    f"worker {worker} ({len(group)} tests): {output.strip().splitlines()[-1]}"
                )
            if briefcase_seed is not None and returncode == 0:
                merge_briefcase_seed(briefcase_home, briefcase_seed)
        for handle in handles:
            handle.close()
        if failed:
            return 1

    combine = subprocess.run(
        [
            sys.executable,
            "-m",
            "coverage",
            "combine",
            f"--data-file={base}",
            str(base.parent),
        ],
        capture_output=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    if combine.returncode != 0:
        sys.stdout.write(combine.stdout)
        sys.stderr.write(combine.stderr)
        return combine.returncode
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
