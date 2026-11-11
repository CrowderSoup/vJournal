# vJournal native app spec

#notes-app · Edited Nov 8, 2026

Native app and sync client for vJournal. Builds on vJournal spec and vJournal storage. Working copy with diagrams: https://claude.ai/artifact/BLcgcYyawMWaUeuCkh4V9v

## Summary
Build one Rust core (models, local index, sync engine) and ship a single Tauri v2 app on top of it for Android, macOS, Linux and Windows. Ship the sync engine first as a headless vj daemon, so files land on Mac, Linux and the home server before any UI exists.

## Goals
- Every vJournal note and list exists as a plain file on each device (.md for notes, .list for lists), editable by any tool.
- Offline-first: the app works with no network and reconciles later without losing edits.
- One codebase for the core and the UI across Android, macOS, Linux and Windows. iOS is out of scope.
- A good markdown editor from day one, using CodeMirror 6 in the Tauri webview.

## Non-goals (v1)
- Replacing the Django/HTMX web app; it stays the web client.
- End-to-end encryption. HTTPS, encryption at rest for revision blobs, and device revocation cover the need.
- Real-time collaborative cursors; item-level merging for lists is enough.

## Why Tauri v2
Tauri v2 ships one app to Android and all three desktops today. The Rust core runs natively inside the app, and the UI is a web frontend in the system WebView. It's stable, with v2.10.1 released in March 2026.

| Need | How Tauri covers it |
|---|---|
| Android + macOS, Linux, Windows | One src-tauri project; tauri android build plus the desktop bundlers |
| Rust sync core in-process | The vj-* crates are normal dependencies. The UI calls them through #[tauri::command] and listens for Tauri events. |
| A real markdown editor | CodeMirror 6 with the markdown language package, the same editor family Obsidian uses |
| Android-only APIs | A Tauri plugin with a Kotlin class extending app.tauri.plugin.Plugin; its @Command methods can be called from Rust or JavaScript |
| Reuse of web skills | Svelte 5 + TypeScript frontend; CSS and design tokens can be shared with the Django app |

Trade-offs to accept
- Three WebView engines: Chromium on Android and Windows, WebKit on macOS (WKWebView) and Linux (WebKitGTK). Test the editor on each; WebKitGTK is usually the odd one out.
- Heavier than fully native, though much lighter than Electron because it uses the OS WebView.
- Background sync on Android runs outside the WebView. WorkManager (Kotlin) has to wake the Rust core without the UI. This is the trickiest Android piece (see Platform specifics).

Rune (from the OpenCode team) was considered. Its iOS (M6) and Android (M7) milestones haven't started, and its multi-line editor isn't built yet, so it's parked. It could come back later for desktop only.

## Architecture
All sync, merge, indexing and file logic lives in one Rust workspace. The Tauri app (desktop and Android) and the headless CLI are thin layers over it.

```mermaid
flowchart TB
  desktop["Desktop app<br/>Tauri, WebView UI<br/>Mac, Linux, Windows"]
  android["Android app<br/>Same Tauri app and UI<br/>+ Kotlin plugin (sync, files)"]
  cli["vj CLI / daemon<br/>Headless sync<br/>laptops + home server"]
  bridge["Tauri commands + events (Rust, in-process)"]
  subgraph core["vj-core (Rust workspace)"]
    model["vj-model<br/>notes, lists, frontmatter, links"]
    index["vj-index<br/>SQLite + FTS5, backlink graph"]
    sync["vj-sync<br/>change feed, push, 3-way + item merge"]
    vault["vj-vault<br/>watcher, atomic writes, attachments"]
  end
  server["vJournal server (Django)<br/>change log, files API, SSE"]
  folder["Local vault folder<br/>.md and .list files"]
  desktop --> bridge
  android --> bridge
  bridge --> core
  cli -->|direct Rust| core
  sync <-->|HTTPS + SSE| server
  vault <--> folder
```

The UI never touches the network or the disk directly. It calls Tauri commands and listens for events like file-changed, sync-status and conflict.

