# vJournal contributor guide
Rust 1.85 minimum. Work core-first: model → index/vault/API → sync → CLI; UI is thin.
No network/disk calls in UI. The scaffold uses: Svelte 5 **runes only**, TypeScript,
SvelteKit static adapter, CodeMirror 6, Tauri v2; iOS out of scope.
Read docs/SPEC.md, docs/REVIEW-NOTES.md and docs/API-CONTRACT.md before changes.
The Django source is local-only, NOT vendored. Its list grammar/auth/model are verified
against the supplied snapshot. The server work is merged into vJournal main;
server-patches/ is the historical series, not the source of truth.
Read docs/SOURCE-VERIFICATION.md and keep SOURCE/PATCH/PROPOSED labels honest.
Run `cargo fmt --all -- --check`, `cargo clippy --workspace --all-targets -- -D warnings`
and `cargo test --workspace --locked`. Preserve raw revisions, never silently overwrite
unmerged edits. Keep API assumptions explicit. No credentials in logs or commits.

App/daemon communication belongs in vj-ipc: private bounded local JSON-RPC, never
direct UI filesystem/HTTP access or OAuth tokens in the webview. The daemon owns the engine.

Frontend: `npm --prefix ui ci`, `npm --prefix ui run format:check`,
`npm --prefix ui run check`, `npm --prefix ui test`, `npm --prefix ui run build`.
SvelteKit3 config is in ui/vite.config.ts, #lib subpath imports, TypeScript6.
Never use export-let/$: legacy reactivity. Keep dirty buffers and exact CAS hashes;
no implicit autosave/reload over edits. Mock browser state is memory-only, not real sync.
src-tauri is excluded/standalone, Rust>=1.90; see its README before native claims.
