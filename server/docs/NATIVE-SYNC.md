# Native sync: the server's design

How `apps/files` serves the native client (`native/`, `vj`): the journal that
orders changes, what each recipient is told, and the limits. The wire format is
[API-CONTRACT](API-CONTRACT.md). It is on in production (`NATIVE_SYNC_ENABLED` in
`config/deploy.yml`).

## Schema and serialized watermark (implemented)

- `SyncClock`: singleton row 1 with transactional `watermark` and `retention_floor`.
- `ChangeLog`: globally ordered recipient-specific immutable metadata events.
- `SyncFileState`: persistent last image per user/file, including deleted/revoked IDs.
  It survives future feed compaction; snapshots must not silently omit known IDs.
- `SyncDevice`: user-owned UUID registry, name, last_seen, revoked_at. Its
  ACK endpoint validates monotonic cursor, complete stored base pins and normalized
  nullable folder choices; migration0011 replaces the unused placeholder default.
- `SyncFileIdentity`: UUID-only graveyard for native-known files, preventing immutable
  object namespace reuse after hard deletion. Keep it when deleting file metadata.

Migrations `0009_native_sync_journal` and `0010_native_uuid_identity` seed the clock
and add the graveyard; `0011_native_device_folder_policy` enables nullable choices.
Existing source revisions remain unchanged at
`files/<uuid>/<revision:08d>`, authored by the current user with hash/size/ops metadata.

### Why a sequence alone is unsafe

A allocates seq10, B allocates seq11 and commits first. A client saves cursor11;
A's later commit10 disappears forever from that client's feed. The server reserves
the singleton **before** file locks: a no-op UPDATE provides SQLite write reservation,
then SELECT FOR UPDATE supplies PostgreSQL row serialization. Watermark increments,
file mutation, revision metadata and recipient event images share one transaction.
Rollback rolls back the counter. No lower seq can commit after a visible watermark.

Nested `sync_atomic` uses a ContextVar to reconcile at the outer boundary. Ordinary
File/Folder/Revision/Share save/delete/update/bulk paths are tracked too. Services,
web, MCP, folder imports, notes, editing, daily, sharing and item-note changes
are covered; MCP's outer transaction acquires the clock before any file lock. Custom
raw SQL outside these hooks is unsupported. User/ACL changes are also reconciled when
a native request constructs its feed/snapshot.

**Scaling (#42):** tracked writes mark the files they touch
and the outermost `sync_atomic` reconciles only those (a folder stands for everything
under it, a list for the notes on its items), with bulk journal writes. Writes that
bypass the tracked models are caught up by `reconcile_native_sync`, which deploys run
in 200-file chunks. Each person's journal image follows the explicit
`syncjournal.transition` table (UNSEEN -> VISIBLE <-> DELETED, either -> REVOKED and
back); the client's receiving side is `vj_sync::engine::Step`. Storage
and SQL are not one transaction: failed uploads can leave orphan objects. No orphan GC
runs. Never reuse an identity or overwrite an already-published revision object.

## HTTP and ACL semantics (implemented)

See [API-CONTRACT](API-CONTRACT.md) for exact envelopes/headers/statuses.

- changes/snapshot capture a consistent recipient view and watermark under the clock.
  Page cursor may advance through invisible events to W, but never skips a visible row.
- File PUT/DELETE compare quoted content `If-Match` **and** recipient metadata
  `X-VJ-Version`. Moves/shares/deletes/restores do not increment content revision, so
  content CAS alone is insufficient. Either mismatch returns direct current Document.
- Create accepts caller UUID at revision/version0. Native-known retired UUIDs are 422;
  uninitialized legacy revision0 rows are not documents (404). No-op writes stay no-op.
- Strongest owner/edit/read role comes from the original ACL system. Owner-only
  move/delete/restore; editors may edit shared content without escalating ownership.
  Paths are `Notes/`, `Lists/` and `Shared/<owner.username>/...` (API-CONTRACT);
  storage is UUID/revision-based.
- Historical reads always check current ACL. Deleted/revoked files are not readable;
  the feed/snapshot retains removal metadata, not read permission. Dirty client bytes
  are preserved privately before removal. Conflict copies go in the caller's own space.
- The original Python list formatter validates/assigns draft IDs. Existing fully-ID'd
  valid raw revisions retain exact bytes. Rust's port is fixture-tested against Python.
- Note bytes <=2,000,000 (existing editing limit), list/attachments <=25MiB, bounded
  36MiB JSON envelope. Proxy size configuration/MIME sniffing need deployment review.

## OAuth and events (implemented, with explicit limits)

Device issuance needs the compatibility bridge in `apps/files/native_oauth.py`
(DOT 3.4.1 with oauthlib 4): response-scope and validator mismatch, client/expiry
checks, pending interval and atomic code consumption.
One-hour access tokens, 30-day refresh tokens that don't rotate (a retried refresh
would otherwise revoke the device; apps/accounts/oauth.py), reuse-family protection,
hashed-token storage and auth-code PKCE remain inherited from DOT.

Enable `NATIVE_SYNC_ENABLED`, set actual `PUBLIC_URL`, run `register_native_client`.
Native tokens explicitly request `<base>/api/sync`; DOT permits legacy empty-resource
tokens as unrestricted and checks configured nonempty audiences. Tightening legacy
unbound tokens is a separate policy decision.
SSE runs under **ASGI**. It wakes when the person's own journal rows commit
(syncjournal publishes their newest seq through apps/files/events.py, LISTEN/NOTIFY
across processes), and otherwise checks every 5 seconds; each check rechecks token
authorization. It emits only that person's seq as a nudge and closes after 30 seconds.
HTTP polling remains the correctness path.
Revoking a device (`DELETE api/devices/{uuid}`) revokes the refresh-token family it
registered with, and the bearer check rejects any token in a revoked device's family.
Devices registered before that binding have no family and keep registry-only revocation.

## Tests and what is still open

- `apps/files/tests/test_syncapi.py`: concurrent CAS, metadata CAS, hard-delete UUID
  reuse prevention, live SSE token revocation, read/edit ACLs, inherited/list-note
  shares, tombstones, device ACK and revocation, invalid/oversized input and expired
  cursors.
- `test_syncjournal.py`: the journal's hooks, and a deliberately interleaved two-writer
  clock test that needs PostgreSQL's row locks. CI runs the suite on PostgreSQL.
- `test_sync_cli.py`: the real `vj` against this server (device approval and refresh,
  pulling a note and a list, a local/web merge, a list toggle). The `contract` workflow
  builds `vj` and runs it on every change to either side.
- Still open: S3 failure tests, and a review of proxy body-size limits and MIME sniffing.

### Retention: ACK and mock GC implemented, real pruning not

An authenticated owned-device ACK atomically publishes applied cursor, complete base
pins and nullable folder picks. It rejects revoked devices, invalid/unavailable/unseen
pins and regressing/ahead cursors. The stock client sends it only after durable apply,
and after lazy download. ACK409 is not a file conflict Document. Details and tested
mock GC invariants are in [RETENTION](../../native/docs/RETENTION.md).

Real Django GC is **not implemented/enabled**. Keep current revisions, all active-device
pins and retained feed references. Preserve recipient state/UUID graveyard after feed
compaction; publish floor + delete log rows under the clock. The original FileStore
has no delete method: add tested local/S3 deletion and durable post-commit work queue,
with locked reachability recheck and retry safety. Define explicit device expiry and
history policy, never assume offline unsent work may be erased. S3 fault tests and
backed-up staging review precede production pruning.
