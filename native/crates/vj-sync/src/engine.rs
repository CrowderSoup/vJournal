use anyhow::{bail, Context, Result};
use std::{
    collections::{BTreeMap, BTreeSet},
    path::Path,
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;
use vj_api::{ApiError, Client};
use vj_index::{FileState, Index, State};
use vj_model::{hash, list::List, note, path, Document, FileMeta, Kind, Role, WriteRequest};
use vj_vault::{EngineLock, Vault};

pub struct Engine {
    pub index: Index,
    pub vault: Vault,
    pub api: Client,
    device: String,
    _lock: EngineLock,
}
#[derive(Default, Debug)]
pub struct SyncReport {
    pub pulled: usize,
    pub pushed: usize,
    pub conflicts: usize,
    pub snapshot: bool,
    pub cursor: u64,
}
impl Engine {
    pub fn open(root: impl AsRef<Path>, api: Client, device: &str) -> Result<Self> {
        let vault = Vault::open(root)?;
        let lock = vault.lock()?;
        let database = vault.state_dir().join("index.sqlite");
        if database
            .symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!("index must not be symlink");
        }
        let index = Index::open(database)?;
        let device: String = device
            .chars()
            .map(|c| {
                if c.is_ascii_alphanumeric() || c == '-' {
                    c
                } else {
                    '_'
                }
            })
            .take(32)
            .collect();
        Ok(Self {
            index,
            vault,
            api,
            device,
            _lock: lock,
        })
    }
    /// Full scan is the source of truth. Native watcher events are only hints (they can be lost).
    pub fn scan(&mut self) -> Result<()> {
        let paths = self.vault.scan()?;
        let mut keys = BTreeMap::new();
        for p in &paths {
            let key = path::collision_key(p)?;
            if let Some(other) = keys.insert(key, p) {
                bail!("portable path collision between {other} and {p}; no files changed");
            }
        }
        let existing = self.index.all()?;
        let present: BTreeSet<_> = paths.iter().cloned().collect();
        let mut claimed = BTreeSet::new();
        for p in &paths {
            let Some(kind) = kind_for_path(p) else {
                continue;
            };
            let bytes = self
                .vault
                .read(p)?
                .context("file disappeared during scan; retry")?;
            let h = hash(&bytes);
            let mut state = if let Some(f) = self.index.by_path(p)? {
                f
            } else {
                // Recognize an external rename only when there is exactly one missing hash match.
                let candidates: Vec<_> = existing
                    .iter()
                    .filter(|f| {
                        !present.contains(&f.meta.path)
                            && !claimed.contains(&f.meta.id)
                            && f.local_hash == h
                            && f.meta.kind == kind
                    })
                    .cloned()
                    .collect();
                if candidates.len() == 1 {
                    candidates[0].clone()
                } else {
                    new_state(p, kind, &bytes)
                }
            };
            claimed.insert(state.meta.id);
            state.meta.path = p.clone();
            state.local_hash = h;
            state.state = if state.local_hash != state.meta.content_hash
                || state.meta.revision == 0
                || state.meta.path != state.base_path
            {
                State::Dirty
            } else {
                State::Clean
            };
            self.index.save_with_working(&state, &bytes)?;
        }
        for mut f in existing {
            if !claimed.contains(&f.meta.id) && !present.contains(&f.meta.path) {
                if f.meta.revision == 0 {
                    self.index.remove(&f.meta.id.to_string())?;
                } else {
                    f.state = State::PendingDelete;
                    self.index.save(&f)?;
                }
            }
        }
        Ok(())
    }
    pub async fn sync_once(&mut self) -> Result<SyncReport> {
        self.scan()?;
        let mut report = SyncReport::default();
        let mut cursor = self.index.cursor()?;
        if cursor == 0 {
            self.resnapshot(&mut report).await?;
            cursor = self.index.cursor()?;
        }
        loop {
            let batch = match self.api.changes(cursor, 100).await {
                Ok(b) => b,
                Err(ApiError::Gone) => {
                    self.resnapshot(&mut report).await?;
                    cursor = self.index.cursor()?;
                    continue;
                }
                Err(e) => return Err(e.into()),
            };
            let mut last = cursor;
            for change in &batch.changes {
                if change.seq <= last || change.seq > batch.cursor {
                    bail!("non-monotonic change feed; cursor not advanced");
                }
                last = change.seq;
            }
            if batch.cursor < cursor || (batch.has_more && batch.cursor == cursor) {
                bail!("invalid change-feed progress");
            }
            let mut latest = BTreeMap::new();
            for change in batch.changes {
                latest.insert(change.file.id, change);
            }
            let mut changes: Vec<_> = latest.into_values().collect();
            changes.sort_by_key(|c| c.seq);
            for change in changes {
                self.apply_remote(change.file, &mut report).await?;
            }
            // Files and index are durable before cursor advancement; replay is idempotent.
            self.index.set_cursor(batch.cursor)?;
            cursor = batch.cursor;
            if !batch.has_more {
                break;
            }
        }
        // Rescan after network I/O: an editor may have changed a file during pull.
        self.scan()?;
        for file in self.index.all()? {
            if matches!(file.state, State::Dirty | State::PendingDelete) {
                self.push(file, &mut report).await?;
            }
        }
        report.cursor = self.index.cursor()?;
        Ok(report)
    }
    async fn resnapshot(&mut self, report: &mut SyncReport) -> Result<()> {
        let snapshot = self.api.snapshot().await?;
        let ids: BTreeSet<_> = snapshot.files.iter().map(|f| f.id).collect();
        // Contract requires explicit tombstones/revocations for every previously visible ID.
        // An unexplained missing ID must not become an accidental upload or deletion.
        for f in self.index.all()? {
            if f.meta.revision > 0 && !ids.contains(&f.meta.id) {
                bail!("snapshot omitted previously known {}; server must include tombstone/revocation metadata",f.meta.id);
            }
        }
        for file in snapshot.files {
            self.apply_remote(file, report).await?;
        }
        self.index.set_cursor(snapshot.cursor)?;
        report.snapshot = true;
        Ok(())
    }
    async fn fetch(&self, meta: &FileMeta) -> Result<Document> {
        path::normalize(&meta.path)?;
        let document = self
            .api
            .revision(&meta.id.to_string(), meta.revision)
            .await?;
        if document.meta.id != meta.id
            || document.meta.revision != meta.revision
            || hash(&document.content) != meta.content_hash
            || document.meta.content_hash != meta.content_hash
        {
            bail!("server revision integrity failure; local bytes untouched");
        }
        // Feed metadata is authoritative for current permissions and path.
        Ok(Document {
            meta: meta.clone(),
            content: document.content,
        })
    }
    async fn apply_remote(&mut self, meta: FileMeta, report: &mut SyncReport) -> Result<()> {
        let old = self.index.get(&meta.id.to_string())?;
        if old
            .as_ref()
            .is_some_and(|f| f.meta.revision > meta.revision)
        {
            return Ok(());
        }
        let local = if let Some(f) = &old {
            self.vault.read(&f.meta.path)?
        } else {
            None
        };
        let edited = old.as_ref().is_some_and(|f| {
            local
                .as_ref()
                .is_some_and(|b| hash(b) != f.meta.content_hash)
                || f.meta.path != f.base_path
        });
        if meta.role == Role::Revoked {
            if edited {
                if let Some(bytes) = &local {
                    self.save_conflict(&meta, bytes, report)?;
                }
            }
            if let Some(f) = old {
                self.vault.remove(&f.meta.path)?;
                self.index.remove(&meta.id.to_string())?;
            }
            return Ok(());
        }
        if meta.deleted {
            if edited {
                if let (Some(bytes), Some(f)) = (local, old) {
                    let body = WriteRequest {
                        path: f.meta.path,
                        kind: meta.kind,
                        content: bytes,
                        restore: true,
                    };
                    let doc = self
                        .api
                        .put(&meta.id.to_string(), meta.revision, &body)
                        .await?;
                    self.install(doc, None, State::Clean)?;
                    report.pushed += 1;
                }
            } else if let Some(f) = old {
                self.vault.remove(&f.meta.path)?;
                self.index.remove(&meta.id.to_string())?;
            }
            return Ok(());
        }
        if old.as_ref().is_some_and(|f| {
            f.meta.revision == meta.revision && f.meta.role == meta.role && f.base_path == meta.path
        }) {
            return Ok(());
        }
        let remote = match self.fetch(&meta).await {
            Ok(remote) => remote,
            Err(error)
                if error
                    .downcast_ref::<ApiError>()
                    .is_some_and(|e| matches!(e,ApiError::Status(s) if s.as_u16()==403)) =>
            {
                // A later ACL revocation may invalidate historical events still in this page.
                if edited {
                    if let Some(bytes) = &local {
                        self.save_conflict(&meta, bytes, report)?;
                    }
                }
                if let Some(f) = old {
                    self.vault.remove(&f.meta.path)?;
                    self.index.remove(&meta.id.to_string())?;
                }
                return Ok(());
            }
            Err(error) => return Err(error),
        };
        if let Some(f) = old {
            let target = if f.meta.path != f.base_path && meta.path == f.base_path {
                f.meta.path.clone()
            } else {
                meta.path.clone()
            };
            if meta.role == Role::Read {
                if edited {
                    if let Some(bytes) = &local {
                        self.save_conflict(&meta, bytes, report)?;
                    }
                }
                self.install(remote, Some(&f.meta.path), State::Clean)?;
            } else if let Some(local) = local {
                let merged = merge::merge(
                    meta.kind,
                    &f.base_content,
                    &local,
                    &remote.content,
                    0,
                    meta.modified_at,
                );
                if let Some(bytes) = merged.local_conflict {
                    self.save_conflict(&meta, &bytes, report)?;
                }
                let changed = merged.content != remote.content || target != meta.path;
                self.install_working(
                    remote,
                    &target,
                    &merged.content,
                    Some(&f.meta.path),
                    if changed { State::Dirty } else { State::Clean },
                )?;
            } else if meta.revision > f.meta.revision {
                // Remote edit beats local delete.
                self.install(remote, Some(&f.meta.path), State::Clean)?;
            }
        } else {
            self.install(remote, None, State::Clean)?;
        }
        report.pulled += 1;
        Ok(())
    }
    fn ensure_target(&self, path: &str, id: Uuid, old_path: Option<&str>) -> Result<()> {
        if let Some(other) = self.index.by_path(path)? {
            if other.meta.id != id {
                bail!("server path collides with another local file: {path}");
            }
        }
        if old_path != Some(path)
            && self.vault.read(path)?.is_some()
            && self.index.get(&id.to_string())?.is_none()
        {
            bail!("untracked file at server path {path}; refusing overwrite");
        }
        Ok(())
    }
    fn install(&mut self, doc: Document, old_path: Option<&str>, state: State) -> Result<()> {
        let path = doc.meta.path.clone();
        let bytes = doc.content.clone();
        self.install_working(doc, &path, &bytes, old_path, state)
    }
    fn install_working(
        &mut self,
        doc: Document,
        target: &str,
        bytes: &[u8],
        old_path: Option<&str>,
        state: State,
    ) -> Result<()> {
        self.ensure_target(target, doc.meta.id, old_path)?;
        if let (Some(old), Some(indexed)) = (old_path, self.index.get(&doc.meta.id.to_string())?) {
            if self
                .vault
                .read(old)?
                .is_some_and(|b| hash(&b) != indexed.local_hash)
            {
                bail!("local file changed during sync; retry without overwriting it");
            }
        }
        self.vault.write(target, bytes)?;
        // On case-insensitive filesystems a case-only rename already replaced the same file.
        if let Some(old) = old_path {
            if old != target && !self.vault.same_file(old, target)? {
                self.vault.remove(old)?;
            }
        }
        self.vault
            .set_readonly(target, doc.meta.role == Role::Read)?;
        let base_path = doc.meta.path.clone();
        let mut meta = doc.meta;
        meta.path = target.into();
        self.index.save_with_working(
            &FileState {
                meta,
                base_path,
                base_content: doc.content,
                local_hash: hash(bytes),
                state,
            },
            bytes,
        )?;
        Ok(())
    }
    fn save_conflict(
        &mut self,
        original: &FileMeta,
        bytes: &[u8],
        report: &mut SyncReport,
    ) -> Result<()> {
        let mut kind = original.kind;
        if std::str::from_utf8(bytes).is_err() {
            kind = Kind::Attachment;
        }
        if kind == Kind::List
            && std::str::from_utf8(bytes)
                .ok()
                .and_then(|s| List::parse(s).ok())
                .is_none()
        {
            kind = Kind::Note;
        }
        let content = if kind != Kind::Attachment {
            let text = String::from_utf8_lossy(bytes);
            note::conflict_copy(&text, &original.id.to_string())
                .unwrap_or_else(|_| format!("---\nconflict_of: {}\n---\n{}", original.id, text))
                .into_bytes()
        } else {
            bytes.to_vec()
        };
        let stem = Path::new(&original.path)
            .file_stem()
            .and_then(|s| s.to_str())
            .unwrap_or("File");
        let stem: String = stem
            .chars()
            .map(|c| {
                if c.is_alphanumeric() || c == '-' || c == '_' {
                    c
                } else {
                    '_'
                }
            })
            .take(64)
            .collect();
        let extension = match kind {
            Kind::Note => "md",
            Kind::List => "list",
            Kind::Attachment => Path::new(&original.path)
                .extension()
                .and_then(|s| s.to_str())
                .unwrap_or("bin"),
        };
        let digest = hash(bytes);
        let mut path = format!(
            "Conflicts/{stem} (conflict, {}, {}-{}).{extension}",
            self.device,
            original.modified_at,
            &digest[..12]
        );
        if self
            .vault
            .read(&path)?
            .is_some_and(|existing| existing != content)
        {
            path = format!(
                "Conflicts/{stem} (conflict, {}, {}-{}).{extension}",
                self.device,
                original.modified_at,
                Uuid::new_v4()
            );
        }
        if self.vault.read(&path)?.as_ref() != Some(&content) {
            self.vault.write(&path, &content)?;
        }
        if self.index.by_path(&path)?.is_none() {
            self.index.save(&new_state(&path, kind, &content))?;
        }
        self.index
            .record_conflict(&path, &original.id.to_string())?;
        report.conflicts += 1;
        Ok(())
    }
    async fn push(&mut self, mut file: FileState, report: &mut SyncReport) -> Result<()> {
        for _ in 0..4 {
            let bytes = self.vault.read(&file.meta.path)?;
            if file.meta.role != Role::Write {
                if let Some(bytes) = bytes {
                    if hash(&bytes) != file.meta.content_hash {
                        self.save_conflict(&file.meta, &bytes, report)?;
                    }
                }
                let doc = self.fetch(&file.meta).await?;
                self.install(doc, Some(&file.meta.path), State::Clean)?;
                return Ok(());
            }
            let result = if let Some(content) = bytes {
                if file.meta.kind == Kind::List {
                    List::parse_with_missing_ids(std::str::from_utf8(&content)?, true)
                        .context("invalid local .list; not uploaded")?;
                }
                if content.len() > vj_model::MAX_ATTACHMENT_BYTES {
                    bail!("{} exceeds 25 MiB limit; not uploaded", file.meta.path);
                }
                self.api
                    .put(
                        &file.meta.id.to_string(),
                        file.meta.revision,
                        &WriteRequest {
                            path: file.meta.path.clone(),
                            kind: file.meta.kind,
                            content,
                            restore: false,
                        },
                    )
                    .await
            } else {
                if file.meta.revision == 0 {
                    self.index.remove(&file.meta.id.to_string())?;
                    return Ok(());
                }
                self.api
                    .delete(&file.meta.id.to_string(), file.meta.revision)
                    .await
            };
            match result {
                Ok(doc) => {
                    if doc.meta.id != file.meta.id
                        || doc.meta.kind != file.meta.kind
                        || doc.meta.revision <= file.meta.revision
                    {
                        bail!("invalid write response identity/version; local state retained");
                    }
                    if doc.meta.deleted {
                        self.index.remove(&file.meta.id.to_string())?;
                    } else {
                        if hash(&doc.content) != doc.meta.content_hash {
                            bail!("push response hash mismatch");
                        }
                        // Preserve edits made during PUT instead of overwriting them with the response.
                        let current = self.vault.read(&file.meta.path)?;
                        if current.as_ref().is_some_and(|b| hash(b) != file.local_hash) {
                            let base_path = doc.meta.path.clone();
                            let mut meta = doc.meta;
                            meta.path = file.meta.path.clone();
                            self.index.save(&FileState {
                                meta,
                                base_path,
                                base_content: doc.content,
                                local_hash: hash(current.as_deref().unwrap()),
                                state: State::Dirty,
                            })?;
                        } else {
                            self.install(doc, Some(&file.meta.path), State::Clean)?;
                        }
                    }
                    report.pushed += 1;
                    return Ok(());
                }
                Err(ApiError::Conflict(remote)) => {
                    self.apply_remote(remote.meta, report).await?;
                    let Some(updated) = self.index.get(&file.meta.id.to_string())? else {
                        return Ok(());
                    };
                    file = updated;
                    if file.state == State::Clean {
                        return Ok(());
                    }
                }
                Err(e) => return Err(e.into()),
            }
        }
        bail!("too many concurrent writes; local changes remain queued")
    }
}
use crate::merge;
fn new_state(path: &str, kind: Kind, bytes: &[u8]) -> FileState {
    FileState {
        meta: FileMeta {
            id: Uuid::new_v4(),
            path: path.into(),
            kind,
            revision: 0,
            content_hash: hash(b""),
            modified_at: now(),
            role: Role::Write,
            deleted: false,
        },
        base_path: path.into(),
        base_content: Vec::new(),
        local_hash: hash(bytes),
        state: State::Dirty,
    }
}
fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_millis() as i64
}
pub fn kind_for_path(path: &str) -> Option<Kind> {
    match Path::new(path)
        .extension()?
        .to_str()?
        .to_ascii_lowercase()
        .as_str()
    {
        "md" => Some(Kind::Note),
        "list" => Some(Kind::List),
        "png" | "jpg" | "jpeg" | "gif" | "webp" | "heic" | "pdf" => Some(Kind::Attachment),
        _ => None,
    }
}
/// Capped exponential retry; authorization failures should be handled as terminal by the caller.
pub fn backoff(attempt: u32) -> Duration {
    Duration::from_secs(1u64 << attempt.min(8))
}
