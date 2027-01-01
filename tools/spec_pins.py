#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Check that the behavior spec in spec/ is complete and pinned to real tests.

Every entry in spec/*.md must have a unique stable ID, a statement, a
**Why:** part and a **Pinned by:** part. Each backticked pin in **Pinned by:**
must resolve to an existing path inside the repository, a definition in source
code (function, class, type, constant), or a test title in a test file.

Acronyms and references are skipped: URLs (#/+http https://), #ID references,
and the explicitly allowed non-test tokens in NON_TEST_PINS. Multi-word tokens
are resolved as whitespace-normalized test titles, so a renamed test title
makes the check fail too.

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
    r"\b(?:fn|def|class|struct|enum|trait|type|const|static)\s+([A-Za-z_][A-Za-z0-9_]*)"
)
BACKTICK = re.compile(r"`([^`]+)`")
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
TITLE_CALL = re.compile(
    r"\b(?:test|it|describe)(?:\.\w+)?\s*\(\s*(?:\"([^\"\n]*)\"|'([^'\n]*)'|`([^`\n]*)`)"
)
RUST_RAW_STRING = re.compile(r'[bc]?r(#*)"')
RUST_CHAR = re.compile(r"'(?:\\.|[^'\\])'")
INLINE_MODULE = re.compile(r"\bmod\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{")

CODE_SUFFIXES = (".rs", ".py", ".ts", ".tsx", ".svelte", ".mjs")
FILE_SUFFIXES = CODE_SUFFIXES + (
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

# Tokens that name something other than a test or code definition: table
# columns, config keys, code excerpts. Explain each entry.
NON_TEST_PINS = {
    "history_is_valid = false",  # code excerpt in spec/scheduling.md
    "is:new",  # search term in spec/scheduling.md
    "is_learning_start",  # revlog column named in spec/scheduling.md
}


def normalize_space(text: str) -> str:
    return " ".join(text.split())


def _scan_quoted(text: str, start: int, quote: str, allow_newline: bool) -> int:
    n = len(text)
    i = start + 1
    while i < n:
        if text[i] == "\\":
            i += 2
            continue
        if text[i] == quote:
            return i + 1
        if text[i] == "\n" and not allow_newline:
            return i
        i += 1
    return n


def _rust_string_end(text: str, start: int) -> int | None:
    quote = text[start]
    if quote == "'":
        match = RUST_CHAR.match(text, start)
        return match.end() if match else None
    if quote != '"':
        return None
    return _scan_quoted(text, start, '"', allow_newline=False)


def _python_string_end(text: str, start: int) -> int | None:
    quote = text[start]
    if quote == "`":
        return None
    for delim in ('"""', "'''"):
        if text.startswith(delim, start):
            end = text.find(delim, start + 3)
            return len(text) if end == -1 else end + 3
    return _scan_quoted(text, start, quote, allow_newline=False)


def string_end(text: str, start: int, suffix: str) -> int | None:
    """Return the index just past a string literal at start, or None."""
    if suffix == ".rs":
        return _rust_string_end(text, start)
    if suffix == ".py":
        return _python_string_end(text, start)
    return _scan_quoted(text, start, text[start], allow_newline=True)


def strip_non_code(text: str, suffix: str, *, keep_strings: bool) -> str:
    """Remove comments (and string contents unless keep_strings)."""
    out: list[str] = []
    i = 0
    n = len(text)
    python = suffix == ".py"
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if (python and ch == "#") or (not python and ch == "/" and nxt == "/"):
            end = text.find("\n", i)
            i = n if end == -1 else end
            continue
        if not python and ch == "/" and nxt == "*":
            if suffix == ".rs":
                depth = 1
                i += 2
                while i < n and depth:
                    if text.startswith("/*", i):
                        depth += 1
                        i += 2
                    elif text.startswith("*/", i):
                        depth -= 1
                        i += 2
                    else:
                        i += 1
            else:
                end = text.find("*/", i + 2)
                i = n if end == -1 else end + 2
            out.append(" ")
            continue
        if suffix == ".rs" and ch in "bcr":
            match = RUST_RAW_STRING.match(text, i)
            prev = text[i - 1] if i > 0 else ""
            if match and not (prev.isalnum() or prev == "_"):
                closing = '"' + match.group(1)
                end = text.find(closing, match.end())
                end = n if end == -1 else end + len(closing)
                out.append(text[i:end] if keep_strings else " ")
                i = end
                continue
        if ch in "\"'`":
            end = string_end(text, i, suffix)
            if end is not None:
                out.append(text[i:end] if keep_strings else " ")
                i = end
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def rust_module_path(rel: Path) -> tuple[str, ...]:
    parts = list(rel.with_suffix("").parts)
    if parts and parts[0] in ("rslib", "build", "tools"):
        parts = parts[1:]
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    if parts and parts[-1] in ("mod", "lib", "main"):
        parts = parts[:-1]
    return tuple(parts)


