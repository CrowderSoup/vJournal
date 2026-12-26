# vJournal monorepo

- `server/`: the Django site and sync API. Python 3.13, uv. From `server/`:
  `uv sync --locked`, `uv run pytest -q`,
  `uv run python manage.py makemigrations --check --dry-run`.
- `native/`: the `vj` Rust workspace, Tauri shell and Svelte UI. Read
  `native/CLAUDE.md` before changing anything there.
- `packages/editor/`: the note editor's CodeMirror extensions, used by both the
  web app and the native app.
- `packages/list/`: the list view both apps mount (`mountList`) and its port of
  `listfmt.py`. A list feature is written there once; each app only says how
  an edit is kept (the web posts ops, native saves the text). Never draw or
  edit a list in one app's own code.
- `packages/theme/`: the fonts, colours, editor styling, icons and logo both
  apps share, and the page of an open note, list or file (`page.css`, `page.ts`:
  its bar, ⋯ menu, writing surface, Undo). A colour, a font, an icon or that
  page changes there, never in one app.

JavaScript is one npm workspace: `npm ci` at the root, then
`npm -w @vjournal/editor test`, `npm -w @vjournal/list test`, `npm -w vj-ui test`.

The web app runs without Node, so what it serves from the packages is
committed: `server/static/web/editor.js`, `list.js`, `theme.css`, `fonts/`,
`icons/logo.svg` and `server/templates/web/_icons.html`. Never edit those.
After changing `packages/` or `server/assets/web`, run
`npm -w vjournal-web-assets run build` and commit the result; CI fails if they are
out of date. Changed built files are a server change, so merging them deploys.

The server is the source of truth for the wire format and the list grammar
(`server/apps/files/syncapi.py`, `listfmt.py`, `server/docs/API-CONTRACT.md`).
Change the client in the same pull request as the server change it depends on.
The `contract` workflow holds the two together:

- It builds `vj` and runs it against Django. Locally, from `server/`:
  `VJ_CLI=$PWD/../native/target/debug/vj uv run pytest apps/files/tests/test_sync_cli.py`.
- The list fixtures (the grammar for the native app, and the edits for
  `packages/list`) are computed from `listfmt.py`. After changing the grammar
  or an edit, or to add a case: `uv run python scripts/list_fixtures.py`.
