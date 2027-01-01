#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Check that spec/*.md entries are complete and pinned to existing tests.

Each entry needs a unique stable ID, a statement, **Why:** and **Pinned by:**.
Backticked pins resolve to an existing path, file, module, callable or
normalized test title; an annotated pin such as `` `test` (`path.rs`) `` must
resolve inside that file. Definitions and titles come from token streams that
skip comments and string literals; tokens with whitespace are prose titles.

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
    r"\b(?:fn|def|class|struct|enum|trait|type|const|static|function|interface)"
    r"\s+([A-Za-z_][A-Za-z0-9_]*)"
)
BACKTICK = re.compile(r"`([^`]+)`")
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
RUST_RAW_STRING = re.compile(r'[bc]?r(#*)"')
RUST_CHAR = re.compile(r"'(?:\\.|[^'\\])'")
INLINE_MODULE = re.compile(r"\bmod\s+([A-Za-z_][A-Za-z0-9_]*)\s*\{")

CODE_SUFFIXES = (".rs", ".py", ".pyi", ".ts", ".tsx", ".svelte", ".mjs")
SCRIPT_SUFFIXES = (".ts", ".tsx", ".svelte", ".mjs")
TEST_SCRIPT_SUFFIXES = (".ts", ".tsx", ".mjs")
FILE_SUFFIXES = frozenset(
    ".rs .py .ts .tsx .svelte .mjs .md .mdx .proto .ftl .json .yml .yaml .toml .pyi .txt".split()
)
SKIP_DIRS = frozenset(
    ".git node_modules out target .venv __pycache__ .mypy_cache .pytest_cache".split()
)
SKIP_SPEC_FILES = {"README.md"}

# Lowercase identifiers or phrases in a Pinned by block that name something
# other than a test, callable or title (a table column, config key, search
# syntax, code excerpt). Explain each entry.
NON_TEST_PINS = {
    "history_is_valid = false",  # code excerpt in spec/scheduling.md
    "is:new",  # Anki search term in spec/scheduling.md
    "is_learning_start",  # revlog column named in spec/scheduling.md
}

REGEX_AFTER_PUNCT = set("([{,;:=!&|?+-*%^~<>")
REGEX_AFTER_OPERATOR = {"=>"}
REGEX_KEYWORDS = frozenset(
    "await case delete do else in instanceof new of return throw typeof void yield".split()
)


def normalize_space(text: str) -> str:
    return " ".join(text.split())


def iter_repo_files(root: Path):
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
        base = Path(dirpath)
        for name in sorted(filenames):
            yield base / name


def rust_module_path(rel: Path) -> tuple[str, ...]:
    parts = list(rel.with_suffix("").parts)
    if parts and parts[0] in ("rslib", "build", "tools"):
        parts = parts[1:]
    if "src" in parts:
        parts = parts[parts.index("src") + 1 :]
    if parts and parts[-1] in ("mod", "lib", "main"):
        parts = parts[:-1]
    return tuple(parts)


def _rust_string_end(text: str, start: int) -> int | None:
    quote = text[start]
    if quote == "'":
        match = RUST_CHAR.match(text, start)
        return match.end() if match else None
    if quote != '"':
        return None
    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == '"':
            return i + 1
        if ch == "\n":
            return i
        i += 1
    return n


def _python_string_end(text: str, start: int) -> int | None:
    for delim in ('"""', "'''"):
        if text.startswith(delim, start):
            end = text.find(delim, start + 3)
            return len(text) if end == -1 else end + 3
    quote = text[start]
    if quote == "`":
        return None
    i = start + 1
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == quote:
            return i + 1
        if ch == "\n":
            return i
        i += 1
    return n


def _string_end(text: str, start: int, suffix: str) -> int | None:
    if suffix == ".rs":
        return _rust_string_end(text, start)
    if suffix == ".py":
        return _python_string_end(text, start)
    return None


