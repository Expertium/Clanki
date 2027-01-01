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


class SpecPinsTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_repo_spec_is_complete_and_pinned(self) -> None:
        problems, entries = spec_pins.check_specs(REPO_ROOT)
        self.assertGreater(entries, 100)
        self.assertEqual(problems, [])

    def test_missing_why_and_pinned_by_are_reported(self) -> None:
        write(self.root, "rslib/a.rs", "#[test]\nfn test_one() {}\n")
        write(
            self.root,
            "spec/a.md",
            "## d.one\n\nWhen x, y.\n**Pinned by:** `test_one`\n\n"
            "## d.two\n\nWhen x, z.\n**Why:** because.\n",
        )
        problems, entries = spec_pins.check_specs(self.root)
        self.assertEqual(entries, 2)
        self.assertEqual(len(problems), 2)
        self.assertIn("(d.one): missing **Why:**", problems[0])
        self.assertIn("(d.two): missing **Pinned by:**", problems[1])

    def test_missing_statement_and_empty_parts_are_reported(self) -> None:
        write(self.root, "rslib/a.rs", "fn test_one() {}\n")
        write(
            self.root,
            "spec/a.md",
            "## d.one\n\n**Why:** because.\n**Pinned by:** `test_one`\n\n"
            "## d.two\n\nWhen x, y.\n**Why:**\n**Pinned by:**\n",
        )
        problems, _ = spec_pins.check_specs(self.root)
        joined = "\n".join(problems)
        self.assertIn("(d.one): missing statement", joined)
        self.assertIn("(d.two): empty **Why:**", joined)
        self.assertIn("(d.two): empty **Pinned by:**", joined)

    def test_duplicate_ids_are_reported(self) -> None:
        write(self.root, "rslib/a.rs", "fn test_one() {}\n")
        write(self.root, "spec/a.md", entry("d.same", "`test_one`"))
        write(self.root, "spec/b.md", entry("d.same", "`test_one`"))
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 1)
        self.assertIn("duplicate spec ID 'd.same'", problems[0])

    def test_deleted_test_pin_is_reported(self) -> None:
        write(self.root, "rslib/a.rs", "#[test]\nfn renamed_test() {}\n")
        write(self.root, "spec/a.md", entry("d.one", "`deleted_test`"))
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 1)
        self.assertIn("pinned 'deleted_test': test not found", problems[0])

    def test_missing_path_and_module_pins_are_reported(self) -> None:
        write(
            self.root,
            "spec/a.md",
            entry("d.one", "`rslib/gone.rs`, `test_gone.py`, `gone_mod::test::*`"),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 3)
        self.assertIn("pinned 'rslib/gone.rs': path does not exist", problems[0])
        self.assertIn("pinned 'test_gone.py': file not found", problems[1])
        self.assertIn("pinned 'gone_mod::test::*': module not found", problems[2])

    def test_module_pin_checks_leaf_in_that_module(self) -> None:
        write(
            self.root,
            "rslib/a.rs",
            "#[cfg(test)]\nmod test {\n    #[test]\n    fn present_test() {}\n}\n",
        )
        write(
            self.root,
            "spec/a.md",
            entry(
                "d.one",
                "`a::present_test`, `a::test::*`, "
                "`a::deleted_test`, `missing_mod::present_test`",
            ),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 2)
        joined = "\n".join(problems)
        self.assertIn("pinned 'a::deleted_test': test not found", joined)
        self.assertIn("pinned 'missing_mod::present_test': module not found", joined)

    def test_tests_file_module_resolves_without_falling_back(self) -> None:
        write(
            self.root,
            "rslib/src/sync/collection/mod.rs",
            "mod tests;\nfn production_helper() {}\n",
        )
        write(
            self.root,
            "rslib/src/sync/collection/tests.rs",
            "#[test]\nfn fsrs_stale() {}\n",
        )
        write(
            self.root,
            "spec/a.md",
            entry(
                "d.one",
                "`sync::collection::tests::fsrs_stale`, "
                "`sync::collection::tests::deleted_test`, "
                "`sync::collection::tests::*`, "
                "`sync::collection::tests::production_helper`",
            ),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 2)
        joined = "\n".join(problems)
        self.assertIn(
            "pinned 'sync::collection::tests::deleted_test': test not found", joined
        )
        self.assertIn(
            "pinned 'sync::collection::tests::production_helper': test not found",
            joined,
        )

    def test_tests_wildcard_does_not_match_an_empty_tests_module(self) -> None:
        write(
            self.root,
            "rslib/src/sync/collection/mod.rs",
            "mod tests;\nfn production() {}\n",
        )
        write(self.root, "rslib/src/sync/collection/tests.rs", "use std::fmt;\n")
        write(
            self.root,
            "spec/a.md",
            entry("d.one", "`sync::collection::tests::*`"),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 1)
        self.assertIn("no test matches wildcard", problems[0])

    def test_existing_path_wildcard_and_ts_title_pins_resolve(self) -> None:
        write(self.root, "rslib/a.rs", "#[test]\nfn advance_restore_schedule() {}\n")
        write(
            self.root,
            "ts/lib/a.test.ts",
            'it("optimize_all_presets_clears_the_parameters_it_cannot_use", () => {});\n',
        )
        write(self.root, "qt/a.py", "def test_qt_thing():\n    pass\n")
        write(
            self.root,
            "spec/a.md",
            entry(
                "d.one",
                "`rslib/a.rs`, `advance_*`, "
                "`optimize_all_presets_clears_the_parameters_it_cannot_use`, "
                "`qt/a.py`, `is_learning_start`, `https://example.invalid/path`",
            ),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(problems, [])

    def test_ts_words_do_not_resolve_pins(self) -> None:
        write(
            self.root,
            "ts/lib/a.test.ts",
            'test("shows deck options", () => {\n'
            '  expect(value).toBe("retention");\n'
            "});\n",
        )
        write(
            self.root,
            "spec/a.md",
            entry("d.one", "`deck`, `retention`, `options`"),
        )
        problems, _ = spec_pins.check_specs(self.root)
        joined = "\n".join(problems)
        self.assertEqual(len(problems), 3)
        for word in ("deck", "retention", "options"):
            self.assertIn(f"pinned '{word}': test not found", joined)

    def test_prose_title_pins_match_ts_titles(self) -> None:
        write(
            self.root,
            "ts/lib/a.test.ts",
            'it("the steps warning shows for any step and only for a non-empty field", () => {});\n',
        )
        write(
            self.root,
            "spec/a.md",
            entry(
                "d.one",
                "`the steps warning shows for any step and only for a non-empty field`",
            ),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(problems, [])

    def test_renamed_prose_title_pin_is_reported(self) -> None:
        write(
            self.root,
            "ts/lib/a.test.ts",
            'it("the steps warning shows for any step", () => {});\n',
        )
        write(
            self.root,
            "spec/a.md",
            entry("d.one", "`the steps warning shows for every step`"),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 1)
        self.assertIn("test title not found", problems[0])

    def test_class_pins_are_checked_and_unknown_forms_fail(self) -> None:
        write(
            self.root,
            "rslib/a.rs",
            "struct LiveClass;\nfn test_one() {}\n",
        )
        write(
            self.root,
            "spec/a.md",
            entry("d.one", "`LiveClass`, `SomeGoneClass`, `some-token`"),
        )
        problems, _ = spec_pins.check_specs(self.root)
        joined = "\n".join(problems)
        self.assertEqual(len(problems), 2)
        self.assertIn("pinned 'SomeGoneClass': test not found", joined)
        self.assertIn("pinned 'some-token': unrecognized pin form", joined)

    def test_http_prefixed_identifier_is_still_checked(self) -> None:
        write(self.root, "rslib/a.rs", "fn other_test() {}\n")
        write(
            self.root,
            "spec/a.md",
            entry("d.one", "`http_retries_are_counted`"),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 1)
        self.assertIn("pinned 'http_retries_are_counted': test not found", problems[0])

    def test_definitions_in_comments_and_strings_are_ignored(self) -> None:
        write(
            self.root,
            "rslib/a.rs",
            "// fn comment_only() {}\n"
            "/* struct BlockOnly; */\n"
            'const TEXT: &str = "struct StringOnly; fn quoted_only() {}";\n',
        )
        write(
            self.root,
            "spec/a.md",
            entry(
                "d.one",
                "`comment_only`, `BlockOnly`, `StringOnly`, `quoted_only`",
            ),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 4)
        joined = "\n".join(problems)
        for token in ("comment_only", "BlockOnly", "StringOnly", "quoted_only"):
            self.assertIn(f"pinned '{token}': test not found", joined)

    def test_python_string_fixtures_do_not_resolve_pins(self) -> None:
        write(
            self.root,
            "tools/fixture.py",
            'SAMPLE = """\nfn fake_in_string() {}\n"""\n# def fake_in_comment(): pass\n',
        )
        write(
            self.root,
            "spec/a.md",
            entry("d.one", "`fake_in_string`, `fake_in_comment`"),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 2)
        joined = "\n".join(problems)
        self.assertIn("pinned 'fake_in_string': test not found", joined)
        self.assertIn("pinned 'fake_in_comment': test not found", joined)

    def test_unpinned_entry_and_markup_only(self) -> None:
        write(self.root, "rslib/a.rs", "fn test_one() {}\n")
        write(
            self.root,
            "spec/a.md",
            entry("d.markup", "markup only; no unit test.")
            + "\n"
            + entry("d.empty", "no test named here", why="because."),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 1)
        self.assertIn("(d.empty): **Pinned by:** has no backticked pin", problems[0])

    def test_path_pins_reject_absolute_and_traversal_paths(self) -> None:
        write(self.root, "rslib/a.rs", "fn test_one() {}\n")
        absolute = (self.root / "rslib/a.rs").as_posix()
        write(
            self.root,
            "spec/a.md",
            entry("d.one", f"`{absolute}`, `../outside.py`"),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 2)
        joined = "\n".join(problems)
        self.assertIn("path escapes the repository", joined)
        self.assertIn("pinned '../outside.py': path escapes the repository", joined)

    def test_ambiguous_files_and_modules_are_rejected(self) -> None:
        write(self.root, "rslib/x/foo.rs", "#[test]\nfn present_test() {}\n")
        write(self.root, "rslib/y/foo.rs", "#[test]\nfn other_test() {}\n")
        write(self.root, "qt/tests/same_name_test.py", "def test_a():\n    pass\n")
        write(self.root, "rslib/tests/same_name_test.py", "def test_b():\n    pass\n")
        write(
            self.root,
            "spec/a.md",
            entry(
                "d.one",
                "`foo::present_test`, `same_name_test.py`, "
                "`x::foo::present_test`, `y::foo::other_test`",
            ),
        )
        problems, _ = spec_pins.check_specs(self.root)
        self.assertEqual(len(problems), 2)
        joined = "\n".join(problems)
        self.assertIn("pinned 'foo::present_test': ambiguous module", joined)
        self.assertIn("pinned 'same_name_test.py': ambiguous file name", joined)

    def test_cli_exit_code_and_output(self) -> None:
        write(self.root, "rslib/a.rs", "fn test_one() {}\n")
        write(self.root, "spec/a.md", entry("d.one", "`test_one`"))
        self.assertEqual(spec_pins.main(["--root", str(self.root)]), 0)
        write(self.root, "spec/b.md", entry("d.two", "`missing_test`"))
        self.assertEqual(spec_pins.main(["--root", str(self.root)]), 1)


if __name__ == "__main__":
    unittest.main()
