#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Merge per-shard Rust lcov files into the single coverage report CI uses.

Usage: merge-rust-lcov.py <output-dir> <input-lcov>...

Writes <output-dir>/lcov.info and <output-dir>/coverage-summary.json (in the
same shape as `cargo llvm-cov --json --summary-only`), and fails if merged line
coverage is below the line threshold.
"""

import argparse
import json
import sys
from pathlib import Path
from typing import Any


def parse(path: Path) -> dict[str, dict[str, Any]]:
    files: dict[str, dict[str, Any]] = {}
    current: dict[str, Any] | None = None
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if line.startswith("SF:"):
            current = {"da": {}, "fn": {}, "br": {}}
            files[line[3:]] = current
        elif line.startswith("DA:") and current is not None:
            line_no, hits = line[3:].split(",")[:2]
            key = int(line_no)
            current["da"][key] = current["da"].get(key, 0) + int(hits)
        elif line.startswith("FN:") and current is not None:
            rest = line[3:].split(",")
            name = rest[-1]
            start = int(rest[0])
            current["fn"][(start, name)] = 0
        elif line.startswith("FNDA:") and current is not None:
            hits, name = line[5:].split(",", 1)
            current["fn"][("hits", name)] = current["fn"].get(("hits", name), 0) + int(
                hits
            )
        elif line.startswith("BRDA:") and current is not None:
            line_no, block, branch, taken = line[5:].split(",")
            branch_key = (int(line_no), block, branch)
            value = None if taken == "-" else int(taken)
            if branch_key not in current["br"]:
                current["br"][branch_key] = value
            elif value is not None:
                previous = current["br"][branch_key]
                current["br"][branch_key] = (
                    value if previous is None else previous + value
                )
    return files


def merge(inputs: list[Path]) -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    for path in inputs:
        for source, data in parse(path).items():
            dst = merged.setdefault(source, {"da": {}, "fn": {}, "br": {}})
            for line_no, hits in data["da"].items():
                dst["da"][line_no] = dst["da"].get(line_no, 0) + hits
            for key, hits in data["fn"].items():
                dst["fn"][key] = dst["fn"].get(key, 0) + (hits or 0)
            for key, hits in data["br"].items():
                if key not in dst["br"]:
                    dst["br"][key] = hits
                elif hits is not None:
                    previous = dst["br"][key]
                    dst["br"][key] = hits if previous is None else previous + hits
    return merged


def write_lcov(path: Path, merged: dict[str, dict[str, Any]]) -> None:
    lines: list[str] = []
    for source in sorted(merged):
        data = merged[source]
        da = data["da"]
        fn = data["fn"]
        br = data["br"]
        lines.append(f"SF:{source}")
        fn_starts = {key[1]: key[0] for key in fn if key[0] != "hits"}
        fn_hits = {key[1]: hits for key, hits in fn.items() if key[0] == "hits"}
        for name in sorted(fn_starts):
            lines.append(f"FN:{fn_starts[name]},{name}")
        for name in sorted(fn_starts):
            lines.append(f"FNDA:{fn_hits.get(name, 0)},{name}")
        lines.append(f"FNF:{len(fn_starts)}")
        lines.append(f"FNH:{sum(1 for n in fn_starts if fn_hits.get(n, 0) > 0)}")
        for line_no in sorted(da):
            lines.append(f"DA:{line_no},{da[line_no]}")
        lines.append(f"LF:{len(da)}")
        lines.append(f"LH:{sum(1 for h in da.values() if h > 0)}")
        for line_no, block, branch in sorted(br):
            taken = br.get((line_no, block, branch))
            lines.append(
                f"BRDA:{line_no},{block},{branch},{'-' if taken is None else taken}"
            )
        lines.append(f"BRF:{len(br)}")
        lines.append(f"BRH:{sum(1 for h in br.values() if h is not None and h > 0)}")
        lines.append("end_of_record")
    path.write_text("\n".join(lines) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("inputs", nargs="+", type=Path)
    parser.add_argument("--fail-under-lines", type=float, default=64.0)
    args = parser.parse_args()

    merged = merge(args.inputs)
    args.output_dir.mkdir(parents=True, exist_ok=True)
    write_lcov(args.output_dir / "lcov.info", merged)

    total = sum(len(data["da"]) for data in merged.values())
    covered = sum(
        1 for data in merged.values() for hits in data["da"].values() if hits > 0
    )
    percent = 100.0 * covered / total if total else 0.0
    summary = {
        "data": [
            {
                "totals": {
                    "lines": {
                        "count": total,
                        "covered": covered,
                        "percent": percent,
                    }
                }
            }
        ],
        "type": "llvm.coverage.json.export",
        "version": "2.0.1",
    }
    (args.output_dir / "coverage-summary.json").write_text(json.dumps(summary))
    print(f"merged line coverage: {percent:.2f}% ({covered}/{total})")
    if percent < args.fail_under_lines:
        print(
            f"error: line coverage {percent:.2f}% is below "
            f"{args.fail_under_lines:.2f}%",
            file=sys.stderr,
        )
        sys.exit(1)


if __name__ == "__main__":
    main()