def strip_non_code(text: str, suffix: str) -> str:
    """Remove comments and strings from Rust/Python source."""
    out: list[str] = []
    i = 0
    n = len(text)
    line_comment = "#" if suffix == ".py" else "//"
    while i < n:
        ch = text[i]
        nxt = text[i + 1] if i + 1 < n else ""
        if (line_comment == "#" and ch == "#") or (
            line_comment == "//" and ch == "/" and nxt == "/"
        ):
            end = text.find("\n", i)
            i = n if end == -1 else end
            continue
        if suffix != ".py" and ch == "/" and nxt == "*":
            depth = 1
            i += 2
            while i < n and depth:
                if suffix == ".rs" and text.startswith("/*", i):
                    depth += 1
                    i += 2
                elif text.startswith("*/", i):
                    depth -= 1
                    i += 2
                else:
                    i += 1
            out.append(" ")
            continue
        if suffix == ".rs" and ch in "bcr":
            match = RUST_RAW_STRING.match(text, i)
            prev = text[i - 1] if i else ""
            if match and not (prev.isalnum() or prev == "_"):
                closing = '"' + match.group(1)
                end = text.find(closing, match.end())
                end = n if end == -1 else end + len(closing)
                out.append(" ")
                i = end
                continue
        if ch in "\"'":
            end = _string_end(text, i, suffix)
            if end is not None:
                out.append(" ")
                i = end
                continue
        out.append(ch)
        i += 1
    return "".join(out)


def _regex_allowed(prev: tuple[str, str] | None) -> bool:
    if prev is None:
        return True
    kind, value = prev
    if kind == "punct":
        return value in REGEX_AFTER_PUNCT or value in REGEX_AFTER_OPERATOR
    if kind == "ident":
        return value in REGEX_KEYWORDS
    return False


def _skip_regex(text: str, start: int) -> int | None:
    i = start + 1
    n = len(text)
    in_class = False
    while i < n:
        ch = text[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "\n":
            return None
        if ch == "[":
            in_class = True
        elif ch == "]":
            in_class = False
        elif ch == "/" and not in_class:
            i += 1
            while i < n and text[i].isalpha():
                i += 1
            return i
        i += 1
    return None


def _script_string(text: str, start: int) -> tuple[int, str]:
    quote = text[start]
    i = start + 1
    n = len(text)
    out: list[str] = []
    while i < n:
        ch = text[i]
        if ch == "\\" and i + 1 < n:
            nxt = text[i + 1]
            out.append({"n": "\n", "t": "\t", "r": "\r"}.get(nxt, nxt))
            i += 2
            continue
        if ch == quote:
            content = "".join(out)
            if quote == "`" and "${" in content:
                return i + 1, ""
            return i + 1, content
        if ch == "\n" and quote != "`":
            return i, ""
        out.append(ch)
        i += 1
    return n, ""


def tokenize_script(text: str) -> list[tuple[str, str]]:
    """Tokenize TypeScript/JavaScript, skipping comments and regex bodies."""
    tokens: list[tuple[str, str]] = []
    i = 0
    n = len(text)
    prev: tuple[str, str] | None = None
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch == "/" and i + 1 < n and text[i + 1] in "/*":
            if text[i + 1] == "/":
                end = text.find("\n", i + 2)
                i = n if end == -1 else end + 1
            else:
                end = text.find("*/", i + 2)
                i = n if end == -1 else end + 2
            continue
        if ch == "/" and _regex_allowed(prev):
            end = _skip_regex(text, i)
            if end is not None:
                prev = ("regex", text[i:end])
                tokens.append(prev)
                i = end
                continue
        if ch in "\"'`":
            end, content = _script_string(text, i)
            prev = ("template" if ch == "`" else "string", content)
            tokens.append(prev)
            i = end
            continue
        if ch.isalpha() or ch in "_$":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "_$"):
                j += 1
            prev = ("ident", text[i:j])
            tokens.append(prev)
            i = j
            continue
        if ch.isdigit():
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] in "._"):
                j += 1
            prev = ("number", text[i:j])
            tokens.append(prev)
            i = j
            continue
        two = text[i : i + 2]
        prev = ("punct", two if two in ("++", "--", "=>", "?.") else ch)
        tokens.append(prev)
        i += len(prev[1])
    return tokens


def script_definitions(tokens: list[tuple[str, str]]) -> set[str]:
    code = " ".join(
        value for kind, value in tokens if kind in ("ident", "punct", "number")
    )
    return set(DEFINITION.findall(code))


def _skip_paren_group(tokens: list[tuple[str, str]], start: int) -> int:
    depth = 0
    index = start
    while index < len(tokens):
        if tokens[index] == ("punct", "("):
            depth += 1
        elif tokens[index] == ("punct", ")"):
            depth -= 1
            if depth == 0:
                return index + 1
        index += 1
    return index


