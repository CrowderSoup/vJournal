# Native client/server contract

What `apps/files/syncapi.py` serves and `native/crates/vj-api` expects. It lives
with the server because the server is the source of truth; change this file in the
pull request that changes the wire format. The `contract` workflow runs the real
`vj` against this Django on every change to either side.

Everything here is implemented in `server/` and on in production, except what
"Not implemented / not claimed" lists. What holds each part in place:

| Area | Checked by |
|---|---|
| The `.list` grammar | Fixtures computed from `listfmt.py` (`scripts/list_fixtures.py`), tested by `vj-model` and the app's UI |
| `/api/sync/*`, `/api/files/*`, `/api/devices*`: routes, envelopes, headers, statuses | `apps/files/tests/test_syncapi.py`, and the real `vj` against Django in `test_sync_cli.py` |
| Commit-ordered journal, metadata CAS, recipient tombstones, UUID graveyard | `test_syncjournal.py`, including a two-writer test on PostgreSQL |
| Device ACK, base pins, folder preferences, device and token-family revocation | `test_syncapi.py`; typed client and mock tests in `vj-api` and `vj-sync` |
| Home pins (`api/pins`) | `test_pins.py`; mock and engine tests in `vj-sync`, and the real `vj` against Django in `test_sync_cli.py` |
| The OAuth device grant under `/o/` | django-oauth-toolkit, with the bridge in `apps/files/native_oauth.py` |
| Server-side retention GC | Not implemented |

The server's design is in [NATIVE-SYNC](NATIVE-SYNC.md).

## Transport and shared types

- Base URL may have a prefix (`https://host/vjournal/`). Relative routes below preserve it.
- HTTPS required; plain HTTP allowed only for literal loopback/localhost mock URLs.
- No credentials/query/fragment in base URLs. Redirects disabled to prevent credential forwarding.
- API requests use `Authorization: Bearer <access_token>` when logged in, JSON UTF-8,
  and `User-Agent: vj/0.1.0`. OAuth calls use URL-encoded forms and no bearer token.
- Ordinary requests: 10-second connect / 30-second total deadline. SSE has no total deadline.
- JSON responses are capped at 36 MiB (including streamed bodies); local file reads at 25 MiB.
- IDs: UUID strings. `version` is a recipient-specific journal metadata version, independent
  of immutable content revision; zero means unsynced. Existing writes send both quoted
  `If-Match: "revision"` and decimal `X-VJ-Version: version`; either mismatch returns 409.
  This prevents a concurrent same-revision move/delete/ACL change from being overwritten.
- Revisions/cursors: nonnegative integers. `modified_at`: server-issued
  Unix **milliseconds** (not a client clock). `content_hash`: lowercase SHA-256 of exact raw bytes.
- `kind`: `note`, `list`, `attachment`; `role`: `owner`, `edit`, `read`, `revoked`.
- `FileMeta` (fields below required except optional `title`, a <=200-character display
string for metadata-only search; filename/path fallback when omitted):

```json
{"id":"00000000-0000-4000-8000-000000000001","path":"Notes/Hello.md",
 "title":"Hello","kind":"note","revision":1,"version":1,"content_hash":"<64 lowercase hex chars>",
 "modified_at":1794196800000,"role":"owner","deleted":false}
```

An attachment or list with stored tags also has `"tags":["Trip","beach"]` (names as first
written, ordered by their casefolded key). The key is absent when it has none, and
never present on notes: a note's tags are in its text. A tag change bumps
`version` and appears in the feed as an `update` at the same `revision`.

`Document` is `{"meta": FileMeta, "content": "<standard padded base64>"}`.
Base64 is a deliberate choice, for byte-exact CRLF/binary content. The real-CLI E2E
exercises this envelope.

## Endpoint inventory

