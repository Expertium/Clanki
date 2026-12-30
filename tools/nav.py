#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""On-demand navigation for the Clanki repo (stdlib only).

Usage:
  python tools/nav.py map [--depth N]
  python tools/nav.py outline <path>
  python tools/nav.py symbol <name>
  python tools/nav.py callers <name>
  python tools/nav.py check-agents
"""

from __future__ import annotations

import argparse
import collections
import os
import re
import stat
import subprocess
import sys

EXTENSIONS = (".rs", ".ts", ".tsx", ".svelte", ".py")
SOURCE_EXTENSIONS = EXTENSIONS
AGENT_EXTS = (
    ".md",
    ".py",
    ".rs",
    ".ts",
    ".tsx",
    ".svelte",
    ".toml",
    ".yml",
    ".yaml",
    ".proto",
    ".json",
    ".sh",
    ".bat",
)
SKIP_DIRS = {"node_modules", "target", "dist", "build", ".git", "coverage"}
RUST_ID = r"(?:r#)?[A-Za-z_]\w*"
RUST_FN = re.compile(
    rf"^\s*(?:pub(?:\([^)]*\))?\s+)?(?:(?:const|async|unsafe|extern(?:\s+\"[^\"]*\")?)\s+)*fn\s+({RUST_ID})"
)
RUST_ITEM = re.compile(
    rf"^\s*(?:pub(?:\([^)]*\))?\s+)?"
    rf"(?P<kind>(?:unsafe\s+)?trait|struct|enum|type|const(?!\s+(?:unsafe\s+)?fn\b)|static(?:\s+mut)?|mod)"
    rf"\s+(?P<name>{RUST_ID})"
)
RUST_IMPL_HEAD = re.compile(r"^\s*(?:unsafe\s+)?impl\b(.*)$")
RUST_MACRO = re.compile(rf"^\s*macro_rules!\s+({RUST_ID})")
RUST_TEST_ATTR = re.compile(r"#\[(?:tokio::|async_std::)?test\b")
RUST_ATTR_PREFIX = re.compile(r"^\s*(?:#!?\[[^\]]*\]\s*)+")
RUST_CHAR_LITERAL = re.compile(
    r"'(?:\\(?:u\{[0-9A-Fa-f_]+\}|x[0-9A-Fa-f]{2}|.)|[^'\\])'"
)
PY_DEF = re.compile(r"^\s*(?:async\s+)?def\s+([A-Za-z_]\w*)")
PY_CLASS = re.compile(r"^\s*class\s+([A-Za-z_]\w*)")
TS_TOP = re.compile(
    r"^(?:export\s+)?(?:default\s+)?(?:declare\s+)?(?:abstract\s+)?(?:async\s+)?"
    r"(function|class|interface|type|(?:const\s+)?enum|const|let|var|namespace)\s+([A-Za-z_$][\w$]*)"
)
TS_MEMBER = re.compile(
    r"^\s*(?:(?:public|private|protected|static|readonly|override|abstract)\s+)*"
    r"(?:async\s+)?(?:get\s+|set\s+)?([A-Za-z_$][\w$]*)\s*(?:<[^>]*>)?\("
)
TS_KEYWORDS = {
    "if",
    "for",
    "while",
    "switch",
    "catch",
    "function",
    "return",
    "new",
    "typeof",
    "await",
    "super",
    "import",
    "export",
    "else",
    "do",
    "try",
    "throw",
    "case",
    "default",
    "delete",
    "void",
    "yield",
}
REGEX_PREFIX_CHARS = set("([{:;,=!?&|+-*%^~<>")
REGEX_PREFIX_WORDS = {
    "return",
    "case",
    "throw",
    "typeof",
    "instanceof",
    "in",
    "of",
    "yield",
    "await",
    "new",
    "delete",
    "void",
    "else",
    "do",
}


def sanitize_text(text: str) -> str:
    """Escape control characters so repository text cannot inject terminal escapes."""

    def clean(ch: str) -> str:
        if ch == "\t" or (ch.isprintable() and ch not in "\r\n\x85\u2028\u2029"):
            return ch
        code = ord(ch)
        return (
            f"\\x{code:02x}"
            if code <= 0xFF
            else f"\\u{code:04x}"
            if code <= 0xFFFF
            else f"\\U{code:08x}"
        )

    return "".join(clean(ch) for ch in str(text))


def repo_root() -> str:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "--show-toplevel"], stderr=subprocess.DEVNULL
        )
        return os.path.realpath(out.decode(errors="replace").strip())
    except Exception:
        return os.path.realpath(os.getcwd())


def inside_root(root: str, path: str) -> bool:
    try:
        root_real = os.path.realpath(root)
        return os.path.commonpath([root_real, os.path.realpath(path)]) == root_real
    except ValueError:
        return False


def regular_file(path: str) -> bool:
    try:
        return stat.S_ISREG(os.lstat(path).st_mode)
    except OSError:
        return False


def resolved_tracked_path(root: str, rel: str) -> str | None:
    full = os.path.join(root, rel)
    if not regular_file(full) or not inside_root(root, full):
        return None
    return os.path.realpath(full)


def tracked_files(root: str) -> list[str]:
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=root, stderr=subprocess.DEVNULL
        )
        files = [p for p in out.decode(errors="replace").split("\0") if p]
    except Exception:
        files = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                files.append(
                    os.path.relpath(os.path.join(dirpath, name), root).replace(
                        "\\", "/"
                    )
                )
    return [
        p
        for p in files
        if p.endswith(EXTENSIONS)
        and not any(part in SKIP_DIRS for part in p.split("/"))
        and resolved_tracked_path(root, p) is not None
    ]


def word_pattern(name: str) -> re.Pattern[str]:
    return re.compile(r"(?<![A-Za-z0-9_$])" + re.escape(name) + r"(?![A-Za-z0-9_$])")


def closing_quote_on_line(line: str, start: int, quote: str) -> int | None:
    i = start
    while i < len(line):
        if line[i] == "\\":
            i += 2
        elif line[i] == quote:
            return i
        else:
            i += 1
    return None


def skip_braced_expression(line: str, start: int) -> int | None:
    depth, i, n = 1, start, len(line)
    while i < n:
        if line.startswith("/*", i):
            end = line.find("*/", i + 2)
            if end < 0:
                return None
            i = end + 2
            continue
        if line.startswith("//", i):
            return None
        ch = line[i]
        if ch == "`":
            end = template_end_on_line(line, i + 1)
            if end is None:
                return None
            i = end + 1
            continue
        if ch in "'\"":
            end = closing_quote_on_line(line, i + 1, ch)
            if end is None:
                return None
            i = end + 1
            continue
        depth += 1 if ch == "{" else -1 if ch == "}" else 0
        if ch == "}" and depth == 0:
            return i + 1
        i += 1
    return None


def template_end_on_line(line: str, start: int) -> int | None:
    i = start
    while i < len(line):
        if line[i] == "\\":
            i += 2
        elif line[i] == "`":
            return i
        elif line.startswith("${", i):
            i = skip_braced_expression(line, i + 2)
            if i is None:
                return None
        else:
            i += 1
    return None


def closes_control_header(text: str) -> bool:
    depth = 0
    for i in range(len(text) - 1, -1, -1):
        if text[i] == ")":
            depth += 1
        elif text[i] == "(":
            depth -= 1
            if depth == 0:
                end = i
                while end > 0 and text[end - 1].isspace():
                    end -= 1
                start = end
                while start > 0 and (
                    text[start - 1].isalnum() or text[start - 1] in "_$"
                ):
                    start -= 1
                return text[start:end] in {"if", "while", "for", "with", "switch"}
    return False


def dedent_script_lines(lines: list[tuple[int, str]]) -> list[tuple[int, str]]:
    indents = [len(line) - len(line.lstrip()) for _, line in lines if line.strip()]
    dedent = min(indents) if indents else 0
    return [(no, line[dedent:] if len(line) >= dedent else line) for no, line in lines]


def can_start_regex(cleaned: str) -> bool:
    text = cleaned.rstrip()
    if not text:
        return True
    last = text[-1]
    if last == "<":
        return False
    if last in REGEX_PREFIX_CHARS:
        return True
    if last == ")":
        return closes_control_header(text)
    if last.isalnum() or last in "_$":
        j = len(text)
        while j > 0 and (text[j - 1].isalnum() or text[j - 1] in "_$"):
            j -= 1
        return text[j:] in REGEX_PREFIX_WORDS
    return False


def skip_regex_literal(line: str, start: int) -> int:
    i, in_class = start, False
    while i < len(line):
        if line[i] == "\\":
            i += 2
        elif line[i] == "[":
            in_class = True
            i += 1
        elif line[i] == "]":
            in_class = False
            i += 1
        elif line[i] == "/" and not in_class:
            return i + 1
        else:
            i += 1
    return len(line)


def new_ts_state(jsx: bool = True) -> dict:
    return {
        "block_comment": False,
        "quote": None,
        "tpl_expr": [],
        "jsx_stack": [],
        "tag": None,
        "jsx": jsx,
        "jsx_expr": 0,
    }


def scan_jsx_expression(line: str, i: int, state: dict, depth: int) -> tuple[int, int]:
    n = len(line)
    while i < n:
        ch = line[i]
        if state["block_comment"]:
            if line.startswith("*/", i):
                state["block_comment"] = False
                i += 2
            else:
                i += 1
            continue
        if line.startswith("//", i):
            break
        if line.startswith("/*", i):
            state["block_comment"] = True
            i += 2
            continue
        if ch == "`":
            end = template_end_on_line(line, i + 1)
            i = n if end is None else end + 1
            continue
        if ch in "'\"":
            end = closing_quote_on_line(line, i + 1, ch)
            i = n if end is None else end + 1
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                state["jsx_expr"] = 0
                return i + 1, 0
        i += 1
    state["jsx_expr"] = depth
    return n, depth


def make_jsx_tag(name: str, closing: bool) -> dict:
    return {
        "name": name,
        "closing": closing,
        "brace": 0,
        "quote": None,
        "self_closing": False,
    }


def is_jsx_name_start(ch: str) -> bool:
    return ch.isalpha() or ch in "_$"


def jsx_starts_after(cleaned: str, next_ch: str) -> bool:
    if not (is_jsx_name_start(next_ch) or next_ch == ">"):
        return False
    text = cleaned.rstrip()
    if not text:
        return True
    last = text[-1]
    if last in "=(,?:{[;&|!>":
        return True
    if last.isalnum() or last in "_$":
        j = len(text)
        while j > 0 and (text[j - 1].isalnum() or text[j - 1] in "_$"):
            j -= 1
        return text[j:] in {"return", "yield", "await", "case", "else", "do"}
    return False


def start_jsx_tag(line: str, index: int, closing: bool) -> tuple[int, dict]:
    start = index + (2 if closing else 1)
    end = start
    while end < len(line) and (line[end].isalnum() or line[end] in "_.:-$"):
        end += 1
    return end, make_jsx_tag(line[start:end], closing)


def strip_ts_line(line: str, state: dict) -> str:  # noqa: PLR0912, PLR0915
    """Remove strings, regexes, comments and JSX text while preserving code braces."""
    out: list[str] = []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if state["jsx_expr"] > 0:
            i, _ = scan_jsx_expression(line, i, state, state["jsx_expr"])
            continue
        if state["block_comment"]:
            if line.startswith("*/", i):
                state["block_comment"] = False
                out.append(" ")
                i += 2
            else:
                i += 1
            continue
        quote = state["quote"]
        if quote:
            if ch == "\\":
                i += 2
            elif line.startswith("${", i):
                state["quote"] = None
                state["tpl_expr"].append(1)
                out.append(" ")
                i += 2
            else:
                if ch == quote:
                    state["quote"] = None
                    out.append(" ")
                i += 1
            continue
        tag = state["tag"]
        if tag is not None:
            if tag["quote"]:
                if ch == "\\":
                    i += 2
                else:
                    if ch == tag["quote"]:
                        tag["quote"] = None
                    i += 1
                continue
            if line.startswith("//", i):
                break
            if line.startswith("/*", i):
                state["block_comment"] = True
                i += 2
                continue
            if ch == "`" or ch in "'\"":
                end = (
                    template_end_on_line(line, i + 1)
                    if ch == "`"
                    else closing_quote_on_line(line, i + 1, ch)
                )
                if end is None:
                    tag["quote"] = ch
                    i += 1
                else:
                    i = end + 1
                out.append(" ")
                continue
            if ch == "{":
                tag["brace"] += 1
                out.append(ch)
                i += 1
                continue
            if tag["brace"] > 0:
                if ch == "}":
                    tag["brace"] -= 1
                    out.append(ch)
                i += 1
                continue
            if ch == ">":
                if tag["closing"]:
                    if state["jsx_stack"]:
                        state["jsx_stack"].pop()
                elif not tag["self_closing"]:
                    state["jsx_stack"].append(tag["name"])
                state["tag"] = None
                out.append(" ")
                i += 1
                continue
            if ch == "/" and i + 1 < n and line[i + 1] == ">":
                tag["self_closing"] = True
                out.append(" ")
                i += 1
                continue
            i += 1
            continue
        if state["jsx_stack"]:
            if ch == "<" and i + 1 < n:
                nxt = line[i + 1]
                if nxt == "/" and (
                    i + 2 >= n or line[i + 2] in ">" or is_jsx_name_start(line[i + 2])
                ):
                    i, state["tag"] = start_jsx_tag(line, i, True)
                    continue
                if is_jsx_name_start(nxt) or nxt == ">":
                    i, state["tag"] = start_jsx_tag(line, i, False)
                    continue
            if ch == "{":
                state["jsx_expr"] = 1
                i += 1
                continue
            i += 1
            continue
        if line.startswith("//", i):
            break
        if line.startswith("/*", i):
            state["block_comment"] = True
            out.append(" ")
            i += 2
            continue
        if ch == "/" and can_start_regex("".join(out)):
            i = skip_regex_literal(line, i + 1)
            out.append(" ")
            continue
        if (
            state["jsx"]
            and ch == "<"
            and i + 1 < n
            and jsx_starts_after("".join(out), line[i + 1])
        ):
            i, state["tag"] = start_jsx_tag(line, i, False)
            continue
        if ch == "`":
            state["quote"] = ch
            out.append(" ")
            i += 1
            continue
        if ch in "'\"":
            end = closing_quote_on_line(line, i + 1, ch)
            if end is None:
                out.append(ch)
                i += 1
            else:
                i = end + 1
                out.append(" ")
            continue
        if state["tpl_expr"] and ch in "{}":
            if ch == "{":
                state["tpl_expr"][-1] += 1
                out.append(ch)
            else:
                state["tpl_expr"][-1] -= 1
                if state["tpl_expr"][-1] == 0:
                    state["tpl_expr"].pop()
                    state["quote"] = "`"
                    out.append(" ")
                else:
                    out.append(ch)
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def skip_angle_group(text: str, start: int) -> int:
    depth, i = 0, start
    while i < len(text):
        if text.startswith("->", i):
            i += 2
            continue
        ch = text[i]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth -= 1
            if depth == 0:
                return i + 1
        elif ch == "{":
            return -1
        i += 1
    return -1


def scan_angles(text: str, on_top_brace: str | None = None) -> tuple[int, int]:
    """Scan angle groups, optionally returning on a top-level brace or ' for '."""
    depth, i = 0, 0
    while i < len(text):
        if text.startswith("=>", i) or text.startswith("->", i):
            i += 2
            continue
        ch = text[i]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            if on_top_brace == "brace" and ch == "{":
                return -1, i
            if on_top_brace == "for" and text.startswith(" for ", i):
                return -1, i
        i += 1
    return depth, -1


def clean_impl_target(target: str) -> str:
    target = target.strip()
    while target.startswith("&"):
        target = target[1:].strip()
        if target.startswith("'"):
            parts = target.split(None, 1)
            target = parts[1] if len(parts) == 2 else ""
        if target.startswith("mut "):
            target = target[4:].strip()
    return target.strip()


def parse_rust_impl(line: str) -> str | None:
    m = RUST_IMPL_HEAD.match(line)
    if not m:
        return None
    rest = m.group(1).strip()
    if rest.startswith("<"):
        end = skip_angle_group(rest, 0)
        if end < 0:
            return None
        rest = rest[end:].strip()
    _, brace = scan_angles(rest, "brace")
    header = rest[:brace] if brace >= 0 else rest
    where = header.find(" where ")
    if where >= 0:
        header = header[:where]
    _, split = scan_angles(header.strip(), "for")
    if split >= 0:
        header = header.strip()
        return clean_impl_target(header[split + 5 :]).removeprefix("r#") or None
    return clean_impl_target(header).removeprefix("r#") or None


def scan_class_body(cleaned: str, angle_depth: int) -> tuple[str, int]:
    """Find a class body brace while skipping generic/type argument braces."""
    _, pos = scan_angles(cleaned, "brace") if angle_depth == 0 else (angle_depth, -1)
    if pos >= 0:
        return "open", 0
    # Continue an angle group split across lines.
    depth, i = angle_depth, 0
    while i < len(cleaned):
        if cleaned.startswith("=>", i) or cleaned.startswith("->", i):
            i += 2
            continue
        ch = cleaned[i]
        if ch == "<":
            depth += 1
        elif ch == ">":
            depth = max(0, depth - 1)
        elif depth == 0:
            if ch == "{":
                return "open", depth
            if ch == ";":
                return "cancel", depth
        i += 1
    return "continue", depth


def new_rust_state() -> dict:
    return {"block_depth": 0, "in_string": False, "raw_delim": None}


def strip_rust_line(line: str, state: dict) -> str:
    """Remove Rust comments, strings and char literals enough to match declarations."""
    out: list[str] = []
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        raw = state["raw_delim"]
        if raw:
            end = line.find(raw, i)
            if end < 0:
                i = n
            else:
                state["raw_delim"] = None
                out.append(" ")
                i = end + len(raw)
            continue
        if state["in_string"]:
            if ch == "\\":
                i += 2
            else:
                if ch == '"':
                    state["in_string"] = False
                    out.append(" ")
                i += 1
            continue
        if state["block_depth"] > 0:
            if line.startswith("/*", i):
                state["block_depth"] += 1
                i += 2
            elif line.startswith("*/", i):
                state["block_depth"] -= 1
                i += 2
                if state["block_depth"] == 0:
                    out.append(" ")
            else:
                i += 1
            continue
        if line.startswith("//", i):
            break
        if line.startswith("/*", i):
            state["block_depth"] = 1
            out.append(" ")
            i += 2
            continue
        if ch == "r" or (ch == "b" and i + 1 < n and line[i + 1] == "r"):
            j = i + (1 if ch == "r" else 2)
            while j < n and line[j] == "#":
                j += 1
            if j < n and line[j] == '"':
                delimiter = '"' + "#" * (j - i - (1 if ch == "r" else 2))
                end = line.find(delimiter, j + 1)
                out.append(" ")
                if end < 0:
                    state["raw_delim"] = delimiter
                    i = n
                else:
                    i = end + len(delimiter)
                continue
        if ch == "'":
            char_match = RUST_CHAR_LITERAL.match(line, i)
            if char_match:
                out.append(" ")
                i = char_match.end()
            else:
                out.append(ch)
                i += 1
            continue
        if ch == '"':
            state["in_string"] = True
            out.append(" ")
            i += 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def strip_python_line(line: str, state: dict) -> str:
    """Remove Python comments and strings enough to match declarations."""
    out: list[str] = []
    i, n = 0, len(line)
    while i < n:
        triple = state["triple"]
        if triple:
            end = line.find(triple, i)
            if end < 0:
                i = n
            else:
                state["triple"] = None
                out.append(" ")
                i = end + 3
            continue
        ch = line[i]
        if ch == "#":
            break
        if line.startswith('"""', i) or line.startswith("'''", i):
            state["triple"] = line[i : i + 3]
            i += 3
            continue
        if ch in "'\"":
            end = closing_quote_on_line(line, i + 1, ch)
            if end is None:
                out.append(ch)
                i += 1
            else:
                out.append(" ")
                i = end + 1
            continue
        out.append(ch)
        i += 1
    return "".join(out)


