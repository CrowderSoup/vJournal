# Excluded Tauri v2 desktop shell — not built on this box

This standalone Cargo workspace is deliberately **excluded from the root workspace**.
The CLI/daemon still builds/tests with system Rust1.85.1. Current pinned Tauri2.12.5 /
tauri-build2.7.4 require **Rust>=1.90**; dependency resolution succeeded, but actual
`cargo check` stopped at those MSRV checks. The independent Cargo.lock is committed.
Serde1.0.228 is shared with the core; all155 core Rust tests still pass on1.85.1.

Linux apt access failed through the box proxy (HTTP500); GTK/WebKit dev prerequisites
are not installed. No signatures/proxy protections were weakened. Native Rust types,
bundling, platform CSP behavior and runtime have **not** been validated here; only
manifest resolution and rustfmt were checked. UI builds independently.

## Laptop
1. Install Rust>=1.90 and platform tooling per https://v2.tauri.app/start/prerequisites/
   - macOS: Xcode command line tools (WKWebView is system-provided).
   - Windows: MSVC build tools and WebView2.
   - Debian/Ubuntu: normally `libwebkit2gtk-4.1-dev build-essential curl wget file
     libxdo-dev libssl-dev librsvg2-dev libayatana-appindicator3-dev`; consult current
     distro instructions. Core API transport uses rustls, not OpenSSL.
2. From repo root, build/install `vj`; start the mock server and
   `vj --vault /absolute/disposable-vault sync --daemon` in separate terminals.
3. `npm --prefix ui ci`, then `npm --prefix ui run tauri:dev`. Enter that absolute vault.
4. `cargo check --manifest-path src-tauri/Cargo.toml --locked` and review errors before
   treating this as a compiling native product. Then `npm --prefix ui run tauri:build`.
   Bundling/installers are disabled in the config; signing/updaters are not set up.

`rpc` forwards typed `vj-ipc::Call`; subscribe/unsubscribe own bounded cancellable
Channel tasks. The daemon is never spawned by the shell. No HTTP/fs/shell plugins,
OAuth storage, arbitrary HTML rendering or external resources are enabled. Runtime
capability stays in Rust. Main-window-only core capability and restrictive CSP are
configured; inline CSS is necessary for CodeMirror. Review native navigation/CSP and
close-with-unsaved-buffer behavior on each platform before shipping.

The server's existing `android/` remains an untouched TWA/Chrome wrapper. It does not
supply offline Rust sync, WorkManager or DocumentsProvider. Tauri Android is future
separate integration; no Android build or source changes are claimed.
