# Excluded Tauri v2 desktop shell

This standalone Cargo workspace is deliberately **excluded from the root workspace**:
Tauri 2.12 needs **Rust>=1.90**, while the core stays on 1.85. It has its own Cargo.lock.

**Linux (verified November 9 on Arch, aarch64, Rust 1.99, WebKitGTK 4.1):** `cargo
clippy -D warnings` is clean, `npm --prefix ui run tauri:build` produces
`target/release/vj-desktop`, and the release app connected over IPC to a daemon synced
with Django on PostgreSQL: it listed the vault, opened a note from the switcher,
and an edit saved with Ctrl-S reached the server. `icons/icon.png` (window and tray icon) is the web app's logo, `ui/static/logo.svg`, rendered at 512px.

**Tray (verified November 9 on Arch/Hyprland with a StatusNotifierItem bar):** signed
in from the window (or pointed at a folder `vj login` set up), the app runs the sync
engine itself and keeps it in the tray: the menu shows the sync state ("Up to date,
synced 3 min ago", "Syncing…", "Sync paused…"), with Open, Sync now, Start at login and
Quit. Closing the window hides it; launching the app again shows the running one
(single instance); `--hidden`, which Start at login passes, starts in the tray. Quit
asks the window first while notes are unsaved. The tray follows a `vj sync --daemon`
instead when one already owns the folder. Linux needs `libayatana-appindicator` and a
bar that hosts tray icons; GNOME needs the AppIndicator extension.

**macOS (Apple silicon):** `.forgejo/workflows/macos.yml` builds `vJournal.app` on the
MacBook runner, on `main` and by hand. Running the app on macOS has not been verified
yet; see [macOS app](#macos-app).

**Not yet verified:** running on macOS, Windows builds, installers and Linux bundling
(disabled), Developer ID signing and notarisation, IME and mixed-newline editing, and
close-with-unsaved-buffer behavior. CI checks this crate's formatting and builds the
macOS app.

## Laptop
1. Install Rust>=1.90 and platform tooling per https://v2.tauri.app/start/prerequisites/
   - macOS: Xcode command line tools (WKWebView is system-provided).
   - Windows: MSVC build tools and WebView2.
   - Debian/Ubuntu: normally `libwebkit2gtk-4.1-dev build-essential curl wget file
     libxdo-dev libssl-dev librsvg2-dev libayatana-appindicator3-dev`; consult current
     distro instructions. Core API transport uses rustls, not OpenSSL.
2. From repo root, build/install `vj`; start the mock server and
   `vj --vault /absolute/disposable-vault sync --daemon` in separate terminals.
3. `npm ci` at the repository root, then `npm --prefix ui run tauri:dev`. Enter that absolute vault.
4. `npm --prefix ui run tauri:build` for a release binary in `src-tauri/target/release/`.
   On macOS it also bundles `src-tauri/target/release/bundle/macos/vJournal.app`
   (`tauri.macos.conf.json`); elsewhere bundling/installers are disabled. Updaters are
   not set up.

## macOS app

`tauri.macos.conf.json` turns bundling on for macOS only: an `.app`, which CI puts
in a disk image with a shortcut to Applications,
`icons/icon.icns` (the logo on a paper tile, the shape macOS expects; `icons/macos.png`
is the same at 1024px), macOS 11 or later. The app has an
ad-hoc signature (`signingIdentity: "-"`), because Apple silicon won't run unsigned
code, but no Developer ID and no notarisation, so Gatekeeper blocks it the first time.

To get a CI build: each `macos` run on main publishes
`vJournal-0.1.<run>-arm64.dmg` to the `vjournal-macos` generic package (Packages on
the CrowderSoup profile in Forgejo, or the Download line in the run's log). Open the
.dmg, drag vJournal onto Applications, eject it, and open vJournal from Applications.
macOS says it can't check the app for malware; click Done, then in System Settings →
Privacy & Security, click Open Anyway next to vJournal. Or, from a terminal:

```sh
xattr -dr com.apple.quarantine /Applications/vJournal.app
```

Each build is a new ad-hoc signature, so macOS may ask again after an update. The
version in About is `0.1.<run number>`.

`rpc` forwards typed `vj-ipc::Call`; subscribe/unsubscribe own bounded cancellable
Channel tasks. The shell never spawns a daemon process; signed in here, it hosts the
engine itself (`embedded.rs`, through `vj-daemon`) and the window still talks to it
over vj-ipc. No HTTP/fs/shell plugins,
OAuth storage, arbitrary HTML rendering or external resources are enabled. Runtime
capability stays in Rust. Main-window-only core capability and restrictive CSP are
configured; inline CSS is necessary for CodeMirror. Review native navigation/CSP and
close-with-unsaved-buffer behavior on each platform before shipping.

The server's existing `android/` remains an untouched TWA/Chrome wrapper. It does not
supply offline Rust sync, WorkManager or DocumentsProvider. Tauri Android is future
separate integration; no Android build or source changes are claimed.

## Android signing key

`.forgejo/workflows/android.yml` builds and signs the APK on `main`. The key is
`~/.config/vjournal/android/release.jks` (password next to it), on Aaron's laptop.
Back it up: an APK signed with a different key won't install over this one, so losing
it means uninstalling the app on every phone. CI gets it from two Forgejo secrets:

```sh
base64 -w0 ~/.config/vjournal/android/release.jks   # ANDROID_KEYSTORE_B64
cat ~/.config/vjournal/android/password             # ANDROID_KEYSTORE_PASSWORD
```

The same key signed the earlier web-wrapper app, so the site still lists its
fingerprint at `/.well-known/assetlinks.json` (`ANDROID_CERT_SHA256` in
`server/config/deploy.yml`).
