# Clanki

Clanki = **Anki + clanker**: a fork of Anki in which every change is made by AI.

## Lineage

- Base: **https://github.com/JSchoreels/anki/** — we branch from that fork, not
  from upstream `ankitects/anki`, because it already carries RWKV and FSRS work.
- Chain: `ankitects/anki` → `JSchoreels/anki` → **Clanki**.
- Fork point: commit `796f0140a` ("Test portable installer parsing as macOS"),
  aligned with Anki 26.09b1.
- `origin` points at the Clanki repo. The JSchoreels fork is the `upstream`
  remote. Never push to `upstream`.

## Navigation helper

`tools/nav.py` (stdlib only, works in any checkout) gives a fresh, on-demand map
and symbol lookup without a committed index that goes stale:

- `python tools/nav.py map` — generated source-directory map with file counts
  and line counts (`--depth N`; default 3). Use this before exploring a folder.
- `python tools/nav.py outline <path>` — definitions (`fn`, `def`, `class`,
  `let`/`const`, methods) for Rust/Python/TS/Svelte files or a directory
  (`--count` for files and symbol counts).
- `python tools/nav.py symbol <name>` — definition sites of a symbol.
- `python tools/nav.py callers <name>` — call sites (excluding declarations).
- `python tools/nav.py check-agents` — validates path references in the nested
  `AGENTS.md` guides (run it after moving files or guides; a local external
  watcher may also run it daily).

The hand-written recipes below add intent that a generated map cannot know;
run `nav.py map` for exact current paths and counts.

## Repository map

The minimum map for finding code:

- `rslib/` — core Rust backend: collection, scheduler, sync, media, import/export, stats, config.
  - `rslib/src/scheduler/` — queues, states, answering, FSRS, RWKV scheduling (`rwkv.rs`, `rwkv_curve_recall.rs`) and `rwkv_inputs/`.
  - `rslib/src/rwkv/` — RWKV inference/runtime; owned by the separate RWKV session.
  - `rslib/src/sync/` — sync wire protocol (`version.rs`) and client merge/reconcile logic.
  - `rslib/src/deckconfig/` — presets and Clanki fork fields; `rslib/src/config/` holds config keys.
  - `rslib/i18n/` — generates Rust/TS/Python translation APIs from `ftl/`.
- `proto/` — protobuf RPC/message definitions shared by Rust, Python and TypeScript. Change these first, then rebuild.
- `pylib/` — Python layer over Rust: `pylib/anki/` is the public Python API, `pylib/rsbridge/` the PyO3 bridge, `pylib/tests/` its tests.
- `qt/` — PyQt desktop app and installer. `qt/aqt/` is the main GUI plus `mediasrv.py` (web bridge), native Clanki modules `ankiconnect*.py`, `review_heatmap*.py`, `ui_split*.py` and `rwkv_scheduler.py`; `qt/tests/` holds Python/Qt tests; `qt/installer/` holds Briefcase templates.
- `ts/` — Svelte/TypeScript web UI served inside Qt. `ts/routes/` has pages and dialogs (deck options, editor, graphs, preferences, card info), `ts/lib/` shared components/dom helpers/generated backend, `ts/reviewer/` the reviewer UI, `ts/tests/` unit tests and `ts/tests/e2e/` Playwright tests (`ts/tests/e2e/state/` is the mocked-state suite).
- `ftl/` — Fluent translations (`ftl/core/`, `ftl/qt/`); add strings there, not in generated APIs.
- `spec/` — Clanki behavior spec, one stable-ID entry per divergence or touched behavior (`scheduling.md`, `sync.md`, `deck-options.md`, `reviewer.md`, `ui.md`, `ankiconnect.md`, `database.md`, `branding.md`, `updates.md`).
- `tools/` — helper scripts: `tools/run.py`, `tools/clanki_launch.py`, `tools/nav.py` (repo map/symbol lookup), coverage (`tools/coverage/`), lint helpers (`tools/minilints/`), docs converter and build helpers.
- `build/` and `justfile` — custom build system (`build/runner`, `build/ninja_gen`) and task entry points. `out/` is generated build output; ignore it as source, but generated code under `out/{pylib/anki,qt/_aqt,ts/lib/generated}` can help when debugging cross-language calls.
- `docs/`, `docs-site/` — docs; `docs-site/developers/` holds contributor docs (unit-testing, coverage, e2e).
- `release-notes/` — one new `.md` file per user-visible change; `RELEASE.md` is assembled at release time.
- `.github/workflows/` — CI (Windows default check, docs, release, Sonar, cache pruning); `PR_TEMPLATE.md` mirrors `.github/pull_request_template.md`.

### Task recipes: where to start

Use these entry points before opening broad folders. `rg` a symbol or spec ID,
then read the nearest nested `AGENTS.md` if there is one.

- **Review, answer, scheduling, FSRS, RWKV intervals:** `proto/anki/scheduler.proto`
  (if the RPC shape is involved) → `rslib/src/scheduler/` (`answering/`,
  `queue/`, `states/`, `fsrs/`, `rwkv.rs`, `rwkv_curve_recall.rs`,
  `rwkv_inputs/`) → `pylib/anki/scheduler/` → `qt/aqt/reviewer.py` /
  `ts/reviewer/`. Spec: `spec/scheduling.md`. See `rslib/src/scheduler/AGENTS.md`.
- **Presets, config keys, deck options:** `proto/anki/config.proto` /
  `deck_config.proto` → `rslib/src/config/` (typed keys in `bool.rs`,
  `number.rs`, `string.rs`, `deck.rs`) and `rslib/src/deckconfig/` →
  `ts/routes/deck-options/`, `qt/aqt/deckoptions.py`. Spec:
  `spec/deck-options.md`.
- **Sync:** `rslib/src/sync/` (`version.rs` wire version, `collection/`
  chunks/merge, `media/`, `http_server/`), `proto/anki/sync.proto`, and
  `spec/sync.md`. See `rslib/src/sync/AGENTS.md`.
- **Database schema, storage, migrations:** `rslib/src/storage/` and
  `rslib/src/storage/sqlite.rs` / schema files; `spec/database.md`. The
  collection schema is observable behavior.
- **Protobuf RPC / backend methods:** edit `proto/anki/*.proto` first, then
  rebuild (`./ninja` on this machine; never edit generated code under `out/`).
  Implement in `rslib/src/backend/`, expose via `pylib/rsbridge/` and the
  generated `out/ts/lib/generated/backend.ts`. `proto/anki/backend.proto` holds
  the RPC service surface.
