# rslib/src/scheduler

Core scheduling: queues, card states, answering, FSRS, and RWKV scheduling
glue.

- `mod.rs` — scheduling entry points and service wiring.
- `answering/`, `queue/`, `states/` — answering, queue order/building, state
  transitions.
- `fsrs/` — FSRS state and parameter handling.
- `service/` — backend RPC implementations for scheduling.
- `rwkv.rs`, `rwkv_curve_recall.rs`, `rwkv_inputs/` — Clanki RWKV scheduling
  integration. The runtime lives in `../rwkv/` (see `../rwkv/AGENTS.md`).
- `filtered/`, `new.rs`, `reviews.rs`, `timing.rs`, `bury_and_suspend.rs`,
  `advance_postpone.rs`, `upgrade.rs`.

## Invariants

- Read `spec/scheduling.md` before changing behavior. A behavior change updates
  the stable-ID entry and its pinning tests in the same commit.
- Rescheduling never writes a review-log row (`sched.reschedule-no-revlog`).
- Same-day (re)learning steps are always on; new cards never ignore the review
  limit; max same-day reviews is per-preset.
- Scheduling outcomes and queue order are observable behavior (golden/property
  tests are the guard).
- Tests are inline `#[cfg(test)]` modules next to the code. Run Rust tests with
  `just test-rust` or a targeted `cargo nextest run -p anki <filter>`.
- Do not edit `rslib/src/rwkv/` from here.
