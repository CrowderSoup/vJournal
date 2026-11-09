//! Contained filesystem access, durable atomic writes, polling safety net and native hints.
use anyhow::{bail, Context, Result};
use fs2::FileExt;
use notify::{RecursiveMode, Watcher};
use std::{
    collections::HashMap,
    fs::{self, File, OpenOptions},
    io::Write,
    path::{Path, PathBuf},
    time::{Duration, Instant},
};
use vj_model::{hash, path};
pub struct Vault {
    root: PathBuf,
    echoes: HashMap<String, String>,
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
            p.push(part);
            if let Ok(m) = p.symlink_metadata() {
                if m.file_type().is_symlink() {
                    bail!("symlink in vault path");
                }
            }
        }
        Ok(p)
    }
    pub fn read(&self, path: &str) -> Result<Option<Vec<u8>>> {
        let p = self.resolve(path)?;
        match fs::read(p) {
            Ok(b) => Ok(Some(b)),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(None),
            Err(e) => Err(e.into()),
        }
    }
    pub fn write(&mut self, path: &str, bytes: &[u8]) -> Result<()> {
        let p = self.resolve(path)?;
        let parent = p.parent().context("missing parent")?;
        fs::create_dir_all(parent)?;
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
        self.echoes.insert(path.into(), hash(bytes));
        Ok(())
    }
    pub fn remove(&mut self, path: &str) -> Result<()> {
        let p = self.resolve(path)?;
        if p.exists() {
            self.set_readonly(path, false)?;
            fs::remove_file(p)?;
        }
        self.echoes.remove(path);
        Ok(())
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
    pub fn is_echo(&self, path: &str, bytes: &[u8]) -> bool {
        self.echoes.get(path).is_some_and(|h| *h == hash(bytes))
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
                path::normalize(&relative)?;
                paths.push(relative);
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
pub struct Watch {
    _watcher: notify::RecommendedWatcher,
    receiver: tokio::sync::mpsc::Receiver<()>,
    last: Option<Instant>,
}
impl Watch {
    pub fn start(root: &Path) -> Result<Self> {
        let (sender, receiver) = tokio::sync::mpsc::channel(1);
        let mut watcher =
            notify::recommended_watcher(move |event: notify::Result<notify::Event>| {
                if event.is_ok_and(|e| !matches!(e.kind, notify::EventKind::Access(_))) {
                    let _ = sender.try_send(());
                }
            })?;
        watcher.watch(root, RecursiveMode::Recursive)?;
        Ok(Self {
            _watcher: watcher,
            receiver,
            last: None,
        })
    }
    /// Coalesces bursts into one scan after 500ms quiet; bounded channel avoids storms.
    pub async fn changed(&mut self) -> bool {
        if self.receiver.recv().await.is_none() {
            return false;
        }
        self.last = Some(Instant::now());
        loop {
            match tokio::time::timeout(Duration::from_millis(500), self.receiver.recv()).await {
                Ok(Some(())) => self.last = Some(Instant::now()),
                _ => return true,
            }
        }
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
}
