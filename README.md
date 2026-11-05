# vJournal

AI-native notes and lists, named after iCalendar's `VJOURNAL` (RFC 5545), the
sibling of the `VTODO` that vTodo is named for. Files are the source of truth;
MCP first, UI second. The spec lives in the vault (`Projects/vJournal spec`).

## Layout

- `apps/files/listfmt.py`: the `.list` file format and per-item edits. Pure
  functions, no database.
- `apps/files/services.py`: reading and editing lists. The only code that
  writes files: row lock, base-revision check, new object per revision.
- `apps/files/storage.py`: where file contents live (a local directory, or
  the private Spaces bucket in production).
- `apps/files/permissions.py` and `apps/files/sharing.py`: who can read and
  edit what. Share a file, or a folder and everything in it, by username.
  Things shared with you show up as `Shared/<owner>/<path>`.
- `apps/files/models.py`: the index over the files (paths, owners,
  revisions). Postgres never holds file contents.

## Sign-in

Pocket ID (`id.crowdersoup.com`) is the only way in: no passwords, no sign-up
form. A first sign-in creates the account, and people are matched on Pocket
ID's `sub`, never on email. Who can sign in at all is the Pocket ID client's
allowed groups.

Pocket ID client settings:

- Callback URL: `https://<host>/accounts/oidc/pocketid/login/callback/`
- PKCE on. Scopes: `openid profile email groups`.

Environment: `POCKET_ID_URL` (e.g. `https://id.crowdersoup.com`),
`POCKET_ID_CLIENT_ID`, `POCKET_ID_CLIENT_SECRET`. Without them the login page
says sign-in isn't set up.

## Development

```sh
uv sync
uv run python manage.py migrate
uv run pytest
```

Tests run on SQLite by default. Set `DATABASE_URL` to a Postgres database to
also run the test that needs real row locks (CI does).