| Crate / package | Responsibility |
|---|---|
| vj-model | Note and list types, frontmatter, [[wikilink]] and #tag parsing, the on-disk .list format |
| vj-index | SQLite (rusqlite) for sync state, an FTS5 search index and the link graph |
| vj-sync | Change-feed client, push queue, diff3 merge (diffy or similar), list item merge, retry and backoff |
| vj-vault | File watcher (notify), atomic writes, ignore rules, lazy attachment downloads |
| vj-api | Typed HTTP client (reqwest), SSE, auth tokens |
| vj-cli | vj login, vj sync [--daemon], vj status, vj conflicts |
| src-tauri | The app crate: Tauri commands, events, window setup; owns the core's runtime |
| tauri-plugin-vj-android | Kotlin side: DocumentsProvider, WorkManager job, FCM nudge, Keystore |
| ui/ | Svelte 5 + TypeScript frontend (SvelteKit, static adapter) with CodeMirror 6 for notes |

Tauri already runs on tokio, so the core's async code runs on the same runtime. Long jobs report progress as events, so the UI never blocks.

## Sync protocol & conflict handling
The server stays the source of truth, and every file is tracked by its stable id, not its path. Clients pull a change feed by cursor and push with optimistic concurrency on revision, which vJournal already has. Renames and moves never look like delete-plus-create.

Local state (per device, in SQLite)

| Column | Purpose |
|---|---|
| file_id | Server UUID, the stable identity |
| path | Current local path relative to the vault root |
| base_revision | Last server revision this device agreed with |
| base_hash / base_content | Hash plus a copy of the base text, for 3-way merge |
| local_hash | Hash of what's on disk now, set by the watcher |
| state | clean · dirty · conflicted · pending_delete |
| cursor (global) | Last change-feed position seen |

The loop
1. Wake. Triggers are a file-watcher event (debounced about 500 ms), a server push over SSE, a timer, or the app coming to the foreground.
2. Pull. GET /api/sync/changes?cursor=N returns changes in order (create, update, move, delete, share-change) with revision and content_hash. If a file is clean locally, write it to disk atomically (temp file, then rename) and update its base.
3. Push. For each dirty file, PUT /api/files/{id} with If-Match: <base_revision>. A 200 advances the base. A 409 sends the file to merge.
4. Merge. See the rules below, then push again.
5. Advance the cursor only after the whole batch is applied.

Conflict rules
- Notes (.md): 3-way text merge (diff3) of base, local and remote. If edits don't overlap, the merge is clean and invisible. If they overlap, keep the remote as the main file and write `Note (conflict, <device>, <date>).md` beside it. The app shows a badge on that note.
- Lists (.list): merge at the item level using the ^id at the end of each item line (in the text itself, per apps/files/listfmt.py). The server's list format is strict (frontmatter, ## sections, checkbox items only) and it rejects anything else. So vj-model ports the listfmt parser to Rust and validates before pushing. A hand-added line with no ^id gets an id from the server and comes back on the next pull. Checks, renames and reorders of different items always merge. When both sides change the same field, last writer wins, judged by the server timestamp.
- Frontmatter: merge per key, remote wins on a clash.
- Delete vs edit: the edit wins and the file comes back. The server's existing restore covers the reverse case.
- Read-only shares (role: read): the file is read-only on disk. Local edits are reverted and saved as a conflict copy in your own folder.

Attachments: these are already ordinary files in vJournal (kind attachment), stored per revision at files/<uuid>/<revision> in Spaces like notes and lists. They sync through the same change feed and files API, with no separate blob store. They're never merged: a conflict always produces a copy.

Selective sync: each device picks folders to keep. Unpicked folders stay as metadata in the index (still searchable by title) and download when opened.

Auth: OAuth with PKCE in the apps and the device-code flow for the headless vj CLI. Tokens go in the OS keychain (keyring crate on desktop, Android Keystore through the Kotlin plugin). Each install registers as a device so you can revoke it.

## Server-side changes to vJournal
The Django app already has most of what's needed: stable file ids, paths, kind, integer revision, roles and Shared/<owner>/ paths. What it still needs is an ordered change log and a few endpoints.

