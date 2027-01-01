#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Check that the behavior spec in spec/ is complete and pinned to real tests.

Every entry in spec/*.md must have a unique stable ID, a statement, a
**Why:** line and a **Pinned by:** part. Each backticked pin in **Pinned by:**
must resolve to an existing path, a defined function, class or test title, so
a deleted or renamed test cannot leave the spec silently stale. Quoted prose
titles (tokens containing whitespace) and explicitly listed non-test names
are not resolved; any other shape that cannot be checked fails.

Usage: python3 tools/spec_pins.py [--root PATH]
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import sys
from pathlib import Path

ENTRY_ID = re.compile(r"^[a-z][a-z0-9-]*(?:\.[a-z0-9-]+)+$")
DEFINITION = re.compile(
    r"\b(?:fn|def|class|struct|enum|trait|type|const|static|mod)\s+"
    r"([A-Za-z_][A-Za-z0-9_]*)"
)
BACKTICK = re.compile(r"`([^`]+)`")
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TITLE_CALL = re.compile(
    r"\b(?:test|it|describe)(?:\.\w+)?\s*\(\s*"
    r"(?:\"([^\"\n]*)\"|'([^'\n]*)'|`([^`\n]*)`)"
)

CODE_SUFFIXES = (".rs", ".py", ".ts", ".tsx", ".svelte", ".mjs")
FILE_SUFFIXES = (
    ".rs",
    ".py",
    ".ts",
    ".tsx",
    ".svelte",
    ".mjs",
    ".md",
    ".proto",
    ".ftl",
    ".json",
    ".yml",
    ".yaml",
    ".toml",
)
SKIP_DIRS = {
    ".git",
    "node_modules",
    "out",
    "target",
    ".venv",
    "__pycache__",
    ".mypy_cache",
    ".pytest_cache",
}
SKIP_SPEC_FILES = {"README.md"}

# Pins that name something other than a test or callable. Explain each entry.
NON_TEST_PINS = {
    "is_learning_start",  # revlog SQL column named in spec/scheduling.md
    "is:new",  # search syntax quoted in spec/ui.md
}


def iter_repo_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            yield base / name


def rust_module_path(path: Path) -> tuple[str, ...]:
    parts = list(path.with_suffix("").parts)
    if parts and parts[0] in ("rslib", "tools", "build"):
        parts = parts[1:]
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    if parts and parts[-1] in ("mod", "lib", "main"):
        parts = parts[:-1]
    return tuple(parts)


class Sources:
    """Names that a pin may resolve to, collected from the repo once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.callables: set[str] = set()
        self.titles: set[str] = set()
        self.files_by_name: dict[str, list[Path]] = {}
        self.rust_modules: dict[tuple[str, ...], set[str]] = {}
        for path in iter_repo_files(root):
            self.files_by_name.setdefault(path.name, []).append(path)
            rel = path.relative_to(root)
            if not path.name.endswith(CODE_SUFFIXES):
                continue
            text = path.read_text(encoding="utf-8", errors="ignore")
            defs = set(DEFINITION.findall(text))
            self.callables.update(defs)
            if path.suffix == ".rs":
                module = rust_module_path(rel)
                self.rust_modules.setdefault(module, set()).update(defs)
            if path.name.endswith((".ts", ".tsx")) and (
                "test" in rel.as_posix().lower() or "/e2e/" in rel.as_posix()
            ):
                for groups in TITLE_CALL.findall(text):
                    self.titles.add(next(group for group in groups if group))

    def module_defs(self, module_parts: list[str]) -> set[str] | str:
        suffix = tuple(module_parts)
        matches = [
            defs
            for module, defs in self.rust_modules.items()
            if len(module) >= len(suffix) and module[-len(suffix) :] == suffix
        ]
        if not matches:
            return "module not found"
        if len(matches) > 1:
            return "ambiguous module"
        return matches[0]


def path_problem(token: str, root: Path) -> str | None:
    rel = Path(token)
    if rel.is_absolute() or ".." in rel.parts:
        return "path escapes the repository"
    resolved_root = root.resolve()
    candidate = (resolved_root / rel).resolve()
    try:
        candidate.relative_to(resolved_root)
    except ValueError:
        return "path escapes the repository"
    return None if candidate.exists() else "path does not exist"


def file_problem(token: str, sources: Sources) -> str | None:
    matches = sources.files_by_name.get(Path(token).name, [])
    if not matches:
        return "file not found"
    if len(matches) > 1:
        return "ambiguous file name"
    return None


def module_problem(token: str, sources: Sources) -> str | None:
    parts = token.split("::")
    leaf = parts[-1]
    module_parts = parts[:-1]
    while module_parts and module_parts[-1] in ("test", "tests"):
        module_parts.pop()
    if not module_parts:
        return "module not found"
    defs = sources.module_defs(module_parts)
    if isinstance(defs, str):
        return defs
    if "*" in leaf:
        found = any(fnmatch.fnmatchcase(name, leaf) for name in defs)
        return None if found else "no test matches wildcard"
    return None if leaf in defs else "test not found"


def pin_problem(token: str, sources: Sources) -> str | None:
    token = token.strip()
    if not token or any(ch.isspace() for ch in token):
        return None
    if token in NON_TEST_PINS or token.startswith("#") or token.startswith("http"):
        return None
    if "/" in token:
        return path_problem(token, sources.root)
    if token.endswith(FILE_SUFFIXES) or ".test." in token:
        return file_problem(token, sources)
    if "::" in token:
        return module_problem(token, sources)
    if "*" in token:
        found = any(fnmatch.fnmatchcase(name, token) for name in sources.callables)
        return None if found else "no test matches wildcard"
    if IDENTIFIER.match(token):
        found = token in sources.callables or token in sources.titles
        return None if found else "test not found"
    return "unrecognized pin form"


def check_specs(root: Path) -> tuple[list[str], int]:
    sources = Sources(root)
    problems: list[str] = []
    seen_ids: dict[str, str] = {}
    entries = 0
    for path in sorted((root / "spec").glob("*.md")):
        if path.name in SKIP_SPEC_FILES:
            continue
        rel = path.relative_to(root).as_posix()
        lines = path.read_text(encoding="utf-8").splitlines()
        heads = [
            (i, line[3:].strip())
            for i, line in enumerate(lines)
            if line.startswith("## ")
        ]
        for index, (start, heading) in enumerate(heads):
            entries += 1
            end = heads[index + 1][0] if index + 1 < len(heads) else len(lines)
            body = "\n".join(lines[start + 1 : end])
            place = f"{rel}:{start + 1}"
            where = f"{place} ({heading})"
            if not ENTRY_ID.match(heading):
                problems.append(
                    f"{place}: heading is not a stable spec ID: {heading!r}"
                )
            elif heading in seen_ids:
                problems.append(
                    f"{place}: duplicate spec ID {heading!r} "
                    f"(first at {seen_ids[heading]})"
                )
            else:
                seen_ids[heading] = place
            why_at = body.find("**Why:**")
            pin_at = body.find("**Pinned by:**")
            statement = body[:why_at] if why_at != -1 else body
            if not statement.strip():
                problems.append(f"{where}: missing statement before **Why:**")
            if why_at == -1:
                problems.append(f"{where}: missing **Why:**")
            else:
                why_end = pin_at if pin_at > why_at else len(body)
                if not body[why_at + len("**Why:**") : why_end].strip():
                    problems.append(f"{where}: empty **Why:**")
            if pin_at == -1:
                problems.append(f"{where}: missing **Pinned by:**")
                continue
            pin_text = body[pin_at + len("**Pinned by:**") :]
            if not pin_text.strip():
                problems.append(f"{where}: empty **Pinned by:**")
                continue
            tokens = BACKTICK.findall(pin_text)
            if not tokens and "markup only" not in pin_text.lower():
                problems.append(f"{where}: **Pinned by:** has no backticked pin")
            for token in tokens:
                problem = pin_problem(token, sources)
                if problem:
                    problems.append(f"{where}: pinned {token.strip()!r}: {problem}")
    return problems, entries


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root", type=Path, default=Path(__file__).resolve().parent.parent
    )
    args = parser.parse_args(argv)
    problems, entries = check_specs(args.root)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(
            f"spec_pins: {len(problems)} problem(s) in {entries} spec entries",
            file=sys.stderr,
        )
        return 1
    print(f"spec_pins: {entries} spec entries, all pins resolve")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