| Route | Request | Success | Other responses used by client |
|---|---|---|---|
| `GET api/sync/changes?cursor=N&limit=100` | cursor, positive limit | `{"changes":[Change],"cursor":N,"has_more":false}` | 410 expired cursor; 401 revoked/expired auth; 400 invalid cursor/limit |
| `GET api/sync/snapshot` | none | `{"files":[FileMeta],"cursor":N}` | 401 |
| `GET api/files/{uuid}` | none | Document of currently readable live file | 403 access removed; 404 unknown; 401 |
| `PUT api/files/{uuid}` | WriteRequest + `If-Match: "N"`, `X-VJ-Version: V` | 200 Document of committed, possibly server-normalized revision, at the path it ended up at (a taken name gets a number) | 409 **Document directly** with current revision/content; 403 read-only; 404 invalid base; 410 deleted without restore; 422 path/list invalid; 413 too large; 428 missing/invalid precondition; 401 |
| `DELETE api/files/{uuid}` | `If-Match: "N"`, `X-VJ-Version: V` | 200 Document with `deleted:true`, unchanged content revision | same 409 Document; 403; 404; 428; 401 |
| `PATCH api/files/{uuid}/tags` | `{"add":["Trip"],"remove":["beach"]}`, each at most 100 names | 200 FileMeta with the attachment or list's tags as stored. Adds and removes rather than a whole list, so two devices tagging at once both land; no precondition | 400 not lists of strings; 403 read-only; 404 unknown; 405 not PATCH; 410 deleted; 422 not an attachment or list, or not a tag; 401 |
| `GET api/files/{uuid}/related` | none | 200 `{"files":[{"id":"uuid","path":"Notes/Run.md","title":"Run"}]}`: up to 5 notes close in meaning to this note, closest first, among those the caller can open, paths as synced. Empty when the server has no embedding model | 404 unknown or not a note; 403 access removed; 405 not GET; 401 |
| `GET api/files/{uuid}/shares` | none | 200 `{"shares":[{"username":"avery","display_name":"Avery","role":"edit"}],"people":["avery"]}`: who a list of the caller's is shared with on its own, and everyone who has it, through its folders too | 403 not owner; 404 unknown or deleted; 422 not a list; 401 |
| `POST api/files/{uuid}/shares` | `{"username":"avery","role":"edit"}` | 200 as GET. Sharing again changes the role | 403 not owner; 404; 422 not a list, unknown user/role; 401 |
| `DELETE api/files/{uuid}/shares/{username}` | none | 200 as GET | 403 not owner; 404; 422 unknown user; 401 |
| `GET api/files/{uuid}/revisions/{revision}` | none | Document with immutable raw revision bytes | 404 pruned/unknown revision; 403 currently revoked; 401 |
| `POST api/devices` | `{"name":"laptop"}` | 200 Device `{"id":"uuid","name":"laptop"}` | 401; 422 invalid name |
| `GET api/devices/{uuid}` | none | DeviceState (RETENTION.md) | 404 non-owned/unknown; 401 |
| `POST api/devices/{uuid}/ack` | DeviceAck (RETENTION.md) | 200 DeviceState | 400 ahead; 409 regression (error, not Document); 422 pins/folders; 403 revoked; 404; 401 |
| `DELETE api/devices/{uuid}` | none | `{"revoked":true}`; revokes the device's bound token family (unbound pre-0009 devices: registry only) | 404 unknown/not owned; 401 |
| `GET api/pins` | none | `{"pins":["today","<uuid>",...]}`: the home screen's pins, in order, leaving out files the caller can't open now | 401 |
| `PUT api/pins` | `{"pins":[...]}`, each `"today"` or a file UUID, at most 50 | 200 `{"pins":[...]}` as kept: duplicates and files the caller can't open dropped | 400 not a JSON object; 422 a pin that's neither; 401 |
| `GET api/collections` | none | `{"collections":[Collection]}`: collections owned by or shared with the caller (including archived) | 401 |
| `POST api/collections` | `{"tag":"vfitness","name":"vFitness","colour":"teal","description":"","overview_note_id":null,"hide_prefix":""}` | 200 `Collection` | 400; 403; 422 invalid/duplicate tag or field; 401 |
| `GET api/collections/{uuid}` | none | 200 `Collection` | 404 unknown/not visible; 401 |
| `PATCH api/collections/{uuid}` | subset of `name`, `colour`, `description`, `overview_note_id`, `hide_prefix`, `is_archived` | 200 `Collection` | 403 not owner; 404; 422; 401 |
| `DELETE api/collections/{uuid}` | none | 200 `{"deleted":true}` (removes collection & collection shares; never deletes files or tags) | 403 not owner; 404; 401 |
| `POST api/collections/{uuid}/shares` | `{"username":"avery","role":"edit"}` | 200 `Collection` with updated `shares` | 403 not owner; 404; 422 unknown user/role; 401 |
| `DELETE api/collections/{uuid}/shares/{username}` | none | 200 `Collection` with updated `shares` | 403 not owner; 404; 422 unknown user; 401 |
| `GET api/sync/stream` | `Last-Event-ID: N` | `text/event-stream`, `event: change`, `id: N`, `data: N` | 401; reconnect on stream closure/error |
| `POST o/device-authorization/` | form: `client_id=vj-cli`, `scope=vjournal`, `resource=<base>/api/sync` | DeviceCode (below) | HTTP errors |
| `POST o/token/` | form: `grant_type=urn:ietf:params:oauth:grant-type:device_code`, `client_id=vj-cli`, `device_code=...`, `resource=<base>/api/sync` | Token (below) | 400 `{"error":"authorization_pending"}` / `slow_down`; otherwise login fails |

