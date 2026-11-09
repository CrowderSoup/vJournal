# vj — vJournal sync foundation

A Rust 1.85+ workspace for the vJournal headless sync client. **Development preview, not
ready for irreplaceable notes.** The Django app is not in this repository; the executable
mock server makes the contract testable without an account. The real supplied Django
source has been reconciled, and opt-in server implementation patches plus a passing
actual-CLI/Django E2E are in [server-patches/](server-patches/README.md). Nothing is deployed.

## Laptop quickstart

Prerequisites: Git, Rust/Cargo **1.85.1 or newer**, a C compiler (bundled SQLite/ring).
No Node, OpenSSL, database service, Tauri dependencies or account needed for Phase 0.

```sh
git clone https://github.com/CrowderSoupBot/vj.git
cd vj
cargo test --workspace --locked
cargo build --workspace --locked
cargo run -p vj-mockserver
```

In a second terminal in the repo:

```sh
cargo run -p vj-cli -- --vault ./demo-vault sync
# Edit demo-vault/Welcome.md with any editor, then:
cargo run -p vj-cli -- --vault ./demo-vault sync
cargo run -p vj-cli -- --vault ./demo-vault status
cargo run -p vj-cli -- --vault ./demo-vault search Welcome
cargo run -p vj-cli -- --vault ./demo-vault conflicts
cargo run -p vj-cli -- --vault ./demo-vault sync --daemon
```

Default server is the **loopback mock** at `http://127.0.0.1:8788`. It starts with a note
and a source-faithful `.list`. It is in-memory: restarting it creates a different test vault. Use
a fresh demo folder after restart; never point it at your only copy of real notes.
For two-device experiments, use two different `--vault` directories. Ctrl-C stops the daemon.
`status` reads persisted state and works while the daemon runs; `status --scan` refreshes
from disk but requires the engine lock. Unsupported file extensions and dotfiles are ignored.

Optional mock device login (no real authentication; instant approval):

```sh
cargo run -p vj-cli -- --vault ./demo-vault login --name laptop --allow-file-storage
```

`--allow-file-storage` explicitly permits a private fallback credential file **only if** the
OS keyring is unavailable. Tokens are never printed. macOS uses Keychain, Windows Credential
Manager, Linux kernel keyutils (session-lifetime; persistent Secret Service is future work).
Unix fallback permissions: `.vj` 0700, credential file 0600. Windows fallback inherits the
vault ACL: keep it in a private user profile and review ACLs. Never sync `.vj` through another
service or commit it. A 401 refreshes/rotates credentials and replays once; refreshed
credentials are persisted before use. A rejected refresh, second 401 or persistence
failure stops authentication safely. Linux persistent Secret Service is still future work.

To install the CLI:

```sh
cargo install --path crates/vj-cli --locked
# Only against a disposable patched Django instance; see server-patches/README.md:
vj --vault "$HOME/vJournal-test" --server https://YOUR-SERVER/ login --name laptop
vj --vault "$HOME/vJournal-test" sync --daemon
```

The saved per-vault config remembers the server. `--server` / `VJ_SERVER` overrides it, and
credentials are only used for an exact matching normalized server URL. `--vault` / `VJ_VAULT`
chooses the folder. Example systemd-user and launchd jobs are in `examples/`; edit paths first.
Nothing in this repo installs a service automatically.

## Workspace

| Crate | Responsibility |
|---|---|
| `vj-model` | Wire types, YAML, references, portable paths, lossless Python-compatible list parser |
| `vj-index` | SQLite migrations, agreed base bytes, queue/cursor, FTS5, links/tags, conflicts |
| `vj-vault` | Safe relative paths, atomic durable writes, watcher/debounce, echo hashes, engine lock |
| `vj-api` | Typed rustls HTTP, device OAuth, revisions, If-Match writes, SSE |
| `vj-sync` | diff3 and item merge; scan/pull/push/recovery; conservative conflict preservation |
| `vj-ipc` | Private typed local JSON-RPC, Unix sockets / Windows named pipes, event stream |
| `vj-cli` | `login`, `sync [--daemon]`, `status`, `conflicts`, `search`, `folders`, `download`, `evict` |
| `vj-mockserver` | Loopback executable + reusable in-process axum protocol test server |

Sync identities are UUIDs, not filenames. Offline bases survive restart. Dirty notes merge
with exact remote revisions; overlapping changes preserve a full local conflict copy.
Read-only edits are preserved privately and reverted; attachment conflicts keep both bytes.
Case/Unicode collisions fail closed, never silently pick a winner. Durable apply intents recover
interrupted file/index installs; local preimages are retained under private `.vj/recovery`.
Changes are cursor-committed
only after their whole batch applies. Snapshot recovery keeps local edits after retention expiry.

## Development

```sh
cargo fmt --all -- --check
cargo clippy --workspace --all-targets --locked -- -D warnings
cargo test --workspace --locked
```

CI runs the same commands plus a build on Linux, macOS and Windows at Rust 1.85.1.
Dependencies and Cargo.lock are pinned for the MSRV. SQLite is bundled; HTTP uses rustls.
Read [STATUS](docs/STATUS.md) for tested/stubbed/known issues, [API-CONTRACT](docs/API-CONTRACT.md)
for SOURCE/PATCH/PROPOSED verification labels, and [SERVER-CHANGES](docs/SERVER-CHANGES.md)
for the implemented Django design and its production-scale/security caveats.
See [RECOVERY](docs/RECOVERY.md) before manually changing sync state. Recovery storage has no
GC yet; it grows with retained revisions. The full source spec and review notes are preserved in `docs/`. No Tauri/Android UI yet:
The existing Django `android/` is an unchanged TWA wrapper, not an offline Rust app.

## Real Django handoff

Read [server-patches/README.md](server-patches/README.md) before applying. Eight reviewable
patches add migrations, serialized journal/watermark, per-recipient snapshots/tombstones,
metadata CAS, file/revision/device/SSE routes and a narrowly scoped DOT/oauthlib device
compatibility bridge. Sync is disabled by default. Production review, PostgreSQL lock
validation, device-token binding and retention ACK/GC remain necessary.

The patched server passed **516 tests, 31 PostgreSQL-only skips**, including a real
`vj` subprocess against live HTTP, SQLite and local storage: device approval, refresh,
initial pull, local/web merge, list toggle, revisions and no-op writes. Run it yourself:

```sh
cargo build -p vj-cli --locked
# In your patched Django checkout:
VJ_CLI=/absolute/path/to/vj/target/debug/vj uv run pytest -q apps/files/tests/test_sync_cli.py
```

No production data/accounts were used. Keep backups and pilot with disposable notes.

The daemon now exposes [private typed app IPC](docs/IPC.md) for status/sync-now,
files/conflicts/search/backlinks and hash-guarded note editing plus change events.
Only the daemon owns the sync engine; no OAuth credential is sent to the UI.

[Selective sync](docs/SELECTIVE-SYNC.md) now supports per-device/vault folder picks,
title-searchable metadata-only entries, download-on-open and clean-only crash-safe cache
eviction. Folder changes never silently drop existing or dirty bytes.

[Device retention support](docs/RETENTION.md) publishes durable cursors/base pins and
folder choices to patched Django. Mock GC tests protect current/feed/pinned revisions
and prove 410/offline recovery. Real-server and local recovery GC remain disabled/unimplemented.
