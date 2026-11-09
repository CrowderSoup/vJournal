# Proposed client/server contract — NOT verified against Django

This repo did not have access to the vJournal Django source. **Every wire shape below
is an explicit proposal**, exercised by the in-memory mock, not a claim about the live
app. Verify/adjust these before pointing the client at real notes. The spec's endpoint
names are retained; response envelopes, UUID creation, auth routes, deletes and restore
semantics are assumptions. No server internals have been reverse-engineered.

## Transport and shared types

- Base URL may have a prefix (`https://host/vjournal/`). Relative routes below preserve it.
- HTTPS required; plain HTTP allowed only for literal loopback/localhost mock URLs.
- No credentials/query/fragment in base URLs. Redirects disabled to prevent credential forwarding.
- API requests use `Authorization: Bearer <access_token>` when logged in, JSON UTF-8,
  and `User-Agent: vj/0.1.0`. OAuth calls use URL-encoded forms and no bearer token.
- Ordinary requests: 10-second connect / 30-second total deadline. SSE has no total deadline.
- JSON responses are capped at 36 MiB (including streamed bodies); local file reads at 25 MiB.
- IDs: UUID strings. Revisions/cursors: nonnegative integers. `modified_at`: server-issued
  Unix **milliseconds** (not a client clock). `content_hash`: lowercase SHA-256 of exact raw bytes.
- `kind`: `note`, `list`, `attachment`; `role`: `read`, `write`, `revoked`.
- `FileMeta` (all fields required):

```json
{"id":"00000000-0000-4000-8000-000000000001","path":"Notes/Hello.md",
 "kind":"note","revision":1,"content_hash":"<64 lowercase hex chars>",
 "modified_at":1794196800000,"role":"write","deleted":false}
```

`Document` is `{"meta": FileMeta, "content": "<standard padded base64>"}`.
Base64 is a deliberate provisional choice to support byte-exact CRLF and binary
attachments in one typed envelope. The spec did **not** choose JSON/base64 over raw
HTTP bodies. If Django uses raw bytes + headers, change vj-api, not the core parsers.

## Endpoint inventory

| Route | Request | Success | Other responses used by client |
|---|---|---|---|
| `GET api/sync/changes?cursor=N&limit=100` | cursor, positive limit | `{"changes":[Change],"cursor":N,"has_more":false}` | 410 expired cursor; 401 revoked/expired auth; 400 invalid cursor/limit |
| `GET api/sync/snapshot` | none | `{"files":[FileMeta],"cursor":N}` | 401 |
| `GET api/files/{uuid}` | none | Document (including tombstone) | 403 access removed; 404 unknown; 401 |
| `PUT api/files/{uuid}` | WriteRequest + `If-Match: "N"` | 200 Document of committed, possibly server-normalized revision | 409 **Document directly** with current revision/content; 403 read-only; 404 invalid base; 410 deleted without restore; 422 path/list invalid or collision; 413 too large; 428 missing/invalid precondition; 401 |
| `DELETE api/files/{uuid}` | `If-Match: "N"` | 200 Document with `deleted:true`, incremented revision | same 409 Document; 403; 404; 428; 401 |
| `GET api/files/{uuid}/revisions/{revision}` | none | Document with immutable raw revision bytes | 404 pruned/unknown revision; 403 currently revoked; 401 |
| `POST api/devices` | `{"name":"laptop"}` | 200 Device `{"id":"uuid","name":"laptop"}` | 401 |
| `DELETE api/devices/{uuid}` | none | any 2xx, no body required | other HTTP errors |
| `GET api/sync/stream` | `Last-Event-ID: N` | `text/event-stream`, `event: change`, `id: N`, `data: N` | 401; reconnect on stream closure/error |
| `POST oauth/device/code` | form: `client_id=vj-cli` | DeviceCode (below) | HTTP errors |
| `POST oauth/token` | form: `grant_type=urn:ietf:params:oauth:grant-type:device_code`, `client_id=vj-cli`, `device_code=...` | Token (below) | 400 `{"error":"authorization_pending"}` / `slow_down`; otherwise login fails |

`Change` = `{"seq":N,"op":"create|update|move|delete|share_change","file":FileMeta}`.
`WriteRequest` = `{"path":"...","kind":"note|list|attachment","content":"base64","restore":false}`.

`DeviceCode` = `{"device_code":"...","user_code":"...","verification_uri":"https://...",
"interval":5,"expires_in":600}`. Token = `{"access_token":"...","refresh_token":null,
"expires_in":3600}`. 401 triggers one refresh (`grant_type=refresh_token`, `refresh_token`, `client_id=vj-cli`)
and one replay of the original buffered request, including writes and SSE handshakes. Clones
share a serialized session so concurrent failures rotate only once. A rotated token is persisted
to the selected credential backend before publication/retry; omitted refresh tokens retain the
previous value. Refresh rejection, a second 401, or credential-storage failure is terminal.
No proactive expiry refresh yet. Browser/app PKCE is future work.

Unexpected statuses become a status-only error; response bodies and credentials are not
logged. Transport errors are displayed generically. The mock intentionally does not enforce
real bearer auth; its test control can force 401. It must only listen on loopback.

## Ordering, snapshots and recovery

