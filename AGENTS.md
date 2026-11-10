# vJournal monorepo

- `server/`: the Django site and sync API. Python 3.13, uv. From `server/`:
  `uv sync --locked`, `uv run pytest -q`,
  `uv run python manage.py makemigrations --check --dry-run`.
- `native/`: the `vj` Rust workspace, Tauri shell and Svelte UI. Read
  `native/CLAUDE.md` before changing anything there.
- `packages/editor/`: the note editor's CodeMirror extensions, used by both the
  web app and the native app. JavaScript is one npm workspace: `npm ci` at the
  root, then `npm -w @vjournal/editor test`, `npm -w vj-ui test`.

The web app serves a committed bundle, `server/static/web/editor.js`. After
changing `packages/editor` or `server/assets/editor`, run
`npm -w vjournal-editor run build` and commit the result; CI fails if it is out of
date. A changed bundle is a server change, so merging it deploys.

A merge to `main` that touches `server/` deploys to production
(`.forgejo/workflows/server.yml`). Workflows are filtered by path: when a
change in one directory needs checking by another's tests, add the path to that
workflow's `paths`.

The server is the source of truth for the wire format and the list grammar
(`server/apps/files/syncapi.py`, `listfmt.py`, `server/docs/API-CONTRACT.md`).
Change the client in the same pull request as the server change it depends on.
The `contract` workflow holds the two together:

- It builds `vj` and runs it against Django. Locally, from `server/`:
  `VJ_CLI=$PWD/../native/target/debug/vj uv run pytest apps/files/tests/test_sync_cli.py`.
- The native app's list fixtures are computed from `listfmt.py`. After changing
  the grammar, or to add a case: `uv run python scripts/list_fixtures.py`.
