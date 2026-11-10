# vJournal

Notes and lists that stay in step between the web, an Obsidian vault and a
native app. One repository, so the client and the server change together.

| Directory | What it is |
| --- | --- |
| [`server/`](server/README.md) | The Django site, MCP server and sync API at vjournal.crowdersoup.com. |
| [`native/`](native/README.md) | `vj`: the Rust sync engine and CLI, and the Tauri app for desktop and Android. |

Each has its own README, tools and lockfiles. Run commands from inside the
directory: `uv run pytest` in `server/`, `cargo test --workspace --locked` in
`native/`, `npm test` in `native/ui/`.

## CI

Workflows in `.forgejo/workflows/` run only for the paths they cover:

- `server.yml` tests `server/` and, on `main`, deploys it with Kamal. A
  change outside `server/` does not deploy.
- `native.yml` checks the Rust workspace; `ui.yml` checks the app's UI.
- `contract.yml` runs the real `vj` against Django, and checks the list
  fixtures the app tests against are what the server produces. It runs when
  either side changes.
- `android.yml` builds and signs the Android APK on `main`.

The native app's history was imported from the former `vj` repository, under
`native/`; `git log --follow` reaches it.
