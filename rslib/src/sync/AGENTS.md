# rslib/src/sync

Anki sync protocol and client-side merge/reconcile logic.

- `version.rs` — sync wire protocol constants; treat as immutable.
- `collection/` — chunk shapes, `apply_chunk`, card/note/tag merge and
  reconcile passes.
- `media/`, `http_server/`, `http_client/`, `login.rs`, `request/`,
  `response.rs`, `mod.rs` — transport and request handling.
- Proto definitions live in `proto/anki/sync.proto`; rebuild after changes.

## Invariants

- Wire protocol is exactly: serialized shapes (`Chunk`, `UnchunkedChanges`,
  `SyncMeta`, graves), the protocol version constants, and the collection
  schema on full sync. They must not change, or AnkiWeb sync dies.
- Client merge/reconcile logic is fair game, but it changes DB contents after
  a sync: update `spec/sync.md` and pinning tests in the same commit.
- Normal sync reconcile rebuilds conflicting FSRS data; the schedule half is
  gated by the remembered reschedule choice and never fires on a pure deck
  move, and no review-log rows are written.
- Run Rust tests with `just test-rust` or targeted `cargo nextest run -p anki
  <filter>`.
