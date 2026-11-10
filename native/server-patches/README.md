# Native sync server patch series

> **Historical.** This series merged into vJournal `main` on November 9 (PR #39) and is
> deployed with `NATIVE_SYNC_ENABLED=true` (#43). vJournal `main` is now the source of
> truth, including later work not exported here: incremental reconcile (#42), which
> replaces the full fan-out described under "Migrations and invariants", and the
> explicit state machines commit. Don't `git am` these onto a current vJournal.

These are **implementation diffs only** against the vJournal Django app. Since
November 9 they are cut from the `crowdersoup/native-sync` branch of
`git.crowdersoup.com/CrowderSoup/vJournal`, based on upstream `main` at `6dff643`.
That branch is the source of truth; this directory mirrors it. Nothing is merged
or deployed (a merge to vJournal `main` deploys, so it waits for review).

## Apply on the laptop

1. Back up your database and immutable file store. Use a clean branch of vJournal
   `main` at `6dff643` (or review the `crowdersoup/native-sync` PR instead).
2. From your Django checkout:
   ```sh
   git switch -c native-sync
   git am /absolute/path/to/vj/server-patches/*.patch
   uv sync --locked
   uv run python manage.py migrate
   uv run python manage.py register_native_client
   uv run pytest -q
   ```
   `git am --abort` stops an unsuccessful application. Do not blindly apply over
   newer changes. Rebase/review conflicts, especially models and service hooks.
3. Configure `NATIVE_SYNC_ENABLED=true` (defaults **false**) and the existing
   `PUBLIC_URL` to your actual HTTPS origin/prefix. `PUBLIC_URL` determines both
   `NATIVE_SYNC_RESOURCE_URL` (`/api/sync`) and
   `OAUTH_DEVICE_VERIFICATION_URI` (`/o/device/`). Keep the resource URL identical
   to the client base URL plus `/api/sync`; do not strip the deployment prefix.
4. `register_native_client` idempotently creates a dedicated public DOT device
   application with client ID `vj-cli` (the server command accepts `--client-id`, but the current CLI uses `vj-cli`,
   so keep that default). It refuses to mutate an existing grant/type mismatch. No client secret is needed.
   Existing authorization-code applications remain separate.
5. Run normal HTTP workers for request/response endpoints. **Run ASGI** for SSE,
   e.g. `uv run uvicorn config.asgi:application --host 127.0.0.1 --port 8000`.
   Do not expose a development server publicly. Existing local/S3 file-store
   settings are unchanged; SQLite/local storage was used for the CLI E2E.
6. In a disposable local vault:
   ```sh
   vj --vault ./native-test login --server http://127.0.0.1:8000 --name laptop
   vj --vault ./native-test sync
   ```
   Use the actual configured origin. Approve the user code while signed in to
   vJournal. Credentials stay in the OS keyring or the restrictive local fallback
   file; never paste them into a command, patch or issue.

## Migrations and invariants

- `0009_native_sync_journal`: transactional singleton `SyncClock`, per-recipient
  `ChangeLog`, persistent `SyncFileState`, `SyncDevice`; seeds clock row 1.
- `0010_native_uuid_identity`: UUID-only graveyard prevents reusing native-known
  file IDs and overwriting immutable `files/<uuid>/<revision:08d>` objects after
  hard deletion. Reconciliation lazily seeds existing file identities/state.
- `0011_native_device_folder_policy`: nullable folder choices (`null` all, `[]` none),
  converting the previously unused empty-list placeholders to all. ACK atomically saves
  complete base pins, cursor and preferences for an owned, non-revoked device.
- `0012_native_device_token_family`: nullable, indexed `SyncDevice.token_family`.
  Devices bind to the DOT refresh-token family they registered with.
- If upstream already used migration numbers 0009–0012, rename and adjust their
  dependency chain before applying; do not run two competing migrations.
- The clock row is acquired **before** file locks. State, recipient events and
  watermark commit together. A plain PostgreSQL `BIGSERIAL`/`MAX(seq)` cursor is
  unsafe: allocation order is not commit order. A PostgreSQL two-writer regression
  is included, but was skipped locally because no PostgreSQL server is installed.
- Hooks cover services, web, legacy vault API, MCP and ordinary ORM/bulk writes.
  Custom raw SQL writers are unsupported and must use `sync_atomic`/reconcile.
- Global reconciliation walks active users x files, including inherited/list-note
  grants, and reads storage while holding the lock. Correctness prototype, **not
  production-scale**: replace full fanout with targeted ACL-aware reconciliation
  without weakening transactional sequencing.
- Device revoke ends the device's token family: `DELETE /api/devices/<id>` calls
  DOT `revoke_family`, and the bearer check rejects any token whose family belongs
  to a revoked device (also covering admin/shell revocations). Devices registered
  before patch 0009 have no family and keep registry-only revocation; re-login them.
  Authorized ACK/base pins and per-device folder preferences are implemented.
  Retention expiry and real garbage collection remain follow-up work. Do not enable feed or blob
  GC until storage deletion, expiry and reachability/rollback safety are implemented. Persistent recipient state and UUID identities
  must survive any eventual log compaction.

## DOT / oauthlib findings (verified against supplied source and lockfile)

Original routes are `/o/device-authorization/`, `/o/device/`, `/o/token/`; scope
is `vjournal`. DOT 3.4.1 and oauthlib 4.0.1 provide device-grant primitives but
have two integration gaps: oauthlib includes `scope` in the device response,
which DOT's response type rejects, and DOT's validator lacks the device-code
validation method oauthlib calls. The patch provides a narrow compatibility
bridge, not an alternate token service:

- Removes the response-only scope extension; preserves actual stored scopes.
- Checks grant client binding, expiry and active user; atomically consumes an
  approved device code once and enforces the pending poll interval.
- Keeps inherited authorization-code PKCE (S256), one-hour access tokens,
  30-day refresh tokens, refresh rotation, reuse protection and hashed storage.
- Native API requires a valid scoped bearer and DOT audience validation; native
  issuance explicitly requests `/api/sync`. DOT accepts legacy empty resource lists
  as unrestricted, so this does not strictly reject all unbound scoped tokens.
  Personal `vj_` tokens for `/api/vault/*` are a different legacy mechanism.
- Refresh-family replay, wrong-client, expired/inactive grants, pending/approved
  flow, single-use code replay, live SSE token revocation and existing MCP
  authorization-code behavior have regression coverage.

## Test commands

```sh
uv run python manage.py makemigrations --check --dry-run
uv run pytest -q -rs
# Optional actual CLI/live HTTP/device-grant/SQLite/local-file-store integration:
VJ_CLI=/absolute/path/to/vj/target/debug/vj uv run pytest -q apps/files/tests/test_sync_cli.py
```

The optional E2E approves a real device code, rotates a refresh token, pulls an
existing note and `.list`, merges adjacent local/web edits, toggles a list item,
checks immutable revisions, verifies a content-identical PUT is a no-op and publishes
registered-device cursor/base pins/folder ACK.
It uses an ephemeral HTTP server, test users, isolated credentials and storage;
never production credentials.

See [API-CONTRACT](../../server/docs/API-CONTRACT.md),
[SERVER-CHANGES](../docs/SERVER-CHANGES.md) and [STATUS](../docs/STATUS.md).

Validation on November 9 (upstream `6dff643` + 0001–0009, PostgreSQL 18 with
pgvector, as CI uses): **549 passed, 0 skipped**, including the interleaved
commit-watermark lock test and the actual CLI E2E. `makemigrations --check
--dry-run` is clean. The earlier box run was 516 passed / 31 skipped on SQLite.

Patch0007 adds optional <=200-character display titles derived from the original note/
list formatter metadata (including historical revisions), for metadata-only client search.
It changes no source bytes or schema.

DOT `allows_audience` accepts empty resource lists as unrestricted/backward-compatible;
the native client explicitly requests `/api/sync` and nonempty audiences are checked.
Strict rejection of legacy unbound scoped tokens would be a separate server policy change.

## Exact exported series

`git format-patch origin/main` from `crowdersoup/native-sync`; a clean `git am` onto
`6dff643` reproduces that branch's tree exactly. Patches 0001–0008 are the earlier
snapshot series, which applied to `6dff643` without conflicts.

| Patch | Purpose |
|---|---|
|0001|Clock/journal/recipient state and hooks|
|0002|UUID identity and serialization regressions|
|0003|DOT/oauthlib device compatibility bridge|
|0004|Native API/CAS/ACL/SSE|
|0005|Actual Rust CLI/Django HTTP E2E|
|0006|Legacy revision-zero guard|
|0007|Selective-sync display titles|
|0008|Authorized monotonic ACK/base pins/folder persistence, migration 0011|
|0009|Device token-family binding and revocation, migration 0012|

For PostgreSQL tests configure `DATABASE_URL` privately for an **isolated test server**
(vJournal's `.forgejo/workflows/test.yml` shows the convention). Without it
config.test_settings uses SQLite and skips 31 PostgreSQL tests. Do not use a production database for the test run.
The E2E uses test_settings/temporary local storage regardless of your production backend.
