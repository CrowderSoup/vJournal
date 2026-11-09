# Selective sync — engine foundation

Folder picks live in each device/vault's private SQLite settings. `None` means all;
an empty list means metadata only. Picks use NFC/lowercase folder-prefix boundaries,
not string prefixes (`Notes` does not select `Notes-other`). Private `Conflicts/` stays
selected. These are local settings, not a claimed server device-settings endpoint.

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
then deliberately merge them. CLI/IPC commands are the next integration step.

Eight protocol regressions verify zero content GETs for excluded metadata, title-only
search/update, unchanged folder materialization, latest download/pinning, revocation/
delete without content, ignored-file safety, dirty eviction refusal and crash recovery.
