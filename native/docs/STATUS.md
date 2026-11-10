# Handoff — November 9, 2026 (MST)

> **A dated record.** This is the handoff as it stood on November 9, 2026, kept for
> its checklist results. Since November 10 the client lives in the vJournal repository
> (`native/`) beside the server (`server/`); the patch series it mentions merged and
> was removed. Test counts and "open" items below are from that day.

**Tested development foundation, not production-ready.** Do not start with irreplaceable
notes. The repo then lived at `git.crowdersoup.com/CrowderSoup/vj` (GitHub copy retired).
The spec's week of zero-lost-edit daily use has **not** started.

**Update, evening of November 9:** the native sync server is in vJournal `main` and on
in production. PR #39 merged it, #42 replaced the all-users x all-files reconcile with
incremental reconcile (plus a `reconcile_native_sync` catch-up the deploy runs), and #43
set `NATIVE_SYNC_ENABLED=true`. The native app runs on the Android phone. The server's
"make implicit state machines explicit" commit changed no wire format; the client
already handled every transition its journal table spells out (restore arrives as
`update`, `role: "revoked"` keeps the last image, revoked can come back as
`share_change` or `delete`). The checklist below is the morning's record.

## Yesterday's checklist — results

1. **Server patches: applied.** All eight applied cleanly onto upstream `main`
   (`6dff643`, which already includes item notes) with no conflicts; migrations
   0009–0011 don't collide with upstream's 0008. Patch 0009 was added (below).
