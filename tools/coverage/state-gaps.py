# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT_PREFIX = Path(__file__).resolve().parents[2].as_posix().rstrip("/") + "/"
path = (
    sys.argv[1]
    if len(sys.argv) > 1
    else "out/state-coverage-report/coverage-final.json"
)
top = int(sys.argv[2]) if len(sys.argv) > 2 else 40
cov = json.load(open(path, encoding="utf-8"))
rows = []
for file, data in cov.items():
    p = file.replace("\\", "/")
    if p.startswith(ROOT_PREFIX):
        rel = p[len(ROOT_PREFIX) :]
    elif p.startswith("ts/"):
        rel = p
    else:
        marker = "/ts/"
        if marker not in p:
            continue
        rel = f"ts/{p.split(marker, 1)[1]}"
    if rel.startswith("ts/"):
        rel = rel[3:]
    if rel.startswith(".svelte-kit/") or rel.startswith("src/"):
        continue
    stmt = data["statementMap"]
    counts = data["s"]
    lines: dict[int, int] = defaultdict(int)
    for sid, loc in stmt.items():
        start = loc["start"]["line"]
        end = loc["end"]["line"]
        if counts.get(sid, 0) == 0:
            for ln in range(start, end + 1):
                lines[ln] += 1
    total_lines = set()
    for loc in stmt.values():
        for ln in range(loc["start"]["line"], loc["end"]["line"] + 1):
            total_lines.add(ln)
    covered = sum(1 for ln in total_lines if ln not in lines)
    rows.append((len(total_lines) - covered, len(total_lines), rel, sorted(lines)))

rows.sort(reverse=True)
for uncovered, total, rel, miss in rows[:top]:
    print(f"{uncovered:4d}/{total:4d} {rel}")
    if len(sys.argv) > 3 and sys.argv[3] == "lines":
        print("   ", miss[:120])