def outline_ts_lines(path: str, lines: list[str]) -> list[tuple[int, str, str]]:
    symbols: list[tuple[int, str, str]] = []
    is_svelte = path.endswith(".svelte")
    line_blocks: list[list[tuple[int, str]]] = []
    if is_svelte:
        current: list[tuple[int, str]] = []
        in_script = False
        for no, line in enumerate(lines, 1):
            stripped = line.strip()
            if not in_script:
                if stripped.startswith("<script"):
                    in_script = True
                    current = []
                continue
            if stripped.startswith("</script"):
                in_script = False
                if current:
                    line_blocks.append(dedent_script_lines(current))
                current = []
                continue
            current.append((no, line))
        if current:
            line_blocks.append(dedent_script_lines(current))
    else:
        line_blocks = [list(enumerate(lines, 1))]
    for line_pairs in line_blocks:
        depth = 0
        class_depths: list[int] = []
        class_angle: int | None = None
        state = new_ts_state(path.endswith((".tsx", ".svelte")))
        for no, line in line_pairs:
            cleaned = strip_ts_line(line, state)
            top = TS_TOP.match(cleaned)
            if top:
                symbols.append((no, top.group(1), top.group(2)))
                if top.group(1) != "class":
                    class_angle = None
            elif class_depths and depth == class_depths[-1]:
                member = TS_MEMBER.match(cleaned)
                if member and member.group(1) not in TS_KEYWORDS:
                    symbols.append((no, "method", member.group(1)))
            while class_depths and depth < class_depths[-1]:
                class_depths.pop()
            if top and top.group(1) == "class":
                class_angle = 0
            if class_angle is not None:
                status, class_angle = scan_class_body(cleaned, class_angle)
                if status == "open":
                    class_depths.append(depth + 1)
                    class_angle = None
                elif status == "cancel":
                    class_angle = None
            depth += cleaned.count("{") - cleaned.count("}")
    return symbols


