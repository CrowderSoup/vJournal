//! Contained filesystem access, durable atomic writes, polling safety net and native hints.
use anyhow::{bail, Context, Result};
use fs2::FileExt;
use notify::{RecursiveMode, Watcher};
use std::{
    collections::{BTreeSet, HashMap},
    fs::{self, File, OpenOptions},
    io::{Read, Write},
    path::{Path, PathBuf},
    sync::{Arc, Mutex},
    time::{Duration, Instant, SystemTime},
};
use unicode_normalization::UnicodeNormalization;
use vj_model::{hash, path};
pub struct Vault {
    root: PathBuf,
    echoes: HashMap<String, String>,
}
/// What a file's metadata says about its bytes without reading them: if
/// none of it changed, neither did they (see [`Stamp::settled`]).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Stamp {
    len: u64,
    modified: Option<SystemTime>,
    /// Unix change time, which no tool can set back. Elsewhere, 0.
    changed: (i64, i64),
}
impl Stamp {
    /// Old enough that a write within the clock's granularity can't hide
    /// behind it: a file written in the last two seconds is read again.
    pub fn settled(&self) -> bool {
        self.modified
            .and_then(|m| SystemTime::now().duration_since(m).ok())
            .is_some_and(|age| age > Duration::from_secs(2))
    }
}
pub struct EngineLock {
    _file: File,
}
impl Vault {
    pub fn open(root: impl AsRef<Path>) -> Result<Self> {
        fs::create_dir_all(root.as_ref())?;
        let root = fs::canonicalize(root)?;
        let state = root.join(".vj");
        if state
            .symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!(".vj must not be a symlink");
        }
        fs::create_dir_all(&state)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(&state, fs::Permissions::from_mode(0o700))?;
        }
        Ok(Self {
            root,
            echoes: HashMap::new(),
        })
    }
    pub fn root(&self) -> &Path {
        &self.root
    }
    pub fn state_dir(&self) -> PathBuf {
        self.root.join(".vj")
    }
    /// Reject symlinks at every existing component, including the final file.
    pub fn resolve(&self, relative: &str) -> Result<PathBuf> {
        let normalized = path::normalize(relative)?;
        let mut p = self.root.clone();
        for part in normalized.split('/') {
            let direct = p.join(part);
            if direct.symlink_metadata().is_ok() {
                p = direct;
            } else {
                // Linux can retain NFD names while the logical index is NFC. macOS usually
                // resolves them directly. Never turn that normalization difference into deletion.
                let mut equivalent = Vec::new();
                if p.is_dir() {
                    for entry in fs::read_dir(&p)? {
                        let entry = entry?;
                        if entry
                            .file_name()
                            .to_str()
                            .is_some_and(|n| n.nfc().collect::<String>() == part)
                        {
                            equivalent.push(entry.path());
                        }
                    }
                }
                if equivalent.len() > 1 {
                    bail!("ambiguous Unicode-normalized path");
                }
                p = equivalent.pop().unwrap_or(direct);
            }
            if p.symlink_metadata()
                .is_ok_and(|m| m.file_type().is_symlink())
            {
                bail!("symlink in vault path");
            }
        }
        Ok(p)
    }
    pub fn read(&self, path: &str) -> Result<Option<Vec<u8>>> {
        let p = self.resolve(path)?;
        let file = match File::open(p) {
            Ok(file) => file,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(e.into()),
        };
        let mut bytes = Vec::new();
        file.take(vj_model::MAX_ATTACHMENT_BYTES as u64 + 1)
            .read_to_end(&mut bytes)?;
        if bytes.len() > vj_model::MAX_ATTACHMENT_BYTES {
            bail!("vault file exceeds 25 MiB limit; not read or uploaded");
        }
        Ok(Some(bytes))
    }
    pub fn write(&mut self, path: &str, bytes: &[u8]) -> Result<()> {
        let p = self.resolve(path)?;
        let parent = p.parent().context("missing parent")?;
        fs::create_dir_all(parent)?;
        if let Some(previous) = self.read(path)? {
            if previous != bytes {
                self.preserve(path, &previous)?;
            }
        }
        let mut tmp = tempfile::Builder::new()
            .prefix(".vj-tmp-")
            .tempfile_in(parent)?;
        tmp.write_all(bytes)?;
        tmp.as_file().sync_all()?;
        // Windows cannot replace a read-only destination. Clear only for this write.
        if p.exists() {
            self.set_readonly(path, false)?;
        }
        tmp.persist(&p).map_err(|e| e.error)?;
        #[cfg(unix)]
        File::open(parent)?.sync_all()?;
        self.echoes.insert(path::normalize(path)?, hash(bytes));
        Ok(())
    }
    pub fn remove(&mut self, path: &str) -> Result<()> {
        let p = self.resolve(path)?;
        if p.exists() {
            if let Some(bytes) = self.read(path)? {
                self.preserve(path, &bytes)?;
            }
            self.set_readonly(path, false)?;
            fs::remove_file(p)?;
        }
        self.echoes.remove(path);
        Ok(())
    }
    /// Give a file another name in the folder it's in, "a.md" to "A.md"
    /// included. The caller has checked that nothing else has the name.
    pub fn rename(&mut self, path: &str, new: &str) -> Result<()> {
        let from = self.resolve(path)?;
        let parent = from.parent().context("missing parent")?.to_path_buf();
        let new = path::normalize(new)?;
        let name = new.rsplit('/').next().context("missing name")?;
        fs::rename(&from, parent.join(name))?;
        #[cfg(unix)]
        File::open(&parent)?.sync_all()?;
        if let Some(echo) = self.echoes.remove(path) {
            self.echoes.insert(new, echo);
        }
        Ok(())
    }
    /// Local preimages are durable safety backups, not a substitute for server revisions.
    fn preserve(&self, relative: &str, bytes: &[u8]) -> Result<()> {
        let digest = self.stage(bytes)?;
        let recovery = self.state_dir().join("recovery");
        let journal_path = recovery.join("journal.tsv");
        if journal_path
            .symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!("recovery journal is a symlink");
        }
        let mut journal = OpenOptions::new()
            .create(true)
            .append(true)
            .open(journal_path)?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            journal.set_permissions(fs::Permissions::from_mode(0o600))?;
        }
        writeln!(journal, "{digest}\t{relative}")?;
        journal.sync_all()?;
        #[cfg(unix)]
        File::open(recovery)?.sync_all()?;
        Ok(())
    }
    /// Content-addressed bytes for an apply intent and local preimage recovery.
    pub fn stage(&self, bytes: &[u8]) -> Result<String> {
        let recovery = self.state_dir().join("recovery");
        if recovery
            .symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!("recovery directory is a symlink");
        }
        fs::create_dir_all(&recovery)?;
        let digest = hash(bytes);
        let target = recovery.join(&digest);
        if target
            .symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!("recovery blob is a symlink");
        }
        if target.exists() && hash(&fs::read(&target)?) != digest {
            bail!("existing recovery blob integrity failure; working file preserved");
        }
        if !target.exists() {
            let mut tmp = tempfile::NamedTempFile::new_in(&recovery)?;
            tmp.write_all(bytes)?;
            tmp.as_file().sync_all()?;
            match tmp.persist_noclobber(&target) {
                Ok(_) => {}
                Err(e) if e.error.kind() == std::io::ErrorKind::AlreadyExists => {}
                Err(e) => return Err(e.error.into()),
            }
            #[cfg(unix)]
            File::open(&recovery)?.sync_all()?;
        }
        Ok(digest)
    }
    pub fn staged(&self, digest: &str) -> Result<Vec<u8>> {
        if digest.len() != 64 || !digest.bytes().all(|c| c.is_ascii_hexdigit()) {
            bail!("invalid recovery blob hash");
        }
        let p = self.state_dir().join("recovery").join(digest);
        if p.symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!("recovery blob is a symlink");
        }
        let bytes = fs::read(p)?;
        if hash(&bytes) != digest {
            bail!("recovery blob integrity failure");
        }
        Ok(bytes)
    }
    fn state_path(&self, name: &str) -> Result<PathBuf> {
        if name.is_empty()
            || name.contains("..")
            || !name
                .chars()
                .all(|c| c.is_ascii_alphanumeric() || c == '-' || c == '.')
        {
            bail!("invalid internal state name");
        }
        let p = self.state_dir().join(name);
        if p.symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!("internal state symlink");
        }
        Ok(p)
    }
    pub fn read_state(&self, name: &str) -> Result<Option<Vec<u8>>> {
        match fs::read(self.state_path(name)?) {
            Ok(b) => Ok(Some(b)),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(e) => Err(e.into()),
        }
    }
    pub fn write_state(&self, name: &str, bytes: &[u8]) -> Result<()> {
        let p = self.state_path(name)?;
        let mut tmp = tempfile::NamedTempFile::new_in(self.state_dir())?;
        tmp.write_all(bytes)?;
        tmp.as_file().sync_all()?;
        tmp.persist(p).map_err(|e| e.error)?;
        #[cfg(unix)]
        File::open(self.state_dir())?.sync_all()?;
        Ok(())
    }
    pub fn remove_state(&self, name: &str) -> Result<()> {
        let p = self.state_path(name)?;
        if p.exists() {
            fs::remove_file(p)?;
        }
        #[cfg(unix)]
        File::open(self.state_dir())?.sync_all()?;
        Ok(())
    }
    pub fn same_file(&self, a: &str, b: &str) -> Result<bool> {
        let (a, b) = (self.resolve(a)?, self.resolve(b)?);
        if !a.exists() || !b.exists() {
            return Ok(false);
        }
        Ok(same_file::is_same_file(a, b)?)
    }
    pub fn set_readonly(&self, path: &str, readonly: bool) -> Result<()> {
        let p = self.resolve(path)?;
        let mut permissions = fs::metadata(&p)?.permissions();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            let mode = permissions.mode();
            permissions.set_mode(if readonly {
                mode & !0o222
            } else {
                mode | 0o200
            });
        }
        #[cfg(not(unix))]
        permissions.set_readonly(readonly);
        fs::set_permissions(p, permissions)?;
        Ok(())
    }
    /// The file's [`Stamp`], or None when it isn't there.
    pub fn stamp(&self, path: &str) -> Result<Option<Stamp>> {
        let metadata = match fs::symlink_metadata(self.resolve(path)?) {
            Ok(m) => m,
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(e.into()),
        };
        #[cfg(unix)]
        let changed = {
            use std::os::unix::fs::MetadataExt;
            (metadata.ctime(), metadata.ctime_nsec())
        };
        #[cfg(not(unix))]
        let changed = (0, 0);
        Ok(Some(Stamp {
            len: metadata.len(),
            modified: metadata.modified().ok(),
            changed,
        }))
    }
    /// Whether these bytes are this vault's own last write there, forgetting
    /// it if so: the next change at that path is someone else's.
    pub fn take_echo(&mut self, path: &str, bytes: &[u8]) -> bool {
        let echo = self.is_echo(path, bytes);
        if echo {
            if let Ok(p) = path::normalize(path) {
                self.echoes.remove(&p);
            }
        }
        echo
    }
    pub fn is_echo(&self, path: &str, bytes: &[u8]) -> bool {
        path::normalize(path)
            .ok()
            .and_then(|p| self.echoes.get(&p))
            .is_some_and(|h| *h == hash(bytes))
    }
    pub fn scan(&self) -> Result<Vec<String>> {
        let mut paths = Vec::new();
        for entry in walkdir::WalkDir::new(&self.root)
            .follow_links(false)
            .into_iter()
            .filter_entry(|e| {
                e.depth() == 0 || !ignored(e.path().strip_prefix(&self.root).unwrap_or(e.path()))
            })
        {
            let e = entry?;
            if e.file_type().is_symlink() {
                continue;
            }
            if e.file_type().is_file() {
                let relative = e
                    .path()
                    .strip_prefix(&self.root)?
                    .to_str()
                    .context("non UTF-8 vault path")?
                    .replace(std::path::MAIN_SEPARATOR, "/");
                match path::normalize(&relative) {
                    Ok(p) => paths.push(p),
                    // A name vJournal can't have ("Who dis?.md"): it stays
                    // here, unsynced, rather than stopping the sync.
                    Err(_) if path::safe(&relative).is_ok() => continue,
                    Err(e) => return Err(e.into()),
                }
            }
        }
        paths.sort();
        Ok(paths)
    }
    pub fn lock(&self) -> Result<EngineLock> {
        let p = self.state_dir().join("engine.lock");
        if p.symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!("lock is symlink");
        }
        let file = OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(p)?;
        file.try_lock_exclusive()
            .context("another vj engine is running for this vault")?;
        Ok(EngineLock { _file: file })
    }
}
pub fn ignored(path: &Path) -> bool {
    path.components().any(|c| {
        let name = c.as_os_str().to_string_lossy();
        name.starts_with('.')
            || name.ends_with('~')
            || name.ends_with(".swp")
            || name.ends_with(".tmp")
    })
}
/// Paths the watcher saw change since they were last taken. Too many, or
/// one vJournal can't name, and it only knows "something".
#[derive(Default)]
struct Seen {
    paths: BTreeSet<String>,
    unknown: bool,
}
const SEEN_MAX: usize = 1024;
pub struct Watch {
    _watcher: notify::RecommendedWatcher,
    receiver: tokio::sync::mpsc::Receiver<()>,
    seen: Arc<Mutex<Seen>>,
    last: Option<Instant>,
}
impl Watch {
    pub fn start(root: &Path) -> Result<Self> {
        let (sender, receiver) = tokio::sync::mpsc::channel(1);
        let seen = Arc::new(Mutex::new(Seen::default()));
        let shared = seen.clone();
        let watch_root = root.to_path_buf();
        let mut watcher =
            notify::recommended_watcher(move |event: notify::Result<notify::Event>| {
                let Ok(event) = event else {
                    if let Ok(mut seen) = shared.lock() {
                        seen.unknown = true;
                    }
                    let _ = sender.try_send(());
                    return;
                };
                if matches!(event.kind, notify::EventKind::Access(_)) {
                    return;
                }
                let mut any = false;
                for p in &event.paths {
                    let Ok(relative) = p.strip_prefix(&watch_root) else {
                        continue;
                    };
                    if relative.as_os_str().is_empty() || ignored(relative) {
                        continue;
                    }
                    any = true;
                    let name = relative
                        .to_str()
                        .map(|r| r.replace(std::path::MAIN_SEPARATOR, "/"))
                        .and_then(|r| path::normalize(&r).ok());
                    if let Ok(mut seen) = shared.lock() {
                        match name {
                            Some(name) if seen.paths.len() < SEEN_MAX => {
                                seen.paths.insert(name);
                            }
                            _ => seen.unknown = true,
                        }
                    }
                }
                if any {
                    let _ = sender.try_send(());
                }
            })?;
        watcher.watch(root, RecursiveMode::Recursive)?;
        Ok(Self {
            _watcher: watcher,
            receiver,
            seen,
            last: None,
        })
    }
    /// Coalesces bursts into one answer after 500ms quiet; bounded channel
    /// avoids storms. The paths that changed, or None when it can't say
    /// which (then assume anything did).
    pub async fn changed(&mut self) -> Option<BTreeSet<String>> {
        if self.receiver.recv().await.is_none() {
            // The watcher is gone: it has nothing more to say.
            return std::future::pending().await;
        }
        self.last = Some(Instant::now());
        while let Ok(Some(())) =
            tokio::time::timeout(Duration::from_millis(500), self.receiver.recv()).await
        {
            self.last = Some(Instant::now());
        }
        let mut seen = self.seen.lock().ok()?;
        let taken = std::mem::take(&mut *seen);
        (!taken.unknown).then_some(taken.paths)
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn atomic_and_echo() {
        let d = tempfile::tempdir().unwrap();
        let mut v = Vault::open(d.path()).unwrap();
        v.write("a/n.md", b"first").unwrap();
        v.write("a/n.md", b"second").unwrap();
        assert_eq!(v.read("a/n.md").unwrap().unwrap(), b"second");
        assert!(v.is_echo("a/n.md", b"second"));
        assert_eq!(
            fs::read(v.state_dir().join("recovery").join(hash(b"first"))).unwrap(),
            b"first"
        );
        assert!(!v.is_echo("a/n.md", b"third"));
        assert_eq!(v.scan().unwrap(), ["a/n.md"]);
    }
    #[test]
    fn lock_excludes_second() {
        let d = tempfile::tempdir().unwrap();
        let v = Vault::open(d.path()).unwrap();
        let lock = v.lock().unwrap();
        assert!(v.lock().is_err());
        drop(lock);
        assert!(v.lock().is_ok());
    }
    #[cfg(unix)]
    #[test]
    fn refuses_symlink() {
        let d = tempfile::tempdir().unwrap();
        let v = Vault::open(d.path()).unwrap();
        std::os::unix::fs::symlink("/tmp", d.path().join("outside")).unwrap();
        assert!(v.read("outside/file").is_err());
    }
    #[test]
    fn rejects_traversal() {
        let d = tempfile::tempdir().unwrap();
        let mut v = Vault::open(d.path()).unwrap();
        assert!(v.write("../escape", b"no").is_err());
    }
    #[test]
    fn ignore_editor_debris() {
        assert!(ignored(Path::new("a/.git/b")));
        assert!(ignored(Path::new("a/x.swp")));
        assert!(!ignored(Path::new("a/Note.md")));
    }
    #[test]
    fn corrupted_preimage_blob_cannot_authorize_overwrite() {
        let d = tempfile::tempdir().unwrap();
        let mut v = Vault::open(d.path()).unwrap();
        v.write("N.md", b"original").unwrap();
        let digest = v.stage(b"original").unwrap();
        fs::write(v.state_dir().join("recovery").join(digest), b"corrupt").unwrap();
        assert!(v.write("N.md", b"replacement").is_err());
        assert_eq!(v.read("N.md").unwrap().unwrap(), b"original");
    }
}
