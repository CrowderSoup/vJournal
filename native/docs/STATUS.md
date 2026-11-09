# Source-reconciliation handoff — November 8, 2026 (MST)

**A working, tested development foundation, not a production sync client.** The Django
source and Python formatter are now supplied and inspected; sync endpoints remain new additions. No real vJournal account or vault
was used. Do not retire Obsidian/backups or point this at irreplaceable notes yet. The spec's
week-of-daily-use acceptance criterion is not satisfied by an automated test suite.

## Implemented

| Component | What works | Local tests |
|---|---|---:|
| vj-model | Typed wire models; strict unique-key YAML frontmatter; per-key merge; wikilinks/tags; lossless strict `.list` parsing/draft validation; portable NFC/case collision keys | 27 |
| vj-index | Schema migration v1; persisted base bytes/path/revision/state/cursor; indexed ID/path lookups; working-copy FTS5, backlinks/tags; conflict records; transaction rollback and future-schema rejection | 6 |
| vj-vault | Contained/symlink-rejecting paths; NFC↔NFD resolution; durable atomic writes; preimage/staging blobs; hash echo tracking; notify debounce + periodic scan safety net; advisory single-engine lock | 6 |
| vj-api | rustls-only reqwest; typed changes/snapshot/file/revision/PUT/DELETE/device APIs; If-Match/409; SSE; device OAuth pending/slow-down; HTTPS/redirect/body-size protections | 6 |
| vj-sync | Note diff3 + frontmatter merge; item-ID field/section/order merge; conservative conflict copies; snapshot/410 recovery; cursor batching; deletes/restores; read-only/revocation handling; durable restart apply intents | 17 unit + 32 integration |
| vj-cli | `login`, `sync [--daemon]`, `status [--scan]`, `conflicts`, `search`; OS keyring + explicit private-file fallback; SSE/watcher/timer wakes; retry/backoff; Ctrl-C | 2 unit + 4 subprocess |
| vj-mockserver | Standalone loopback binary and in-process axum server; ordered writer/watermark, manifests, revisions/tombstones, moves/roles, If-Match writes, fake OAuth/devices/SSE; deterministic paused-PUT test barrier | Exercised through protocol/CLI integration tests |

**100 local Linux tests pass** (Windows excludes two Unix-only symlink tests).
Nine are property tests. A separate `PROPTEST_CASES=4096` model/sync-library stress pass
passed: 36,864 generated accepted cases, in addition to fixed regression examples.
That is useful coverage, not a mathematical guarantee against all lost-edit scenarios.

## Verification performed

- System rustc/cargo 1.85.1: `cargo test --workspace --locked` and workspace debug build.
- Rustfmt and clippy (Rust 1.85.1): formatting check and all-targets `-D warnings` clean.
- `cargo install --path crates/vj-cli --locked --debug` successfully installs `vj`.
- Actual installed CLI + standalone mock binary: initial pull, external note edit, push,
  clean status, FTS search and conflict inbox verified (not only library tests).
- CLI subprocess tests exercise fake device login, credential-free output, daemon watcher
  edits, readable status during daemon operation, no internal `.vj` wake storm, and lock
  recovery after abrupt daemon termination.
- Protocol regressions include two-device nonoverlap/overlap merges, list byte identity and
  missing-ID assignment, read-only delete/recreate, edit-vs-delete both directions,
  attachment conflicts, case-only moves, NFD local names, retention expiry with offline
  edits, monotonic pagination/SSE, revocation across a page boundary, concurrent If-Match
  writers, in-flight PUT edits, oversized files and traversal rejection.
- Five simulated crash windows cover create/rename replay, intent before file write,
  external edits after interruption and corrupted staged bytes. Existing corrupted
  preimage blobs block replacement rather than authorizing destructive writes.
- GitHub Actions runs fmt/clippy/tests/build on Linux, macOS and Windows at Rust 1.85.1.
  An initial macOS case-insensitive spelling regression was found in CI and fixed. All three
  platforms passed run 42561197651 for the portability fix; the final 100-test head is also
  covered by subsequent runs. Consult Actions for the exact latest commit result.
  The logical-path fix prevents server rename ping-pong.

Box tooling note: rustfmt/clippy were not supplied with Debian's system Rust. Matching
1.85.1 components were installed without rustup; clippy used an isolated official 1.85.1
sysroot/target directory because Debian and upstream compiler metadata differ. Ordinary
builds/tests remained on the system compiler. CI/laptop standard Rust toolchains use the
normal documented commands, with no box-specific paths required by the repository.

