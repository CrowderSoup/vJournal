# Source-reconciled development handoff — November 8, 2026 (MST)

**Tested foundation, not production-ready.** The supplied real Django source and
formatter were inspected and reconciled. Server additions are exported only as patches;
no server source tree was uploaded, no deployed service/account/vault changed, no
collaborators or existing Android code touched. Keep backups and disposable test data.
The spec's week of zero-lost-edit daily use has **not** been satisfied by automated tests.

## Crates / done

| Component | Implemented | Rust tests (Linux) |
|---|---|---:|
| vj-model | Typed wire models; YAML note frontmatter/per-key merge; wikilinks/tags; exact Python flat-list grammar and canonical fixtures; byte-identical raw roundtrip; NFC/case portable paths; bounded display titles | 32 |
| vj-index | SQLite migration v2 (lossless v1 upgrade), per-file base/path/revision/metadata version/state/cursor; working FTS5; backlinks/tags; conflict records; rollback/future-version checks, metadata-only/title search and folder-policy foundation | 9 |
| vj-vault | Symlink/traversal containment, NFC/NFD resolution, durable atomic writes/preimages/staged recovery, hash echoes, notify debounce, engine lock | 6 |
| vj-api | rustls reqwest, native changes/snapshot/files/revisions/devices/SSE; two-part CAS; DOT device flow; serialized rotating refresh + one 401 replay; persist-before-use; device ACK/state APIs | 6 |
| vj-sync | Note diff3 + safe adjacent-line fallback; per-key/list-ID field/section/order merge; full conflict copies; pull/push/410/snapshot; dirty/read-only/revocation handling; durable restart intents; metadata-only/lazy fetch/eviction engine | 20 unit + 55 protocol |
| vj-ipc | Typed bounded authenticated local JSON-RPC, Unix socket / Windows pipe, subscriptions, backpressure/private lifecycle; selective commands | 12 |
| vj-cli | login/keyring/explicit fallback, daemon + IPC note CAS/query/events, status/search/conflicts, watcher/SSE/backoff/Ctrl-C; folders/download/evict and lazy read | 8 unit + 7 subprocess |
| vj-mockserver | Executable/in-process axum, serialized watermark, source-faithful no-op revisions and metadata CAS, roles/moves/tombstones, fake rotating OAuth/devices/SSE, deterministic paused writes | Covered by protocol/CLI tests |

**155 Rust tests pass**; Windows excludes four Unix-only tests. Fmt, clippy
all-targets `-D warnings`, locked workspace tests/build are clean. Rust/cargo 1.85.1;
MSRV/pinned lockfile, bundled SQLite and rustls. CI builds/tests on Linux/macOS/Windows.
CI exposed macOS canonical temp-path socket length limits; endpoint names were
shortened without weakening the random auth capability and a regression added.
See Actions for exact latest head status; source/refresh/CAS changes already passed all
three. Ten property tests also ran with `PROPTEST_CASES=4096` (40,960 accepted generated
cases plus fixed regressions); useful coverage, not a proof against all lost edits.

## Real Django / completed

- Eight local-only implementation commits after pristine `52e4f24`, exported under
  `server-patches/`. Clean `git am` reproduces the exact tested tree. No server remote.
- Migrations0009/0010: transactional singleton clock, recipient journal/state,
  device registry and UUID graveyard. Hooks span service/web/MCP/legacy API/ORM/bulk
  paths, with clock-before-file lock ordering and metadata independent of content rev.
- Native changes/snapshot, file GET/PUT/DELETE, revisions, devices, bounded async SSE.
  Current ACLs on every historical read, persistent removed-ID snapshot state, exact
  raw revision bytes, 409 current Document, dual content/metadata optimistic CAS.
- Actual source model: UUIDs, owner/edit/read, `Shared/<owner.username>/...`, object key
  `files/<uuid>/<revision:08d>`, metadata-only mutations retain content revision.
- DOT3.4.1/oauthlib4.0.1 device bridge fixes response scope/type mismatch and missing
  validator support; enforces expiry/client binding, pending interval and single use.
  Original PKCE and rotating/reuse-protected refresh remain inherited/tested.
- **516 Django tests passed, 31 PostgreSQL-only skipped**, with `VJ_CLI` enabled.
  `makemigrations --check --dry-run` clean. A PostgreSQL interleaved-writer clock test
  exists but could not run locally (no PostgreSQL server).
