# vJournal for Arch Linux (pacman)

CI (`.forgejo/workflows/linux.yml`) builds the desktop app on every change to
main that touches it and publishes it to this Forgejo's Arch repository as
`vjournal` 0.1.<run number>. A computer set up once, as below, then gets new
builds with the rest of the system: `sudo pacman -Syu`.

It's built for x86_64 (on the NUC) and aarch64 (on the MacBook runner's
Docker, so that one waits while the laptop sleeps); pacman picks the one for
the computer.

## Set up once

Trust the repository's signing key:

```sh
curl -fsSL https://git.crowdersoup.com/api/packages/CrowderSoup/arch/repository.key -o /tmp/vjournal.key
sudo pacman-key --add /tmp/vjournal.key
sudo pacman-key --lsign-key "$(gpg --show-keys --with-colons /tmp/vjournal.key | awk -F: '/^fpr/ {print $10; exit}')"
```

Add the repository at the end of `/etc/pacman.conf`:

```ini
[CrowderSoup.vjournal.git.crowdersoup.com]
SigLevel = Required
Server = https://git.crowdersoup.com/api/packages/CrowderSoup/arch/vjournal/$arch
```

(Forgejo names the database `<owner>.<group>.<domain>`; the group is
`vjournal`, where linux.yml publishes.)

Install it:

```sh
sudo pacman -Sy vjournal
```

The app is `/usr/bin/vj-desktop`, with a vJournal entry in the launcher. Its
"Start at login" setting writes `~/.config/autostart/vJournal.desktop`
pointing at that path.

## Moving from a build in the repository

If the app ran from `native/src-tauri/target/release/vj-desktop`, quit it, and
then remove `~/.local/share/applications/vJournal.desktop`, because the package
installs its own launcher entry. Point `~/.config/autostart/vJournal.desktop`
at `/usr/bin/vj-desktop --hidden`, or turn "Start at login" off and on again in
the app. Your notes, sign-in and settings live in your home directory, not
beside the binary, so they carry over.

## Making a package by hand

```sh
cd native/packaging/arch
VJ_VERSION=0.1.0 VJ_BINARY=../../src-tauri/target/release/vj-desktop \
  VJ_ICON=../../src-tauri/icons/icon.png makepkg --nodeps -f
```
