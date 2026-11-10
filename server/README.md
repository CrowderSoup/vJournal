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
  revisions, and for notes their links, tags, and frontmatter). Postgres
  never holds file contents, though the search index (`tsvector` lexemes,
  and embeddings, which can be partly turned back into text) comes close.
- `apps/files/notefmt.py`: reads a note's frontmatter, `[[wikilinks]]`,
  `![[embeds]]`, and `#tags`. Pure functions; it never rewrites a note.
- `apps/files/notes.py`: storing notes and attachments byte for byte,
  indexing notes, and resolving links the way Obsidian does.
- `apps/files/vault.py`: the two-way vault sync behind
  `manage.py import_notes` and the push API.
- `apps/files/editing.py`: writing notes (create, update with a base
  revision, append, move, delete, restore), with permissions.
- `apps/files/reading.py`: reading a note and its backlinks, over what
  the person can open.
- `apps/web/markdown.py`: rendering notes for the web UI (`/notes/`):
  CommonMark plus wikilinks, embeds, tags, and callouts. Raw HTML in a
  note is shown as text, never rendered.
- `apps/files/search.py`: searching notes by words, meaning, tags, and
  folder, over what the person can open. Full text is Postgres
  (`tsvector`); on SQLite the words match file names only.
- `apps/files/embedding.py` and `apps/files/semantic.py`: semantic search.
  Notes are cut into sections at their headings, each embedded by a local
  model, and stored in pgvector as offsets plus a vector.

## Importing the vault

```sh
python manage.py import_notes ~/Obsidian/Notes --owner CrowderSoup --dry-run   # report only
python manage.py import_notes ~/Obsidian/Notes --owner CrowderSoup
```

`--owner` is the vJournal username (matched ignoring case), which comes from
Pocket ID; check it in the admin. The folder is wherever the vault lives on
the machine running the import.

Run it as often as you like. Files match by path: new ones are created,
changed ones get a new revision, unchanged ones write nothing, and ones gone
from the folder are soft-deleted (and restored with their history if they
come back). `.md` files become notes; everything else becomes an attachment.
Dot folders and files (`.obsidian/`, `.trash/`, ...), symlinks, and `.list`
files are skipped. Paths it skipped or couldn't read are never deleted,
and a folder with no files is refused unless you pass `--allow-empty`.

It needs the same database and file store as the running site
(`DATABASE_URL`, `FILE_STORE=s3`, and the `FILE_STORE_S3_*` settings).

`import_notes` only reads the folder: files changed in vJournal are
skipped, and the push below writes them to the vault.

### Keeping it current, both ways

