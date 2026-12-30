# rslib/src/rwkv

RWKV inference/runtime kernel. **Owned by the separate RWKV session**: from
other sessions, measure and report/propose changes rather than editing this
directory without coordinating first.

- `mod.rs` — inference runtime, warm-up, query and state paths.
- `bulk.rs` — bulk warm-up and checkpoint machinery.
- `matmul.rs` — CPU SIMD/matmul kernels.
- `collection_benchmark.rs`, `query_math_bench.rs` — benchmarks.
- Scheduling integration lives outside this directory in
  `../scheduler/rwkv.rs`, `../scheduler/rwkv_curve_recall.rs` and
  `../scheduler/rwkv_inputs/`. Design notes: `docs/rwkv.MD`.

## Invariants

- CPU is the main source of compute; GPU may be an optional bonus but must
  fall back to CPU with the same results.
- Tests here are expensive. Never run the lazy-state/lazy-session tests in
  loops during unrelated work; when running them locally or in CI, remember
  `RAYON_NUM_THREADS=1` is much faster for them than oversubscribed rayon.
- Rebuild/optimize must be automatic; never add UI that asks the user to
  optimize, rebuild or read history.
- Observable scheduling behavior changes need `spec/scheduling.md` entries
  and pinned tests, same as the scheduler.
