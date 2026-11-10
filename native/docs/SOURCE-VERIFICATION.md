# Reconciliation with the supplied Django snapshot

Inspected November 8, 2026 (MST). Server source is kept local, not vendored or uploaded.
A local-only pristine git baseline exists at `/workspace/vjournal-src/vjournal`.
Eight implementation commits are exported as diffs in `server-patches/`; a clean
`git am` onto the pristine local baseline reproduces the tested tree.
Since November 9 the series is merged into vJournal `main` (PR #39), so PATCH items are
now upstream source there; the labels below record what was verified at the time.

## Verified against source

- `File.id` and `Folder.id` are UUIDs. Kinds: `note`, `list`, `attachment`.
- `File.revision` starts at zero; first stored content is revision one. Immutable `Revision`
  records carry number, author, ops, SHA-256 and size. Object keys are exactly
  `files/<uuid>/<revision:08d>` (zero-padded eight-digit number), never the visible path.
- Existing `deleted_at` soft deletion retains the file, shares and revisions. Moves,
  share changes, deletes and restores **do not** increment the content revision.
- ACLs are `owner`, `edit`, `read`. Direct/folder/ancestor/list-notes shares combine by
  strongest role, evaluated at request time. Shared paths are `Shared/<owner.username>/...`.
  The Rust variant `Write` now serializes as `edit`; `Owner` is a distinct writable role.
- Existing legacy vault endpoints are `/api/vault/plan`, `/push`, `/ack`, `/wait`, under
  `/api/vault/`. They use hashed personal `vj_` API tokens, NOT OAuth device credentials.
- DOT is mounted at `/o/`: `/o/token/`, `/o/device-authorization/`, `/o/device/`.
  Root RFC8414 metadata exists. Locked DOT 3.4.1 includes device grant support even though
  the settings comment says only authorization-code+PKCE is used. A dedicated public
  device-grant Application and verification URI configuration are still needed; no claim
  is made that production already has such an application. Default CLI client ID: `vj-cli`.
- OAuth scope is `vjournal`; PKCE S256 is required for authorization-code apps. Refresh
  tokens rotate with reuse protection; access tokens expire in one hour, refresh in 30 days.
  Stored access tokens are hashed; resource audience restrictions must be respected.
- Web and MCP mutations delegate to `services`, `editing`, `notes`, `sharing`, `item_notes`,
  `daily`, and `vault`; imports contain queryset/bulk metadata writes. Signals alone are
  insufficient. These paths now have the server patch's transaction/ORM hooks.

## Exact list format

`vj-model/src/list.rs` ports `apps/files/listfmt.py`. JSON differential fixtures were
computed by that Python module, including its original GROCERIES test fixture. The
server source/test modules themselves are not included in this client repo.

- Frontmatter is simple flat `key: value`, key regex `[A-Za-z_][A-Za-z0-9_-]*`, values
  trimmed raw strings. `type` must be unquoted `list`; title uses custom quote/unquote,
  trimmed/nonempty, <=200 Unicode characters. Duplicate keys are last-wins, preserving
  initial insertion order. YAML comments, nested values and YAML coercion are not supported.
- Opening/closing delimiters allow surrounding whitespace. CRLF is normalized for parsing
  only; `to_source()` returns the original bytes. `serialize()` explicitly canonicalizes.
- Unsectioned items and repeated headings are valid. Empty headings become no section;
  section names are <=100 characters. Canonical output drops empty sections.
- Existing `^id` is any nonempty lowercase ASCII alphanumeric string, not necessarily eight.
  Missing IDs get unique eight-character IDs. Draft mode may leave assignment to the server.
- Checkboxes accept uppercase X. A final linked note is split from text, aliases discarded;
  a lone `[[Plan]]` stays item text. Notes are merged independently of text/check/section.
- Existing parsed item text may exceed 500 characters. Editing helpers separately enforce
  text <=500, note paths <=400, no newlines and no ambiguous trailing item ID.

## Newly implemented, not originally present/deployed

All `/api/sync/*`, `/api/files/*`, `/api/devices*` endpoints, base64 JSON envelopes,
caller UUID create with revision/version zero, direct 409 current Document, persistent
recipient tombstones and serialized watermark are **PATCH** additions. The actual Rust
CLI has passed an E2E against patched Django/SQLite/local storage, including DOT device
approval, refresh, a two-sided note merge, list toggle and immutable revision checks.

The locked DOT/oauthlib device path required a narrow compatibility bridge (response
scope extension, missing validator method, atomic single-use approved code). Existing
PKCE/auth-code tests and refresh reuse-family invalidation still pass. See the patch
README. Device ACK/base pins and persisted folder picks are now PATCH0008; selective sync
is implemented in the client. Device token-family binding is PATCH0009. Real
feed/revision GC remains **PROPOSED**. No production server or real vault has been changed or exercised.

## Existing Android app

`android/README.md` describes a Trusted Web Activity wrapper around the hosted web UI,
with app links and share-sheet `/add`. It is not an offline native Rust sync client and
has no DocumentsProvider/WorkManager layer. A Tauri Android app would be a separate future
implementation/migration, not a continuation of an existing Tauri app. Android source,
release signing configuration and keys were not modified or used.

DOT audience detail: its original `allows_audience` accepts empty resource arrays as
unrestricted for compatibility; nonempty arrays use the configured validator. Native
issuance explicitly requests the sync audience. No stricter policy is silently invented.
