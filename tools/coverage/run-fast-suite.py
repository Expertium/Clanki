#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

"""Runs the under-two-minute frontend + backend coverage suite.

Phases:
  1. Fast mocked-state Playwright e2e suite (frontend).
  2. Drift check: every mocked RPC must exist in the real backend and every
     recorded request/reply must decode with the generated protobuf classes.
  3. Vitest frontend unit tests (all on 8+ cores, the coverage-bearing subset
     on 4-core machines to stay inside the two-minute budget).
  4. Rust library unit tests, minus the ten slowest RWKV heavy tests.

Use --with-coverage to also capture frontend line/branch/function coverage and
write the source-mapped report to out/state-coverage-report/.
"""

from __future__ import annotations

import argparse
import glob
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
OUT = ROOT / "out" / "fast-suite"
STATE_COVERAGE_DIR = OUT / "coverage-raw"

# Ten slowest RWKV tests (measured individually). Skipping them keeps the
# remaining 1297 Rust library tests under the two-minute wall-clock budget on
# a 4-core machine. They still run in the regular `cargo test` CI job.
SLOW_RUST_TESTS = [
    "rwkv::tests::bulk_warm_up_matches_sequential",
    "rwkv::tests::a_schema_4_store_upgrades_without_changing_a_state",
    "rwkv::tests::bulk_fast_query_preserves_state_with_small_prediction_delta",
    "rwkv::tests::bulk_warm_up_chunked_calls_match_sequential",
    "rwkv::tests::bulk_warm_up_curve_values_match_sequential_over_a_batch",
    "rwkv::tests::lazy_state_reads_match_resident_predictions",
    "rwkv::tests::curve_sources_rebuild_the_curve_stored_at_each_review",
    "rwkv::tests::a_lazy_session_writes_a_complete_checkpoint_chain",
    "rwkv::tests::bulk_state_only_wavefront_matches_sequential_across_chunks",
    "rwkv::tests::curve_retrievability_from_warm_up_matches_predict_many",
]

# Vitest files that add lines no browser test reaches. On a 4-core machine the
# full Vitest suite takes ~29s; this subset takes ~15s and adds nearly all of
# the union coverage gain. On 8+ cores the runner runs the full Vitest suite.
VITEST_FAST_FILES = [
    "routes/card-info/forgetting-curve.test.ts",
    "routes/graphs/simulator.test.ts",
    "routes/deck-options/lib.test.ts",
    "routes/editor/rich-text-input/data-transfer.test.ts",
    "routes/deck-options/minimum-interval.test.ts",
    "routes/card-info/lib.test.ts",
    "lib/html-filter/index.test.ts",
    "routes/graphs/total-knowledge.test.ts",
]

PHASE_TIMES: dict[str, float] = {}


def effective_cpus() -> int:
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0))
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.GetProcessAffinityMask.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_size_t),
            ctypes.POINTER(ctypes.c_size_t),
        ]
        kernel32.GetProcessAffinityMask.restype = ctypes.c_int
        process_mask = ctypes.c_size_t()
        system_mask = ctypes.c_size_t()
        if kernel32.GetProcessAffinityMask(
            kernel32.GetCurrentProcess(),
            ctypes.byref(process_mask),
            ctypes.byref(system_mask),
        ):
            return max(1, bin(process_mask.value).count("1"))
    return os.cpu_count() or 1


def run_phase(
    name: str,
    cmd: list[str],
    *,
    env: dict[str, str] | None = None,
    cwd: Path = ROOT,
) -> subprocess.CompletedProcess[str]:
    print(f"\n=== {name} ===", flush=True)
    start = time.perf_counter()
    proc = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        check=False,
    )
    elapsed = time.perf_counter() - start
    PHASE_TIMES[name] = elapsed
    if proc.returncode != 0:
        print(proc.stdout[-8000:])
        print(f"FAILED in {elapsed:.1f}s (exit {proc.returncode})", file=sys.stderr)
        sys.exit(proc.returncode)
    print(
        proc.stdout.strip().splitlines()[-1]
        if proc.stdout.strip()
        else f"ok ({elapsed:.1f}s)"
    )
    print(f"{name}: {elapsed:.1f}s", flush=True)
    return proc


def python_for_backend() -> str:
    candidates = [
        ROOT / "out" / "pyenv" / "Scripts" / "python.exe",
        ROOT / "out" / "pyenv" / "bin" / "python",
    ]
    for candidate in candidates:
        if candidate.exists():
            return str(candidate)
    return sys.executable