def script_titles(tokens: list[tuple[str, str]]) -> set[str]:
    titles: set[str] = set()
    for index, (kind, value) in enumerate(tokens):
        if kind != "ident" or value not in ("test", "it", "describe"):
            continue
        if index and tokens[index - 1] == ("punct", "."):
            continue
        cursor = index + 1
        while (
            cursor + 1 < len(tokens)
            and tokens[cursor] == ("punct", ".")
            and tokens[cursor + 1][0] == "ident"
        ):
            cursor += 2
        if cursor >= len(tokens) or tokens[cursor] != ("punct", "("):
            continue
        cursor += 1
        if cursor >= len(tokens) or tokens[cursor][0] not in ("string", "template"):
            cursor = _skip_paren_group(tokens, index + 1)
            while (
                cursor + 1 < len(tokens)
                and tokens[cursor] == ("punct", ".")
                and tokens[cursor + 1][0] == "ident"
            ):
                cursor += 2
            if cursor >= len(tokens) or tokens[cursor] != ("punct", "("):
                continue
            cursor += 1
            if cursor >= len(tokens) or tokens[cursor][0] not in ("string", "template"):
                continue
        title = tokens[cursor][1]
        if title:
            titles.add(normalize_space(title))
    return titles


def _brace_block_end(code: str, open_index: int) -> int:
    depth = 1
    index = open_index + 1
    while index < len(code) and depth:
        if code[index] == "{":
            depth += 1
        elif code[index] == "}":
            depth -= 1
        index += 1
    return index - 1


def rust_scopes(code: str) -> tuple[set[str], dict[tuple[str, ...], set[str]]]:
    """Return file-level definitions and inline module definitions by path."""
    modules: dict[tuple[str, ...], set[str]] = {}
    root_defs: set[str] = set()

    def scan(segment: str, prefix: tuple[str, ...], target: set[str]) -> None:
        position = 0
        for match in INLINE_MODULE.finditer(segment):
            if match.start() < position:
                continue
            target.update(DEFINITION.findall(segment[position : match.start()]))
            close = _brace_block_end(segment, match.end() - 1)
            child_prefix = prefix + (match.group(1),)
            child_defs: set[str] = set()
            scan(segment[match.end() : close], child_prefix, child_defs)
            modules[child_prefix] = child_defs
            position = close + 1
        target.update(DEFINITION.findall(segment[position:]))

    scan(code, (), root_defs)
    return root_defs, modules


