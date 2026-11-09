# Overnight handoff — November 8, 2026 (MST)

**Tested development foundation, not production-ready.** Do not start with irreplaceable
notes. Supplied Django source was reconciled and changed **locally only**; this repo
contains implementation format-patches, never the complete server tree. No deployment,
real vault, collaborator or existing Android code was changed. The spec's week of
zero-lost-edit daily use has **not** been satisfied by automated tests.

## Aaron's morning checklist — in order

1. **Review/apply the eight server patches on a clean branch first.** Back up database
   and immutable storage; follow [server-patches/README](../server-patches/README.md).
   Resolve migration-number/context conflicts deliberately, run migrations0009–0011,
   register default public client `vj-cli`, configure actual `PUBLIC_URL`. Keep native
   sync disabled except in isolated staging until the remaining checks pass.
2. **Run the real PostgreSQL + staging storage/proxy tests.** All31 local skips need
   Postgres, including the deliberately interleaved commit-watermark lock test. Use an
   isolated test `DATABASE_URL`, not production. Review full-user×file reconciliation
   and storage under the global clock: correctness-first, not production-scale. Exercise
   ASGI SSE/current ACLs and local/S3 immutable storage failures before rollout.
3. **Verify OAuth policy/security.** DOT3.4.1/oauthlib4.0.1 device compatibility bridge,
   PKCE settings, rotating refresh/reuse protection, exact deployment-prefix audience.
   DOT accepts legacy empty resource lists as unrestricted. Device registry revocation
   stops this client at ACK but **does not revoke bearer/refresh families**; implement
   token/device binding before claiming lost-device logout. Keep real GC disabled.
4. **Run a disposable two-device CLI pilot with backups.** Start with the mock, then
   patched Django; test offline edits, 410/snapshot, move/share/revoke, list-ID and
   cross-section merges, conflicts, selective folders/lazy open and process-kill
   recovery. Inspect `.vj/recovery`; do not delete it. The actual CLI/Django E2E passes,
   but this is not a substitute for the week-of-daily-use gate.
5. **Try UI, then build the native shell on the laptop.** Node24: `npm --prefix ui ci`
   and `npm --prefix ui run dev` opens the memory-only demo. Native Tauri2.12 requires
   Rust>=1.90 and platform libraries; follow [src-tauri/README](../src-tauri/README.md).
   Start the daemon separately and connect an absolute test vault. Verify native
   commands/events/CSP, keyboard/IME/mixed-newline behavior, dirty-buffer races/close
   behavior and visual layout. Native runtime/browser UI E2E are not yet validated.

## Done, crate by crate

| Component | Implemented | Rust tests (Linux) |
|---|---|---:|
| vj-model | Typed wire models/ACK state; note YAML/per-key merge; wikilinks/tags; exact Python flat-list grammar/fixtures/raw roundtrip; NFC/case portable paths, display titles | 32 |
| vj-index | SQLite schema2/lossless v1 migration; base/path/revision/metadata version/state/cursor; FTS5, links/tags/conflicts; metadata-only/title search and folder policy | 9 |
| vj-vault | Containment/symlink/NFC-NFD checks; atomic durable writes/preimages/staged recovery; watcher/debounce/hash echoes; engine lock | 6 |
| vj-api | rustls native HTTP, dual CAS, revisions/devices/SSE, DOT device login; serialized rotating refresh/persist/replay once on401; device state/ACK | 6 |
| vj-sync | diff3/adjacent-line safe fallback; list ID/field/section/order merges + full conflict copies; pull/push/410/snapshot; durable restart intents; selective/lazy/eviction; durable cursor/base-pin ACK | 20 unit + 55 protocol |
| vj-ipc | Typed bounded authenticated local JSON-RPC, Unix sockets/Windows pipe; subscriptions/backpressure/private lifecycle; queries, hash-CAS notes, selective commands | 12 |
| vj-cli | Login/keyring/explicit fallback; single-engine daemon/IPC, status/search/conflicts, watcher/SSE/backoff/Ctrl-C; folders/download/evict/lazy read | 8 unit + 7 subprocess |
| vj-mockserver | Executable/in-process axum; serialized watermark/metadata CAS/roles/moves/tombstones; fake rotating auth/devices/SSE; validated ACK/base pins and library-only reachability-preserving GC | Covered above |

## Tested

- **155 Rust tests pass** on system Rust/cargo1.85.1; Windows excludes four Unix-only
  tests (151). Fmt, locked workspace build/test and clippy all-targets `-D warnings`
  pass. GitHub CI ran Linux/macOS/Windows; a macOS canonical temp-path IPC issue was
  found there and fixed without weakening endpoint authentication. Since the move to
  Forgejo (November 9) CI is **Linux only**: macOS/Windows paths are no longer exercised.
