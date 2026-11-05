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
- `apps/files/models.py`: the index over the files (paths, owners,
  revisions). Postgres never holds file contents.

## Development

```sh
uv sync
uv run python manage.py migrate
uv run pytest
```

Tests run on SQLite by default. Set `DATABASE_URL` to a Postgres database to
also run the test that needs real row locks (CI does).
