# Selective sync — CLI, IPC and engine

Folder picks live in each device/vault's private SQLite settings. `None` means all;
an empty list means metadata only. Picks use NFC/lowercase folder-prefix boundaries,
not string prefixes (`Notes` does not select `Notes-other`). Conflict copies (the
index's `conflicts` table) stay selected wherever they are. These are local settings,
not a claimed server device-settings endpoint. Index schema 3 dropped picks made
before paths became `Notes/`, `Lists/` and `Shared/<owner>/` (vTodo #362), so an
upgraded device syncs everything until new ones are picked.

Excluded newly seen files get metadata-only rows: UUID/path/revision/version/hash/role
and optional bounded display title, **no content bytes or merge ancestor**. They remain
searchable by title, not body/backlinks. The server title addition derives from actual
note/list formatter data and is exported as patch0007; omitted hints fall back to paths.
Missing metadata-only files are never treated as local deletes.

Selecting a folder materializes unchanged entries even without new feed events.
Explicit `Engine::download(path)` fetches the latest authorized document, validates
identity/kind/version/hash and uses the normal durable install path. Opened files stay
offline and receive later updates; changing picks never silently evicts existing bytes.
Ignored dot/temp paths stay metadata-only and cannot be materialized.

`Engine::evict(path)` only accepts a clean, unrenamed, exact-hash file outside the
current picks. A durable eviction intent precedes unlink, so a crash cannot turn cache
eviction into a server DELETE. Changed targets fail closed; dirty bytes are never dropped.
Preimage/recovery backups remain: eviction is **not secure erasure or recovery GC**.
If an external editor creates a metadata-only path without downloading first, sync
stops instead of merging against a fake empty base; move those bytes aside, download,
then deliberately merge them.

Eight protocol regressions verify zero content GETs for excluded metadata, title-only
search/update, unchanged folder materialization, latest download/pinning, revocation/
delete without content, ignored-file safety, dirty eviction refusal and crash recovery.

## Commands

```sh
vj --vault ./demo-vault folders              # null = all; [] = metadata only
vj --vault ./demo-vault folders Notes Work   # include these folder trees
vj --vault ./demo-vault folders --none
vj --vault ./demo-vault sync
vj --vault ./demo-vault search titleword
vj --vault ./demo-vault download Other/N.md  # fetch latest and keep offline
vj --vault ./demo-vault evict Other/N.md     # clean + excluded only
vj --vault ./demo-vault folders --all
```

Folder/cache commands route through live daemon IPC when available, never start a
second engine. Without a daemon they acquire the same engine lock. `status` reports
`metadata_only` separately from queued edits. Folder changes queue an async sync wake;
existing bytes stay until explicitly evicted. A stale killed-daemon endpoint is probed
before falling back to an exclusive engine.

Typed IPC adds get_folders/set_folders/download/evict. `read_note` automatically
materializes a metadata-only note; files entries expose `local` and optional `title`.
Create-only writes against an existing metadata row fail409 before touching disk.
Real CLI/daemon subprocess tests cover policy, title search, lazy open, dirty eviction
refusal and routing cache commands while the daemon owns the engine.
