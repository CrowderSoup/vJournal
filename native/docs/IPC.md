# Local app ↔ daemon IPC (implemented)

Start `vj --vault /your/private/vault sync --daemon`. The daemon owns the existing
single-engine lock. `vj-ipc::Client::open(vault.join(".vj"))` is the typed Rust client
for the future Tauri shell; the UI must never open SQLite, filesystem notes or OAuth
credentials itself. No HTTP/TCP listener and no OAuth tokens in the protocol.

## Transport and security boundary

- Unix/macOS: private Unix-domain socket under `.vj`; platform socket-path length
  limits apply (keep the vault path reasonably short).
- Windows: local named pipe with remote clients rejected. Default user ACLs plus a
  random per-daemon capability authenticate every call; keep the vault in a private
  user profile. This is not a sandbox against other processes with the same OS user.
- `.vj/ipc.json` advertises a versioned endpoint and private runtime capability. It
  is **not a user configuration file**: never sync, log, commit, copy to a browser or
  manually edit it. Unix state dir0700, endpoint/socket0600. Symlinks are rejected.
- Independent IPC advisory lock prevents endpoint replacement. Fresh random endpoint
  on restart; clean shutdown removes it, and startup removes stale protocol sockets
  after locking. Reopen Client after a daemon restart; old capabilities are invalid.
- One newline-delimited JSON frame per request/response; maximum12MiB (allows worst
  JSON escaping of a2,000,000-byte note), 16 connections, queue32, 5-second handshake
  and write deadlines, 120-second call deadline. Subscription buffer128; slow readers
  get a `lagged` event and must refresh state. No batches or request notifications.

## JSON-RPC subset

```json
{"jsonrpc":"2.0","id":1,"auth":"<private runtime capability>","method":"read_note","params":{"path":"Notes/A.md"}}
```

Responses carry matching integer ID and either `result` or `error:{code,message}`.
Typed calls: `status`, `sync_now`, `conflicts`, `files`, `search {query}`,
`backlinks {target}`, `read_note {path}`, `write_note {path,content,if_hash}`,
`delete_note {path,if_hash}`, `rename_note {path,name}`,
`file_shares {path}`, `share_file {path,username,role}`, `unshare_file {path,username}`,
`get_folders`, `set_folders {folders}`, `get_home_pins`, `set_home_pins {pins}`,
`download {path}`, `evict {path}`, `retag_note {path,add,remove}`. Home pins are the server's (`api/pins`), cached in
the index; `set_home_pins` keeps them locally and wakes sync to send them.
`read_note` lazily downloads metadata-only entries. `files` includes `local`/`title`;
Status reports `metadata_only` separately from queued writes.
`subscribe` acknowledges then streams JSON-RPC `event` notifications:
`file_changed {path}`, `sync_status {state}`, `conflict {path}`, `lagged {missed}`.
Sync states (`vj_ipc::SyncState`, which documents the transitions): idle, queued,
syncing, paused, plus `disconnected`, which only the app sends once a subscription ends
and which a window treats as final until it reconnects. An app ignores a state it
doesn't know. Events are hints, not a replication log.

`sync_now` acknowledges a **queued wake**, returning current persisted Status; it does
not claim the network batch already completed. RPC operations are serialized between
sync batches, so a very large active pull can delay queries. The independent event
stream continues. Timed-out queue entries are discarded before later dispatch.

## Editing safety and query semantics

- Text only (`.md`, `.list`), UTF-8, maximum2,000,000 bytes; attachments are not exposed
  as text. Actual list/note frontmatter validation runs before writes.
- `if_hash:null` means **create-only**. Existing notes require the exact last-read
  SHA-256. A changed/deleted file yields409; keep the editor buffer and re-read/merge,
  never blindly retry with the new hash. Read-only roles yield403; bad paths/lists422.
- Writes use contained Vault atomic replacement/preimage preservation, update the
  working FTS/link index immediately, emit a file hint and queue sync. A narrow race
  with non-cooperating external filesystem writers remains (see RECOVERY.md).
- `retag_note` adds tags to, or removes them from, a note's own text and saves it from
  the exact bytes it read (vj-model `retag`, the server's `tags.retag`), so filing a
  note into or out of a collection works offline. An edit in between yields 409. A tag
  it can't take out safely (frontmatter the server can't rewrite) yields 422, changing
  nothing. Frontmatter outside strict YAML that the server reads is filed as it is
  there, not refused as `write_note` refuses it.
- `delete_note` removes a note or list you own if it's still the exact version last read
  (409 if not, 403 if it's someone else's, 404 if it's gone). The file goes at once, a
  copy stays in local recovery, and the next sync deletes the server's, so it works
  offline. `files` leaves it out from then on. The app calls it only once its Undo has
  gone: restoring after a sync would make a new file, without the old ID or shares.
- `rename_note` renames a note you own in the folder it's in and answers the Note at its
  new path (403 if it's someone else's, 422 for a name that can't be used). A name you
  already use gets a number, as the server's do, and the server has the last word when it
  syncs. It works offline and keeps the ID, history and shares. A list's name is its
  title, in its text: `write_note` changes it.
- `file_shares`, `share_file` and `unshare_file` ask the server who a list of yours is
  shared with, and change it. They need a connection (503) and answer
  `{shares:[{username,display_name,role}],people:[username]}`; `people` also counts who
  has it through a folder.
- A timeout can have an uncertain outcome: re-read before retrying, retaining the
  unsaved editor buffer. Successful save returns the new hash and exact content.
- Search uses local SQLite FTS5 query syntax (invalid syntax422). Search hits carry `item_note` for a note on a list item
  (frontmatter `list:`), which the Inbox leaves out. Backlinks returns
  source UUID strings for exact wikilink target text; resolve those through `files`.
- Errors use404 absent,409 stale buffer,413 app size limit,422 validation,403 read-only;
  JSON-RPC -32001 authorization, -32002 busy/unavailable, -32603 internal operation.

Tests cover typed/null/error roundtrips, private endpoints, wrong capability, bounded
framing, Unicode/CRLF and maximum escaped payload, stream gaps/cleanup/exclusivity,
CAS/read-only/collision/invalid text, and a real CLI subprocess doing IPC edit → paused
PUT → web conflict → conflict event/search/backlinks → abrupt restart/reconnect.
