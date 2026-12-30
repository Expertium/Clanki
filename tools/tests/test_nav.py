#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Focused tests for tools/nav.py (run: python3 tools/tests/test_nav.py)."""

from __future__ import annotations

import contextlib
import io
import os
import stat
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import nav  # type: ignore[import-not-found]


class NavTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.realpath(tmp.name)

    def write(self, rel: str, content: str) -> str:
        path = Path(self.root, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return rel

    def symbols(self, rel: str, lines: list[str]) -> set[tuple[str, str]]:
        return {(kind, name) for _, kind, name in nav.outline_lines(rel, lines)}

    def test_paths_tracked_files_and_mocked_symlinks(self) -> None:
        self.write("src/a.ts", "export class A {}\n")
        self.write("node_modules/x.ts", "export const x = 1;\n")
        self.assertEqual(nav.normalize_outline_target(self.root, "."), (".", None))
        self.assertEqual(nav.normalize_outline_target(self.root, "src"), ("src", None))
        self.assertEqual(
            nav.normalize_outline_target(
                self.root, os.path.join(self.root, "src", "a.ts")
            ),
            ("src/a.ts", None),
        )
        self.assertIsNotNone(nav.normalize_outline_target(self.root, "missing.ts")[1])
        self.assertIsNotNone(
            nav.normalize_outline_target(self.root, os.path.dirname(self.root))[1]
        )
        with mock.patch.object(nav.subprocess, "check_output", side_effect=OSError):
            self.assertEqual(nav.tracked_files(self.root), ["src/a.ts"])
        with mock.patch.object(
            nav.os, "lstat", return_value=mock.Mock(st_mode=stat.S_IFLNK | 0o777)
        ):
            self.assertFalse(nav.regular_file(os.path.join(self.root, "src", "a.ts")))
            self.assertIsNone(nav.resolved_tracked_path(self.root, "src/a.ts"))
        outside = os.path.realpath(os.path.join(self.root, "..", "outside"))
        with (
            mock.patch.object(
                nav.os, "lstat", return_value=mock.Mock(st_mode=stat.S_IFREG | 0o644)
            ),
            mock.patch.object(
                nav.os.path, "realpath", side_effect=[self.root, outside]
            ),
        ):
            self.assertIsNone(nav.resolved_tracked_path(self.root, "src/a.ts"))

    def test_rust_outline(self) -> None:
        source = [
            "pub const fn compute() {}",
            'pub unsafe extern "C" fn ffi() {}',
            "pub static mut STATE: i32 = 0;",
            "fn r#match() {}",
            "unsafe trait Marker {}",
            "unsafe impl Send for Worker {}",
            "impl<'a> Holder<'a> {}",
            "impl<T> IntoVec<T> for &mut Vec<T> {}",
            "impl<T> Bag<{ N }> {",
            "    fn put() {}",
            "}",
            "impl<T> SomeTrait<T>",
            "    for SomeType<T>",
            "{",
            "    fn real() {}",
            "}",
            "#[inline] fn quick() {}",
            "#[test] fn test_inline() {}",
            "/* fn commented() {}",
            "impl Fake {}",
            "*/",
            'const S: &str = "fn in_string()";',
            'let raw = r#"',
            "fn in_raw() {}",
            '"#;',
        ]
        expected = {
            ("fn", "compute"),
            ("fn", "ffi"),
            ("static mut", "STATE"),
            ("fn", "match"),
            ("trait", "Marker"),
            ("impl", "Worker"),
            ("impl", "Holder<'a>"),
            ("impl", "Vec<T>"),
            ("impl", "Bag<{ N }>"),
            ("impl", "SomeType<T>"),
            ("fn", "put"),
            ("fn", "real"),
            ("fn", "quick"),
            ("test", "test_inline"),
            ("const", "S"),
        }
        found = self.symbols("a.rs", source)
        self.assertTrue(expected <= found)
        self.assertFalse(
            any(
                name in {"commented", "Fake", "in_string", "in_raw"}
                for _, name in found
            )
        )

    def test_python_outline_skips_comments_and_triple_strings(self) -> None:
        source = [
            "# def commented(): pass",
            '"""',
            "def in_docstring():",
            '"""',
            "def real(x='#'):",
            "    '''",
            "    class Hidden:",
            "    '''",
            "    return x",
            "class Visible:",
            "    def method(self):",
            "        pass",
        ]
        found = self.symbols("a.py", source)
        self.assertTrue(
            {("def", "real"), ("class", "Visible"), ("def", "method")} <= found
        )
        self.assertFalse(
            any(name in {"commented", "in_docstring", "Hidden"} for _, name in found)
        )

    def test_ts_outline_comments_strings_templates_and_jsx(self) -> None:
        source = [
            "/*",
            "export class Commented {}",
            "*/",
            "const tpl = `",
            "export class InTemplate {}",
            "`;",
            "export const enum Mode { A }",
            "export class Real extends Base<() => { x: number }>",
            "{",
            "  render() {",
            "    if (ok) /{/.test(s);",
            "    return (",
            "      <Wrapper",
            "        // Don't add extra props",
            "        title={`https://example.com/${id}`}",
            "      >",
            "        visit http://example.com // visible text",
            '        { "}" }',
            "        {/* } */}",
            "        <_Foo>{a < b ? 1 : 2}</_Foo>",
            "        <Icon />",
            "      </Wrapper>",
            "    );",
            "  }",
            "  template() {",
            "    return `'${value.replace(/'/g, `'\\\\''`)}'`;",
            "  }",
            "  /* fake() {} */",
            "  after() {}",
            "}",
            "const tail = 1;",
        ]
        found = self.symbols("a.tsx", source)
        expected = {
            ("const enum", "Mode"),
            ("class", "Real"),
            ("method", "render"),
            ("method", "template"),
            ("method", "after"),
            ("const", "tail"),
        }
        self.assertTrue(expected <= found)
        self.assertFalse(
            any(name in {"Commented", "InTemplate", "fake"} for _, name in found)
        )
        ts = [
            "export class Util {",
            "  run() {",
            "    const id = <T>(x: T) => x;",
            "    return id(1);",
            "  }",
            "  after() {}",
            "}",
        ]
        self.assertTrue(
            {("class", "Util"), ("method", "run"), ("method", "after")}
            <= self.symbols("b.ts", ts)
        )

    def test_callers_and_dollar_identifiers(self) -> None:
        self.write(
            "a.rs",
            "fn make() -> Target {\n    target()\n}\nfn target() { target(); }\n",
        )
        self.write("b.ts", "const $foo = 1;\nconst foo = 2;\n")
        self.write("r.rs", "fn r#match() {}\nfn call() { r#match(); }\n")
        with (
            mock.patch.object(nav, "repo_root", return_value=self.root),
            mock.patch.object(
                nav, "tracked_files", return_value=["a.rs", "b.ts", "r.rs"]
            ),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                nav.cmd_callers(Namespace(name="target", limit=200, full=False))
                nav.cmd_callers(Namespace(name="Target", limit=200, full=False))
                nav.cmd_symbol(Namespace(name="match"))
                nav.cmd_callers(Namespace(name="match", limit=200, full=False))
            text = out.getvalue()
            self.assertIn("a.rs:2:", text)
            self.assertIn("a.rs:4:", text)
            self.assertIn("a.rs:1:", text)
            self.assertIn("r.rs:1: fn match", text)
            self.assertIn("r.rs:2:", text)
            self.assertEqual(text.count("r.rs:1:"), 1)
            self.assertEqual(
                [line for _, _, line in nav.search_word(self.root, "foo")],
                ["const foo = 2;"],
            )
            self.assertEqual(
                [line for _, _, line in nav.search_word(self.root, "$foo")],
                ["const $foo = 1;"],
            )

    def test_output_sanitizes_control_characters(self) -> None:
        self.write("a.rs", "fn target() {}\nfn caller() { /*\x1b[31m*/ target(); }\n")
        with (
            mock.patch.object(nav, "repo_root", return_value=self.root),
            mock.patch.object(nav, "tracked_files", return_value=["a.rs"]),
        ):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                nav.cmd_callers(Namespace(name="target", limit=200, full=False))
            sanitized = out.getvalue()
            self.assertNotIn("\x1b", sanitized)
            self.assertIn("\\x1b[31m", sanitized)
            out = io.StringIO()
            with (
                mock.patch.object(nav, "outline_file", return_value=[(1, "fn", "x")]),
                mock.patch.object(nav, "tracked_files", return_value=["bad\x1b.ts"]),
                contextlib.redirect_stdout(out),
            ):
                nav.cmd_outline(Namespace(path=".", count=False))
            sanitized = out.getvalue()
            self.assertNotIn("\x1b", sanitized)
            self.assertIn("bad\\x1b.ts", sanitized)

    def test_svelte_outline_uses_dedented_script_block(self) -> None:
        source = [
            '<script lang="ts">',
            '    import Foo from "./Foo.svelte";',
            "    let count = 0;",
            "    function inc() {",
            "        count += 1;",
            "    }",
            "</script>",
            "<button on:click={inc}>{count}</button>",
        ]
        found = self.symbols("a.svelte", source)
        self.assertTrue({("let", "count"), ("function", "inc")} <= found)
        self.assertFalse(any(name == "button" for _, name in found))

    def test_svelte_outline_reads_every_script_block(self) -> None:
        source = [
            '<script context="module" lang="ts">',
            "    export const shared = 1;",
            "</script>",
            '<script lang="ts">',
            "    function second() {}",
            "</script>",
        ]
        found = self.symbols("a.svelte", source)
        self.assertIn(("const", "shared"), found)
        self.assertIn(("function", "second"), found)

    def test_ts_outline_handles_regex_character_classes(self) -> None:
        self.assertEqual(nav.skip_regex_literal("/[a-z]+/", 1), 8)
        source = ["const re = /[/]/;", "function afterRegex() {}", ""]
        self.assertIn(("function", "afterRegex"), self.symbols("a.ts", source))

    def test_skip_braced_expression_handles_nested_template_literal(self) -> None:
        self.assertEqual(nav.skip_braced_expression("{`a ${b}`}", 1), 10)

    def test_repo_map_lists_source_directories(self) -> None:
        self.write("rslib/src/lib.rs", "pub fn one() {}\n")
        self.write("rslib/src/scheduler/mod.rs", "pub fn two() {}\n")
        self.write(
            "ts/routes/Page.svelte", '<script lang="ts">\n  let x = 1;\n</script>\n'
        )
        files = [
            "rslib/src/lib.rs",
            "rslib/src/scheduler/mod.rs",
            "ts/routes/Page.svelte",
        ]
        out = io.StringIO()
        with (
            mock.patch.object(nav, "repo_root", return_value=self.root),
            mock.patch.object(nav, "tracked_files", return_value=files),
            contextlib.redirect_stdout(out),
        ):
            self.assertEqual(nav.cmd_map(Namespace(depth=3)), 0)
        text = out.getvalue()
        self.assertIn("`rslib/`", text)
        self.assertIn("`src/`", text)
        self.assertIn("`scheduler/`", text)
        self.assertIn("`routes/`", text)
        self.assertIn("Page.svelte", text)

    def test_check_agents_flags_only_broken_nested_references(self) -> None:
        self.write("AGENTS.md", "See `gone/file.rs` (history is allowed).\n")
        self.write("rslib/AGENTS.md", "Current: `src/kept.rs` and `mod.rs`.\n")
        self.write("rslib/src/kept.rs", "pub fn kept() {}\n")
        self.write("rslib/mod.rs", "pub fn root_mod() {}\n")
        with mock.patch.object(nav, "repo_root", return_value=self.root):
            self.assertEqual(nav.cmd_check_agents(Namespace()), 0)
        self.write("rslib/AGENTS.md", "Now missing: `src/removed.rs`.\n")
        err = io.StringIO()
        with (
            mock.patch.object(nav, "repo_root", return_value=self.root),
            contextlib.redirect_stderr(err),
        ):
            self.assertEqual(nav.cmd_check_agents(Namespace()), 1)
        self.assertIn("src/removed.rs", err.getvalue())


if __name__ == "__main__":
    unittest.main()