def find_rust_test_binary() -> str | None:
    profiles = ["debug", "release", "release-lto", "ci"]
    patterns = [
        f"{base}/{profile}/deps/anki-*"
        for base in ("out/rust", "target")
        for profile in profiles
    ]
    candidates: list[Path] = []
    for pattern in patterns:
        for name in glob.glob(str(ROOT / pattern)):
            path = Path(name)
            if not path.is_file():
                continue
            if path.suffix in {".d", ".rlib", ".rmeta"}:
                continue
            if os.name == "nt" and path.suffix != ".exe":
                continue
            if os.name != "nt" and not os.access(path, os.X_OK):
                continue
            candidates.append(path)
    if not candidates:
        return None
    return str(max(candidates, key=lambda p: p.stat().st_mtime))


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--with-coverage", action="store_true")
    parser.add_argument("--workers", type=int, default=None)
    parser.add_argument("--skip-rust", action="store_true")
    parser.add_argument("--skip-state", action="store_true")
    parser.add_argument("--skip-vitest", action="store_true")
    parser.add_argument("--full-vitest", action="store_true")
    args = parser.parse_args()

    cpu_count = effective_cpus()
    state_workers = args.workers or max(4, min(16, cpu_count // 2))
    rust_threads = max(2, min(cpu_count * 4, 16))

    if OUT.exists():
        shutil.rmtree(OUT)
    rpc_dir = OUT / "rpc-logs"
    rpc_dir.mkdir(parents=True)
    if args.with_coverage:
        STATE_COVERAGE_DIR.mkdir(parents=True)

    env = os.environ.copy()
    env.pop("STATE_COVERAGE_DIR", None)
    env.pop("STATE_RPC_LOG", None)
    env["STATE_RPC_LOG"] = str(rpc_dir / "rpc").replace("\\", "/")
    if args.with_coverage:
        env["STATE_COVERAGE_DIR"] = str(STATE_COVERAGE_DIR).replace("\\", "/")

    if not args.skip_state:
        run_phase(
            "state-e2e",
            [
                "node",
                "out/node_modules/playwright/cli.js",
                "test",
                "--config",
                "playwright.state.config.ts",
                "--reporter=line",
                f"--workers={state_workers}",
            ],
            env=env,
        )

        drift_env = os.environ.copy()
        python_paths = [
            str(ROOT / "pylib"),
            str(ROOT / "out" / "pylib"),
            str(ROOT / "qt"),
            str(ROOT / "out" / "qt"),
        ]
        drift_env["PYTHONPATH"] = os.pathsep.join(python_paths)
        drift_proc = run_phase(
            "mock-drift-guard",
            [
                python_for_backend(),
                "tools/coverage/check_mock_drift.py",
                str(rpc_dir / "rpc").replace("\\", "/"),
            ],
            env=drift_env,
        )
        drift_summary = (
            drift_proc.stdout.strip().splitlines()[-1]
            if drift_proc.stdout.strip()
            else ""
        )
        print(f"drift: {drift_summary}")

        if args.with_coverage:
            cov_proc = run_phase(
                "state-coverage-report",
                [
                    "node",
                    "tools/coverage/state-coverage.mjs",
                    str(STATE_COVERAGE_DIR.relative_to(ROOT)).replace("\\", "/"),
                    "out/state-coverage-report",
                ],
            )
            for line in cov_proc.stdout.strip().splitlines()[-3:]:
                print(f"coverage: {line}")

    if not args.skip_vitest:
        run_full_vitest = args.full_vitest or cpu_count >= 8
        vitest_cov_dir = OUT / "vitest-coverage"
        vitest_cmd = [
            "node",
            str(ROOT / "out/node_modules/vitest/vitest.mjs"),
            "run",
        ]
        if args.with_coverage:
            vitest_cmd.extend(
                [
                    "--coverage",
                    "--coverage.reporter=json",
                    f"--coverage.reportsDirectory={str(vitest_cov_dir).replace('\\', '/')}",
                ]
            )
        if not run_full_vitest:
            vitest_cmd.extend(VITEST_FAST_FILES)
        run_phase("vitest-frontend", vitest_cmd, cwd=ROOT / "ts")

        state_final = ROOT / "out" / "state-coverage-report" / "coverage-final.json"
        if args.with_coverage and not args.skip_state and state_final.exists():
            vitest_final = vitest_cov_dir / "coverage-final.json"
            run_phase(
                "frontend-union-coverage",
                [
                    "node",
                    "tools/coverage/frontend-union-coverage.mjs",
                    "out/state-coverage-report/coverage-final.json",
                    str(vitest_final.relative_to(ROOT)).replace("\\", "/"),
                    "out/state-coverage-report/summary-union.json",
                ],
            )

    if not args.skip_rust:
        binary = find_rust_test_binary()
        if binary is None:
            print(
                "No Rust test binary found; run the normal build first "
                "(cargo test --no-run or the ninja test build).",
                file=sys.stderr,
            )
            return 2
        rust_cmd = [binary, f"--test-threads={rust_threads}"]
        for skipped in SLOW_RUST_TESTS:
            rust_cmd.extend(["--skip", skipped])
        rust_env = os.environ.copy()
        rust_env["ANKI_TEST_MODE"] = "1"
        rust_proc = run_phase("rust-lib-tests", rust_cmd, env=rust_env)
        summary_lines = [
            line
            for line in rust_proc.stdout.splitlines()
            if line.startswith("test result:")
        ]
        if summary_lines:
            print(f"rust: {summary_lines[-1]}")

    total = sum(PHASE_TIMES.values())
    print("\n=== summary ===")
    for name, elapsed in PHASE_TIMES.items():
        print(f"{name:26s} {elapsed:6.1f}s")
    print(f"{'TOTAL':26s} {total:6.1f}s")
    score = {
        "phases_seconds": PHASE_TIMES,
        "total_seconds": total,
        "state_workers": state_workers,
        "rust_threads": rust_threads,
        "vitest_mode": None
        if args.skip_vitest
        else ("full" if (args.full_vitest or cpu_count >= 8) else "fast-subset"),
        "with_coverage": args.with_coverage,
    }
    (OUT / "summary.json").write_text(json.dumps(score, indent=2), encoding="utf-8")
    if total > 120:
        print(f"WARNING: total {total:.1f}s exceeds the 120s budget", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