## Deliberately absent / not disguised as complete

- No Django code, migrations or live-server validation. SERVER-CHANGES.md is a concrete
  integration guide, not a patch against invented model names.
- `.list` grammar has now been ported against `apps/files/listfmt.py`, including
  Python-generated differential fixtures. See SOURCE-VERIFICATION.md.
- Mock auth is intentionally fake/instant, not production OAuth or multi-user isolation.
- Refresh rotation and one-time 401 replay implemented/tested; no app PKCE, durable Linux Secret Service backend, Android
  Keystore, token/device binding, device cursor/base-pin ACK protocol or server revision GC.
- No selective folders/lazy attachment download/keep-offline policy; supported attachments
  currently download eagerly. No streaming upload or MIME sniffing.
- No PATCH list-item API, actual daemon/app socket IPC, Windows service packaging,
  conflict-resolution/acknowledge command or automated conflict-record cleanup.
- No Tauri/Svelte/CodeMirror shell or Kotlin/JNI/WorkManager/FCM pieces. Phase 0 depth was
  prioritized over a decorative UI scaffold while the real server contract is unverified.

## Assumptions Aaron must verify first

1. JSON/base64 Document/WriteRequest envelopes, all required FileMeta fields, quoted integer
   `If-Match`, direct Document response on 409, and exact revision GET semantics.
2. Caller-chosen UUID + revision-0 create; DELETE tombstones; restore PUT with `restore:true`;
   metadata-only moves/share changes incrementing the contract revision.
3. Commit-ordered feed/watermark, consistent manifest+cursor, explicit tombstone/revocation
   metadata in snapshots, and historical bytes retained for old bases/feed entries.
4. Actual OAuth endpoint paths/client ID/scopes, device registration/revocation and expiry.
5. Actual `.list` grammar/ID assignment; per-item same-field time semantics. Offline local
   edits have no fresh **server** timestamp, so remote wins a field clash and the complete
   local original is preserved as a conflict copy. Device mtimes are not trusted as server time.
6. Path collision policy and default private ACL on new conflict copies. Base64/proxy/body
   size limits must support 25 MiB decoded bytes plus expansion, with MIME enforcement server-side.

Every endpoint, JSON shape, header, status and related caveat is in API-CONTRACT.md.

## Known limits / next steps, in order

1. **Integrate/verify Django first.** Port real formatter fixtures; implement serialized
   ChangeLog/SyncClock and endpoints; run this protocol suite against a Django test server.
   Do not weaken integrity/ACL failures to make an incompatible live endpoint "work".
2. **Pilot safety testing.** Stress concurrent external editors, process-kill/restart at more
   disk boundaries, server rollback/retention/ACL changes, real macOS/Windows filesystems,
   and proxy/SSE behavior. Complete a week with disposable daily-use data and backups.
3. **Auth and retention.** Add refresh, persistent Linux credentials and device base-pin ACKs;
   only then prune server revisions and local recovery storage. Current `.vj/recovery` grows
   with staged/base/preimage content and has no GC. Revocation is not remote erasure.
4. **Identity/concurrency edges.** External rename+edit without a unique hash match may look
   like delete/create. Case-only external renames on insensitive filesystems are indistinguishable
   from retained physical spelling; server logical paths stay stable. Add a rename/inode journal
   or explicit app rename command without making paths the identity.
5. **Recovery UX.** A changed target/source after interrupted apply fails closed with all
   bytes staged; follow RECOVERY.md. Non-cooperating filesystem writers still have a narrow
   compare/rename race. Add more fault injection, user-facing recovery and conflict resolution.
6. **Scale/platform polishing.** Stream attachments, selective sync, MIME checks, Windows ACL/
   directory durability review, bounded/observable logs, and daemon socket IPC. Full scans
   remain a correctness fallback (though unchanged records are not rewritten).
7. **Then UI.** Svelte 5 runes-only + SvelteKit static + CodeMirror 6 + Tauri v2. Prototype
   Android background Rust invocation early; iOS remains out of scope.

Start on a laptop with README.md. Nothing installed a user service or touched collaborators.

## Round 2 / source steering in progress

Refresh was pushed in 3603416 (five new integration tests). Actual DOT routes, flat list
grammar, item-note references, variable-length existing IDs and owner/edit/read roles
are reconciled. Local Django baseline: **481 passed, 30 skipped** on SQLite; Postgres-only
search/semantic/row-lock/NOTIFY tests require PostgreSQL. Server patch work is next.
The existing Android wrapper is a TWA, not native offline sync; it remains unchanged.