`scripts/push_vault.py` syncs a vault from the machine that has it, over
HTTPS, with the same rules as `import_notes`. It sends a manifest (each
file's sha256 and modified time) and then only the files vJournal asks
for, so a push with nothing changed is a few KB. Standard library only.

It also writes back what changed in vJournal: edited, created, and moved
notes are written to the vault, and deleted ones go to the vault's
`.trash/`. vJournal remembers what the vault last held for each file, so
it knows which side changed. When both did, vJournal's version wins and
the vault's version is kept next to it as `Name (conflict YYYY-MM-DD).md`,
in both places. Each write says what the file should be first, and is
skipped if it changed since the scan (the next run sorts it out). More
than `--max-trash` (25) deletes in one run are held back.

```sh
python manage.py create_api_token CrowderSoup --name home-server   # prints the token once
VJOURNAL_TOKEN=vj_... scripts/push_vault.py ~/Notes --dry-run
VJOURNAL_TOKEN=vj_... scripts/push_vault.py ~/Notes
```

Tokens are stored hashed. Revoke one by deleting it in the admin.

`--watch` keeps it running and syncs within seconds: after the folder
changes and settles for a few seconds, when vJournal says a note changed
there (a long poll on `/api/vault/wait`), and every 15 minutes regardless.
Errors are logged and retried with a backoff. As a systemd user service:

```ini
# ~/.config/systemd/user/vjournal-sync.service
[Unit]
Description=Keep ~/Notes and vJournal in step
After=network-online.target

[Service]
EnvironmentFile=%h/.config/vjournal/push.env   # VJOURNAL_TOKEN=vj_...
ExecStart=/usr/bin/python3 %h/vJournal/scripts/push_vault.py %h/Notes --watch
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
```

Daily notes and templates follow Obsidian's core plugins:
`DAILY_NOTES_FOLDER` (`Daily`), `DAILY_NOTES_FORMAT` (`YYYY/MM/DD`, moment.js
style), `DAILY_NOTES_TEMPLATE` (`_Templates/daily`), and `TEMPLATES_FOLDER`
(`_Templates`). Templates fill `{{title}}`, `{{date}}`, `{{time}}`, and
`{{date:FORMAT}}`.

`python manage.py reindex_notes` rebuilds the index (links, tags,
frontmatter, search) of notes indexed from an older revision or by an older
parser, reading them from the file store. It writes no revisions. Run it
after a deploy that bumps `notefmt.PARSER_VERSION`; `--all` redoes every
note.

## Semantic search

Search matches meaning as well as words: "burned out" finds a note about
being exhausted at work. Both rankings are merged (reciprocal rank
fusion), so the web UI and the MCP `search` tool need nothing new. A query
with "quotes" or -excluded words stays words only.

The model is `BAAI/bge-small-en-v1.5`, run in-process with fastembed (ONNX
on the CPU, about 130 MB per worker), so notes never leave the server. The
Docker image ships it and sets `EMBEDDING_MODEL`; without that setting
(the default in development) search is keyword only. Other settings:
`EMBEDDING_THREADS` (1), `EMBEDDING_BATCH_SIZE` (8; memory grows fast with
it, and fastembed's default of 256 got `embed_notes` killed for running out of
memory), `EMBEDDING_MIN_MARGIN` (0.15: a passage counts as a match only if it's at
least that much closer to the query than the median passage is, since with
this model nonsense queries are as close to everything as real ones are to
their matches), and `EMBEDDING_CACHE_DIR`. Sections under about 300
characters are merged with their neighbours, and a chunk with fewer than 5
words is left out: near-empty chunks matched every query.

Writing a note re-chunks it in the same transaction, and a background
thread embeds the new chunks after the commit. Unchanged sections keep
their embeddings. `python manage.py embed_notes` fills in anything missed
(printing progress; a note that fails is skipped and reported, and the
command exits non-zero) and runs after `reindex_notes` on every deploy; `--all` re-embeds
everything, for a new model (one with a size other than 384 needs a
migration too).

It needs the pgvector extension, which isn't trusted, so the `vjournal`
user can't create it. Create it once as doadmin before the first deploy
with it, from crowder-cloud:
`terraform/scripts/db-create-extension.sh vjournal vector`.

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

## MCP

`/mcp` is a remote MCP server (streamable HTTP) for the claude.ai connector
and the Geralds. Every tool acts as the person who approved the connection,
through the same services as everything else. The tools:

- Finding things: `list_files`, `get_list`, `search` (notes: words, tags,
  folder)
- Vault push (not MCP; `Authorization: Bearer` API token):
  `POST /api/vault/plan`, `POST /api/vault/push`, `POST /api/vault/ack`.
  See `apps/web/api.py`.
- Notes: `read_note` (text, revision, frontmatter, tags, links),
  `backlinks`. A note is named by path, id, or the way a `[[wikilink]]`
  names it.
- Writing notes: `create_note` (optionally from a template),
  `append_to_note` (at the end or under a heading), `append_to_daily`
  (makes today's daily note from the template if needed), `update_note`
  (needs the revision from `read_note`), `move_note`, `delete_note`,
  `restore_note`, `list_templates`. Changes reach the vault on the next
  push.
- Lists: `create_list`, `add_items`, `check_item`, `uncheck_item`,
  `update_item` (rename or move), `remove_item`, `clear_checked`,
  `delete_list` (owner only), `restore_list` (owner only)
- Sharing: `share`, `unshare`, `list_shared`, `create_shared_folder`

Deleting a list hides it. It drops out of your index, out of `Shared/` for
anyone it was shared with, and out of search and direct links (those act as
not-found). The file, its shares, and its revisions stay, so the owner can
bring it back with `restore_list` or from Recently deleted, history intact.
Nothing is purged automatically.

Lists are referred to by path as you see them (`Groceries`,
`Shared/aaron/Household/Groceries`) or by id. Edits return the new revision;
pass it back as `base_revision` and a change someone made in between becomes
a conflict instead of being overwritten.

Clients sign in with OAuth: vJournal is its own authorization server at `/o`
(django-oauth-toolkit), with dynamic client registration and PKCE. Set
`PUBLIC_URL` (e.g. `https://vjournal.crowdersoup.com`); the issuer is
`PUBLIC_URL/o` and the MCP resource is `PUBLIC_URL/mcp`. To connect Claude,
add a custom connector with the URL `PUBLIC_URL/mcp`.

## Running it

One ASGI app serves the site and `/mcp` (`config/asgi.py`):

```sh
uv run uvicorn config.asgi:application
```

## Deploying

Merging to `main` deploys: once the tests pass, the `deploy` job in
`.forgejo/workflows/server.yml` runs `kamal deploy` on the NUC runner, then
`manage.py reindex_notes` and `manage.py embed_notes` in the new container. It needs these Actions
secrets on the repo: `CROWDER_CLOUD_SSH_KEY` (the deploy user's private
key) and everything in `.kamal/secrets.example`.

By hand, from a laptop, in `server/`: `kamal deploy` (config `config/deploy.yml`, secrets in the gitignored
`.kamal/secrets`, see `.kamal/secrets.example`). The image builds on the
droplet. Infrastructure and first-deploy steps live in the crowder-cloud
repo (`docs/vjournal.md`). `python manage.py export_files --output -` writes
every non-deleted file's current revision as a tar.gz; the droplet runs it nightly.

## Development

```sh
uv sync
uv run python manage.py migrate
uv run pytest
```

Tests run on SQLite by default. Set `DATABASE_URL` to a Postgres database to
also run the test that needs real row locks (CI does).