def outline_lines(path: str, lines: list[str]) -> list[tuple[int, str, str]]:
    symbols: list[tuple[int, str, str]] = []
    if path.endswith(".rs"):
        pending_test = False
        state = new_rust_state()
        impl_lines: list[str] | None = None
        impl_start = 0
        for no, line in enumerate(lines, 1):
            code = strip_rust_line(line, state)
            if impl_lines is not None:
                impl_lines.append(code.strip())
                if "{" in code or ";" in code or len(impl_lines) >= 40:
                    name = parse_rust_impl(" ".join(p for p in impl_lines if p))
                    if name:
                        symbols.append((impl_start, "impl", name))
                    impl_lines = None
                continue
            attr_match = RUST_ATTR_PREFIX.match(code)
            attrs = attr_match.group(0) if attr_match else ""
            if RUST_TEST_ATTR.search(attrs):
                pending_test = True
            rest = code[attr_match.end() :] if attr_match else code
            if not rest.strip():
                continue
            m = RUST_FN.match(rest)
            if m:
                name = m.group(1).removeprefix("r#")
                symbols.append(
                    (
                        no,
                        "test" if pending_test or name.startswith("test_") else "fn",
                        name,
                    )
                )
                pending_test = False
                continue
            pending_test = False
            m = RUST_ITEM.match(rest)
            if m:
                symbols.append(
                    (
                        no,
                        m.group("kind").removeprefix("unsafe "),
                        m.group("name").removeprefix("r#"),
                    )
                )
                continue
            if RUST_IMPL_HEAD.match(rest):
                impl_start, impl_lines = no, [rest.strip()]
                if "{" in rest or ";" in rest:
                    name = parse_rust_impl(rest)
                    if name:
                        symbols.append((no, "impl", name))
                    impl_lines = None
                continue
            m = RUST_MACRO.match(rest)
            if m:
                symbols.append((no, "macro", m.group(1).removeprefix("r#")))
    elif path.endswith((".ts", ".tsx", ".svelte")):
        symbols.extend(outline_ts_lines(path, lines))
    elif path.endswith(".py"):
        state = new_python_state()
        for no, line in enumerate(lines, 1):
            code = strip_python_line(line, state)
            m = PY_DEF.match(code)
            if m:
                name = m.group(1)
                symbols.append(
                    (no, "test" if name.startswith("test_") else "def", name)
                )
                continue
            m = PY_CLASS.match(code)
            if m:
                symbols.append((no, "class", m.group(1)))
    return symbols