- Actual CLI E2E against live patched Django/SQLite/local storage passed: real device
  approval, refresh, initial note/list pull, non-overlapping local/web edits, list
  toggle, immutable revisions and no-op PUT. It exposed conservative adjacent-line
  diff3 conflicts; the Rust fix preserves independent slots without merging same-line
  disagreements or weakening full local conflict copies.

Apply/settings/OAuth details: [server-patches/README](../server-patches/README.md).
[API-CONTRACT](API-CONTRACT.md) marks SOURCE vs implemented PATCH vs PROPOSED.
[SOURCE-VERIFICATION](SOURCE-VERIFICATION.md) records exact formatter/auth/Android facts.

## Not implemented / explicit limits

- Selective engine/index, CLI and IPC are implemented/tested: local per-device folder
  picks, metadata-only title search, lazy open and clean crash-safe eviction. Server ACK now persists per-device
  folder choices and durable cursor/base pins (patch0008). Mock-only GC is tested. Still
  missing: real-server/local-recovery GC, native app PKCE, device-token binding, persistent Linux Secret
  Service backend, streaming uploads/MIME sniffing and conflict-resolution UX.
- Device DELETE marks registry state and the stock client stops on revoked ACK; it
  does **not** revoke OAuth token families.
  Mock auth is fake, instant and single-user; loopback only, never production.
- No Tauri/Svelte/CodeMirror UI yet. Current Tauri2.12 requires Rust1.90; Linux apt
  repositories failed through the box network (HTTP500), so desktop system dependencies
  were not installed. A separate UI can still build with Node24; excluded Tauri shell
  would need newer laptop Rust/system libraries.
- Existing server Android app is a **TWA/Chrome wrapper**, app links/share sheet only,
  not offline sync/WorkManager/DocumentsProvider. Future Tauri Android is a separate
  implementation/migration; no signing configuration or Android source changed.
- Server full-user×file reconciliation/storage under a global lock is deliberately
  correctness-first, inefficient and not production-scale. Raw SQL bypass is unsupported.
- Feed/blobs/persistent recipient identities and client `.vj/recovery` have no GC and
  grow. Never prune before the device ACK/pin protocol and offline expiry policy exist.
- External rename+edit may appear delete/create; no inode journal. Insensitive filesystems
  may retain physical case while logical server spelling remains stable. Filesystem
  writers have a narrow compare/rename race; interrupted changed targets fail closed
  with staged bytes. Read [RECOVERY](RECOVERY.md), do not manually erase sync state.
- Client cap25MiB; source server note limit2,000,000 bytes, list/attachment25MiB. Proxy
  JSON expansion, real S3 immutability/durability, filesystem ACLs and SSE require review.

## Prioritized next steps

1. Review/apply patches on a branch; run Postgres concurrency/search/NOTIFY tests and
   staging S3/ASGI/proxy, dual-device ACL and long-offline tests before enabling sync.
2. IPC is implemented/tested ([IPC.md](IPC.md)); wire the Tauri app to it. Queries
   queue behind active sync batches; improve responsiveness for large pulls.
3. Selective sync is implemented ([SELECTIVE-SYNC.md](SELECTIVE-SYNC.md)); add
   preference restore UX and recovery cleanup, preserving dirty data.
4. Bind devices to credentials and implement real-server GC; ACK/base pins and
   per-device preference persistence are implemented ([RETENTION.md](RETENTION.md));
   persistent Linux credentials and local recovery lifecycle/UX.
5. Svelte5 runes/SvelteKit-static/TS/CodeMirror/Tauri scaffold; then Android background
   Rust early prototype. iOS remains out of scope. Keep the web/TWA distinction clear.
6. Disposable week-of-daily-use pilot, more process-kill/editor fault injection, user
   recovery/conflict resolution, performance, installer/service packaging and observability.

Nothing installs a user service automatically. Laptop commands are in README.md.

## Box/toolchain notes

Ordinary builds/tests used system Rust1.85.1 (no rustup). Missing rustfmt/clippy were
installed as matching official components; lint-only isolated sysroot avoids Debian
metadata differences. Laptop/CI use normal documented Cargo commands; no box paths are
required. A transient box-tool outage interrupted earlier work; all recovered changes
were tested/committed. Apt/PostgreSQL/Tauri limitations are not hidden as passed tests.