class Sources:
    """Indexes of names a spec pin may resolve to, built from the repo once."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.callables: set[str] = set()
        self.titles: set[str] = set()
        self.files_by_name: dict[str, int] = {}
        self.file_defs: dict[str, set[str]] = {}
        self.file_titles: dict[str, set[str]] = {}
        self.modules: dict[tuple[str, ...], set[str]] = {}
        for path in iter_repo_files(root):
            self.files_by_name[path.name] = self.files_by_name.get(path.name, 0) + 1
            if not path.name.endswith(CODE_SUFFIXES):
                continue
            rel = path.relative_to(root)
            rel_posix = rel.as_posix()
            text = path.read_text(encoding="utf-8", errors="ignore")
            suffix = path.suffix
            defs: set[str]
            if suffix in SCRIPT_SUFFIXES:
                tokens = tokenize_script(text)
                defs = script_definitions(tokens)
                is_test_file = "test" in rel_posix.lower() or "/e2e/" in rel_posix
                if suffix in TEST_SCRIPT_SUFFIXES and is_test_file:
                    titles = script_titles(tokens)
                    if titles:
                        self.file_titles[rel_posix] = titles
                        self.titles.update(titles)
            else:
                code = strip_non_code(text, ".py" if suffix == ".pyi" else suffix)
                if suffix == ".rs":
                    root_defs, scopes = rust_scopes(code)
                    module = rust_module_path(rel)
                    self.modules.setdefault(module, set()).update(root_defs)
                    defs = set(root_defs)
                    for relative, scope_defs in scopes.items():
                        self.modules.setdefault(module + relative, set()).update(
                            scope_defs
                        )
                        defs.update(scope_defs)
                else:
                    defs = set(DEFINITION.findall(code))
            if defs:
                self.file_defs[rel_posix] = defs
                self.callables.update(defs)

    def module_defs(self, module_parts: list[str]) -> set[str] | str:
        parts = tuple(module_parts)
        matches = [
            defs
            for module, defs in self.modules.items()
            if len(module) >= len(parts) and module[-len(parts) :] == parts
        ]
        if not matches:
            return "module not found"
        if len(matches) > 1:
            return "ambiguous module"
        return matches[0]


def looks_like_path(token: str) -> bool:
    if any(ch.isspace() for ch in token):
        return False
    return (
        "/" in token
        or ".test." in token
        or any(token.endswith(suffix) for suffix in FILE_SUFFIXES)
    )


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
    if len(parts) < 2 or not parts[-2]:
        return "module not found"
    result = sources.module_defs(parts[:-1])
    if isinstance(result, str):
        return result
    leaf = parts[-1]
    if "*" in leaf:
        found = any(fnmatch.fnmatchcase(name, leaf) for name in result)
        return None if found else "no test matches wildcard"
    return None if leaf in result else "test not found"


def annotated_problem(token: str, path: str, sources: Sources) -> str | None:
    defs = sources.file_defs.get(path, set())
    titles = sources.file_titles.get(path, set())
    if any(ch.isspace() for ch in token):
        return None if normalize_space(token) in titles else "test title not found"
    if "::" in token:
        return _leaf_problem(token.rsplit("::", maxsplit=1)[-1], defs)
    if "*" in token:
        found = any(fnmatch.fnmatchcase(name, token) for name in defs)
        return None if found else "no test matches wildcard"
    if IDENTIFIER.match(token):
        return None if token in defs or token in titles else "test not found"
    return "unrecognized pin form"


def _leaf_problem(leaf: str, defs: set[str]) -> str | None:
    if "*" in leaf:
        found = any(fnmatch.fnmatchcase(name, leaf) for name in defs)
        return None if found else "no test matches wildcard"
    return None if leaf in defs else "test not found"


def pin_problem(token: str, sources: Sources) -> str | None:
    if not token or token in NON_TEST_PINS:
        return None
    if token.startswith("#") or token.startswith(("http://", "https://")):
        return None
    if any(ch.isspace() for ch in token):
        found = normalize_space(token) in sources.titles
        return None if found else "test title not found"
    if "::" in token:
        return module_problem(token, sources)
    if "*" in token:
        found = any(fnmatch.fnmatchcase(name, token) for name in sources.callables)
        return None if found else "no test matches wildcard"
    if IDENTIFIER.match(token):
        found = token in sources.callables or token in sources.titles
        return None if found else "test not found"
    return "unrecognized pin form"


def check_pins(
    pin_text: str, where: str, sources: Sources, problems: list[str]
) -> None:
    matches = list(BACKTICK.finditer(pin_text))
    if not matches and "markup only" not in pin_text.lower():
        problems.append(f"{where}: **Pinned by:** has no backticked pin")
        return
    last_symbol: str | None = None
    for match in matches:
        token = match.group(1).strip()
        if not token or token in NON_TEST_PINS:
            continue
        if token.startswith("#") or token.startswith(("http://", "https://")):
            continue
        before = pin_text[: match.start()].rstrip()
        after = pin_text[match.end() :].lstrip()
        is_annotation = (
            looks_like_path(token) and before.endswith("(") and after.startswith(")")
        )
        if is_annotation:
            problem = path_problem(token, sources.root)
            if problem:
                problems.append(f"{where}: pinned {token!r}: {problem}")
            elif last_symbol is not None:
                symbol_problem = annotated_problem(last_symbol, token, sources)
                if symbol_problem:
                    problems.append(
                        f"{where}: pinned {last_symbol!r} in {token!r}: {symbol_problem}"
                    )
            last_symbol = None
            continue
        if looks_like_path(token):
            problem = (
                path_problem(token, sources.root)
                if "/" in token
                else file_problem(token, sources)
            )
            if problem:
                problems.append(f"{where}: pinned {token!r}: {problem}")
            last_symbol = None
            continue
        last_symbol = token
        problem = pin_problem(token, sources)
        if problem:
            problems.append(f"{where}: pinned {token!r}: {problem}")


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
            (index, line[3:].strip())
            for index, line in enumerate(lines)
            if line.startswith("## ")
        ]
        for position, (start, heading) in enumerate(heads):
            entries += 1
            end = heads[position + 1][0] if position + 1 < len(heads) else len(lines)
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
            check_pins(pin_text, where, sources, problems)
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
