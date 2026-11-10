# vJournal

Notes and lists that stay in step between the web, an Obsidian vault and a
native app. One repository, so the client and the server change together.

| Directory | What it is |
| --- | --- |
| [`server/`](server/README.md) | The Django site, MCP server and sync API at vjournal.crowdersoup.com. |
| [`native/`](native/README.md) | `vj`: the Rust sync engine and CLI, and the Tauri app for desktop and Android. |
| [`packages/editor/`](packages/editor/README.md) | The note editor, shared by the web app and the native app. |
| [`packages/theme/`](packages/theme/README.md) | The fonts, colours, editor styling, icons and logo both apps share. |

Run commands from inside the directory: `uv run pytest` in `server/`,
`cargo test --workspace --locked` in `native/`. The JavaScript is one npm
workspace with one lockfile: `npm ci` at the root, then
`npm -w @vjournal/editor test` or `npm -w vj-ui test`.

## CI

Workflows in `.forgejo/workflows/` run only for the paths they cover:

- `server.yml` tests `server/` and, on `main`, deploys it with Kamal. A
  change outside `server/` does not deploy.
- `native.yml` checks the Rust workspace. `ui.yml` checks the shared editor and
  the app's UI, and that the web app's committed copies of the shared editor
  and theme are up to date.
- `contract.yml` runs the real `vj` against Django, and checks the list
  fixtures the app tests against are what the server produces. It runs when
  either side changes.
- `android.yml` builds and signs the Android APK on `main`.

The native app's history was imported from the former `vj` repository, under
`native/`; `git log --follow` reaches it.