def inline_module_defs(code: str) -> dict[str, set[str]]:
    """Definitions inside inline ``mod name { ... }`` blocks."""
    result: dict[str, set[str]] = {}
    for match in INLINE_MODULE.finditer(code):
        depth = 1
        i = match.end()
        while i < len(code) and depth:
            if code[i] == "{":
                depth += 1
            elif code[i] == "}":
                depth -= 1
            i += 1
        block = code[match.end() : i - 1]
        result.setdefault(match.group(1), set()).update(DEFINITION.findall(block))
    return result


def iter_repo_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            yield base / name


class Sources:
    """Indexes of names a pin may resolve to, collected once per run."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.callables: set[str] = set()
        self.titles: set[str] = set()
        self.files_by_name: dict[str, int] = {}
        self.modules: dict[tuple[str, ...], set[str]] = {}
        for path in iter_repo_files(root):
            self.files_by_name[path.name] = self.files_by_name.get(path.name, 0) + 1
            if not path.name.endswith(CODE_SUFFIXES):
                continue
            rel = path.relative_to(root)
            text = path.read_text(encoding="utf-8", errors="ignore")
            code = strip_non_code(text, path.suffix, keep_strings=False)
            defs = set(DEFINITION.findall(code))
            self.callables.update(defs)
            if path.suffix == ".rs":
                module = rust_module_path(rel)
                self.modules.setdefault(module, set()).update(defs)
                for name, inner in inline_module_defs(code).items():
                    self.modules.setdefault((*module, name), set()).update(inner)
            if path.suffix in (".ts", ".tsx", ".mjs") and (
                "test" in rel.as_posix().lower() or "/e2e/" in rel.as_posix()
            ):
                titled_code = strip_non_code(text, path.suffix, keep_strings=True)
                for groups in TITLE_CALL.findall(titled_code):
                    title = next(group for group in groups if group)
                    self.titles.add(normalize_space(title))

    def module_defs(self, module_parts: tuple[str, ...]) -> set[str] | str:
        matches = [
            defs
            for module, defs in self.modules.items()
            if len(module) >= len(module_parts)
            and module[-len(module_parts) :] == module_parts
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
    count = sources.files_by_name.get(Path(token).name, 0)
    if count == 0:
        return "file not found"
    if count > 1:
        return "ambiguous file name"
    return None


def module_problem(token: str, sources: Sources) -> str | None:
    parts = token.split("::")
    module_parts = tuple(parts[:-1])
    if not module_parts:
        return "module not found"
    defs = sources.module_defs(module_parts)
    if isinstance(defs, str):
        return defs
    leaf = parts[-1]
    if "*" in leaf:
        found = any(fnmatch.fnmatchcase(name, leaf) for name in defs)
        return None if found else "no test matches wildcard"
    return None if leaf in defs else "test not found"


def pin_problem(token: str, sources: Sources) -> str | None:
    token = token.strip()
    if (
        not token
        or token in NON_TEST_PINS
        or token.startswith("#")
        or token.startswith(("http://", "https://"))
    ):
        return None
    if any(ch.isspace() for ch in token):
        return (
            None if normalize_space(token) in sources.titles else "test title not found"
        )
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
    spec_dir = root / "spec"
    for path in sorted(spec_dir.glob("*.md")):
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
                    f"{place}: duplicate spec ID {heading!r} (first at {seen_ids[heading]})"
                )
            else:
                seen_ids[heading] = place
            why_at = body.find("**Why:**")
            pin_at = body.find("**Pinned by:**")
            statement = body[: why_at if why_at != -1 else len(body)]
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
        "--root",
        type=Path,
        default=Path(__file__).resolve().parent.parent,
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