def new_python_state() -> dict:
    return {"triple": None}


def read_source_lines(root: str, rel: str) -> list[str]:
    full = resolved_tracked_path(root, rel)
    if full is None:
        return []
    try:
        with open(full, "r", encoding="utf-8", errors="replace") as handle:
            return handle.read().splitlines()
    except OSError:
        return []


def outline_file(root: str, rel: str) -> list[tuple[int, str, str]]:
    return outline_lines(rel, read_source_lines(root, rel))


def normalize_outline_target(root: str, raw_path: str) -> tuple[str | None, str | None]:
    candidate = raw_path if os.path.isabs(raw_path) else os.path.join(root, raw_path)
    if not inside_root(root, candidate):
        return None, f"path is outside the repository: {raw_path}"
    try:
        mode = os.lstat(candidate).st_mode
    except OSError:
        return None, f"no such file or directory: {raw_path}"
    if not (stat.S_ISREG(mode) or stat.S_ISDIR(mode)):
        return None, f"not a regular file or directory: {raw_path}"
    resolved = os.path.realpath(candidate)
    return os.path.relpath(resolved, root).replace("\\", "/"), None


def cmd_outline(args: argparse.Namespace) -> int:
    root = repo_root()
    rel, error = normalize_outline_target(root, args.path)
    if error or rel is None:
        print(f"nav: {sanitize_text(error or '')}", file=sys.stderr)
        return 1
    full = os.path.join(root, rel)
    tracked = tracked_files(root)
    if os.path.isdir(full):
        files = (
            tracked if rel == "." else [p for p in tracked if p.startswith(rel + "/")]
        )
    elif os.path.isfile(full):
        files = [rel]
    else:
        print(
            f"nav: no such file or directory: {sanitize_text(args.path)}",
            file=sys.stderr,
        )
        return 1
    if not files:
        print(
            f"nav: no matching source files in {sanitize_text(args.path)}",
            file=sys.stderr,
        )
        return 1
    for rel_file in files:
        symbols = outline_file(root, rel_file)
        if args.count:
            print(f"{sanitize_text(rel_file)}\t{len(symbols)} symbols")
            continue
        for no, kind, name in symbols:
            print(
                f"{sanitize_text(rel_file)}:{no}: {sanitize_text(kind)} {sanitize_text(name)}"
            )
    return 0