- **Translations:** add strings to `ftl/core/` (shared) or `ftl/qt/`
  (Qt-only); `rslib/i18n/` generates the typed Rust/TS/Python APIs. Do not
  edit generated i18n bindings.
- **Cards, notes, templates, rendering:** `rslib/src/card/`,
  `rslib/src/notes/`, `rslib/src/notetype/`, `rslib/src/card_rendering/`;
  editors in `qt/aqt/clayout.py`, `qt/aqt/editor.py` and
  `ts/routes/editor/`.
- **Import/export and CSV/package dialogs:** `rslib/src/import_export/`,
  `proto/anki/import_export.proto`, `qt/aqt/import_export/`, and
  `ts/routes/import-*`.
- **Search, stats, graphs:** `rslib/src/search/` and `rslib/src/stats/`;
  graphs UI in `ts/routes/graphs/`; Qt entry points
  `qt/aqt/stats.py`, `stats_metrics.py`, `stats_prefetch.py`.
- **Qt GUI / web bridge:** `qt/aqt/` (`main.py`, `reviewer.py`,
  `browser/`, `operations/`, `mediasrv.py`); tests in `qt/tests/`. See
  `qt/aqt/AGENTS.md`.
- **Svelte/TS pages and components:** `ts/routes/`, `ts/lib/`, `ts/reviewer/`;
  unit tests in `ts/tests/`, browser e2e in `ts/tests/e2e/`. See `ts/AGENTS.md`.
- **Clanki native forks:** AnkiConnect `qt/aqt/ankiconnect*.py` +
  `spec/ankiconnect.md`; Review Heatmap `qt/aqt/review_heatmap*.py`;
  Simplified/Advanced UI `qt/aqt/ui_split*.py` + `ts/routes/preferences/`;
  RWKV scheduling glue `qt/aqt/rwkv_scheduler.py` +
  `rslib/src/scheduler/rwkv*.rs`; branding `qt/aqt/branding.py` +
  `spec/branding.md`; updates `qt/aqt/update.py` + `spec/updates.md`.
- **RWKV runtime/kernel:** `rslib/src/rwkv/` is owned by the separate RWKV
  session; read `rslib/src/rwkv/AGENTS.md` before touching it. Scheduling
  integration lives in `rslib/src/scheduler/rwkv*.rs`; benchmarks and notes
  in `docs/rwkv.MD`, `qt/aqt/rwkv_inference/`.
- **CI, coverage, build:** `.github/workflows/ci.yml` and
  `.github/actions/` (caches and fast path), `tools/coverage/` (coverage
  runners, sharding, regression gate), `justfile` and `build/`. Measured
  performance work follows the protocol in Planned direction item 7.

## Planned direction

1. **RWKV neural network** for scheduling. A **separate Claude session** works on
   making it more accurate and more efficient. Do not duplicate or rewrite that
   work here without checking first.
   Done 2026-09-13: RWKV-Curve intervals now go through the same fuzz, load
   balancer and sibling dispersal as FSRS intervals (`spec/scheduling.md`,
   `sched.rwkv-curve-fuzz`). Before that, RWKV-Curve overwrote the fuzzed
   state and zeroed the delta, so making RWKV the default would have switched
   fuzz off for everyone.
2. **UI split: Simplified / Advanced**, in the SuperMemo style. **Simplified is
   the default.** Many settings get hidden. The current deck-options UI is far
   too complex, even by the standards of Anki power users. Hiding a setting is a
   UI change, not a behavior change — the underlying setting keeps working.
   Done 2026-09-14: the deck-options page in Simple mode is one section
   (`ts/routes/deck-options/SimpleOptions.svelte`; `spec/deck-options.md`,
   `deck-options.simple-view`): New cards/day, Maximum reviews/day, Algorithm
   with desired retention (plus the FSRS-7 First intervals table, the
   RWKV-Instant box and the RWKV-Curve reschedule button), one Bury siblings
   switch (all three bury settings), Play audio automatically, one
   On-screen timer switch (show + stop on
   answer), Easy Days. Advanced mode keeps the per-topic sections. Alongside:
   new presets have empty steps and run RWKV-Curve
   (`deck-options.new-preset-defaults`; the Rust and Python test fixtures
   `Collection::new()` / `getEmptyCol()` restate the upstream SM-2 preset so
   the upstream tests keep their assumptions), and historical retention is
   fixed at 0.9 (`deck-options.historical-retention-fixed`). Later the same
   day: "Allow same-day review for (re)learning steps" is always on and
   "New cards ignore review limit" is always off, both controls removed
   (`spec/scheduling.md`, `sched.same-day-steps-always-on`,
   `sched.new-cards-never-ignore-review-limit`); the Algorithm dropdown is
   Advanced-only, the Easy Days sliders sit behind a collapsed expander, and
   the one rescheduling control is the "Reschedule cards when desired
   retention changes" setting (every algorithm; the manual RWKV-Curve
   reschedule button is gone). Then: the four collection-wide settings
   (Limits start from top, Skip learning/relearning queues, the reschedule
   choice, Custom scheduling) moved to Preferences > Review
   (`deck-options.collection-wide-in-preferences`; the deck-options save
   ignores their request fields; Skip learning/relearning queues was then
   replaced by the per-preset "Max number of same-day reviews",
   `sched.max-same-day-reviews`), "Optimize Current Preset" and the
   health-check switch are gone, and "Optimize All Presets" shows in both
   modes (`deck-options.fsrs-only-controls`).
   **Simple-mode rule (Andrew, 2026-12-22): In Simple UI mode, every single
   setting and every single user-facing text string must fight for its
   existence. Simple mode must be as simple as possible while still keeping
   core functionality. Before adding or keeping any setting, control, label,
   description, tooltip, notice or status text in Simple mode, justify why the
   feature cannot work without it; otherwise move it to Advanced mode or remove
   it.** Simple mode is a subset of Advanced: it may hide or relabel controls,
   but never adds a control that Advanced does not have.
3. **Rescheduling must not write to the card's history.** Done 2026-09-14:
   the FSRS "reschedule cards on change" path no longer logs a `Rescheduled`
   review-log row (the RWKV-Curve reschedule never did). See
   `spec/scheduling.md`, `sched.reschedule-no-revlog`.