| Endpoint / change | Notes |
|---|---|
| ChangeLog table | Append-only rows: seq (bigserial), file_id, op, revision, content_hash, actor, device_id, ts. Written in the same transaction as every file write, including web and MCP edits. The existing Revision table already orders content edits, so this mainly adds moves, deletes and share changes. |
| GET /api/sync/changes?cursor=&limit= | Returns changes after seq that are visible to the user, including files that became shared or unshared. Returns 410 if the cursor is older than retention, which forces a full resync. |
| GET /api/sync/snapshot | Full manifest (id, path, revision, hash) for first sync and recovery |
| GET/PUT /api/files/{id} | If-Match revision check. 409 returns the current revision and content. |
| GET /api/files/{id}/revisions/{rev} | Returns a stored snapshot, so a client that lost its local base copy can still merge. Revision blobs already exist; this only exposes them. |
| PATCH /api/lists/{id}/items | Item-level ops (check, rename, move, add, remove), possibly reusing what Revision.ops already records |
| GET /api/sync/stream | SSE that sends "new seq available". Clients still pull, so it's just a nudge. |
| POST /api/devices | Register and revoke devices; shown in settings |
| Tombstones | Keep deleted ids with deleted_at so offline devices learn about deletes |

The Obsidian vault sync was removed on 2026-11-10. vJournal no longer syncs with Obsidian.

## Platform specifics
On desktop the vault is an ordinary folder. On Android the OS controls file access, so "sync files to the device" means exposing the vault through a DocumentsProvider.

| Platform | Where files live | Background sync | Key pieces |
|---|---|---|---|
| macOS / Linux / Windows (Tauri app) | User-chosen folder, e.g. ~/vJournal | The vj daemon (launchd, systemd user unit, or Windows service), so sync runs with the app closed. The app talks to the daemon over a local socket rather than running a second sync engine. | Tray or menu-bar status via Tauri's tray API |
| Android (Tauri app) | App storage, exposed through a DocumentsProvider so Files and other apps can open it; optional mirror to a user-picked folder | WorkManager periodic job (about every 15 minutes) plus an FCM nudge from the server; sync on app open | Kotlin plugin calls into the Rust core through JNI so sync runs without the WebView |
| Home server / headless | Any path | vj sync --daemon under systemd | Lets the home-server Claude agent read and write notes as plain files |

The Android background question: Tauri's Rust code normally lives with the WebView activity. For WorkManager, expose a small JNI entry point from the core (vj_sync_once()) that the Kotlin worker calls directly. Prototype this early in the Android phase, because it's the one place Tauri doesn't hand you a pattern.

## App UX & screens
On desktop the layout has three panes: a sidebar tree, the editor, and a context pane. On Android, the same UI collapses into a single-column stack with a drawer for the tree. With a real editor available from day one, notes and lists can ship together.

| Screen | v1 scope | Built with |
|---|---|---|
| Sidebar / drawer | Folder tree, Shared/<owner>/ group, per-file sync dot | Frontend tree component; collapses to a drawer on narrow screens |
| Note editor | Markdown with live styling (headings, links, checkboxes), [[wikilink]] autocomplete, preview toggle | CodeMirror 6 plus @codemirror/lang-markdown and a custom autocomplete source fed by vj-index |
| List view | Sections, checkboxes, drag to reorder, add item, clear checked | Plain DOM, with item ops sent straight to Rust commands |
| Daily note | Opens today's note from a template; quick append box | Editor plus a Rust command |
| Quick switcher / palette | Fuzzy open, commands (Ctrl/Cmd-K) | Frontend overlay; fuzzy matching in Rust |
| Search | Local SQLite FTS5 over titles, bodies and list items; works offline | Rust command |
| Backlinks / outline pane | From the local link index | Rust command |
| Share dialog | Share a folder or file, set roles | Calls the server API |
| Sync status | Last sync, queue, conflicts inbox, devices | Tauri events |
| Android extras | Share-to-vJournal target, home-screen quick-capture widget | Kotlin plugin |

The frontend shares CSS and design tokens with the Django web app, so the web and native apps look like the same product.

## Phased roadmap
Start with Phase 0. It gets files onto your devices in weeks, and the Tauri app reuses it unchanged.

| Phase | Scope | Done when |
|---|---|---|
| 0. Sync foundation (start here) | Change log + sync API; vj CLI + daemon on Mac, Linux and the home server; web app is the editor meanwhile | A week of daily use with zero lost edits; Obsidian retired |
| 1. Desktop app (Tauri) | Tauri shell + shared theme; CodeMirror note editor; lists, search, daily note; talks to the vj daemon | Daily notes are written in the app, not the web app |
| 2. Android (same app) | Android build of the same UI; DocumentsProvider vault; WorkManager + FCM sync; share target, quick capture | Grocery list and daily note used on the phone |