def search_word(root: str, name: str) -> list[tuple[str, int, str]]:
    pattern = word_pattern(name)
    hits: list[tuple[str, int, str]] = []
    for rel in tracked_files(root):
        full = resolved_tracked_path(root, rel)
        if full is None:
            continue
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as handle:
                for no, line in enumerate(handle, 1):
                    if pattern.search(line):
                        hits.append((rel, no, line.strip()))
        except OSError:
            continue
    return hits


def cmd_symbol(args: argparse.Namespace) -> int:
    root = repo_root()
    name = args.name.removeprefix("r#")
    files = list(dict.fromkeys(rel for rel, _, _ in search_word(root, name)))
    findings = []
    for rel in files:
        for no, kind, symbol in outline_file(root, rel):
            if symbol == name:
                findings.append((rel, no, kind))
    if not findings:
        print(f"nav: no definitions for {sanitize_text(args.name)}", file=sys.stderr)
        return 1
    for rel, no, kind in findings:
        print(
            f"{sanitize_text(rel)}:{no}: {sanitize_text(kind)} {sanitize_text(args.name)}"
        )
    return 0


def cmd_callers(args: argparse.Namespace) -> int:
    root = repo_root()
    name = args.name.removeprefix("r#")
    pattern = word_pattern(name)
    definition_lines: dict[str, set[int]] = {}
    found = 0
    for rel, no, line in search_word(root, name):
        if rel not in definition_lines:
            definition_lines[rel] = {
                sym_no
                for sym_no, _, symbol in outline_file(root, rel)
                if symbol == name
            }
        if no in definition_lines[rel] and len(pattern.findall(line)) <= 1:
            continue
        text = line if args.full else (line[:140] + ("..." if len(line) > 140 else ""))
        print(f"{sanitize_text(rel)}:{no}: {sanitize_text(text)}")
        found += 1
        if args.limit and found >= args.limit:
            print(f"nav: stopped at --limit {args.limit}")
            break
    if not found:
        print(f"nav: no references for {sanitize_text(args.name)}", file=sys.stderr)
        return 1
    return 0