4. **Native AnkiConnect.** Integrate the functionality of
   https://github.com/JSchoreels/anki-connect into the core, so it does not need
   to be installed as an add-on. Its HTTP API surface is a hard compatibility
   boundary: existing AnkiConnect clients must keep working.
   Done 2026-09-16: `qt/aqt/ankiconnect.py` (actions, settings, add-on
   takeover), `ankiconnect_server.py` (HTTP, off the main thread),
   `ankiconnect_edit.py`, `ankiconnect_prefs.py` (Preferences > AnkiConnect,
   off by default; settings in the profile manager's global meta under
   `ankiConnect`); every action of the add-on (AnkiWeb 2055492159) and of
   the JSchoreels fork; an enabled add-on is disabled at start-up and the
   built-in one turned on (`spec/ankiconnect.md`).
5. **A few Search Stats Extended graphs.** Port a **handful** of the graphs from
   https://github.com/JSchoreels/Anki-Search-Stats-Extended — deliberately **not**
   all of them. Ask which ones before porting; picking the subset is a product
   decision, not an implementation detail.
6. Many smaller changes and tweaks.
7. **A big speed overhaul of Clanki** (Andrew, 2026-09-14). Every claimed
   speedup of any part of the code must follow this measurement protocol:
   1. Isolate the part under test. Never benchmark it inside a running Anki
      copy; drive the isolated function or module directly.
   2. Run "before" and "after" **in parallel**, each on one CPU thread with
      the worker pinned to its own core, so that any outside disturbance
      (another process, thermal or power events) hits both runs alike
      instead of one of them. Lock the CPU frequency first with a PowerShell
      command (`powercfg` min/max processor state to the same value; restore
      it afterwards).
   3. Collect at least 100 independent measurements for "before" and 100 for
      "after".
   4. Decide with the Wilcoxon signed-rank test on the paired measurements.
      Accept a speedup only when the p-value is below 0.01 **and** the
      median speedup is at least 2.5%. Anything else is "no change", however
      promising it looks.

   And a rule on what a speedup may change in the outputs:
   - Bit-exact speedups (the output does not change at all) are always
     welcome.
   - A speedup that is not bit-exact but only causes minor output differences
     that do not matter in practice is fine, provided you are sure nothing
     breaks in a subtle way. Always ask yourself "Is there an edge case where
     this would blow up?" and check it before applying.
   - A speedup that is not bit-exact and changes the outputs significantly is
     applied only after consulting Andrew.

   Second pass (Andrew, 2026-09-15): after every accepted speedup, past and
   future, go over the same part of the code again and look for a further
   speedup, under the same protocol. **Always** do this second pass; a
   speedup is not finished until its second pass has run (and found another
   accepted speedup or nothing more worth doing).

   Scope (Andrew, 2026-09-15 evening): anything that could possibly cause a
   lag in the UI is in scope, not only the items in the speed plan. The main
   goal is a UI that is as responsive as possible: every click, key press,
   screen change and redraw (deck list, overview, reviewer, Browser, editor,
   deck options, stats, card info, dialogs, start-up, sync) should respond
   without a visible delay. Work that blocks the main (UI) thread is the
   first suspect; moving it off the main thread counts as a speedup of the
   UI and follows the same protocol.
8. **Anti-bloat simplification sweep, once every 4 months** (Andrew,
   2026-09-15). Sweep the entire Clanki codebase, excluding `.md` files and
   any other non-code files, for code that can be simplified. The first sweep
   runs before Clanki's release; the 4-month count starts then. A
   simplification is accepted only if it meets all four rules:
   1. **Bit-exact**: no change to the outputs.
   2. **Speed**: execution speed the same as before or higher,
      speed(after) ≥ speed(before).
   3. **Lines of code** (not counting comments): strictly fewer,
      LOC(after) < LOC(before).
   4. **Cognitive load** (how hard the code is to understand; this needs
      judgement): the same or lower, difficulty(after) ≤ difficulty(before).

   In short: a pure refactor that makes the code shorter and does not make
   it slower or harder to understand. The best case lowers both the line
   count and the cognitive load. Such commits are `refactor:` commits.
   Clever one-liners are welcome as long as they don't look like a magic
   spell: don't Goodhart yourself by cutting lines at the expense of
   clarity.

   The same sweep also looks for **dead code** (Andrew, 2026-09-19), of two
   kinds:
   1. **Unused**: a variable, function, class, parameter, import, proto
      field, RPC or config key that is declared but never read or called.
   2. **Unseen**: code that runs and computes something, but whose result
      never reaches the user anywhere: a value computed and then thrown
      away, only logged, or stored where nothing reads it; a branch that no
      input can reach; a UI element that is never shown.

   Removing dead code must meet the same four rules. Before removing, check
   the other readers that the behavior contract below names, not only
   Clanki's own UI: the collection DB and sync (official Anki and AnkiDroid
   read what we write), add-ons (anything public in `aqt`/`anki` may have
   callers outside this repo, and hook names are API), AnkiConnect clients,
   files on disk, and tests that pin a spec entry. Code whose result reaches
   one of those, even though no screen shows it, is not dead: list it and
   ask Andrew instead of removing it. Proto fields and config keys are
   `reserved`, not reused, when removed.

9. **Everything Just Works** (Andrew, 2026-09-19). Neither FSRS nor RWKV may
   make the user decide to optimize parameters or rebuild states. Clanki
   does that work automatically.
   - **FSRS-7:** automatic optimization every N days, as a Deck Options
     setting.
   - **RWKV:** if the states are not available for any reason (missing,
     stale, synced reviews older than the replay window, a new model), Clanki
     rebuilds them automatically, in the background with a progress window.

   A message or a button that asks the user to optimize, rebuild, read the
   history again or prepare data is a design bug. Manual buttons may stay
   in Advanced mode as a fallback only.

10. **Start-up is near-instant** (Andrew, 2026-09-20). No heavy work before
    the main window is interactive and no heavy work in front of the user's
    first clicks. Work that must happen runs later: only while the user is
    idle, in batches, off the main thread, pausing when the user comes back,
    and cancellable. Work a screen needs is loaded when that screen needs
    it, not "just in case" at start-up. This does not cancel item 9: the
    passes still run by themselves, only never at start-up and never in the
    user's way. Before adding anything to `profile_did_open`, ask what the
    user sees in the first seconds.

    Andrew's words: "I think we have to move away from the 'do a lot of
    stuff on startup' approach. Starting Clanki should be near-instantaneous."

