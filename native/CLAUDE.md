# vJournal contributor guide
Rust 1.85 minimum. Work core-first: model → index/vault/API → sync → CLI; UI is thin.
No network/disk calls in UI. The scaffold uses: Svelte 5 **runes only**, TypeScript,
SvelteKit static adapter, CodeMirror 6, Tauri v2; iOS out of scope.
Read docs/SPEC.md, docs/REVIEW-NOTES.md and ../server/docs/API-CONTRACT.md before changes.
The Django source is ../server, in this repository, and is the source of truth for
the list grammar, auth and model; its design is ../server/docs/NATIVE-SYNC.md. Say only
what the code does: when a doc and the server disagree, the doc is wrong.
Run `cargo fmt --all -- --check`, `cargo clippy --workspace --all-targets -- -D warnings`
and `cargo test --workspace --locked`. Preserve raw revisions, never silently overwrite
unmerged edits. Keep API assumptions explicit. No credentials in logs or commits.

App/daemon communication belongs in vj-ipc: private bounded local JSON-RPC, never
direct UI filesystem/HTTP access or OAuth tokens in the webview. The daemon owns the engine.

Frontend: `npm ci` at the repository root (one npm workspace), then
`npm --prefix ui run format:check`, `npm --prefix ui run check`, `npm --prefix ui test`,
`npm --prefix ui run build`. The editor's CodeMirror extensions are ../packages/editor,
shared with the web app: change them there, never copy them into ui. Fonts, colours,
editor styling, icons and the logo are ../packages/theme, also shared; the list view
is ../packages/list (ListView.svelte only hosts it); ui/src/app.css is
only the app's own layout and components.
SvelteKit3 config is in ui/vite.config.ts, #lib subpath imports, TypeScript6.
Never use export-let/$: legacy reactivity. Notes and lists save themselves (no Save
button): unsaved text stays in drafts until the daemon has it, written from its exact CAS
hash, so a save never overwrites someone else's edit; never reload over unsaved text. Mock browser state is memory-only, not real sync.
src-tauri is excluded/standalone, Rust>=1.90; see its README before native claims.