def cmd_map(args: argparse.Namespace) -> int:
    root = repo_root()
    try:
        out = subprocess.check_output(
            ["git", "ls-files", "-z"], cwd=root, stderr=subprocess.DEVNULL
        )
        tracked = [p for p in out.decode(errors="replace").split("\0") if p]
    except Exception:
        tracked = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
            for name in filenames:
                tracked.append(
                    os.path.relpath(os.path.join(dirpath, name), root).replace(
                        "\\", "/"
                    )
                )
    stats: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    files_by_dir: dict[str, list[str]] = collections.defaultdict(list)
    for rel in tracked:
        if not rel.endswith(SOURCE_EXTENSIONS):
            continue
        if any(part in SKIP_DIRS for part in rel.split("/")):
            continue
        full = resolved_tracked_path(root, rel)
        if full is None:
            continue
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as handle:
                line_count = sum(1 for _ in handle)
        except OSError:
            continue
        directory = os.path.dirname(rel) or "."
        stats[directory][0] += 1
        stats[directory][1] += line_count
        files_by_dir[directory].append(os.path.basename(rel))

    # Aggregate each directory's subtree counts for the tree view.
    totals: dict[str, list[int]] = collections.defaultdict(lambda: [0, 0])
    for directory, (count, lines) in stats.items():
        parts = directory.split("/") if directory != "." else []
        for depth in range(len(parts) + 1):
            prefix = "/".join(parts[:depth]) or "."
            totals[prefix][0] += count
            totals[prefix][1] += lines

    print("# Repository map")
    print()
    print(
        "Generated by `python tools/nav.py map`; do not edit by hand. Fresh symbols: `python tools/nav.py outline <path>`."
    )
    print()

    def children(prefix: str) -> list[str]:
        result = []
        for d in sorted(totals):
            if d == ".":
                continue
            if prefix == ".":
                if "/" not in d:
                    result.append(d)
            elif d.startswith(prefix + "/") and "/" not in d[len(prefix) + 1 :]:
                result.append(d)
        return result

    def walk(prefix: str, depth: int) -> None:
        for d in children(prefix):
            name = d if prefix == "." else d[len(prefix) + 1 :]
            count, lines = totals[d]
            indent = "  " * depth
            print(f"{indent}- `{name}/` — {count} files, {lines:,} lines")
            direct = sorted(files_by_dir.get(d, []))
            if direct:
                limit = 12 if depth + 1 < args.depth else 8
                shown = direct[:limit]
                suffix = (
                    f" (+{len(direct) - len(shown)} more)"
                    if len(direct) > len(shown)
                    else ""
                )
                print(f"{indent}  files: {', '.join(shown)}{suffix}")
            if depth + 1 < args.depth:
                walk(d, depth + 1)

    root_files = sorted(files_by_dir.get(".", []))
    if root_files:
        print(f"- root files: {', '.join(root_files)}")
    walk(".", 0)
    return 0


