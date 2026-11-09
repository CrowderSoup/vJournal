# Device ACK / retention support

Implemented: typed client ACK/state API, end-of-cycle durable cursor/base-pin ACK,
lazy-download pin publication, per-device folder preferences, authorized Django ACK
endpoint (patch0008), and library-only mock GC tests. **Real Django feed/blob GC and
local recovery GC are not implemented or enabled.** Nothing pruned production data.

## Wire contract (new PATCH additions)

`GET api/devices/{uuid}` returns:

```json
{"id":"uuid","name":"laptop","ack_seq":12,"bases":[{"id":"file-uuid","revision":3}],"folders":["Notes"],"revoked":false}
```

`POST api/devices/{uuid}/ack` takes a **complete replacement** snapshot:

```json
{"cursor":12,"bases":[{"id":"file-uuid","revision":3}],"folders":["Notes"]}
```

`folders:null` means all; `[]` means metadata only. Successful ACK returns DeviceState.
Cursor cannot decrease or exceed committed watermark. Pins must be unique positive
stored revisions of previously visible file IDs; they do not grant read permission.
Unknown/non-owned device404, revoked403, ahead cursor400, regressing cursor409,
invalid/unknown/duplicate pin or folder422. ACK409 is a normal error envelope, **not**
a file Document. GET/PUT/DELETE file conflict handling remains separate.

The stock client maps revoked-device ACK403 to terminal authorization loss. Since patch
0009 a device is bound to the DOT refresh-token family it registered with; revoking it
revokes that family and the bearer check rejects any token in it, so a lost device can
no longer push. Devices registered before 0009 are unbound and keep registry-only
revocation; re-login them. Do not copy `.vj` between devices.

## Client safety

- Only registered/saved devices ACK. Anonymous loopback quickstarts/library callers
  omit it unless `Engine::set_device` is supplied.
- Cursor is already durable and the full pull/push cycle applied before ACK. A failed
  batch never acknowledges its unapplied cursor. Failed ACK reports sync paused; local
  edits/index/cursor remain durable and retrying the complete snapshot is safe.
- Pins describe agreed **base revisions**, not unuploaded working bytes. Metadata-only
  files and revision-zero new drafts have no server base pin.
- Explicit lazy download ACKs after durable installation, even before another pull.
  Eviction removes a pin only after durable metadata-only transition; CLI/daemon then
  publishes that state. A network error may follow a completed local cache operation:
  inspect status/re-read and run sync, never assume bytes were rolled back.
- Client validates echoed device/cursor/pins/folders; a partial ACK is not accepted.
  401 uses the same serialized refresh/persist/replay-once path as other requests.

## Mock GC / proof of protocol

`MockServer::gc()` is library-only, never an HTTP/automatic production operation.
It serializes with writers, advances the floor only through active-device ACKs,
removes feed rows at/below the floor and preserves current revisions, every active
base pin and every revision referenced by retained feed rows. No devices means no
new floor advance. Revoked devices are explicitly excluded, not silently aged out.
Recipient identities/tombstones remain in snapshots. Old cursor gets410; pruned
revision404. Tests cover two devices holding the floor, old base pins, pin release,
retained feed revisions, current bytes, failed pull ACK prevention, revoked ACK,
401 refresh and offline local-edit merge after real mock GC/410 snapshot recovery.

## Real-server GC still needed

The supplied `FileStore` has put/get/get_many, **no delete interface**. Do not invent
one or silently unlink objects. Extend/test local/S3 deletion, introduce a durable
post-commit deletion queue and recheck reachability under the same clock before
removing blobs. Preserve current + all active pins + retained feed references and
an explicit history policy. Floor update/log pruning must be atomic with the clock;
recipient state and UUID graveyard survive. Define explicit inactive-device expiry,
never prune an unexpired device's ancestor just because it is offline.

Run S3 failure/retry tests and a backed-up staging pilot before enabling real pruning
(PostgreSQL concurrency and device/token binding are done). Local `.vj/recovery` remains
unbounded; cache eviction is not secure erasure or recovery cleanup.
