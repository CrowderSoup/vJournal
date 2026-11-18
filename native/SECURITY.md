# Security / pilot boundaries

This is a private development preview; no license or public package release has been chosen.
All crates set `publish = false`. Test only against the included loopback mock or a disposable
vault on the real server. Do not retire existing backups yet.

- No credentials in source, logs or test fixtures. OAuth access/refresh values are stored in
  a native credential store, or an explicitly permitted private file. The server binds each
  device to its refresh-token family and revokes the family with the device. An app PKCE
  flow is not implemented.
- HTTPS for non-loopback servers, no URL credentials, no redirects, rustls only. JSON response
  and file read sizes are bounded. SQLite is bundled, not a network service.
- Incoming paths must be relative/portable; traversal and symlinks are rejected. Every existing
  path component is checked, but arbitrary hostile processes running as the same OS user can
  race filesystem checks. This is not an adversarial multi-user filesystem sandbox.
- `.vj` must not be synced/shared. It contains plaintext agreed bases, staged revisions, conflict
  records and possibly fallback credentials. Unix `.vj` is mode 0700; credential files 0600.
  Windows relies on the user's vault/profile ACL, which needs review before production use.
- Revoking a share/device is not remote erasure. Already downloaded content can remain in
  local preimages/backups. Retention/GC and explicit local erasure UX are not implemented.
- Server authorization is mandatory for every file/revision/share operation. Local read-only
  permissions are advisory; the client also preserves/reverts edits, but cannot replace ACLs.
- The mock has intentionally fake/instant OAuth and in-memory state. It only binds loopback;
  do not expose it through a reverse proxy or tunnel as an authenticated service.

For a suspected data-loss bug: stop the daemon, privately back up the entire vault including
`.vj`, and follow docs/RECOVERY.md. Do not paste note bodies, credentials or `.vj` archives
into public issues. Only app builds made with `VJ_SENTRY_DSN` set (CI release builds) send
error reports to GlitchTip: panics, errors the webview didn't handle, and the engine's error
text for a sync that failed three times in a row (once per distinct error, at most ten per
run). See src-tauri/src/telemetry.rs. Note text, the vault folder, the server URL, tokens and
the device's name are not sent; a sync error that names a note's path does include that path.
The `vj` CLI and daemon send nothing.