1. Change `seq` is **commit ordered**, not merely PostgreSQL sequence ordered. Use the
   serialized SyncClock write path in SERVER-CHANGES.md. A visible watermark guarantees
   that no lower seq can commit after the client advances past it.
2. `changes` is strictly seq-ascending and each seq is `old_cursor < seq <= returned_cursor`.
   `has_more` pages must advance the cursor. An empty final page may advance through invisible
   events to the committed watermark. The server must not skip visible changes when filtering ACLs.
3. Each event includes a metadata image at its revision. The client fetches **that revision**,
   not `GET latest`, so it never associates newer bytes with an older feed hash.
4. Snapshot manifest and cursor form one consistent view. They include tombstones and
   revocation markers for every ID previously visible to that principal. A snapshot silently
   omitting an indexed ID is ambiguous (deleted? unshared? filtered?) and this client **fails
   closed** rather than deleting/uploading it. A real server may instead provide an explicit
   `removed` list; change the typed contract accordingly.
5. After 410, merge from the persisted local base against snapshot revisions; never clear
   the vault/index first. The cursor advances only after all files in a batch/snapshot are applied.
   Already-applied entries can be replayed. Durable apply intents stage exact base/working bytes
   before file/index updates; startup completes interrupted installs before assigning new UUIDs.
   See RECOVERY.md for the remaining non-cooperating-editor race windows.
6. Preserve tombstone metadata and client-pinned merge bases beyond feed retention. A missing
   old revision returns an error; it must not silently turn into an empty merge ancestor.
7. Permissions are evaluated at request time, including revision reads. A revision GET returning
   403 is treated as loss of access: preserve dirty local work privately, remove the shared copy,
   continue toward the revocation event (even if it is on a later page). Revocation entries need
   only enough already-known identity metadata to remove the local copy without fetching content.
8. This prototype treats metadata-only moves/shares as revision increments. Verify whether
   Django currently does that; otherwise introduce a separate metadata version.

## Writes, lists and collisions

- New local files get client-generated UUIDs, persisted before upload. `PUT` with `If-Match:
  "0"` creates that UUID idempotently. Existing files use their exact agreed revision.
  Verify that Django can accept caller-generated UUIDs; the spec did not define file creation.
- DELETE creates a revisioned tombstone. Edit-vs-delete restores through PUT at the tombstone's
  revision with `restore:true` (same ID). Read-only or revoked shares are never restored.
- List validation is isolated in `vj-model/src/list.rs`. **Verify with `apps/files/listfmt.py`:**
  YAML frontmatter required, nonempty unique `## ` section headings, only `- [ ] ` / `- [x] `
  items, trailing ` ^id` with exactly six lowercase ASCII letters/digits, globally unique per
  file, no item before first section. Blank lines allowed, arbitrary prose rejected.
- Draft uploads may omit IDs; server assigns permanent IDs and returns the normalized file.
  Existing clean revisions are written byte-for-byte. Newly merged/draft revisions are
  serialized once; this is not a promise that edited lists preserve all whitespace.
- Lists merge fields by stable item ID; delete-vs-edit preserves the edit, section moves
  combine with text/check edits, independent reorders combine adjacency constraints. Cycles
  use deterministic timestamp preference and preserve a full local conflict copy.
- Same-field preference uses **server** timestamps, remote wins ties. Offline local writes
  have no new server timestamp, so the engine passes 0 (remote wins) and preserves the losing
  raw local revision in a conflict copy. Do not pretend a device mtime is a server timestamp.
  Per-item/field server timestamps or accepted operation stamps are still a design decision.
- Paths are relative, logically NFC-normalized and portable; reject traversal, absolute paths, symlinks,
  Windows reserved names/characters, trailing dots/spaces, internal `.vj`/`.git`. Collision key
  is NFC + Unicode lowercase (not full Unicode case folding). Enforce the same policy server-side;
  additional filesystem-specific equivalences need platform testing. Client stops on collision.
  NFC logical names resolve to existing NFD filesystem spellings without manufacturing a deletion.
  Case-insensitive filesystems may retain physical directory-entry casing; the client retains the
  server's logical casing instead of pushing that spelling back as a rename.
- New local files upload only `.md`, `.list`, common image suffixes and `.pdf`; no audio/video.
  File size cap is 25 MiB (26,214,400 bytes), currently applied to all uploads. Server/proxy JSON
  body limit must allow base64 overhead (~35 MiB plus envelope). MIME sniffing is not implemented.
- Attachment conflicts preserve exact bytes. Text/list conflicts get `conflict_of` frontmatter
  without reserializing an existing frontmatter block (comments/CRLF/quoting survive);
  binary copies use the local conflict index, not invalid frontmatter prepended to an image.
- Conflicts live in the caller's own `Conflicts/`, never inside a shared folder. Names contain
  a sanitized device, server timestamp in epoch milliseconds and a local-content digest for
  replay stability. They are uploaded as new ordinary files; server default ACLs must be private.

## Not implemented / not claimed

No PATCH list-item client/route, OAuth PKCE, refresh, device cursor ACK/pin protocol,
selective sync/lazy attachment fetch, local app-daemon IPC, Tauri/Kotlin UI, FCM or real
Django migrations. The mock's `seed/edit/set_role/...` helpers are library-only test controls,
not HTTP endpoints. `pause_next_write()` is a deterministic library-only barrier for testing
edits made while PUT is in flight. Its state and revision history disappear on restart.
