# Local safety and interrupted-operation recovery

Use a disposable pilot vault until the server contract is verified and a week of daily use
passes. This client does not claim that non-cooperating editors and a process crash can
magically become one database/filesystem transaction.

## Automatic recovery

Before installing a pulled/merged revision, the engine durably stages exact agreed-base and
working bytes under `.vj/recovery/<sha256>` and atomically writes `.vj/pending-apply.json`.
It then atomically installs the working file, removes an old rename source if appropriate,
updates the SQLite record/search/links, and removes the intent. Parent directories and files
are fsynced on Unix. Windows has atomic replacement/file flushes but directory durability
has not been established here.

On startup, before scanning for new UUIDs, the engine replays any intent. This handles a
crash before writing, after writing but before indexing, and during a rename. An already
indexed file is updated idempotently. Intent/blob hash validation is mandatory.

Before *every* replacement/removal of different existing bytes, the vault also saves that
preimage under `.vj/recovery/<sha256>` and appends `hash<TAB>relative-path` to
`.vj/recovery/journal.tsv`. This includes clean removals after remote deletion/revocation.
These files are local safety copies, **never uploaded**, and must stay inside the private
`.vj` directory. They retain sensitive journal content even after a share is removed.
There is no GC yet: disk usage grows with retained revisions. Do not prune automatically
until a retention/ack policy exists. SQLite also retains agreed base bytes independently.

## When recovery stops instead of guessing

If the target or rename source was edited after an interrupted operation, startup stops
rather than overwriting it. All working files, the intent and staged bytes remain. A
corrupted/missing blob also stops recovery. This is deliberate, not a reason to delete
`.vj` and let sync "fix" the vault.

Manual pilot procedure (keep the daemon stopped throughout):

1. Copy the **entire vault including `.vj`** to a separate private backup folder.
2. Inspect `pending-apply.json` locally: `meta.path` is the target; `old_path` is a possible
   rename source; `base_hash` and `local_hash` name the intended exact byte blobs. Do not
   paste note bodies, credential files or tokens into bug reports.
3. Preserve every differing working file separately. Compare the two staged blobs, actual
   target/source and the SQLite base. Merge by hand if needed. For a `.list`, use the actual
   Django format validator before upload.
4. Only after making the backup and choosing which working bytes to retain, move the intent
   out of `.vj` into that backup. Keep the index and recovery blobs. Run `vj status --scan`,
   inspect the queued state and filenames, then run one `vj sync` against the pilot server.
   The next pull will reconcile from the persisted base; a conflicting target may require
   manually moving a preserved extra copy out of its path first. There is no automated
   `repair --force` command that could silently discard a side.

Other fail-closed cases: portable path collision, unexplained snapshot omission, missing
historical revision, malformed list, body/hash mismatch, another engine holding the lock,
or an invalid future index schema. Fix the cause; do not reset the cursor/index casually.

## Remaining concurrency limits

An editor can write in the narrow interval between a final comparison/preimage read and
an atomic replace. Local preimages reduce the window but are not a kernel compare-and-swap
for files. No daemon can guarantee safety against arbitrary non-cooperating filesystem
writers without stronger OS/filesystem coordination. The engine checks hashes immediately
before installs, rescans after pulls and preserves edits observed during PUT; continue
stress-testing live editing. Simultaneous rename+edit with no unique old hash match may
be seen as delete/create instead of a stable-ID rename. The watcher is a hint, not the
source of identity. A future watcher rename journal or filesystem identity mapping can
improve that without trusting paths as IDs.

On a case-insensitive filesystem, physical directory-entry casing can differ from the server's
logical path; the index preserves server casing to avoid rename ping-pong. External case-only
renames on such a filesystem cannot be reliably distinguished from that retained spelling yet.
Server-initiated moves and unique-hash local moves preserve the UUID.
