# vJournal contributor guide
Rust 1.85 minimum. Work core-first: model → index/vault/API → sync → CLI; UI is thin.
No network/disk calls in UI. Future frontend: Svelte 5 **runes only**, TypeScript,
SvelteKit static adapter, CodeMirror 6, Tauri v2; iOS out of scope.
Read docs/SPEC.md, docs/REVIEW-NOTES.md and docs/API-CONTRACT.md before changes.
The Django source is NOT in this repo. Do not claim its list grammar is verified.
Run `cargo fmt --all -- --check`, `cargo clippy --workspace --all-targets -- -D warnings`
and `cargo test --workspace --locked`. Preserve raw revisions, never silently overwrite
unmerged edits. Keep API assumptions explicit. No credentials in logs or commits.