- Ten properties additionally ran at `PROPTEST_CASES=4096`: **40,960 accepted generated
  cases**, plus fixed regressions. Coverage is not a proof against all lost edits.
- **516 Django tests pass, 31 PostgreSQL-only skipped**, re-run with actual `VJ_CLI`.
  Migration dry-run/check is clean. **Real CLI E2E passes** against live patched Django,
  SQLite/local storage: real device approval/refresh, byte-exact note/list pull,
  independent adjacent local/web merge, list toggle, immutable revisions/no-op PUT and
  registered-device ACK. No production users/credentials/storage used.
- All **eight commits after pristine52e4f24 through e7bc7d7** are uniformly exported as
  patch0001–0008. Clean `git am` on the pristine snapshot reproduces the exact tested
  server tree; source checkout is clean and has no remote.
- **28 UI unit tests pass** (15 real Python list fixtures, checkbox-byte preservation,
  CRLF CodeMirror, tree, demo CAS/ACL/search/lazy/events). `svelte-check`: zero errors
  and warnings. Prettier and static `npm run build` pass. Separate UI CI added.
- Native Tauri dependency resolution/manifest/rustfmt checked, **not native compilation
  or launch**. Root workspace explicitly excludes src-tauri; independent lockfile kept.

## Frontend scaffold

`ui/`: Svelte5 **runes only**, SvelteKit3 static adapter, TypeScript6, CodeMirror6.
Three-pane tree/editor/backlinks, `[[wikilink]]` completion, checkbox list view,
Cmd-K/Ctrl-K switcher, explicit Cmd-S/Ctrl-S hash-CAS save, cloud-only lazy open,
folder picks, conflict filter and event hints. Dirty buffers survive note switches
within the open window; failures/events never silently overwrite them. Browser demo
is isolated memory only, cleared on refresh. Native commands/Channels delegate to
`vj-ipc`; no filesystem/HTTP/OAuth credentials in the webview. See [ui/README](../ui/README.md).

## Stubbed / known limits / next development

- **Native shell unbuilt:** pinned Tauri2.12 needs Rust1.90; box is1.85.1. Apt proxy
  returnedHTTP500, so GTK/WebKit dev libraries were not installed. Do not infer a
  successful native build from frontend CI. Review platform CSP/navigation/packaging.
- UI has no durable draft persistence, creation/rename/delete, attachment preview,
  native login, settings persistence or conflict-resolution UX. Unsaved buffers can be
  lost on crash/reload; beforeunload is best effort. Remote-rename draft discoverability,
  editor races, IME and mixed line endings need UI E2E. Bundle ~637kB minified.
- npm audit reports four **low** paths from one unfixed build-time deepmerge advisory
  (GHSA-gcqx-w48m-w2h4); no moderate/high/critical at validation. Do not force the
  suggested downgrade to ancient SvelteKit. Recheck before shipping.
- **Real-server/local-recovery GC not implemented.** ACK/base pins/folder persistence
  and mock GC are implemented ([RETENTION](RETENTION.md)); real FileStore has no delete
  method. Add tested storage deletion + durable postcommit queue/reachability recheck,
  explicit expiry/history policy and token-device binding before pruning. Recipient
  state/UUID graveyard survive compaction. Recovery storage currently grows unbounded.
- Linux keyutils credentials are session-lifetime; persistent Secret Service backend is
  future work. Mock OAuth is fake/single-user/loopback, never production authentication.
- Selective policy restore UX remains; changing picks never silently evicts dirty or
  cached bytes. Lazy download/clean eviction are crash-safe with durable intents.
- IPC queries queue behind active sync batches; large pulls can delay app responses.
- External rename+edit can appear delete/create; no inode journal. Noncooperating
  writers have narrow compare/rename races; staged changed targets fail closed.
  See [RECOVERY](RECOVERY.md). MIME sniffing/streamed uploads remain future work.
- Existing server `android/` is an untouched **TWA/Chrome wrapper**, not offline
  Rust/WorkManager/DocumentsProvider. Tauri Android is future separate integration;
  iOS out of scope. No signing changes made.

After the morning checks: target large-vault journal performance, durable UI drafts/
conflict recovery, persistent credentials/device security, safe retention lifecycle,
installer/service packaging, then Android background prototype. Nothing automatically
installs a user service or changes a deployed server.

## Reference / box notes

[API verification labels](API-CONTRACT.md), [source findings](SOURCE-VERIFICATION.md),
[server design](SERVER-CHANGES.md), [IPC](IPC.md), [selective sync](SELECTIVE-SYNC.md).
System builds/tests use Rust1.85.1 without rustup. Matching official rustfmt/clippy were
installed; lint-only isolated sysroot avoids Debian metadata differences. Laptop/CI
use normal documented commands, no box paths. Earlier box-tool interruption recovered;
all work is committed/pushed. The original spec/review files remain preserved verbatim.
