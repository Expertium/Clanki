# ts

Svelte/TypeScript web UI served inside the Qt app.

- `routes/` — pages and dialogs (deck options, editor, graphs, preferences,
  card info, import pages).
- `lib/` — shared components and DOM/Svelte helpers. `lib/generated/` holds
  hand-written helpers (`lib/generated/ftl-helpers.ts`, `lib/generated/post.ts`);
  the generated backend lives in `out/ts/lib/generated/` and must never be
  edited by hand.
- `reviewer/` — reviewer UI; `src/` — shared TS entry code.
- `tests/` — Vitest unit tests; `tests/e2e/` — Playwright specs;
  `tests/e2e/state/` — mocked-state Playwright suite (no Anki process).

## Working here

- Playwright configs are at repo root: `playwright.config.ts` (real Anki),
  `playwright.state.config.ts` (mocked state). Commands: `just test-e2e`,
  `just test-e2e-state`, or `out/extracted/node/yarn.cmd test:e2e
  --shard=1/3`.
- Unit tests: `just test-ts` (or targeted Vitest via the built node env).
- Fast e2e shards rely on `ts/.svelte-kit` from the CI runtime cache; only run
  `svelte-kit:sync` when not on that cache path.
- For UI state, focus, event-timing or async reviewer bugs, run the affected
  Playwright spec; unit mocks alone are not enough.
