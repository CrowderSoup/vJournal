# vj — local-first vJournal client

A Rust 1.85+ workspace for the vJournal sync client (`vj`), and the Tauri app built on
it. **Development preview, not ready for irreplaceable notes.** The server is
[`../server`](../server/README.md), in this repository; native sync is on in production.
The executable mock server makes the contract testable without an account.

## Laptop quickstart

Prerequisites: Git, Rust/Cargo **1.85.1 or newer**, a C compiler (bundled SQLite/ring).
No Node, OpenSSL, database service, Tauri dependencies or account needed for Phase 0.

```sh
git clone ssh://git@git.crowdersoup.com:2222/CrowderSoup/vJournal.git
cd vJournal/native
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
service or commit it. Tokens refresh shortly before they expire (a tenth of their
life, at least a minute), and a 401 still refreshes/rotates credentials and
replays once; concurrent requests share one refresh, and refreshed credentials
are persisted before use. A rejected refresh, second 401 or persistence failure
stops authentication safely. Linux persistent Secret Service is still future work.

To install the CLI:

```sh
cargo install --path crates/vj-cli --locked
# Against a real server. Pilot with a disposable vault first:
vj --vault "$HOME/vJournal-test" --server https://YOUR-SERVER/ login --name laptop
vj --vault "$HOME/vJournal-test" sync --daemon
```

The saved per-vault config remembers the server. `--server` / `VJ_SERVER` overrides it, and
credentials are only used for an exact matching normalized server URL. `--vault` / `VJ_VAULT`
chooses the folder. Example systemd-user and launchd jobs are in `examples/`; edit paths first.
Nothing in this repo installs a service automatically.

## UI / native scaffold (optional)

Node **24**; no Tauri/system libraries needed to try the isolated browser demo:

```sh
(cd .. && npm ci)   # one npm workspace, installed at the repository root
npm --prefix ui run check
npm --prefix ui test
npm --prefix ui run build
npm --prefix ui run dev
# Open http://127.0.0.1:5173 — memory-only demo, never real files/accounts.
```

Three panes (tree / CodeMirror markdown with wikilinks / backlinks), list checkboxes,
Cmd-K/Ctrl-K switcher, guarded saves, lazy note open and folder choices. Demo edits
clear on refresh; unsaved native drafts are not crash-persistent either.

The [Tauri2 shell](src-tauri/README.md) delegates all native commands/events to `vj-ipc`.
It is **excluded from the default workspace** because current Tauri needs Rust>=1.90
and platform libraries. It builds and runs on Linux; macOS/Windows are unverified:
`npm --prefix ui run tauri:dev`, start the CLI daemon separately, and connect an absolute
disposable vault path. See [ui/README](ui/README.md) for tested vs untested limits.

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

CI (`.forgejo/workflows/native.yml`) runs the same commands plus a build at Rust 1.85.1,
on Linux only: the macOS and Windows paths are not exercised.
Dependencies and Cargo.lock are pinned for the MSRV. SQLite is bundled; HTTP uses rustls.
Read [API-CONTRACT](../server/docs/API-CONTRACT.md) for the wire format and
[NATIVE-SYNC](../server/docs/NATIVE-SYNC.md) for the server's design and its limits.
See [RECOVERY](docs/RECOVERY.md) before manually changing sync state. Recovery storage has no
GC yet; it grows with retained revisions. The original spec and review notes are preserved
in `docs/`.

## Against the real server

The server side of native sync is `../server/apps/files` (`syncapi.py`,
`syncjournal.py`, `native_oauth.py`). One test runs the real `vj` against it over live
HTTP: device approval, token refresh, a byte-exact pull, a local/web merge and a list
toggle. The `contract` workflow runs it on every change to either side. To run it yourself:

```sh
cargo build -p vj-cli --locked
cd ../server
VJ_CLI=$PWD/../native/target/debug/vj uv run pytest -q apps/files/tests/test_sync_cli.py
```

Keep backups and pilot with disposable notes.

The daemon now exposes [private typed app IPC](docs/IPC.md) for status/sync-now,
files/conflicts/search/backlinks and hash-guarded note editing plus change events.
Only the daemon owns the sync engine; no OAuth credential is sent to the UI.

[Selective sync](docs/SELECTIVE-SYNC.md) now supports per-device/vault folder picks,
title-searchable metadata-only entries, download-on-open and clean-only crash-safe cache
eviction. Folder changes never silently drop existing or dirty bytes.

[Device retention support](docs/RETENTION.md) publishes durable cursors/base pins and
folder choices to Django. Mock GC tests protect current/feed/pinned revisions
and prove 410/offline recovery. Real-server and local recovery GC remain disabled/unimplemented.

## Validation

CI runs the Rust tests, the UI tests and the real `vj` against Django on every change
(see the [root README](../README.md)). The Tauri app runs on Linux and Android; macOS and
Windows builds and S3 failure testing remain open. [STATUS](docs/STATUS.md) is the
handoff record from November 9, 2026.