2. **PostgreSQL: done.** Against PostgreSQL 18 + pgvector (CI's image), **549 passed, 0
   skipped**, including the interleaved commit-watermark lock test and the real CLI
   E2E. Staging storage/proxy and S3 failure tests are **still open**.
3. **OAuth/security: main gap closed.** A live pilot showed a revoked device could
   still push. Patch 0009 binds each device to its DOT refresh-token family; revoking
   the device revokes the family, and the bearer check rejects any token in a revoked
   device's family. Verified by Django tests and live. Still open: DOT accepting
   legacy empty-resource tokens as unrestricted, and a human review of PKCE/DOT settings.
4. **Two-device pilot: done, mock and patched Django on PostgreSQL.** Passing:
   different-line merges, same-line conflict copies (nothing lost), list check +
   cross-section add with IDs kept, folder create/move/delete, delete-vs-edit keeps
   the edit, three random `kill -9`s of a live daemon mid-burst (450 notes converged),
   selective folders/lazy download/clean evict, live SSE wakeup of a web edit (~4 s,
   600 s timer), share/edit/unshare with a recipient (unsynced recipient words kept
   in a conflict copy; nothing leaked to the owner), device revoke. One adjacent-line
   web/local edit pair produced a conflict copy rather than a merge: conservative by
   design, nothing lost. `.vj/recovery` was inspected and left intact.
5. **UI + native shell: built and run on Linux.** UI checks pass. The native shell
   compiled for the first time after three fixes (Result-returning command, missing
   icon, wrong before-command path); the release app connected to the live daemon,
   opened a note via the switcher and saved an edit that reached Django. Fixed on
   the way: switcher had no Enter/arrow keys; opened notes didn't take focus.

## Still yours, in order

1. ~~Review and merge the vJournal `crowdersoup/native-sync` PR.~~ Done (#39, #42, #43).
2. Staging: ASGI SSE behind kamal-proxy, S3 immutable storage failures, and an
   idle-connection check through the proxy (one local login hit a transport race; the
   CLI now retries, but confirm through the real proxy).
3. Start the week of real daily use on a **copy** of a vault with two devices.
4. Build/run the desktop app on macOS (and Windows if you care), check IME and
   close-with-unsaved-buffer behavior, and replace the placeholder icon.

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

- **155 Rust tests pass** on Rust 1.85.1 (re-run November 9 on Linux aarch64); Windows
  excludes four Unix-only tests (151). Fmt, locked workspace build/test and clippy all-targets `-D warnings`
  pass. GitHub CI ran Linux/macOS/Windows; a macOS canonical temp-path IPC issue was
  found there and fixed without weakening endpoint authentication. Since the move to
  Forgejo (November 9) CI is **Linux only**: macOS/Windows paths are no longer exercised.
- Ten properties additionally ran at `PROPTEST_CASES=4096`: **40,960 accepted generated
  cases**, plus fixed regressions. Coverage is not a proof against all lost edits.
- **549 Django tests pass, 0 skipped on PostgreSQL 18** (upstream `6dff643` + patches
  0001–0009) with actual `VJ_CLI`. Earlier box run: 516 passed / 31 skipped on SQLite.
  Migration dry-run/check is clean. **Real CLI E2E passes** against live patched Django,
  SQLite/local storage: real device approval/refresh, byte-exact note/list pull,
  independent adjacent local/web merge, list toggle, immutable revisions/no-op PUT and
  registered-device ACK. No production users/credentials/storage used.
- Patches 0001–0009 are `git format-patch` of the vJournal `crowdersoup/native-sync`
  branch; clean `git am` onto `6dff643` reproduces its tree exactly.
- **28 UI unit tests pass** (15 real Python list fixtures, checkbox-byte preservation,
  CRLF CodeMirror, tree, demo CAS/ACL/search/lazy/events). `svelte-check`: zero errors
  and warnings. Prettier and static `npm run build` pass. Separate UI CI added.
- Native Tauri shell compiles (clippy `-D warnings`) and its release build runs on Linux
  against a live daemon; see [src-tauri/README](../src-tauri/README.md). macOS/Windows
  unverified. Root workspace excludes src-tauri; independent lockfile kept.

## Frontend scaffold

`ui/`: Svelte5 **runes only**, SvelteKit3 static adapter, TypeScript6, CodeMirror6.
The web app's design and live-preview editor (see ui/README), sidebar/drawer tree,
backlinks, `[[wikilink]]` completion, checkbox list view with adding items,
Cmd-K/Ctrl-K switcher, explicit Cmd-S/Ctrl-S hash-CAS save, cloud-only lazy open,
folder picks, conflict filter and event hints. Dirty buffers survive note switches
within the open window; failures/events never silently overwrite them. Browser demo
is isolated memory only, cleared on refresh. Native commands/Channels delegate to
`vj-ipc`; no filesystem/HTTP/OAuth credentials in the webview. See [ui/README](../ui/README.md).

## Stubbed / known limits / next development

- **Native shell:** built and run on Linux only; no bundling/signing, placeholder icon,
  CI only checks its formatting. Review platform CSP/navigation/packaging.
- **CI is Linux-only** on the Forgejo NUC runner; macOS/Windows paths (named pipes,
  macOS socket paths) are no longer exercised automatically.
- The daemon's Unix socket lives under `.vj`, so a vault at a long path (over ~100
  bytes) can't start the daemon. Documented in IPC.md; a runtime-dir fallback would fix it.
- `vj status | head` panics on the closed pipe instead of exiting quietly (cosmetic).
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
  explicit expiry/history policy before pruning (token-device binding is patch 0009). Recipient
  state/UUID graveyard survive compaction. Recovery storage currently grows unbounded.
- Linux credentials go to the Secret Service (gnome-keyring, KWallet, KeePassXC) with
  a keyutils cache, so they survive reboots; a desktop without a Secret Service provider
  cannot store a login. Sessions saved by older builds live only in keyutils: they keep
  working until a token refresh copies them over, or are lost at the next reboot (log
  in again). Mock OAuth is fake/single-user/loopback, never production authentication.
- Selective policy restore UX remains; changing picks never silently evicts dirty or
  cached bytes. Lazy download/clean eviction are crash-safe with durable intents.
- IPC queries queue behind active sync batches; large pulls can delay app responses.
- External rename+edit can appear delete/create; no inode journal. Noncooperating
  writers have narrow compare/rename races; staged changed targets fail closed.
  See [RECOVERY](RECOVERY.md). MIME sniffing/streamed uploads remain future work.
- Existing server `android/` is an untouched **TWA/Chrome wrapper**, not offline
  Rust/WorkManager/DocumentsProvider. Tauri Android is future separate integration;
  iOS out of scope. No signing changes made.

Next development: target large-vault journal performance, durable UI drafts/
conflict recovery, persistent credentials/device security, safe retention lifecycle,
installer/service packaging, then Android background prototype. Nothing automatically
installs a user service or changes a deployed server.

## Reference / box notes

[API contract](../../server/docs/API-CONTRACT.md),
[server design](../../server/docs/NATIVE-SYNC.md), [IPC](IPC.md), [selective sync](SELECTIVE-SYNC.md).
System builds/tests use Rust1.85.1 without rustup. Matching official rustfmt/clippy were
installed; lint-only isolated sysroot avoids Debian metadata differences. Laptop/CI
use normal documented commands, no box paths. Earlier box-tool interruption recovered;
all work is committed/pushed. The original spec/review files remain preserved verbatim.
