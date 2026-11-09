# vJournal UI scaffold

Svelte **5 runes only**, SvelteKit3 static SPA, TypeScript6 and CodeMirror6. Node24.
No filesystem, database, OAuth or server HTTP access in the webview.

```sh
npm ci
npm run check       # svelte-check, zero errors/warnings
npm test            # 28 tests, including real Python list fixtures and CRLF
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

- Folder tree, markdown editor with `[[wikilink]]` path completion, backlinks pane.
- `.list` checkbox view: toggles just the checkbox character, leaving IDs/raw rest alone.
  Source validation remains exclusively `vj-model`; the UI helper is not a second formatter.
- Cmd-K / Ctrl-K search/switcher; Cmd-S / Ctrl-S explicit save; source/list switch.
- Metadata-only titles/lazy open; selective-folder choices; conflicts tree filter.
- Read-only editing guard; hash-CAS saves; stale/failed saves retain the editor buffer.
- Unsaved buffers survive switching notes within the open window. Events never replace
  dirty text; reload requires confirmation. Refreshing/crashing loses unsaved buffers:
  **draft persistence is not implemented**. Browser beforeunload is only a best effort.

## Limits / checks next

The native shell builds and runs on Linux (see src-tauri/README); one manual native run
connected, opened a note and saved an edit to the server. No automated UI browser/native
E2E, IME or mixed-newline testing yet. No creation,
rename/delete, attachment preview, conflict-resolution UI, settings persistence or native
login UX. On daemon restart click Reconnect; save buffers elsewhere first if needed.
The CodeMirror bundle is ~637kB minified; split it before production packaging.

`npm audit` reports four **low** advisory paths from the single unfixed build-time
`deepmerge` prototype-poisoning advisory GHSA-gcqx-w48m-w2h4 (latest4.3.1). No
moderate/high/critical findings at validation. Do not force-downgrade SvelteKit to
pre-release versions suggested by the audit tool. Recheck before shipping.

SvelteKit3 moves configuration into `vite.config.ts`, uses `#lib/*` package subpath
imports and TypeScript6; do not reintroduce the removed `svelte.config.js` convention.
All direct npm versions and package-lock are pinned. `npm run format:check` is in CI.
