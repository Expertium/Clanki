# qt/aqt

PyQt desktop application and bridge to the Rust backend and Svelte/TS pages.

- `main.py`, `reviewer.py`, `overview.py`, `deckbrowser.py`, `browser/`,
  `editor.py`, `clayout.py` — main GUI flows.
- `mediasrv.py` — web bridge for Svelte/TS pages and mediasrv handlers; keep
  request/response shapes in step with `ts/` and `proto/`.
- `operations/` — background operations and progress handling.
- Clanki native modules: `ankiconnect*.py`, `review_heatmap*.py`,
  `ui_split*.py`, `rwkv_scheduler.py`, `branding.py`, `update.py`. Their
  behavior specs are in `spec/ankiconnect.md`, `spec/ui.md`,
  `spec/scheduling.md`, `spec/branding.md`, `spec/updates.md`.
- Python/Qt tests live in `qt/tests/`.

## Working here

- On this Windows machine build with `./ninja pylib qt` from Git Bash and
  launch with `out/pyenv/Scripts/Clanki.exe tools/run.py -b
  C:/Users/Andrew/clanki-devbase`. Always pass `-b`; never touch the live
  `%APPDATA%\Anki2` collection.
- Target Python tests with `out/pyenv/Scripts/python.exe -m pytest
  qt/tests/test_foo.py -q`, or use `just test-py`.
- Focus/timing/async reviewer or webview fixes need a real runtime check
  (Playwright e2e or an offscreen reviewer session), not only unit mocks.
- Do not edit generated Python bindings under `out/` as source.
