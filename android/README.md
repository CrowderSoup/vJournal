# vJournal for Android

The web app, packaged as a [Trusted Web Activity][twa]: it opens the site full
screen in the phone's Chrome, so it has the same UI, the same sign-in, and
every deploy updates it. What the APK adds over "Install app" in Chrome:

- an app you can hand someone as a file;
- vJournal in the share sheet (text and links open `/add`, where they go into
  today's note, a list, or a new note);
- vJournal links from other apps open in it.

[twa]: https://developer.chrome.com/docs/android/trusted-web-activity

## Getting the APK

`.forgejo/workflows/android.yml` builds it on every change to `android/`
(or run it by hand from the Actions tab). On main it's signed; download
`vjournal-apk` from the run, unzip it, and open the `.apk` on the phone
(allow installs from Files or the browser when Android asks). Builds number
themselves, so a newer APK installs over an older one.

The phone needs Chrome. Without it the app opens in a Custom Tab, with a URL
bar.

## The signing key

The app and the site vouch for each other: the APK lists the site
(`asset_statements` in `res/values/strings.xml`), and the site lists the
APK's key at `/.well-known/assetlinks.json` (`ANDROID_CERT_SHA256` in
`config/deploy.yml`). If they don't match, everything still works but Chrome
shows a URL bar.

The key is `~/.config/vjournal/android/release.jks` (password next to it),
on Aaron's laptop. Back it up: an APK signed with a different key won't
install over this one, so losing it means uninstalling the app on every
phone. CI gets it from two Forgejo secrets:

```sh
base64 -w0 ~/.config/vjournal/android/release.jks   # ANDROID_KEYSTORE_B64
cat ~/.config/vjournal/android/password             # ANDROID_KEYSTORE_PASSWORD
```

## Building locally

Gradle 8.11 with JDK 17, and the Android SDK (platform 35). Open `android/`
in Android Studio, or `gradle -p android assembleRelease` with
`VJOURNAL_KEYSTORE` and `VJOURNAL_KEYSTORE_PASSWORD` set to sign. Google
ships the build tools for x86 only, so on an arm64 Linux laptop let CI build
it.
