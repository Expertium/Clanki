<!--
Clanki's pull-request body. Keep it short: a reviewer must understand the
change in under a minute. The title's prefix says which kind of change this is,
and the comments below say what each kind needs. Delete a section that does
not apply instead of writing "N/A". This file and
.github/pull_request_template.md hold the same text (GitHub fills in the
.github one; keep the two in step). A body written by an AI agent ends with
"🤖 Written by an AI agent".
-->

## Needs a decision from a human

<!-- No. — or Yes, and what the decision is (a product choice, a behavior
change, anything not obviously right). Dependency bump: Yes only when one of
them crosses a major version, needs a migration or changes behavior. -->

No.

## How to reproduce the bug or see the feature

<!-- fix: numbered steps on the current main that show the bug.
feat: numbered steps that show the new behavior; a screenshot covers a visual
one. docs: the page and the sentence that was wrong. perf: the command, the
machine and what the measurement covers, so that it can be repeated.
refactor, test, dependency bump: delete this section. -->

1.
2.

## Cause

<!-- fix: why it happens. feat: what was missing, and why this is the shape of
the change. docs: why the sentence was wrong, and what is right. perf: what
was slow, and why. refactor, dependency bump: delete this section. -->

## Fix

<!-- What this PR does, and what a reviewer must not miss: a spec entry, a
migration, a wire-format change, a reserved proto or config field. Dependency
bump: what a reviewer must look at, or "nothing".

perf: add the speed protocol's numbers (AGENTS.md) — median before, median
after, the Wilcoxon p-value, and whether the output is bit-exact. A speedup
without them is not reviewable. -->

<details><summary>Checks</summary>

<!-- The local preflight commands you ran and their results (mandatory before
pushing: every changed test, targeted test suites, and relevant build/check;
e2e specs run against the built app, timing-sensitive ones repeated 3 times).
A docs-only change that touches nothing executable needs only the docs build;
a dependency bump needs only the CI run. Windows is the default CI check; add
the `check:linux` or `check:macos` label only when this PR fixes a Linux- or
macOS-specific bug. -->

</details>