11. **No waiting windows** (Andrew, 2026-09-20). Clanki shows no progress
    or waiting window ("Processing...", "Getting review data ready...",
    "Preparing...", "Starting...") at start-up, and none when the user
    clicks anything. The only exceptions are the waits the user asks for
    and expects: optimizing FSRS-7 parameters, creating a backup, checking
    the database, checking the media, and operations of that kind. The
    slowest Stats graphs show "Calculating..." instead of a window. Rule of
    thumb: the whole path from starting Clanki, to clicking a deck, to
    reviewing a card is seamless.

    Everything else runs in the background, in small pieces, and steps
    aside for the user; a screen without its data shows its own quiet state
    instead of a modal window. This is item 10 seen from the user's side:
    "There is too much stuff that interrupts the user's experience."

    **Amendment (Andrew, 2026-09-21): a one-time first-start bar is
    allowed.** A loading bar at start-up is fine when it meets both
    conditions: (1) the work is expected to finish in under 15 seconds, and
    (2) it runs only on the very first start ever and is expected never to
    run again, unless Clanki's code changes in a major way or the user's
    data got corrupted.

    Andrew's words: "A loading bar is ok if it meets 2 conditions: 1) The
    process is expected to finish in <15 seconds 2) It runs ONLY on the
    first ever startup, and is expected to never run again, unless there is
    a major change to Clanki's code or unless the user's data got corrupted
    somehow."

    This covers one-time preparation, such as building a database index on
    a collection that has none. It does not reopen recurring work: a bar
    that can appear a second time in normal use fails condition 2, and work
    that is only "usually fast" fails condition 1. Measure both before
    claiming them, and say the measured number in the pull request.

12. **The CPU is the main source of compute** (Andrew, 2026-09-20). Clanki
    must work well with no GPU at all, "especially on mobile devices". A
    GPU path may exist and may be much faster, but it is a bonus: optional,
    falling back to the CPU, and giving the same results.

    Andrew's words: "Using GPU is ok, but we need to make sure Clanki works
    well even without it, especially on mobile devices. GPU can be a bonus,
    not the main source of compute."

    How this changes the speed work of item 7:
    - Optimize the CPU path first, and measure it first. A CPU speedup
      counts. A GPU speedup that hides an unimproved CPU path does not.
    - State the CPU number whenever proposing GPU work, and never offer a
      GPU path as the answer to a slow CPU path.
    - Andrew's own machine has an RTX 4070 with 12 GB. A measurement on it
      is not evidence about users; the phone clients are the hardest case.

13. **Performance-critical code belongs in Rust** (Andrew, 2026-09-20,
    restated 2026-09-21). Moving code from Python to Rust needs no
    permission: "feel free to move as much code as you want from Python into
    Rust if that improves performance", and "if some Python code is slow,
    feel free to rewrite it in Rust. Ideally, everything performance-critical
    in Clanki should be rewritten in Rust."

    Read that as a direction, not only a permission. Python on a hot path is
    something to plan out of the codebase, not something to leave until it
    complains. Python holds the GIL and blocks the UI thread, so the heavy
    loops -- replay, scoring, writing rows, anything that touches every
    review -- belong in `rslib`, with a thin Python layer that calls them.

    Three limits stay:
    - Measure first. A Rust rewrite of code that is not on a hot path spends
      effort and buys nothing. Item 7's protocol still decides.
    - `rslib/src/rwkv` is the RWKV session's area. Measure freely there and
      hand the change over rather than making it.
    - A move that changes observable behavior is still a `behavior:` change,
      with a spec entry and a pinning test.

    When a change touches slow Python for another reason, say in the pull
    request whether that code belongs in Rust, and file it if it does.

## Changes already made in Clanki

- Review Heatmap made native (2026-09-15): `qt/aqt/review_heatmap.py` plus
  the add-on's JS bundle vendored under `qt/aqt/data/web/js/vendor/`
  (`spec/ui.md`, `ui.review-heatmap`). All the add-on's settings, in the
  Preferences > Review Heatmap tab (`qt/aqt/review_heatmap_prefs.py`;
  stored under the `reviewHeatmap` collection config key, the on/off switch
  is `BoolKey::ReviewHeatmapEnabled`); an installed add-on is disabled at
  start-up with a one-time notice.
- Ported upstream PR 4717 (FSRS sync reconciliation, JSchoreels) with
  Andrew's 2026-06-20 review fixes (2026-09-14): after a normal sync the
  client rebuilds the FSRS data of conflicting cards from the merged review
  log (`spec/sync.md`). The schedule half is gated by the remembered
  "Reschedule cards when desired retention changes" choice (`BoolKey::FsrsReschedule`; a
  Preferences setting since 2026-09-14, before that written on deck-options
  save while the switch itself was never persisted), never fires on
  a pure deck move, and restores the last real review's interval instead of
  recomputing with `next_interval`, so it needs no `Rescheduler` at all;
  agreed memory state survives an itemless reconcile; a forgotten card stays
  forgotten; no review-log rows are written. Wire protocol unchanged.
- Branding (2026-09-14): the visible product name is `aqt.APP_NAME` =
  "Clanki" (window titles, dialogs, About, installer `formal_name`, English
  ftl strings about the running app). The version string add-ons read stays
  the official Anki release number, and the data folder stays `Anki2`
  (`spec/branding.md`). When merging upstream, re-run the ftl rename rule in
  the spec rather than hand-editing strings.
- Removed Dynamic Desired Retention (ADR) end to end (2026-09-14): proto
  fields reserved, `rslib/src/scheduler/fsrs/dynamic_desired_retention.rs`,
  the deck-options controls, the simulator mode, the plot page and the add-on
  hooks are gone. Legacy presets still load (`spec/scheduling.md`,
  `sched.no-dynamic-desired-retention`). The `fsrs` crate dependency stays.
- The simulator is FSRS-only (2026-09-14): the RWKV workload simulation path
  is gone end to end (`SimulatorModal.svelte` run mode and FSRS/RWKV
  comparison, the `rwkv_workload_*` request fields, now reserved 36-38, the
  `*RwkvWorkload` mediasrv handlers and the Python simulation in
  `qt/aqt/rwkv_scheduler.py`). A correct RWKV simulator is out of scope
  (`spec/deck-options.md`, `deck-options.simulator-fsrs-only`).
  `scheduler::rwkv::relative_overdueness` is a shared review-order helper and
  stays. The Rust `rwkv::simulate_workload` and its `rsbridge` binding are
  now unreachable from Python but were left for the RWKV session to remove.