Phases 1 and 2 are one codebase, so Android is mostly the Kotlin plugin plus responsive layout. A throwaway tauri android dev build of the editor during Phase 1 will catch WebView problems early. The first concrete step is the ChangeLog table and /api/sync/changes in the Django app.

## Risks
With Tauri, the biggest risk moves from the editor to Android background sync. Everything else uses well-trodden paths.

| Risk | Mitigation |
|---|---|
| Android background sync outside the WebView | JNI entry point (vj_sync_once) called from a WorkManager worker; prototype it first in Phase 2 |
| WebView differences (WebKitGTK on Linux especially) | Test the CodeMirror editor and IME on all three engines; keep CSS conservative |
| Merge bugs that lose data | Property tests on merge; keep server revisions so any version can be restored; conflict copies instead of silent overwrites |
| Desktop app and vj daemon both syncing the same folder | The app talks to the daemon over a local socket; only one sync engine per machine, enforced by a lock file |
| Mobile keyboard and editor feel on Android | Use CodeMirror's mobile support; add a small toolbar for markdown actions (checkbox, link, heading) |
| Bark Phone plan blocks the Play Store | Test a hello-world internal-testing build on one Bark Phone before Phase 2 |

## Open questions
- [ ] Attachment upload path: does Django's 2.5 MB default body cap or the proxy's body limit apply? Both need to allow 25 MB, and put() holds the whole file in memory.
- [ ] Revision pruning: every edit (including every checkbox tap) keeps a full copy forever. Prune old revisions, and should pruning respect the change feed's retention window?

## Decisions
| Date | Decision | Why |
|---|---|---|
| 2026-11-08 | Frontend: Svelte 5 (runes only) with SvelteKit's static adapter, TypeScript | The UI is a thin view over Rust events, which suits runes. Templates are close to Django/HTMX habits, and SvelteKit gives routing for links to individual notes. Pin Svelte 5 and say "runes only" in AGENTS.md/CLAUDE.md. |
| 2026-11-08 | App shell: Tauri v2; iOS out of scope | One app for Android and desktop today; CodeMirror 6 handles the note editor |
| 2026-11-08 | Notes merge on the client with diff3 over the raw text | The server stores each revision as a byte-exact blob (files/<file_id>/<revision>), and NoteMeta, Link and Tag are index-only. Clients can merge text safely, and the server can return any base revision by number. |
| 2026-11-08 | Obsidian is retired once Phase 0 lands; no bridge work | Obsidian is already backup-only, with no editing there. The vj daemon takes over the backup and cross-device role. |
| 2026-11-10 | The Obsidian vault sync is removed (server push API, `push_vault.py`, vault baselines, API tokens) | Aaron no longer uses Obsidian. `import_notes` stays for one-time imports, and notes keep their `[[links]]` |
| 2026-11-08 | No end-to-end encryption | vJournal doesn't hold secrets. MCP, the home-server agent, server-side search and household sharing all need the server to read the text. HTTPS, encryption at rest and device revocation instead. |
| 2026-11-08 | Attachments sync as ordinary files (kind attachment, files/<uuid>/<revision> in Spaces); 25 MB cap; photos, screenshots and PDFs only | The server already stores attachments this way, so no separate content-addressed store: today's 81 files total about 56 MB. vJournal sets no size limit yet, so 25 MB has to be added; that covers the largest current file (a 10 MB PDF). No audio or video. Android downloads attachments when opened, with a per-folder keep-offline toggle. |
| 2026-11-08 | .list files on disk are byte-identical to the server's stored markdown | The server stores each list as a strict-format markdown file with a ^id on every item, and re-serializes it on each edit. The client writes exactly the bytes of the latest revision and never reformats them. |
| 2026-11-08 | Lists merge item by item on the client using the ^id in each line | Item ids live in the text (6 lowercase letters and digits). Items aren't DB rows, so the client can diff two revisions by id with no server help. |
| 2026-11-08 | Android distribution: Google Play internal testing track, with the family's Google accounts as testers | It has to install on the kids' Bark Phones, which manage installs through the Play Store with parent approval. Internal testing has no review and no 12-tester rule, and it delivers updates through Play. Kids' phones need Allow App Store on (plan-dependent) plus Require app approval; approve vJournal once. Complete Android developer verification too, so a sideloaded build stays possible after 2027. |

## Related
vJournal spec · vJournal storage
