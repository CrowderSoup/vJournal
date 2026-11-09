# vj — vJournal sync foundation

A Rust 1.85+ workspace for the vJournal headless sync client. **Development preview, not
ready for irreplaceable notes.** The Django app is not in this repository; the executable
mock server makes the proposed contract testable now. No production endpoint is assumed.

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
and a strict `.list`. It is in-memory: restarting it creates a different test vault. Use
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
service or commit it. No token refresh yet; 401 stops the daemon and requires login again.

To install the CLI:

```sh
cargo install --path crates/vj-cli --locked
# Only after adapting/validating docs/API-CONTRACT.md against Django:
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
| `vj-model` | Wire types, YAML, references, portable paths, lossless strict list parser |
| `vj-index` | SQLite migrations, agreed base bytes, queue/cursor, FTS5, links/tags, conflicts |
| `vj-vault` | Safe relative paths, atomic durable writes, watcher/debounce, echo hashes, engine lock |
| `vj-api` | Typed rustls HTTP, device OAuth, revisions, If-Match writes, SSE |
| `vj-sync` | diff3 and item merge; scan/pull/push/recovery; conservative conflict preservation |
| `vj-cli` | `login`, `sync [--daemon]`, `status`, `conflicts`, `search` |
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
for assumptions, and [SERVER-CHANGES](docs/SERVER-CHANGES.md) for the Django integration plan.
See [RECOVERY](docs/RECOVERY.md) before manually changing sync state. Recovery storage has no
GC yet; it grows with retained revisions. The full source spec and review notes are preserved in `docs/`. No Tauri/Android UI yet:
Phase 0 correctness takes priority over a decorative scaffold.