def looks_like_path(token: str) -> bool:
    if not token or " " in token or "\n" in token or "\t" in token:
        return False
    if any(ch in token for ch in "*{}<>$~") or "..." in token:
        return False
    if token.startswith(("http://", "https://", "-", "@")):
        return False
    if token in {".", ".."} or token.startswith(".."):
        return False
    if token.endswith("/"):
        token = token.rstrip("/")
    return (
        "/" in token
        or token.endswith(AGENT_EXTS)
        or token in {"justfile", "Cargo.toml"}
    )


def cmd_check_agents(args: argparse.Namespace) -> int:
    root = repo_root()
    agents_files: list[str] = []
    # Nested guides list current files; the root AGENTS.md also mentions history,
    # so only the path-scoped guides are checked for live file references.
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            if name == "AGENTS.md":
                rel = os.path.relpath(os.path.join(dirpath, name), root).replace(
                    "\\", "/"
                )
                if rel != "AGENTS.md":
                    agents_files.append(rel)
    generated_prefixes = (
        "out/",
        "ts/lib/generated",
        "ts/.svelte-kit",
        "qt/_aqt/",
        "rslib/proto_gen/",
        "ftl/",
    )
    stale: list[str] = []
    checked = 0
    for rel in sorted(agents_files):
        full = os.path.join(root, rel)
        try:
            with open(full, "r", encoding="utf-8", errors="replace") as handle:
                text = handle.read()
        except OSError:
            stale.append(f"{rel}: cannot read")
            continue
        base = os.path.dirname(full)
        for token in re.findall(r"`([^`]+)`", text):
            if not looks_like_path(token):
                continue
            path_token = token.rstrip("/")
            if path_token.startswith(generated_prefixes) or path_token.startswith(
                "out\\"
            ):
                continue
            if "/" in path_token and path_token.count("/") == 1:
                first, rest = path_token.split("/", 1)
                if "." not in rest and not os.path.isdir(os.path.join(root, first)):
                    # owner/repo prose such as `ankitects/anki`, not a repo path
                    continue
            candidate_rel = os.path.join(base, path_token)
            candidate_root = os.path.join(root, path_token)
            checked += 1
            if not (os.path.exists(candidate_rel) or os.path.exists(candidate_root)):
                stale.append(f"{rel}: `{token}` does not exist")
    if stale:
        print("nav: stale AGENTS.md references:", file=sys.stderr)
        for item in stale:
            print(f"  {item}", file=sys.stderr)
        return 1
    print(
        f"nav: AGENTS.md references OK ({checked} paths checked in {len(agents_files)} files)"
    )
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="nav.py", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    p_map = sub.add_parser("map", help="compact directory map")
    p_map.add_argument("--depth", type=int, default=3)
    p_map.set_defaults(func=cmd_map)
    p_outline = sub.add_parser("outline", help="symbols with line numbers")
    p_outline.add_argument("path")
    p_outline.add_argument("--count", action="store_true")
    p_outline.set_defaults(func=cmd_outline)
    p_symbol = sub.add_parser("symbol", help="find definitions")
    p_symbol.add_argument("name")
    p_symbol.set_defaults(func=cmd_symbol)
    p_callers = sub.add_parser("callers", help="find references")
    p_callers.add_argument("name")
    p_callers.add_argument("--limit", type=int, default=200)
    p_callers.add_argument("--full", action="store_true")
    p_callers.set_defaults(func=cmd_callers)
    p_check = sub.add_parser(
        "check-agents", help="check paths referenced by AGENTS.md files"
    )
    p_check.set_defaults(func=cmd_check_agents)
    args = parser.parse_args()
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
