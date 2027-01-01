#!/usr/bin/env python3
# Copyright: Ankitects Pty Ltd and contributors
# License: GNU AGPL, version 3 or later; http://www.gnu.org/licenses/agpl.html
"""Tests for tools/spec_pins.py (run: python3 tools/tests/test_spec_pins.py)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import spec_pins  # type: ignore[import-not-found]

REPO_ROOT = Path(__file__).resolve().parent.parent.parent


def write(root: Path, rel: str, text: str) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def entry(spec_id: str, pin: str, why: str = "because it matters.") -> str:
    return f"## {spec_id}\n\nWhen x, the system does y.\n**Why:** {why}\n**Pinned by:** {pin}\n"


def check_pins(
    files: dict[str, str], pins: str, spec_files: dict[str, str] | None = None
) -> list[str]:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for rel, text in files.items():
            write(root, rel, text)
        for rel, text in (spec_files or {"spec/a.md": entry("d.one", pins)}).items():
            write(root, rel, text)
        problems, _ = spec_pins.check_specs(root)
        return problems


class SpecPinsTests(unittest.TestCase):
    def assert_problems(
        self, files: dict[str, str], pins: str, *fragments: str
    ) -> None:
        problems = check_pins(files, pins)
        self.assertEqual(len(problems), len(fragments), problems)
        joined = "\n".join(problems)
        for fragment in fragments:
            self.assertIn(fragment, joined)

    def test_repo_spec_is_complete_and_pinned(self) -> None:
        problems, entries = spec_pins.check_specs(REPO_ROOT)
        self.assertGreater(entries, 100)
        self.assertEqual(problems, [])

    def test_missing_parts_are_reported(self) -> None:
        spec = (
            "## d.one\n\nWhen x, y.\n**Pinned by:** `test_one`\n\n"
            "## d.two\n\nWhen x, z.\n**Why:** because.\n\n"
            "## d.three\n\n**Why:** due.\n**Pinned by:** `test_one`\n\n"
            "## d.four\n\nWhen x, y.\n**Why:**\n**Pinned by:**\n"
        )
        problems = check_pins(
            {"rslib/a.rs": "fn test_one() {}"}, "", {"spec/a.md": spec}
        )
        joined = "\n".join(problems)
        for fragment in (
            "(d.one): missing **Why:**",
            "(d.two): missing **Pinned by:**",
            "(d.three): missing statement",
            "(d.four): empty **Why:**",
            "(d.four): empty **Pinned by:**",
        ):
            self.assertIn(fragment, joined)

    def test_duplicate_ids_are_reported(self) -> None:
        problems = check_pins(
            {"rslib/a.rs": "fn test_one() {}"},
            "",
            {
                "spec/a.md": entry("d.same", "`test_one`"),
                "spec/b.md": entry("d.same", "`test_one`"),
            },
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("duplicate spec ID 'd.same'", problems[0])

    def test_deleted_test_pin_is_reported(self) -> None:
        self.assert_problems(
            {"rslib/a.rs": "#[test]\nfn renamed_test() {}\n"},
            "`deleted_test`",
            "pinned 'deleted_test': test not found",
        )

    def test_missing_path_and_module_pins_are_reported(self) -> None:
        self.assert_problems(
            {},
            "`rslib/gone.rs`, `test_gone.py`, `gone_mod::test::*`",
            "path does not exist",
            "file not found",
            "module not found",
        )

    def test_module_pin_checks_leaf_in_that_module(self) -> None:
        files = {
            "rslib/a.rs": "#[cfg(test)]\nmod test {\n    fn present_test() {}\n}\n"
        }
        self.assert_problems(
            files,
            "`a::present_test`, `a::test::*`, `a::deleted_test`, `missing_mod::present_test`",
            "pinned 'a::deleted_test': test not found",
            "pinned 'missing_mod::present_test': module not found",
        )

    def test_tests_file_module_resolves_without_falling_back(self) -> None:
        files = {
            "rslib/src/sync/collection/mod.rs": "mod tests;\nfn production_helper() {}\n",
            "rslib/src/sync/collection/tests.rs": "#[test]\nfn fsrs_stale() {}\n",
        }
        self.assert_problems(
            files,
            "`sync::collection::tests::fsrs_stale`, `sync::collection::tests::deleted_test`, "
            "`sync::collection::tests::*`, `sync::collection::tests::production_helper`",
            "pinned 'sync::collection::tests::deleted_test': test not found",
            "pinned 'sync::collection::tests::production_helper': test not found",
        )

    def test_tests_wildcard_does_not_match_an_empty_tests_module(self) -> None:
        files = {
            "rslib/src/sync/collection/mod.rs": "mod tests;\nfn production() {}\n",
            "rslib/src/sync/collection/tests.rs": "use std::fmt;\n",
        }
        self.assert_problems(
            files, "`sync::collection::tests::*`", "no test matches wildcard"
        )

    def test_existing_path_wildcard_and_ts_title_pins_resolve(self) -> None:
        files = {
            "rslib/a.rs": "#[test]\nfn advance_restore_schedule() {}\n",
            "ts/lib/a.test.ts": 'it("optimize_all_presets_clears_the_parameters_it_cannot_use", () => {});\n',
            "qt/a.py": "def test_qt_thing():\n    pass\n",
        }
        problems = check_pins(
            files,
            "`rslib/a.rs`, `advance_*`, "
            "`optimize_all_presets_clears_the_parameters_it_cannot_use`, "
            "`qt/a.py`, `is_learning_start`, `https://example.invalid/path`",
        )
        self.assertEqual(problems, [])

    def test_ts_words_do_not_resolve_pins(self) -> None:
        files = {
            "ts/lib/a.test.ts": (
                'test("shows deck options", () => {\n'
                '  expect(value).toBe("retention");\n'
                "});\n"
            )
        }
        self.assert_problems(
            files,
            "`deck`, `retention`, `options`",
            "pinned 'deck': test not found",
            "pinned 'retention': test not found",
            "pinned 'options': test not found",
        )

    def test_prose_title_pins_match_ts_titles(self) -> None:
        title = "the steps warning shows for any step and only for a non-empty field"
        files = {"ts/lib/a.test.ts": f'it("{title}", () => {{}});\n'}
        self.assertEqual(check_pins(files, f"`{title}`"), [])
        self.assert_problems(
            files,
            "`the steps warning shows for every step`",
            "test title not found",
        )

    def test_class_pins_are_checked_and_unknown_forms_fail(self) -> None:
        self.assert_problems(
            {"rslib/a.rs": "struct LiveClass;\nfn test_one() {}\n"},
            "`LiveClass`, `SomeGoneClass`, `some-token`",
            "pinned 'SomeGoneClass': test not found",
            "pinned 'some-token': unrecognized pin form",
        )

    def test_http_prefixed_identifier_is_still_checked(self) -> None:
        self.assert_problems(
            {"rslib/a.rs": "fn other_test() {}\n"},
            "`http_retries_are_counted`",
            "pinned 'http_retries_are_counted': test not found",
        )

    def test_definitions_in_comments_and_strings_are_ignored(self) -> None:
        files = {
            "rslib/a.rs": (
                "// fn comment_only() {}\n"
                "/* struct BlockOnly; */\n"
                'const TEXT: &str = "struct StringOnly; fn quoted_only() {}";\n'
            ),
            "tools/fixture.py": (
                'SAMPLE = """\nfn fake_in_string() {}\n"""\n'
                "# def fake_in_comment(): pass\n"
            ),
        }
        tokens = (
            "comment_only",
            "BlockOnly",
            "StringOnly",
            "quoted_only",
            "fake_in_string",
            "fake_in_comment",
        )
        self.assert_problems(
            files,
            ", ".join(f"`{token}`" for token in tokens),
            *[f"pinned '{token}': test not found" for token in tokens],
        )

    def test_unpinned_entry_and_markup_only(self) -> None:
        spec = (
            entry("d.markup", "markup only; no unit test.")
            + "\n"
            + entry("d.empty", "no test named here", why="because.")
        )
        problems = check_pins(
            {"rslib/a.rs": "fn test_one() {}\n"}, "", {"spec/a.md": spec}
        )
        self.assertEqual(len(problems), 1)
        self.assertIn("(d.empty): **Pinned by:** has no backticked pin", problems[0])

    def test_path_pins_reject_absolute_and_traversal_paths(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            absolute = (root / "rslib/a.rs").as_posix()
            write(
                root / "spec", "a.md", entry("d.one", f"`{absolute}`, `../outside.py`")
            )
            write(root, "rslib/a.rs", "fn test_one() {}\n")
            problems, _ = spec_pins.check_specs(root)
        self.assertEqual(len(problems), 2)
        self.assertIn("path escapes the repository", "\n".join(problems))

    def test_ambiguous_files_and_modules_are_rejected(self) -> None:
        files = {
            "rslib/x/foo.rs": "#[test]\nfn present_test() {}\n",
            "rslib/y/foo.rs": "#[test]\nfn other_test() {}\n",
            "qt/tests/same_name_test.py": "def test_a():\n    pass\n",
            "rslib/tests/same_name_test.py": "def test_b():\n    pass\n",
        }
        self.assert_problems(
            files,
            "`foo::present_test`, `same_name_test.py`, `x::foo::present_test`, `y::foo::other_test`",
            "pinned 'foo::present_test': ambiguous module",
            "pinned 'same_name_test.py': ambiguous file name",
        )

    def test_annotated_pin_binding(self) -> None:
        files = {
            "rslib/a.rs": "fn target_test() {}\nfn first_test() {}\n",
            "rslib/b.rs": "fn other_test() {}\nfn second_test() {}\n",
            "ts/lib/a.test.ts": 'it("real title here", () => {});\n',
        }
        self.assert_problems(
            files,
            "`target_test` (`rslib/b.rs`), `first_test`, `second_test`\n(`rslib/a.rs`), "
            "`real title here` (`rslib/b.rs`)",
            "pinned 'target_test' in 'rslib/b.rs': test not found",
            "pinned 'second_test' in 'rslib/a.rs': test not found",
            "pinned 'real title here' in 'rslib/b.rs': test title not found",
        )
        # target_test in a.rs and the title in a.test.ts resolve when annotated correctly.
        self.assertEqual(
            check_pins(
                files,
                "`target_test` (`rslib/a.rs`), `real title here` (`ts/lib/a.test.ts`)",
            ),
            [],
        )

    def test_ts_regex_literals_and_strings_do_not_hide_or_fake_titles(self) -> None:
        files = {
            "ts/lib/a.test.ts": (
                'const q = /"[^"]*"/;\n'
                "const s = 'test(\"fake title\", () => {});';\n"
                'test("real title", () => {});\n'
            )
        }
        self.assertEqual(check_pins(files, "`real title`"), [])
        self.assert_problems(files, "`fake title`", "test title not found")

    def test_function_and_interface_pins_are_checked(self) -> None:
        files = {"ts/lib/a.ts": "export function build_row() {}\ninterface Row {}\n"}
        self.assertEqual(
            check_pins(files, "`build_row` (`ts/lib/a.ts`), `Row` (`ts/lib/a.ts`)"), []
        )

    def test_cli_exit_code_and_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write(root, "rslib/a.rs", "fn test_one() {}\n")
            write(root, "spec/a.md", entry("d.one", "`test_one`"))
            self.assertEqual(spec_pins.main(["--root", str(root)]), 0)
            write(root, "spec/b.md", entry("d.two", "`missing_test`"))
            self.assertEqual(spec_pins.main(["--root", str(root)]), 1)


if __name__ == "__main__":
    unittest.main()