Home pins (`apps/files/pins.py`) are per person, not per device: `"today"` is
today's daily note, whichever day it is, and a UUID is a note or list, theirs or
shared with them. A new account has `["today"]`. The client takes the server's
pins each sync, or sends its own first when they were changed locally (a 422
makes it take the server's instead). A server without the route (404) is left alone.

`Change` = `{"seq":N,"op":"create|update|move|delete|share_change","file":FileMeta}`.
`WriteRequest` = `{"path":"...","kind":"note|list|attachment","content":"base64","restore":false}`.

`DeviceCode` = `{"device_code":"...","user_code":"...","verification_uri":"https://...",
"interval":5,"expires_in":600}`. Token = `{"access_token":"...","refresh_token":null,
"expires_in":3600}`. The client records when the token expires and refreshes shortly before
then (a tenth of its life, at least a minute) before a request or SSE reconnect. A 401 still
triggers one refresh (`grant_type=refresh_token`, `refresh_token`, `client_id=vj-cli`) and one
replay of the original buffered request, including writes and SSE handshakes. Clones share a
serialized session so concurrent refreshes rotate only once. A rotated token and its expiry are
persisted to the selected credential backend before publication/retry; omitted refresh tokens
retain the previous value. Refresh rejection, a second 401, or credential-storage failure is terminal.
The current CLI uses client ID `vj-cli`; `--name` is the device display name, not an OAuth client ID.
Browser/app PKCE is future work. Native tokens request the `/api/sync` resource audience;
refresh inherits it. DOT 3.4.1 with oauthlib 4 needs the compatibility bridge in
`apps/files/native_oauth.py` for device issuance, expiry, client binding and single-use codes.

Unexpected statuses become a status-only error; response bodies and credentials are not
logged. Transport errors are displayed generically. The mock uses optional synthetic bearer enforcement with refresh rotation; it is not
real OAuth or production multi-user isolation. It must only listen on loopback.

## Ordering, snapshots and recovery

1. Change `seq` is **commit ordered**, not merely PostgreSQL sequence ordered. Use the
   serialized SyncClock write path in [NATIVE-SYNC](NATIVE-SYNC.md). A visible watermark guarantees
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
8. **Verified:** Django metadata-only moves/deletes/restores/shares do not increment content
   revisions. Feed seq orders those events independently. Repeated content revisions must
   still apply path/role/tombstone changes. A same-revision PUT is valid for a no-op or move.

## Writes, lists and collisions

- New local files get client-generated UUIDs, persisted before upload. `PUT` with `If-Match:
  "0"` creates that UUID idempotently. Existing files use their exact agreed revision.
  Caller UUID creation is implemented. Retired native-known UUIDs are
  rejected (422) so an old immutable storage namespace cannot be reused. Uninitialized legacy
  revision-zero rows are not native documents (404).
- **Paths follow one layout** (`apps/files/paths.py`), which is also where the native app
  keeps files on disk. Your notes and attachments are `Notes/<name>`, your lists
  `Lists/<name>.list`, both flat. Folders are only for sharing: a file in a shared folder
  is `Shared/<owner>/<folders>/<name>` for everyone, its owner too. The path starts at the
  outermost folder with a share, so an unshared folder never shows. A file shared on its own
  is `Shared/<owner>/<name>` to the people it's shared with, and stays in `Notes/` or `Lists/`
  for its owner. So is a note on a list item (frontmatter `list: "[[<list>]]"` naming one
  of its owner's lists), for whoever holds the list. A PUT to any other path, a list outside `Lists/`, a note or attachment
  outside `Notes/`, or a subfolder of either is 422. New files and folders under `Shared/` go
  inside an existing shared folder (owner, or an editor of it). The client leaves a local file
  that fits none of these where it is, unsynced (`vj_sync::engine::fits_layout`).
  When the last share on a folder is removed, the server empties it (`apps/files/flatten.py`):
  for the owner its files move to `Notes/` and `Lists/` (notes gain a revision adding the
  folder's path as a tag), and for everyone else they go away, as for any lost share.
- **Names are unique per owner**, ignoring case and Unicode form, across all their folders
  (`apps/files/names.py`). A create, move or restore to a name the owner already uses isn't
  refused: the server numbers it ("Plan.md" becomes "Plan 2.md") and the response Document's
  `meta.path` says where it went. The client installs the file at that path, moving its
  local copy. A file that stays put keeps its name.
- DELETE soft-deletes without changing the content revision. Edit-vs-delete restores through PUT at the tombstone's
  revision with `restore:true` (same ID). Only the owner can move, delete or restore. Editors preserve local edits
  privately when the owner deletes; read-only/revoked shares are never restored.
- **Verified against listfmt.py and Python-generated fixtures:** required flat `type: list`
  and title frontmatter (not general YAML); duplicate keys use last value; unsectioned items
  and repeated sections are allowed; `[ ]`, `[x]`, `[X]`; existing IDs are any nonempty
  `[a-z0-9]+`, newly generated IDs have six characters; duplicate IDs rejected.
  Trailing `[[path|alias]]` is a separate note reference when preceded by item text.
  Parsing preserves raw bytes; explicit canonical serialization matches Python, including
  title quoting, extra-key order, sections in the order their headings first appear (those
  with no items are kept) and unsectioned items first.
  Parser limits differ from edit-helper limits: a parsed item may be longer than the
  editing helpers (`clean_text`, `clean_note` in `listfmt.py`) let one be made.
- Draft uploads may omit IDs; server assigns permanent IDs and returns the normalized file.
  Existing clean revisions are written byte-for-byte. Newly merged/draft revisions are
  serialized once; this is not a promise that edited lists preserve all whitespace.
- A section only one side removed stays removed unless the other put items in it; one only
  one side added is kept.
- Lists merge fields by stable item ID; delete-vs-edit preserves the edit, section moves
  combine with text/check edits, independent reorders combine adjacency constraints. Cycles
  use deterministic timestamp preference and preserve a full local conflict copy.
- Same-field preference uses **server** timestamps, remote wins ties. Offline local writes
  have no new server timestamp, so the engine passes 0 (remote wins) and preserves the losing
  raw local revision in a conflict copy. Do not pretend a device mtime is a server timestamp.
  Per-item/field server timestamps or accepted operation stamps are still a design decision.
- Paths are relative, logically NFC-normalized and portable; reject traversal, absolute paths, symlinks,
  the characters vJournal names can't have on any platform (`:*?"<>|`, `models.BANNED_IN_NAMES`),
  Windows reserved names, trailing dots/spaces, internal `.vj`/`.git`. A local file whose name
  only breaks the name rules stays where it is, unsynced; a remote one is skipped
  (`path::safe` vs `path::normalize`). Collision key
  is NFC + Unicode lowercase (not full Unicode case folding). Enforce the same policy server-side;
  additional filesystem-specific equivalences need platform testing. Client stops on collision.
  NFC logical names resolve to existing NFD filesystem spellings without manufacturing a deletion.
  Case-insensitive filesystems may retain physical directory-entry casing; the client retains the
  server's logical casing instead of pushing that spelling back as a rename.
- New local files upload only `.md`, `.list`, common image suffixes and `.pdf`; no audio/video.
  Client file cap is 25 MiB (26,214,400 bytes). The server preserves the existing note
  limit of **2,000,000 bytes**; list/attachment cap is 25 MiB. A larger note gets 413.
  Server reads JSON with a bounded 36 MiB envelope. Configure proxy limits for expansion.
  MIME sniffing/streamed uploads are not implemented.
- Attachment conflicts preserve exact bytes. Text/list conflicts get `conflict_of` frontmatter
  without reserializing an existing frontmatter block (comments/CRLF/quoting survive);
  binary copies use the local conflict index, not invalid frontmatter prepended to an image.
- Conflicts live in the caller's own `Notes/` or `Lists/`, never inside a shared folder. Names contain
  a sanitized device, server timestamp in epoch milliseconds and a local-content digest for
  replay stability. They are uploaded as new ordinary files; server default ACLs must be private.

## Not implemented / not claimed

No native PATCH list-item client/route, app PKCE flow, real-server GC or FCM. The Tauri
app builds and runs on Linux and Android; macOS and Windows are unverified. Device
ACK/base pins and selective sync/lazy fetch are implemented
([RETENTION](../../native/docs/RETENTION.md), [SELECTIVE-SYNC](../../native/docs/SELECTIVE-SYNC.md)).
Local IPC is implemented separately ([IPC](../../native/docs/IPC.md)); it is not an
HTTP/Django endpoint. The mock's `seed/edit/set_role/...` helpers are library-only test controls,
not HTTP endpoints. `pause_next_write()` is a deterministic library-only barrier for testing
edits made while PUT is in flight. Its state and revision history disappear on restart.

## Deployment and authorization details

- `NATIVE_SYNC_ENABLED=false` by default: native endpoints return 503 until enabled.
  Production enables it in `config/deploy.yml`.
- Bearers require hashed-token lookup, unexpired access, active user, `vjournal`
  scope and DOT `allows_audience(NATIVE_SYNC_RESOURCE_URL)`. **Verified DOT behavior:**
  empty resource lists are unrestricted/backward-compatible; scoped nonempty audiences
  are checked by the original configured validator. The native client explicitly requests
  `/api/sync`; strict rejection of legacy unbound tokens would be a separate policy change. OAuth refresh inherits that audience.
- Content and historical revisions enforce **current** ACLs. Deleted/revoked files
  cannot be GET even by an owner; owners restore using tombstone metadata from the
  feed/snapshot and their retained local bytes. Successful DELETE/restore PUT may
  return an owner Document; this is not a general tombstone read permission.
- Snapshot includes persistent metadata for formerly visible IDs, even after hard
  deletion/revocation; stale metadata is removal information, not new read access.
- Path, extension/kind and list validation use the actual server model/formatter;
  `Notes/`, `Lists/` and `Shared/<owner.username>/...` map to the owner's namespace with
  existing ACL checks.
- Native writes use clock-before-file locks and existing immutable revision storage.
  No-op content/path/ACL writes retain both revision and metadata version.
- Device names are trimmed, 1–100 characters. DELETE device revokes the device and the
  refresh-token family it registered with; the bearer check rejects any token in a
  revoked device's family. A device registered before that binding has no family and
  keeps registry-only revocation. GET-by-ID and ACK/pin/folder snapshot are
  implemented; no GET device-list yet.
- SSE sends a nudge when the caller's own change feed moves past `Last-Event-ID`
  (`id`/`data` is the newest seq in their feed), and a keepalive every 5 seconds
  otherwise. It rechecks token authorization at each, and closes after 30 seconds.
  Run under ASGI; clients reconnect. Another person's change doesn't nudge. It is a
  nudge (no metadata), not an event/content stream.
- Error envelopes are `{"error":"message"}` except file PUT/DELETE409's direct current
  Document. Device ACK409 is an ordinary error envelope.
  Invalid integer/cursor/JSON: 400; auth: 401; forbidden: 403; absent/uninitialized:404;
  expired cursor/explicit restore needed:410; large body:413; path/list/envelope,
  or retired UUID:422; absent/bad CAS:428; feature disabled:503.
- No GC is enabled: existing revision bytes, ChangeLog, recipient state and recovery
  blobs remain retained. 410 handling is tested using both explicit floors and actual mock GC;
  ACK/pins are implemented, but real pruning still requires deletion queue/storage,
  explicit expiry policy and deployment review. Mock GC is test-only.

## App boundary (client-only, not Django)

`native/ui/` calls Tauri Rust commands which use `vj-ipc`; no HTTP, SQLite, filesystem or
OAuth API is exposed to the webview. IPC status/files/search/backlinks/conflicts,
read/write with exact `if_hash`, selection and events are documented in [IPC](../../native/docs/IPC.md).
The browser fallback is memory-only demo state, not a new server protocol. UI checkbox
helpers never replace the authoritative verified list parser/validator in vj-model.
