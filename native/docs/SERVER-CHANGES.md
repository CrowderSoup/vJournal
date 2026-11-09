# Django implementation guide (proposed, source not available)

This is a concrete integration plan, **not a patch against unseen model names**. Map the
placeholder `File`, `Revision`, actor and ACL references to the real app. First verify
API-CONTRACT.md and the Python list grammar. Preserve existing byte-exact Spaces revisions.

## 1. Tables and the commit-order fix

Suggested additions, all scoped/authorized by the existing tenant/user model:

```python
class SyncClock(models.Model):
    # One singleton row initially. This deliberately serializes all write commits.
    id = models.PositiveSmallIntegerField(primary_key=True, default=1)
    value = models.BigIntegerField(default=0)

class ChangeLog(models.Model):
    seq = models.BigIntegerField(primary_key=True)  # NOT bigserial allocation alone!
    file_id = models.UUIDField(db_index=True)
    op = models.CharField(max_length=24)
    revision = models.BigIntegerField()
    content_hash = models.CharField(max_length=64)
    actor_id = models.UUIDField(null=True)  # adapt real auth PK type
    device_id = models.UUIDField(null=True)
    ts = models.DateTimeField()
    metadata = models.JSONField()  # immutable path/kind/role/deleted image at this seq

class SyncDevice(models.Model):
    id = models.UUIDField(primary_key=True)
    # owner FK; name; created_at; last_seen; revoked_at; acknowledged_cursor

class RevisionPin(models.Model):
    # device FK, file UUID, base revision; UNIQUE(device,file)
    pass
```

Create singleton clock row in a data migration. Retain File tombstones (`deleted_at`,
last revision/path/hash), plus per-principal share-loss markers that survive normal ACL
filtering. Add unique portable path keys scoped to the applicable owner/vault namespace.

**Why not just bigserial?** Transaction A obtains seq=10, B gets 11 and commits first.
A reader sees 11 and saves cursor=11; A's later commit at 10 is then lost forever.

Safe initial write path:

```python
# Stage/upload the immutable revision blob before this transaction where possible.
# Recheck the optimistic precondition *under* the transaction lock.
with transaction.atomic():
    clock = SyncClock.objects.select_for_update().get(pk=1)
    file = File.objects.select_for_update().get(pk=file_id)
    check_current_acl_and_if_match(file, request)
    # Apply actual file/revision/index/ACL mutation here.
    # For a new file, insert it only after acquiring the same clock lock.
    clock.value += 1
    clock.save(update_fields=["value"])
    ChangeLog.objects.create(seq=clock.value, ...)
    transaction.on_commit(lambda: publish_sync_nudge(clock.value))
```

All web, MCP, admin/bulk, move, restore, delete and share changes must use this same
transactional path, lock order clock → file(s sorted by UUID), **before** any row mutation.
The clock lock is held until commit. The next writer cannot allocate/commit a higher seq
until the previous transaction commits or rolls back. Rollback restores the counter too.
One singleton is intentionally simple; per-tenant clocks are possible only with independent
cursor namespaces. Never mix independent counters into one globally ordered cursor.

Spaces and PostgreSQL cannot share a SQL transaction. Upload to the immutable
`files/<uuid>/<revision>` key first, verify length/hash, then reference it in the locked SQL
transaction after rechecking revision. Concurrent writers must not overwrite the same
revision object: use conditional object creation or stage unique temporary keys and publish
an immutable reference. Failed/abandoned uploads become GC candidates, not visible revisions.
Do not hold the global lock across long uploads. Document the exact existing revision
storage strategy before implementing this (the spec alone does not settle object races).

## 2. Change feed and snapshot

- Capture the committed clock value W. Read append-only rows `cursor < seq <= W`, ordered
  by seq; return immutable metadata from the event, not today's joined File state.
- ACL filtering must not allow a cursor to skip a visible event. Track **last scanned seq**
  (including invisible rows), scan at most to W, return that cursor when paginating, and W
  on the final page. Empty final pages may legitimately advance the cursor.
