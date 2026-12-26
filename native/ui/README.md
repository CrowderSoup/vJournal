# vJournal UI scaffold

Svelte **5 runes only**, SvelteKit3 static SPA, TypeScript6 and CodeMirror6. Node24.
No filesystem, database, OAuth or server HTTP access in the webview.

```sh
(cd ../.. && npm ci)   # one npm workspace, installed at the repository root
npm run check       # svelte-check, zero errors/warnings
npm test            # Python list fixtures, CRLF, the tree and sync helpers
npm run build      # static build/; no native/system dependencies
npm run dev        # http://127.0.0.1:5173, isolated memory-only demo
```

The browser demo seeds notes/list/shared/cloud-only entries. It has no credentials,
network or disk writes; refreshing discards demo edits. It approximates search and
sync, not the authoritative SQLite/merge/ACL implementation.

Native shell (see [../src-tauri/README.md](../src-tauri/README.md)):

```sh
npm run tauri:dev
# or npm run tauri:build
```

Start `vj sync --daemon` separately, then enter an **absolute vault path**. Commands
and cancellable Tauri Channels delegate to the Rust `vj-ipc` client. Never expose the
private endpoint capability or OAuth credentials to JavaScript.

## Included

- The web app's look, from the same source (`@vjournal/theme`, `../../packages/theme`): its
  colours, Plus Jakarta Sans and Literata (OFL), logo and icons, light and dark. A sidebar on wide
  windows, a drawer and floating bar on phones, a home screen with today's note and lists.
- The web app's live-preview editor (`@vjournal/editor`, `../../packages/editor`, the
  same source the web app bundles): Markdown drawn as it reads, marks shown only
  under the cursor, list continuation and Mod-B/I/E. Images stay a label: the app
  loads nothing from the network. Plus `[[wikilink]]` path completion and backlinks.
- `.list` checkbox view: toggles just the checkbox character, leaving IDs/raw rest alone.
  Adding an item appends an ID-less line to its section; the server assigns the ID.
  Source validation remains exclusively `vj-model`; the UI helper is not a second formatter.
- Cmd-K / Ctrl-K search/switcher; Cmd-S / Ctrl-S explicit save; source/list switch.
- An open note fills the window beside the sidebar, with one bar over it: Back, links and
  details, and ⋯ (pin, collections, rename, a list's sharing and Markdown, delete). Formatting tools show only
  while you type. Android's Back closes one layer at a time (`src/lib/back.ts`).
- Renaming: a note by its file name (`rename_note`, offline too), a list by its title.
  Sharing a list needs a connection. An open note follows a rename from another device.
- Deleting your own notes and lists, with Undo for a few seconds (`src/lib/undo.ts`).
- Metadata-only titles/lazy open; selective-folder choices; conflicts tree filter.
- Read-only editing guard; hash-CAS saves; stale/failed saves retain the editor buffer.
- Unsaved buffers survive switching notes within the open window. Events never replace
  dirty text; reload requires confirmation. Refreshing/crashing loses unsaved buffers:
  **draft persistence is not implemented**. Browser beforeunload is only a best effort.

## Limits / checks next

The native shell builds and runs on Linux (see src-tauri/README); one manual native run
connected, opened a note and saved an edit to the server. No automated UI browser/native
E2E, IME or mixed-newline testing yet. No
attachment delete or preview, conflict-resolution UI, settings persistence or native
login UX. On daemon restart click Reconnect; save buffers elsewhere first if needed.
The CodeMirror bundle is ~590kB minified; split it before production packaging.

`npm audit` reports four **low** advisory paths from the single unfixed build-time
`deepmerge` prototype-poisoning advisory GHSA-gcqx-w48m-w2h4 (latest4.3.1). No
moderate/high/critical findings at validation. Do not force-downgrade SvelteKit to
pre-release versions suggested by the audit tool. Recheck before shipping.

SvelteKit3 moves configuration into `vite.config.ts`, uses `#lib/*` package subpath
imports and TypeScript6; do not reintroduce the removed `svelte.config.js` convention.
All direct npm versions and package-lock are pinned. `npm run format:check` is in CI.