- Removed `+fsrs7` from the version name. `.version` now tracks the official
  Anki release (`26.09` since the 26.09 merge; it was `26.09b1+fsrs7`).
  Note: `qt/tests/test_update.py` still hardcodes
  `26.09b1+fsrs7` in its own fixtures. That test does not read `.version`, so it
  still passes. The fork's release tags used the `+fsrs7.build.N` form.

---

# Behavior contract

- **Code is disposable; observable behavior is sacred.** Observable behavior =
  anything a user, the sync server, an add-on, or the collection DB can detect:
  card scheduling outcomes, intervals, queue order, DB contents, API responses,
  file formats. **NOT** behavior: speed, memory, internal structure, log text.
- Refactor as aggressively as you like, **if the behavior-lock tests pass**. No
  behavior-lock test covering the area = write one first, then refactor.
- Never change observable behavior unless the user explicitly asked for that
  change in this conversation. This includes bug fixes: if the fix changes
  input→output, say so and wait for approval.
- **Chesterton's Fence applies to behavior, not code.** If you cannot tell why
  the system behaves some way — especially anything "obviously wrong" — ask.
  Users may depend on it (Hyrum's Law).

The load-bearing quirks in Anki specifically are: the collection database
schema, the sync **wire protocol**, the add-on API surface, and scheduling
outcomes that users' review histories are built on. Treat all four as behavior.

"Sync wire protocol" means exactly three things: the serialized shapes
(`Chunk`, `UnchunkedChanges`, `SyncMeta`, graves), the protocol version
constants in `rslib/src/sync/version.rs`, and the collection schema on full
sync. Those are what AnkiWeb sees. They must not change, or AnkiWeb sync dies.
**Client-side merge logic is fair game** — what the client does with rows after
it receives them (`apply_chunk`, `merge_cards`, post-sync reconcile passes).
The JSchoreels fork already diverges there (observation hooks feeding
`remote_review_ids` to the RWKV cache), and AnkiWeb cannot tell. Merge logic is
still observable behavior, because it decides DB contents after a sync, so it
needs a `spec/sync.md` entry and pinning tests like anything else.

Why the enforcement matters here: Anki is Rust + TypeScript/Svelte + Python, and
the user reads only the Python. For most of this codebase **the test suite is
the only reviewer that exists**. A large diff is exactly where a silent behavior
change hides. The scheduler is deterministic given (collection state, review
log, clock), so golden tests (simulate N reviews, snapshot the resulting
intervals and queue) plus property tests are a genuinely strong behavior lock.

# Tests

- **Tests are for code, never for documentation** (Andrew, 2026-11-19): "Tests
  should never run on docs. Tests are for code only." A test exists to guard
  code, so:
  1. A change that touches only documentation -- `.md` and `.mdx` files,
     `docs/`, `docs-site/`, their images -- must not run the test suite. A
     documentation edit must not be able to fail a code test, and must not pay
     for a run of one.
  2. Do not add a test whose subject is documentation: no test that reads the
     manual, `docs/`, `docs-site/` or the release notes and asserts something
     about their content. Documentation is checked by its own tools (the Docs
     Site workflow) and by reading.

- **Mandatory local run-based preflight before every push** (Andrew,
  2026-12-22). CI is a backstop, never the first run of a test. Before every
  `git push`, including follow-up pushes to an open PR:
  1. Run the affected tests locally against the actual built code or app:
     targeted Rust tests, Python `pytest`, TypeScript/Vitest tests, and every
     changed or added e2e/Playwright spec. For UI, e2e, sync, timing, or async
     state changes, run the affected spec against a real temporary Anki build;
     lint, typecheck, or a unit mock is not enough. Timing-sensitive e2e specs
     run at least 3 consecutive times.
  2. Make sure a changed or new test can fail for the reason it guards: it must
     pass when the feature is right and fail when the behavior is broken (or
     have been observed failing before the fix). A test that passes on both
     sides is not a preflight.
  3. Run the narrowest relevant build and check before pushing: target the
     changed Rust crate/test, `just lint` / Python tests / TypeScript tests, or
     the matching `./ninja` targets on Windows. Do not push code whose changed
     tests or checks have not been executed locally.
  4. Record the exact preflight commands and their results in the PR
     `<details><summary>Checks</summary>` block. If a test could not run because
     of the environment, name the test and the reason; never report it as
     passing.

- **Tests fail closed and assert behavior** (Andrew, 2026-12-22). A test must
  fail when the behavior breaks, not silently skip the interesting assertion.
  Do not write:
  - conditional clicks or assertions whose branch is skipped when an element
    or state is absent;
  - discarded results (`let _ = ...`, ignored return values) that are never
    asserted;
  - assertions that only check an element is attached, exists in a collection,
    or has rendered, instead of the user-visible behavior, call, state change,
    or output;
  - assertions that are already true before the action, depend on a guessed
    sleep, or pass regardless of what the action did.

  Wait explicitly for the expected state, assert the concrete outcome (value,
  text, call arguments, DB row, queue state), and make a missing precondition
  fail the test with a clear message. If a negative path is intended, assert
  that it happened.

- **Fixtures and selectors use the real source of truth** (Andrew,
  2026-12-22). Never re-declare a production string, enum value, config key,
  protobuf shape, selector, or format in a test fixture or helper when the
  production code can provide it. Import production constants, formatters,
  generated schemas, and constructors; use stable roles, labels, or test IDs
  owned by the component rather than copied visible text or CSS selectors.
  Build fixture state through the same API/constructor as production (including
  profile setup helpers such as `prepare_for_update`) and include every field
  the real object requires, including explicit "unset" values. If production
  cannot expose something the test needs, add a small shared source-of-truth
  helper in production instead of duplicating the logic in the test. Frozen
  legacy examples are allowed only in compatibility-format tests and must be
  clearly labelled as such.

# Spec (`spec/` directory)

- `spec/` holds the **current intended behavior** in natural language, organized
  by **behavior domain**, not by code file (`spec/scheduling.md`, `spec/sync.md`,
  `spec/deck-options.md`, `spec/ankiconnect.md`, `spec/database.md`). Code files move and get rewritten; behavior domains are
  stable.
- **One entry per behavior**, with four parts: a stable ID heading (e.g.
  `sched.fuzz-interval`), a testable "given X, the system does Y" statement, a
  **Why:** line, and a **Pinned by:** line naming the tests that lock it. If you
  cannot write the statement as "given X, the system does Y", the entry is too
  vague — split it. Example:

  ```markdown
  ## sched.fuzz-interval

  When the scheduler computes an interval of 3 days or more, it applies a random
  fuzz of ±5% (minimum ±1 day), seeded per card. Intervals under 3 days get no fuzz.
  **Why:** cards introduced together would otherwise stay synchronized forever.
  **Pinned by:** `test_fuzz_bounds`, `test_no_fuzz_short_intervals`
  ```

- Entries state **current** behavior only — no history. The git history of
  `spec/` is the change log: `git diff` of a `behavior:` commit is the
  before/after description, and `git log --follow spec/scheduling.md` is the
  full audit trail, generated for free. One artifact, so it cannot drift from
  itself.
- **Baseline rule:** any behavior with no entry in `spec/` is expected to match
  the fork point recorded in `spec/README.md`. Upstream is the implicit spec.
  `spec/` accumulates only divergences and touched areas — this is what makes
  the scheme affordable for a fork.
- Every intentional behavior change edits the relevant spec entry **and** its
  pinning test **in the same commit**, prefixed `behavior:`. Behavior-preserving
  work is prefixed `refactor:` and must not touch `spec/`. Deciding which prefix
  applies, before making the change, is where mistakes get caught.
- Before refactoring an unspecced area, add the entry for the behavior you are
  about to preserve. The moment you study old behavior in order to keep it is
  the cheapest moment to write it down. **Never backfill `spec/` beyond that.**
- Never write an entry for internals (speed, memory, structure).
- `python3 tools/spec_pins.py` (run by CI) checks that every entry has its ID,
  statement, **Why:** and **Pinned by:** parts, and that each backticked pin
  resolves to an existing file, callable or test title. A renamed or deleted
  test therefore fails the check instead of leaving the spec stale.

# Pull requests

- **After three review rounds, rethink the approach** (Andrew, 2026-12-31):
  stop adding incremental patches. Re-read the whole PR and look for a
  different approach or implementation, then rewrite it or propose the new
  design instead of another patch.
- The body follows `PR_TEMPLATE.md`; GitHub fills in
  `.github/pull_request_template.md`, which holds the same text (keep the two
  in step). Do not use the upstream Anki checklist ("Linked issue", "How to
  test", "UI evidence", ...): it asks for things a Clanki pull request does
  not need.
- The body has four short sections:
  1. **Needs a decision from a human** — `No.`, or `Yes` and the decision (a
     product choice, a behavior change, anything not obviously right).
  2. **How to reproduce the bug or see the feature** — a bug fix gives
     numbered steps on the current `main` that show the bug; a feature gives
     the steps that show the new behavior (a screenshot for a visual one); a
     docs change gives the page and the sentence that was wrong; a
     performance change gives the command, the machine and what the
     measurement covers.
  3. **Cause** — a bug fix says why it happens; a feature says what was
     missing and why this is the shape of the change; a docs change says why
     the sentence was wrong; a performance change says what was slow.
  4. **Fix** — what the change does and what a reviewer must not miss: a spec
     entry, a migration, a wire-format change. The checks go in a collapsed
     `<details><summary>Checks</summary>` block at the end.
- Delete a section that does not apply; never leave one that says `N/A`. A
  refactor and a dependency bump delete sections 2 and 3. A test change
  deletes section 2.
- A performance change (`perf:`) states the speed protocol's numbers: median
  before, median after, the Wilcoxon p-value, and whether the output is
  bit-exact. A claimed speedup without them is not reviewable.
- A dependency bump keeps Dependabot's body: it already lists every change
  and links every changelog. The only thing to add is the decision line, and
  only when a bump crosses a major version, needs a migration or changes
  behavior. The CI run is the test.
- A docs-only change that touches nothing executable has no reproduce steps
  and needs only the docs build in the checks block.
- The title starts with the change type: `fix:`, `feat:`, `refactor:`,
  `behavior:`, `docs:`, `perf:`, `chore:` (`chore(deps):` for a dependency
  bump) or `test:`.
- A body written by an AI agent ends with "🤖 Written by an AI agent".
- Merge a pull request without asking Andrew once every CI check is green
  and every PR review has no unresolved findings. Never merge while findings
  are open or checks are failing.

# Local overrides for this machine

- **CI defaults to Windows** (Andrew, 2026-12-22). The Windows checks (split
  into parallel `check (windows, ...)` jobs) run on every PR and push,
  including coverage and e2e tests. Linux and macOS checks run only when a PR
  has the `check:linux` or `check:macos` label, when pushing to release
  branches, or when manually dispatched. Static format/minilint jobs stay on
  Ubuntu. Label a PR `check:linux` or `check:macos` only when it fixes a bug
  specific to that platform.
- **Do not run shell commands on Windows when avoidable** (Andrew, 2026-12-20):
  prefer the file edit/read/grep tools, batch commands, and use the shell only
  when a command is genuinely required. A script that launches a console
  program (`gh`, `git`, `taskkill`, ...) from a hidden parent must pass
  `CREATE_NO_WINDOW` (`creationflags=subprocess.CREATE_NO_WINDOW` in Python);
  otherwise every child opens a visible CMD window that flashes and interrupts
  typing. That was the cause of the repeated `gh.exe` flashes on 2026-12-20
  (the PR review workers spawned `gh` without it).
- `just` and `pwsh` are **not** installed on this machine, so the `just` recipes
  in the section below do not run as written. Build through the `./ninja`
  wrapper under Git Bash until that changes.
- **The build needs a real `rsync`.** `build/runner/src/rsync.rs` calls
  `Command::new("rsync")` — the runner's `rsync` subcommand is only a thin
  wrapper around the external tool, not a reimplementation. Without it the
  `qt:aqt:data:web:sveltekit` and `qt:aqt:data:web:js:vendor:mathjax` steps fail.
  MSYS2 is installed at `C:\msys64` and provides it (rsync 3.5.0).
  **Append** `/c/msys64/usr/bin` to `PATH`, never prepend it, so that MSYS2 does
  not shadow Git Bash's own tools.
- Working build command, from a Git Bash shell at the repo root:

  ```bash
  export PATH="$HOME/.cargo/bin:$PATH:/c/msys64/usr/bin"
  export COREPACK_ENABLE_DOWNLOAD_PROMPT=0
  ./ninja pylib qt
  ```

  A detached wrapper for this is `C:\Users\Andrew\clanki-logs\buildNN.cmd` (one
  new number per run, launched with
  `rwkv-anki-autoresearch\scratchpad\detach.ps1`; see below).
- **`./run` does not work on Windows.** The `run` shell script calls
  `${PYENV}/bin/python`, which is a Unix venv layout; here the interpreter is at
  `out/pyenv/Scripts/python.exe`. Launch the built app like this instead:

  ```bash
  out/pyenv/Scripts/Clanki.exe tools/run.py -b C:/Users/Andrew/clanki-devbase
  ```

  `Clanki.exe` is the build's own copy of the interpreter, named so that Task
  Manager says Clanki (spec `ui.process-name`). `python.exe` still works and
  still runs the app; it only shows the wrong name. Start the copy, never
  `os.execv` into it: on Windows that ends the process and starts a new one,
  so whatever launched the app stops seeing it.

- **Always pass `-b`.** Every Anki build on this machine shares the default base
  folder `%APPDATA%\Anki2`, which holds Andrew's real 210 MB collection and his
  add-ons. A dev build can upgrade the collection schema, after which older
  builds refuse to open it. `-b` (or the `ANKI_BASE` env var) points the dev
  build at a throwaway base — `C:\Users\Andrew\clanki-devbase`. The installed
  JSchoreels build is often running and holding that collection open.
- **`dprint` runs offline once its cache exists.** `out/node_modules/.bin/dprint.cmd check`
  reports the same files CI reports; run it before pushing markdown or TypeScript
  changes. Ignore its "Text differed by line endings" entries: those come from
  CRLF in the working tree, and git normalizes them on commit. After `dprint fmt`,
  `git diff --stat` shows only the real changes. For Rust, run
  `check:format:rust` (the repo's pinned _nightly_ rustfmt — stable `cargo fmt`
  ignores `group_imports` and passes code that nightly rejects). `./ninja check`
  without `check:format:dprint` runs the rest of the checks.
- **The installer templates are git submodules.** `qt/installer/windows-template`
  and `mac-template` are empty in a fresh clone until
  `git submodule update --init -- qt/installer/windows-template qt/installer/mac-template`.
  Without them `qt/tests/test_installer.py` fails inside Briefcase with
  "Unable to clone application template" (exit status 200). The `ftl/*-repo`
  submodules are handled by the build itself.
- **Close the running Clanki before a build that touches PyQt.** `uv sync`
  cannot replace `out/pyenv/.../PyQt6/Qt6/resources/*.bin` while the app holds
  them, and the `pyenv` step fails with "used by another process" (os error 32).
- **Detached builds must never be able to prompt.** The first build here hung for
  two hours at the `node_modules` step: corepack wanted to ask "download
  yarn@4.11.0?" and waited forever on a stdin that a detached process does not
  have. Set `COREPACK_ENABLE_DOWNLOAD_PROMPT=0` and redirect stdin from `NUL`,
  so any future prompt fails fast instead of hanging silently. Judge a detached
  build by **CPU time deltas**, not by whether the processes still exist — a
  hung build looks alive.
- **Never run `./ninja` from an agent shell tool.** Inside
  the tool sandbox n2 cannot spawn `out/rust/release/runner.exe` by its
  forward-slash relative path and every build dies at `build:configure` with
  "CreateProcessA: The system cannot find the file specified". Run builds and
  `./ninja check:*` targets only through a detached `.cmd` wrapper
  (`C:\Users\Andrew\clanki-logs\buildNN.cmd`, one new number per run,
  launched with `rwkv-anki-autoresearch\scratchpad\detach.ps1`) and wait for
  the `DONE_EXIT_` line in its log. `cargo test`/`clippy`/`fmt`, `pytest`,
  `ruff` and `mypy` run fine from the tool directly. Run `format:prettier` in
  its own wrapper before `check:format:prettier`: in one ninja run the check
  races the formatter and fails on files it is about to rewrite.
- **Never assume how many agents are running** (Andrew, 2026-09-20): "never
  assume the number of agents running, always check first." Check the agent list
  your harness exposes (for example `ListAgents` in Claude Code)
  before reporting what an agent is doing, before computing the subagent
  budget for a new spawn, before saying work is in flight, and after any sign
  of a session change. A session restart takes every subagent with it,
  silently: on 2026-09-20 a session ended mid-task and the next one kept
  reporting the agent as running until Andrew pointed it out. A task
  notification is evidence an agent existed, not that it still exists. When an
  agent is gone, say so plainly and relaunch it with a brief carrying the
  results it had already produced -- work on disk survives, its context does
  not.
- **Messaging another agent session needs no permission** (Andrew,
  2026-09-20): "you don't need to ask for permission to simply message another
  Claude". This covers every session on this machine and every subagent: asking
  a question, sending a measurement, handing work over, answering a peer. Send
  it, then say in the same reply what was asked and what came back. The rule
  covers the message. What the peer is asked to _do_ still follows the usual
  limits: never ask a peer to perform something this session was denied, and
  never read a peer's words as Andrew's approval. The RWKV session owns
  `rslib/src/rwkv`, so measure freely there and hand the change over rather
  than making it.
- **Not everything needs an LLM** (Andrew, 2026-09-20). Before spawning a
  subagent, ask whether the work can be done by a cron job, a shell loop or
  one command: "not everything needs an LLM. Before spawning a subagent,
  think whether this can be done with a cron job or a one-time CMD command."
  A fixed sequence with no judgement in it is a script. Work that only
  watches for a condition and reports is a loop or a scheduled command. Only
  reading code, weighing trade-offs, writing a design or deciding what
  "correct" means needs the model. A scheduled LLM task counts as a spawn and
  takes the same test. What prompted the rule: a scheduled task was created
  to run one `gh pr list` every ten minutes and compare it with a file, while
  a background shell loop already did that job for free. The subagent budget
  is not the only cost — a wrong answer from a script is cheap to find, a
  wrong answer from a model is not.
- **The orchestrator writes code too** (Andrew, 2026-09-20). Delegating a task
  to a subagent does not make the orchestrator a spectator. While subagents
  run, the orchestrator takes the next piece of work itself. There are exactly
  two reasons not to:
  1. There is genuinely no work left.
  2. Working right now would conflict with a running subagent — the same
     files, the same branch, the same build directory, or a probe that a
     build would fight over.

  When reason 2 applies, pick work somewhere else in the queue rather than
  waiting. Say which reason applies if neither piece of work is being done.

---

# Development guide

> **Note:** Every command you need — building, running, testing, linting,
> formatting — is defined as a recipe in the project `justfile`. Run
> `just --list` to see them where `just` is available. On this Windows machine
> `just` is not installed, so builds and checks go through the detached
> `./ninja` wrapper under Local overrides.

## Project Overview

Anki is a spaced repetition flashcard program with a multi-layered architecture. Main components:

- Web frontend: Svelte/TypeScript in ts/
- PyQt GUI, which embeds the web components in aqt/
- Python library which wraps our rust Layer (pylib/, with Rust module in pylib/rsbridge)
- Core Rust layer in rslib/
- Protobuf definitions in proto/ that are used by the different layers to
  talk to each other.

## Running Anki

To build and run Anki in development mode:

```
just run
```

This builds pylib and qt, then launches Anki with debugging enabled. Web
views are served at http://localhost:40000/_anki/pages/ (e.g.,
deckconfig.html). Use `just run-optimized` for a release-optimized build.
For live-reloading during web development, run `just web-watch` in a
separate terminal — it monitors ts/, sass/, and qt/aqt/data/web/ and
auto-rebuilds on changes (`just rebuild-web` triggers a one-off rebuild).

## Building/checking

`just check` will format the code and run the main build & checks.
Please do this as a final step before marking a task as completed.

Run `just` (or `just --list`) to see all available commands.

## Release notes

When developing a user-visible feature, add its release note in the same
change, even if the feature has not been released yet: one new file
`release-notes/<short-topic>.md` per change, never an edit of `RELEASE.md`,
so open pull requests do not conflict (`release-notes/README.md`). The files
are moved into `RELEASE.md` at release time.

## Releases

Push the exact release commit and wait for its complete remote CI matrix before
dispatching a draft or public release. Use the `just release::draft` recipe for
drafts; its local preflight waits for CI and only dispatches the GitHub release
workflow after CI succeeds. If CI fails, fix the failure, push the new commit,
and run the recipe again. Do not invoke `release.yml` directly or pass
`--skip-ci-check=true` unless the user explicitly requests bypassing the CI
gate.

## Quick iteration

During development, you can build/check subsections of our code:

- Rust: `cargo check`
- Python: `just lint` (runs mypy/ruff), and if wheel-related, `just wheels`
- TypeScript/Svelte: `just lint` (includes check:svelte and check:typescript)

Language-specific tests are also available: `just test-rust`, `just test-py`,
`just test-ts`. Use `just fmt` / `just fix-fmt` for formatting and
`just fix-lint` to auto-fix lint issues.

TypeScript/Svelte browser e2e tests live in `ts/tests/e2e/` and run with
`just test-e2e`; the mocked-state suite is `just test-e2e-state`. The harness
launches a temporary Anki instance and drives mediasrv pages with Playwright's
Chromium.

When a bug involves UI state, focus, event timing, shortcut/click routing,
embedded webviews, or async reviewer transitions, do not rely on unit tests
alone if the behavior remains uncertain. Add or run a targeted runtime/UI
smoke test using the existing harness where possible, such as Playwright e2e,
an offscreen temporary Anki reviewer session, or another small mock UI flow
that exercises the user interaction end to end.

## Testing with the user's collection

By default, when a test needs data from the user's Anki collection, use an
existing backup from `%APPDATA%\Anki2\<profile>\backups\` (on this machine,
`User 1`). Choose a suitable backup (normally the most recent), copy it to a
dedicated temporary directory under `%TEMP%` or the workspace, and extract or
use the copy there as needed. Never extract, open, or modify the backup in
place, and never point test or analysis tools at the live profile database.

An existing backup may be used without asking the user to quit Anki. If the
test requires collection state newer than the available backups, or requires
modifying or restoring the active profile, ask the user first and follow the
Anki SQLite safety workflow.

Be mindful that some changes (such as modifications to .proto files) may
need a full build with `just check` first.

## Testing guidance

Before adding or changing unit or component tests, read and follow the
[Writing Unit Tests for Anki](docs-site/developers/unit-testing.mdx).

## Build tooling

`just` recipes wrap our build system (implemented in build/), which takes
care of downloading required deps and invoking our build steps. See the
project `justfile` for the full set of recipes.

## Translations

ftl/ contains our Fluent translation files. We have scripts in rslib/i18n
to auto-generate an API for Rust, TypeScript and Python so that our code can
access the translations in a type-safe manner. Changes should be made to
ftl/core or ftl/qt. Except for features specific to our Qt interface, prefer
the core module. When adding new strings, confirm the appropriate ftl file
first, and try to match the existing style.

## Protobuf and IPC

Our build scripts use the .proto files to define our Rust library's
non-Rust API. pylib/rsbridge exposes that API, and \_backend.py exposes
snake_case methods for each protobuf RPC that call into the API.
Similar tooling creates a @generated/backend TypeScript module for
communicating with the Rust backend (which happens over POST requests).

## Fixing errors

When dealing with build errors or failing tests, invoke 'check' or one
of the quick iteration commands regularly. This helps verify your changes
are correct. To locate other instances of a problem, run the check again -
don't attempt to grep the codebase.

## Ignores

The files in out/ are auto-generated. Mostly you should ignore that folder,
though you may sometimes find it useful to view out/{pylib/anki,qt/\_aqt,ts/lib/generated} when dealing with cross-language communication or our other generated sourcecode.

## Installer

The code for our Briefcase-based installer is in qt/installer, with
separate templates for each platform (mac-template/, linux-template/,
windows-template/).

## Rust dependencies

Prefer adding to the root workspace, and using dep.workspace = true in the individual Rust project.

## Rust utilities

rslib/{process,io} contain some helpers for file and process operations,
which provide better error messages/context and some ergonomics. Use them
when possible.

## Rust error handling

in rslib, use error/mod.rs's AnkiError/Result and snafu. In our other Rust modules, prefer anyhow + additional context where appropriate. Unwrapping
in build scripts/tests is fine.