- Resolve current permission before returning any content, including historical revisions.
  Send revocation events/markers to formerly authorized principals even though ordinary
  current-file filtering would hide them. Never broadcast another user's file metadata.
- Validate limit/cursor bounds; return 410 if cursor is below retained floor (except the
  first-install snapshot path), not a misleading empty success.
- Snapshot must observe manifest + W consistently. Use a repeatable-read transaction with
  its snapshot established before reading either, or briefly acquire the writer lock for
  both reads. Include deleted/revoked known IDs (or revise the contract to add `removed`).
- A retained feed event's exact revision must remain downloadable. The client validates
  hash/id/revision and will not substitute latest bytes for a missing historical version.

Tests: two deliberately interleaved writer transactions; rollback; invisible rows spanning
pages; permission grant/revoke; events arriving during snapshot; stale cursor after retention;
more than one page; a client with unsent local edits during recovery.

## 3. Optimistic file operations

- PUT and DELETE require strong quoted revision `If-Match: "N"`. Under the lock, return
  409 with the current Document on mismatch. Do not mutate the file on a mismatch.
- Support caller UUID + revision 0 for create, or agree a separate idempotent-create route
  and adapt the client. A retry must not create duplicate IDs/files.
- Validate ownership, path normalization/collision, kind and byte limit before commit.
  Use the canonical Python list parser; assign only missing list IDs, rejecting duplicate
  or malformed existing IDs. Return the stored bytes and their actual SHA-256.
- Revision GET returns byte-identical stored blobs. Deleted revisions may be read by their
  still-authorized owner for restore/merge; revoked shares cannot read old content.
- Restore PUT uses the tombstone's revision + `restore:true`; edit beats delete, but this
  is never permission escalation. Return a new revision and append a restore/update event.
- Metadata-only move and ACL operations must increment the contract's version or introduce
  a metadata version; old-revision short-circuiting otherwise misses them.
- Share-revert conflict copies must create private files in the caller's namespace. Do not
  inherit the original shared folder ACL merely from `conflict_of`.

## 4. SSE, devices and authentication

GET stream is a nudge, not a replication log. Emit `event: change`, `id: seq`, `data: seq`;
heartbeat comments, honor proxy streaming (no buffering), reconnect safely, enforce ACL/auth
at connection time and disconnect revoked tokens. Notifications happen after SQL commit.
A missed nudge must be harmless because clients periodically pull.

Register devices after device-code OAuth, bind issued tokens to device ID, support revocation
in settings/API, and enforce it on every sync/revision route. Choose actual OAuth routes,
client ID, scopes and token expiry/refresh semantics with the current OAuth provider; the
mock's instant approval is not authentication. Long-lived CLI operation needs refresh.

## 5. Retention, size and deployment

- Retain current revision + all pinned device bases + revisions referenced by retained
  feed rows. Introduce authenticated device ACK/base-pin updates before pruning. The client
  does **not** implement this protocol yet: retain historical blobs while piloting.
- Retention expiry does not mean dropping a device's unsent edits. Establish an inactive-device
  policy with explicit revocation/full-recovery rules. Tombstone/share-loss identity metadata
  must outlive any permitted offline interval (or persist per-device removal records).
- Coalesce checkbox-tap history only after it cannot be a merge base/feed reference.
  Never prune first and assume a snapshot can reconstruct a device's common ancestor.
- Enforce 25 MiB decoded bytes for permitted photo/screenshot/PDF types (sniff MIME and
  extension), reject audio/video. JSON/base64 is ~4/3 expansion; configure reverse proxy,
  Django DATA_UPLOAD_MAX_MEMORY_SIZE/upload handling and ASGI server limits accordingly.
  Django's default setting is not simply a universal 2.5 MB body cap for all upload styles;
  verify whether the real endpoint reads JSON, raw request.body or streamed file uploads.
  Do not load unbounded attachments into memory. Consider a raw streaming endpoint instead.
- Start behind a feature flag with one test user/vault; run dual-device conflict and long-offline
  suites. Do not retire Obsidian backups until the spec's week of zero-lost-edit daily use passes.
