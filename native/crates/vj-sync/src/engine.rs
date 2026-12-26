use anyhow::{bail, Context, Result};
use std::{
    collections::{BTreeMap, BTreeSet, HashMap},
    path::Path,
    time::{Duration, Instant, SystemTime, UNIX_EPOCH},
};
use uuid::Uuid;
use vj_api::{ApiError, Client};
use vj_index::{FileState, Index, Listed, State};
use vj_model::{hash, list::List, note, path, Document, FileMeta, Kind, Role, WriteRequest};
use vj_vault::{EngineLock, Stamp, Vault};

#[derive(serde::Serialize, serde::Deserialize)]
struct ApplyIntent {
    meta: FileMeta,
    base_path: String,
    base_hash: String,
    local_hash: String,
    state: State,
    old_path: Option<String>,
    old_hash: Option<String>,
}
const PENDING_APPLY: &str = "pending-apply.json";
const PENDING_EVICT: &str = "pending-evict.json";
/// How long the server's home pins are trusted by a sync that only sends an
/// edit. They change on another device without a change in the feed.
const PINS_FRESH: Duration = Duration::from_secs(30);
/// How long an unchanged device ACK goes unsent. The server only shows when
/// a device was last seen.
const ACK_FRESH: Duration = Duration::from_secs(300);
/// How many file revisions a pull fetches at once. One at a time, a new
/// device's first sync of an imported vault is thousands of round trips in
/// a row; more at once would crowd the server's small connection pool.
const PREFETCH: usize = 4;
/// How many changes are prefetched and then applied together: a snapshot is
/// taken in pages of this size so it never holds every file in memory.
const PREFETCH_PAGE: usize = 100;
pub struct Engine {
    pub index: Index,
    pub vault: Vault,
    pub api: Client,
    device: String,
    device_id: Option<Uuid>,
    _lock: EngineLock,
    /// Each scanned file's stamp and hash, so a file that didn't change
    /// isn't read and hashed again. Only settled stamps are kept.
    stamps: HashMap<String, (Stamp, String)>,
    /// When the server's home pins were last taken.
    pins_at: Option<Instant>,
    /// When the server's collections were last taken.
    collections_at: Option<Instant>,
    /// Revisions fetched ahead by `prefetch`, by (id, revision), waiting for
    /// `apply_remote`. Only ever holds one page of the feed.
    prefetched: HashMap<(Uuid, u64), Document>,
    /// The last ACK the server kept, and when.
    acked: Option<(vj_model::DeviceAck, Instant)>,
    /// Local files currently being pushed aside by `make_way`, so a 409 bounce
    /// back through `apply_remote` can never loop on the same id.
    making_way: BTreeSet<Uuid>,
}
#[derive(Default, Debug)]
pub struct SyncReport {
    pub pulled: usize,
    pub pushed: usize,
    pub conflicts: usize,
    pub snapshot: bool,
    pub cursor: u64,
    /// Server files whose names this system can't hold. They stay on the
    /// server untouched and sync again once renamed.
    pub skipped: Vec<String>,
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
        let mut engine = Self {
            index,
            vault,
            api,
            device,
            device_id: None,
            _lock: lock,
            stamps: HashMap::new(),
            pins_at: None,
            collections_at: None,
            prefetched: HashMap::new(),
            acked: None,
            making_way: BTreeSet::new(),
        };
        engine.recover_pending()?;
        Ok(engine)
    }
    /// Full scan is the source of truth. Native watcher events are only hints (they can be lost).
    pub fn scan(&mut self) -> Result<()> {
        // Retried/IPC operations cannot scan past an unresolved durable install/eviction.
        self.recover_pending()?;
        let paths = self.vault.scan()?;
        let mut keys = BTreeMap::new();
        for p in &paths {
            let key = path::collision_key(p)?;
            if let Some(other) = keys.insert(key, p) {
                bail!("portable path collision between {other} and {p}; no files changed");
            }
        }
        // Rows without their agreed bytes: one is only read whole to change it.
        let existing = self.index.list()?;
        let mut by_key = HashMap::new();
        for (n, f) in existing.iter().enumerate() {
            by_key.insert(path::collision_key(&f.meta.path)?, n);
        }
        let present: BTreeSet<_> = paths.iter().cloned().collect();
        self.stamps.retain(|p, _| present.contains(p));
        let mut claimed = BTreeSet::new();
        for p in &paths {
            let Some(kind) = kind_for_path(p) else {
                continue;
            };
            let (h, mut bytes) = self.hash_of(p)?;
            let found = by_key.get(&path::collision_key(p)?).map(|&n| &existing[n]);
            let mut row = match found {
                Some(f) => f.clone(),
                None => {
                    // Recognize an external rename only when there is exactly one missing hash match.
                    let candidates: Vec<_> = existing
                        .iter()
                        .filter(|f| {
                            !present.contains(&f.meta.path)
                                && !claimed.contains(&f.meta.id)
                                && f.local_hash == h
                                && f.meta.kind == kind
                        })
                        .collect();
                    if candidates.len() == 1 {
                        candidates[0].clone()
                    } else {
                        new_row(p, kind, &h)
                    }
                }
            };
            if row.state == State::MetadataOnly {
                bail!("metadata-only path {p} has an external file; move it aside, download the agreed base, then merge your bytes");
            }
            let previous_path = row.meta.path.clone();
            let previous_hash = row.local_hash.clone();
            let previous_state = row.state;
            claimed.insert(row.meta.id);
            // A case-insensitive FS may retain the old directory-entry spelling after
            // replacement. Keep the server's logical path instead of pushing a rename back.
            if row.meta.path == *p || !self.vault.same_file(&row.meta.path, p)? {
                row.meta.path = p.clone();
            }
            if row.meta.revision == 0 {
                // Never uploaded, so there's nothing on the server to move.
                row.base_path = row.meta.path.clone();
            }
            row.local_hash = h;
            row.state = State::scanned(&row.meta, &row.base_path, &row.local_hash);
            if previous_path != row.meta.path
                || previous_hash != row.local_hash
                || previous_state != row.state
                || row.meta.revision == 0
            {
                let read = match bytes.take() {
                    Some(read) => read,
                    None => self
                        .vault
                        .read(p)?
                        .context("file disappeared during scan; retry")?,
                };
                if hash(&read) != row.local_hash {
                    // Changed since its stamp was taken: the next scan has it.
                    self.stamps.remove(p);
                    continue;
                }
                let base_content = self
                    .index
                    .get(&row.meta.id.to_string())?
                    .map(|f| f.base_content)
                    .unwrap_or_default();
                self.index.save_with_working(
                    &FileState {
                        meta: row.meta,
                        base_path: row.base_path,
                        base_content,
                        local_hash: row.local_hash,
                        state: row.state,
                    },
                    &read,
                )?;
            }
        }
        for f in existing {
            if f.state == State::MetadataOnly || vj_vault::ignored(Path::new(&f.meta.path)) {
                continue;
            }
            if !claimed.contains(&f.meta.id) && !present.contains(&f.meta.path) {
                let id = f.meta.id.to_string();
                if f.meta.revision == 0 {
                    self.index.remove(&id)?;
                } else if let Some(mut full) = self.index.get(&id)? {
                    full.state = State::PendingDelete;
                    self.index.save(&full)?;
                }
            }
        }
        Ok(())
    }
    /// A file's hash: from its stamp when the file hasn't changed since it
    /// was last hashed, else read, with the bytes that were read.
    fn hash_of(&mut self, p: &str) -> Result<(String, Option<Vec<u8>>)> {
        let stamp = self.vault.stamp(p)?;
        if let (Some(now), Some((then, h))) = (&stamp, self.stamps.get(p)) {
            if now == then {
                return Ok((h.clone(), None));
            }
        }
        let bytes = self
            .vault
            .read(p)?
            .context("file disappeared during scan; retry")?;
        let h = hash(&bytes);
        match stamp {
            // Only a settled stamp can vouch for the bytes later.
            Some(stamp) if stamp.settled() => {
                self.stamps.insert(p.to_owned(), (stamp, h.clone()));
            }
            _ => {
                self.stamps.remove(p);
            }
        }
        Ok((h, Some(bytes)))
    }
    pub async fn sync_once(&mut self) -> Result<SyncReport> {
        self.scan()?;
        let mut report = SyncReport::default();
        // A newly selected folder may contain unchanged metadata-only rows: no feed
        // event is required to materialize them.
        for file in self.index.list()? {
            if file.state == State::MetadataOnly && self.selected(&file.meta.path)? {
                self.materialize(&file.meta.id.to_string()).await?;
                report.pulled += 1;
            }
        }
        if self.index.cursor()? == 0 {
            self.resnapshot(&mut report).await?;
        }
        self.pull(&mut report).await?;
        // Rescan after network I/O: an editor may have changed a file during pull.
        self.scan()?;
        for file in self.index.list()? {
            if file.state == State::Dirty
                && (file.meta.revision == 0 || file.meta.path != file.base_path)
                && !fits_layout(&file.meta.path, file.meta.kind)
            {
                // Somewhere the server keeps nothing (a folder of your own,
                // a note in Lists/): it stays here, unsynced, until moved.
                report.skipped.push(file.meta.path.clone());
                continue;
            }
            if matches!(file.state, State::Dirty | State::PendingDelete) {
                if let Some(file) = self.index.get(&file.meta.id.to_string())? {
                    self.push(file, &mut report).await?;
                }
            }
        }
        if report.pushed > 0 {
            // Our own writes are in the feed now: take them, so the server's
            // nudge for them finds this device already caught up.
            self.pull(&mut report).await?;
        }
        report.cursor = self.index.cursor()?;
        // A sync for an edit made here skips the server's pins if it has
        // them freshly; any other sync asks.
        let (_, pins_dirty) = self.index.home_pins()?;
        if pins_dirty
            || report.pushed == 0
            || self.pins_at.is_none_or(|at| at.elapsed() >= PINS_FRESH)
        {
            self.sync_home_pins().await?;
            self.pins_at = Some(Instant::now());
        }
        if report.pushed == 0
            || self
                .collections_at
                .is_none_or(|at| at.elapsed() >= PINS_FRESH)
        {
            self.sync_collections().await?;
            self.collections_at = Some(Instant::now());
        }
        self.acknowledge().await?;
        Ok(report)
    }
    /// Apply the change feed from the cursor to its end.
    async fn pull(&mut self, report: &mut SyncReport) -> Result<()> {
        if self.index.setting("need_resnapshot")?.as_deref() == Some("1") {
            self.resnapshot(report).await?;
            self.index.set_setting("need_resnapshot", "0")?;
        }
        let mut cursor = self.index.cursor()?;
        loop {
            let batch = match self.api.changes(cursor, 100).await {
                Ok(b) => b,
                Err(ApiError::Gone) => {
                    let expired = cursor;
                    self.resnapshot(report).await?;
                    cursor = self.index.cursor()?;
                    if cursor <= expired {
                        bail!("snapshot did not advance beyond expired cursor; server retention/watermark inconsistent");
                    }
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
            let metas = self.order_remote(changes.into_iter().map(|c| c.file).collect())?;
            self.prefetch(&metas).await;
            let applied = async {
                for meta in metas {
                    self.apply_remote(meta, report).await?;
                }
                Ok::<_, anyhow::Error>(())
            }
            .await;
            self.prefetched.clear();
            applied?;
            // Files and index are durable before cursor advancement; replay is idempotent.
            self.index.set_cursor(batch.cursor)?;
            cursor = batch.cursor;
            if !batch.has_more {
                break;
            }
        }
        Ok(())
    }
    /// Send home pins set here, or else take the server's. The server's
    /// answer is kept either way, since it drops pins on files this person
    /// can no longer open. A server without pins (404) is left alone.
    pub async fn sync_home_pins(&self) -> Result<()> {
        let (pins, dirty) = self.index.home_pins()?;
        let result = if dirty {
            self.api
                .set_home_pins(&vj_model::pins::HomePins { pins })
                .await
        } else {
            self.api.home_pins().await
        };
        match result {
            Ok(kept) => {
                self.index.set_home_pins(&kept.pins, false)?;
            }
            Err(ApiError::Status(status)) if status.as_u16() == 404 => {}
            Err(ApiError::Status(status)) if dirty && status.as_u16() == 422 => {
                // Refused: take the server's instead of retrying forever.
                let kept = self.api.home_pins().await?;
                self.index.set_home_pins(&kept.pins, false)?;
            }
            Err(error) => return Err(error.into()),
        }
        Ok(())
    }
    /// Fetch the caller's collections (owned and shared with them). A server
    /// without `/api/collections` (404) is left alone.
    pub async fn sync_collections(&self) -> Result<()> {
        match self.api.collections().await {
            Ok(list) => {
                self.index.set_collections(&list.collections)?;
            }
            Err(ApiError::Status(status)) if status.as_u16() == 404 => {}
            Err(error) => return Err(error.into()),
        }
        Ok(())
    }
    pub async fn create_collection(
        &self,
        body: &vj_model::collections::CreateCollection,
    ) -> Result<vj_model::collections::Collection> {
        let created = self.api.create_collection(body).await?;
        let mut all = self.index.collections()?;
        all.retain(|c| c.id != created.id);
        all.push(created.clone());
        self.index.set_collections(&all)?;
        Ok(created)
    }
    pub async fn update_collection(
        &self,
        id: &str,
        body: &vj_model::collections::UpdateCollection,
    ) -> Result<vj_model::collections::Collection> {
        let updated = self.api.update_collection(id, body).await?;
        let mut all = self.index.collections()?;
        if let Some(slot) = all.iter_mut().find(|c| c.id == updated.id) {
            *slot = updated.clone();
        } else {
            all.push(updated.clone());
        }
        self.index.set_collections(&all)?;
        Ok(updated)
    }
    pub async fn delete_collection(&self, id: &str) -> Result<()> {
        self.api.delete_collection(id).await?;
        let mut all = self.index.collections()?;
        all.retain(|c| c.id.to_string() != id);
        self.index.set_collections(&all)?;
        Ok(())
    }
    pub async fn share_collection(
        &self,
        id: &str,
        username: &str,
        role: &str,
    ) -> Result<vj_model::collections::Collection> {
        let updated = self.api.share_collection(id, username, role).await?;
        let mut all = self.index.collections()?;
        if let Some(slot) = all.iter_mut().find(|c| c.id == updated.id) {
            *slot = updated.clone();
        }
        self.index.set_collections(&all)?;
        Ok(updated)
    }
    pub async fn unshare_collection(
        &self,
        id: &str,
        username: &str,
    ) -> Result<vj_model::collections::Collection> {
        let updated = self.api.unshare_collection(id, username).await?;
        let mut all = self.index.collections()?;
        if let Some(slot) = all.iter_mut().find(|c| c.id == updated.id) {
            *slot = updated.clone();
        }
        self.index.set_collections(&all)?;
        Ok(updated)
    }
    pub fn set_device(&mut self, id: Uuid) {
        self.acked = None;
        self.device_id = Some(id);
    }
    /// ACK only durable cursor/base state. Metadata-only files have no base pins.
    pub async fn acknowledge(&mut self) -> Result<()> {
        let Some(id) = self.device_id else {
            return Ok(());
        };
        let mut bases: Vec<_> = self
            .index
            .list()?
            .into_iter()
            .filter(|f| f.meta.revision > 0 && f.state != State::MetadataOnly)
            .map(|f| vj_model::RevisionPin {
                id: f.meta.id,
                revision: f.meta.revision,
            })
            .collect();
        bases.sort();
        let ack = vj_model::DeviceAck {
            cursor: self.index.cursor()?,
            bases,
            folders: self.index.folder_picks()?,
        };
        if self
            .acked
            .as_ref()
            .is_some_and(|(kept, at)| *kept == ack && at.elapsed() < ACK_FRESH)
        {
            return Ok(());
        }
        let state = self.api.acknowledge(&id.to_string(), &ack).await?;
        if state.id != id
            || state.revoked
            || state.ack_seq != ack.cursor
            || state.bases != ack.bases
            || state.folders != ack.folders
        {
            bail!("device ACK did not retain the exact durable cursor/base pins");
        }
        self.acked = Some((ack, Instant::now()));
        Ok(())
    }
    fn selected(&self, path: &str) -> Result<bool> {
        Ok(!vj_vault::ignored(Path::new(path)) && self.index.selected(path)?)
    }
    /// Explicit open/download pins a materialized file until a safe explicit eviction.
    pub async fn download(&mut self, path: &str) -> Result<FileMeta> {
        self.scan()?;
        let file = self
            .index
            .by_path(path)?
            .context("unknown file; sync metadata first")?;
        if file.state == State::MetadataOnly {
            self.materialize(&file.meta.id.to_string()).await?;
        }
        self.acknowledge().await?;
        Ok(self
            .index
            .get(&file.meta.id.to_string())?
            .context("file no longer available")?
            .meta)
    }
    async fn materialize(&mut self, id: &str) -> Result<()> {
        let old = self.index.get(id)?.context("unknown metadata-only file")?;
        if old.state != State::MetadataOnly {
            return Ok(());
        }
        if vj_vault::ignored(Path::new(&old.meta.path)) {
            bail!("ignored paths cannot be materialized");
        }
        let document = self.api.file(id).await?;
        if document.meta.id != old.meta.id
            || document.meta.kind != old.meta.kind
            || document.meta.revision < old.meta.revision
            || document.meta.version < old.meta.version
            || document.meta.deleted
            || document.meta.role == Role::Revoked
            || hash(&document.content) != document.meta.content_hash
        {
            bail!("invalid lazy-download document; local bytes untouched");
        }
        if vj_vault::ignored(Path::new(&document.meta.path)) {
            bail!("ignored paths cannot be materialized");
        }
        self.install(document, None, State::Clean)
    }
    /// Add and remove an attachment's stored tags on the server, and keep
    /// the tags it answers with. Needs a connection: tag changes aren't
    /// queued like edits. Other devices get them from the change feed.
    pub async fn tag_file(
        &mut self,
        path: &str,
        add: &[String],
        remove: &[String],
    ) -> Result<FileMeta> {
        let mut file = self.index.by_path(path)?.context("unknown file")?;
        if !matches!(file.meta.kind, Kind::Attachment | Kind::List) {
            bail!("only attachments and lists have stored tags; a note's are in its text");
        }
        let meta = self
            .api
            .tag_file(&file.meta.id.to_string(), add, remove)
            .await?;
        // Only the tags: the version and the rest arrive with the feed.
        file.meta.tags = meta.tags;
        if file.state == State::MetadataOnly {
            self.index.save_metadata(&file.meta)?;
        } else {
            self.index.save(&file)?;
        }
        Ok(file.meta)
    }
    /// Delete a file this person asked to delete (the caller has scanned, so
    /// every file on disk is indexed). It's pushed by the next sync.
    ///
    /// Unlike a file that merely went missing, this one can't have been
    /// renamed: its hash is cleared so the next scan never takes a new file
    /// with the same bytes (two empty notes) for it, which would hand that
    /// file this one's ID and the people it's shared with.
    pub fn delete(&mut self, path: &str) -> Result<()> {
        let file = self.index.by_path(path)?.context("unknown file")?;
        let id = file.meta.id.to_string();
        self.vault.remove(&file.meta.path)?;
        self.index.forget_conflict(&file.meta.path)?;
        self.scan()?;
        if let Some(mut gone) = self.index.get(&id)? {
            if gone.state == State::PendingDelete {
                gone.local_hash.clear();
                self.index.save(&gone)?;
            }
        }
        Ok(())
    }
    /// Rename a file in the folder it's in (the caller has scanned, and
    /// checked the name is free). The next sync moves the server's, which
    /// keeps its ID, history and shares.
    ///
    /// The index is told here, not left to the scan: that goes by the text,
    /// so it can't tell which of two empty notes was renamed, and it keeps
    /// the old spelling when only the case changed.
    pub fn rename(&mut self, path: &str, new: &str) -> Result<()> {
        let mut file = self.index.by_path(path)?.context("unknown file")?;
        let old = file.meta.path.clone();
        let bytes = self.vault.read(&old)?.context("file disappeared; retry")?;
        self.vault.rename(&old, new)?;
        self.stamps.remove(&old);
        file.meta.path = new.into();
        if file.meta.revision == 0 {
            file.base_path = new.into();
        }
        file.local_hash = hash(&bytes);
        file.state = State::scanned(&file.meta, &file.base_path, &file.local_hash);
        self.index.save_with_working(&file, &bytes)?;
        self.index.move_conflict(&old, new)?;
        self.scan()
    }
    /// Never evict dirty/renamed bytes or selected folders. Recovery backups remain.
    pub fn evict(&mut self, path: &str) -> Result<()> {
        self.scan()?;
        let file = self.index.by_path(path)?.context("unknown file")?;
        if file.state == State::MetadataOnly {
            return Ok(());
        }
        if self.selected(&file.meta.path)? {
            bail!("exclude this folder before evicting its file");
        }
        if file.state != State::Clean
            || file.meta.path != file.base_path
            || file.meta.revision == 0
            || self
                .vault
                .read(&file.meta.path)?
                .as_deref()
                .map(hash)
                .as_deref()
                != Some(&file.meta.content_hash)
        {
            bail!("dirty or missing file cannot be evicted");
        }
        // Durable intent prevents a crash between unlink and index update from
        // looking like an intentional local DELETE at the next scan.
        self.vault
            .write_state(PENDING_EVICT, &serde_json::to_vec(&file.meta)?)?;
        self.recover_eviction()
    }
    fn recover_eviction(&mut self) -> Result<()> {
        let Some(raw) = self.vault.read_state(PENDING_EVICT)? else {
            return Ok(());
        };
        let meta: FileMeta =
            serde_json::from_slice(&raw).context("invalid eviction intent; files preserved")?;
        path::normalize(&meta.path)?;
        if let Some(bytes) = self.vault.read(&meta.path)? {
            if hash(&bytes) != meta.content_hash {
                bail!("eviction target changed after interruption; bytes and intent preserved");
            }
            self.vault.remove(&meta.path)?;
        }
        self.index.save_metadata(&meta)?;
        self.vault.remove_state(PENDING_EVICT)?;
        Ok(())
    }
    async fn resnapshot(&mut self, report: &mut SyncReport) -> Result<()> {
        let snapshot = self.api.snapshot().await?;
        let ids: BTreeSet<_> = snapshot.files.iter().map(|f| f.id).collect();
        if ids.len() != snapshot.files.len() {
            bail!("snapshot contains duplicate IDs");
        }
        if snapshot.cursor < self.index.cursor()? {
            bail!("snapshot watermark regressed");
        }
        // Contract requires explicit tombstones/revocations for every previously visible ID.
        // An unexplained missing ID must not become an accidental upload or deletion.
        for f in self.index.list()? {
            if f.meta.revision > 0 && !ids.contains(&f.meta.id) {
                bail!("snapshot omitted previously known {}; server must include tombstone/revocation metadata",f.meta.id);
            }
        }
        let ordered = self.order_remote(snapshot.files)?;
        for page in ordered.chunks(PREFETCH_PAGE) {
            self.prefetch(page).await;
            let applied = async {
                for file in page {
                    self.apply_remote(file.clone(), report).await?;
                }
                Ok::<_, anyhow::Error>(())
            }
            .await;
            self.prefetched.clear();
            applied?;
        }
        self.index.set_cursor(snapshot.cursor)?;
        report.snapshot = true;
        Ok(())
    }
    /// Fetch, `PREFETCH` at a time, the revisions `apply_remote` is about to
    /// download one by one: new or changed files in selected folders. A
    /// guess, not a decision: anything it misses or gets wrong (a 403, a
    /// network error) is fetched or reported by `apply_remote` as before,
    /// and everything fetched is checked by `verify` all the same.
    async fn prefetch(&mut self, metas: &[FileMeta]) {
        use futures_util::stream::{self, StreamExt};

        let mut wanted = Vec::new();
        for meta in metas {
            if meta.deleted || meta.role == Role::Revoked || path::normalize(&meta.path).is_err() {
                continue;
            }
            if !self.selected(&meta.path).unwrap_or(false) {
                continue;
            }
            let old = self.index.get(&meta.id.to_string()).ok().flatten();
            let have = old.is_some_and(|f| {
                f.state != State::MetadataOnly && f.meta.revision >= meta.revision
            });
            if !have {
                wanted.push((meta.id, meta.revision));
            }
        }
        if wanted.len() < 2 {
            return; // nothing to overlap
        }
        let api = &self.api;
        let fetched: Vec<_> = stream::iter(wanted)
            .map(|(id, revision)| async move {
                (id, revision, api.revision(&id.to_string(), revision).await)
            })
            .buffer_unordered(PREFETCH)
            .collect()
            .await;
        for (id, revision, document) in fetched {
            if let Ok(document) = document {
                self.prefetched.insert((id, revision), document);
            }
        }
    }
    async fn fetch(&self, meta: &FileMeta) -> Result<Document> {
        path::normalize(&meta.path)?;
        let document = self
            .api
            .revision(&meta.id.to_string(), meta.revision)
            .await?;
        Self::verify(meta, document)
    }
    /// The server's revision is the one the feed promised, byte for byte.
    fn verify(meta: &FileMeta, document: Document) -> Result<Document> {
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
        let selected = self.selected(&meta.path).ok();
        let next = step(old.as_ref(), &meta, edited, selected)?;
        match next {
            Step::Stale | Step::Unchanged => return Ok(()),
            Step::RefreshMeta => {
                if let Some(mut f) = old {
                    f.meta.version = meta.version;
                    f.meta.title = meta.title;
                    f.meta.modified_at = meta.modified_at;
                    f.meta.tags = meta.tags;
                    let working = local.as_deref().unwrap_or(&f.base_content);
                    self.index.save_with_working(&f, working)?;
                }
                return Ok(());
            }
            Step::Forget => return self.forget(&meta, old, local, edited, report),
            Step::Restore => {
                if let (Some(bytes), Some(f)) = (local, old) {
                    let body = WriteRequest {
                        path: f.meta.path.clone(),
                        kind: meta.kind,
                        content: bytes,
                        restore: true,
                    };
                    let doc = self
                        .api
                        .put(&meta.id.to_string(), meta.revision, meta.version, &body)
                        .await?;
                    self.install(doc, Some(&f.meta.path), State::Clean)?;
                    report.pushed += 1;
                }
                return Ok(());
            }
            Step::Skip => {
                report.skipped.push(meta.path.clone());
                return Ok(());
            }
            Step::Track => {
                self.make_way(&meta, report).await?;
                self.ensure_target(&meta.path, meta.id, None)?;
                self.index.save_metadata(&meta)?;
                return Ok(());
            }
            Step::Fetch => {}
        }
        let ahead = self.prefetched.remove(&(meta.id, meta.revision));
        let fetched = match ahead {
            Some(document) => {
                path::normalize(&meta.path)?;
                Self::verify(&meta, document)
            }
            None => self.fetch(&meta).await,
        };
        let remote = match fetched {
            Ok(remote) => remote,
            Err(error)
                if error
                    .downcast_ref::<ApiError>()
                    .is_some_and(|e| matches!(e,ApiError::Status(s) if s.as_u16()==403)) =>
            {
                // A later ACL revocation may invalidate historical events still in this page.
                return self.forget(&meta, old, local, edited, report);
            }
            Err(error) => return Err(error),
        };
        self.make_way(&meta, report).await?;
        if let Some(f) = old {
            if f.state == State::MetadataOnly {
                self.install(remote, None, State::Clean)?;
                report.pulled += 1;
                return Ok(());
            }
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
    /// Order a batch or snapshot so a file leaving a path (deleted, revoked or
    /// moved) is applied before another file claiming that path. Deduplicating
    /// a change-feed batch by id, or reading a snapshot in database order, can
    /// otherwise put the newcomer first and fail on a false path collision.
    fn order_remote(&self, metas: Vec<FileMeta>) -> Result<Vec<FileMeta>> {
        if metas.len() < 2 {
            return Ok(metas);
        }
        let mut local_key = HashMap::new();
        for f in self.index.list()? {
            if let Ok(key) = path::collision_key(&f.meta.path) {
                local_key.insert(f.meta.id, key);
            }
        }
        let mut vacating = HashMap::new();
        for (idx, meta) in metas.iter().enumerate() {
            let Some(cur) = local_key.get(&meta.id) else {
                continue;
            };
            let leaves = meta.deleted
                || meta.role == Role::Revoked
                || path::collision_key(&meta.path).ok().as_ref() != Some(cur);
            if leaves {
                vacating.insert(cur.clone(), idx);
            }
        }
        if vacating.is_empty() {
            return Ok(metas);
        }
        let blocker: Vec<Option<usize>> = metas
            .iter()
            .enumerate()
            .map(|(idx, meta)| {
                if meta.deleted || meta.role == Role::Revoked {
                    return None;
                }
                let target = path::collision_key(&meta.path).ok()?;
                vacating.get(&target).copied().filter(|&dep| dep != idx)
            })
            .collect();
        let mut state = vec![0u8; metas.len()];
        let mut order = Vec::with_capacity(metas.len());
        let mut stack = Vec::new();
        for start in 0..metas.len() {
            let mut cur = start;
            while state[cur] == 0 {
                state[cur] = 1;
                stack.push(cur);
                match blocker[cur] {
                    Some(dep) if state[dep] == 0 => cur = dep,
                    _ => break,
                }
            }
            while let Some(idx) = stack.pop() {
                state[idx] = 2;
                order.push(idx);
            }
        }
        let mut slots: Vec<Option<FileMeta>> = metas.into_iter().map(Some).collect();
        Ok(order
            .into_iter()
            .map(|idx| slots[idx].take().unwrap())
            .collect())
    }
    /// A remote file arrives at a path held by a local file that hasn't settled
    /// on the server at this path: either never uploaded (`revision == 0`, e.g.
    /// today's note made on two devices before either synced) or moved here
    /// locally (`path != base_path`, including a never-uploaded note edited
    /// while its first upload was in flight). Upload it first: the server gives
    /// it a free name ("2026-11-18 2.md"), its local copy moves there, and the
    /// path is the remote file's. Without this the pull stops at the collision
    /// and, since pushes wait for the pull, so does every sync after it. A file
    /// the server wouldn't take (outside its layout) still stops it, as before.
    async fn make_way(&mut self, meta: &FileMeta, report: &mut SyncReport) -> Result<()> {
        let Some(local) = self.index.by_path(&meta.path)? else {
            return Ok(());
        };
        let movable = local.meta.revision == 0 || local.meta.path != local.base_path;
        if local.meta.id == meta.id
            || !movable
            || !fits_layout(&local.meta.path, local.meta.kind)
            || !self.making_way.insert(local.meta.id)
        {
            return Ok(());
        }
        let local_id = local.meta.id;
        // push answers a 409 through apply_remote, which brings us here.
        let result = Box::pin(self.push(local, report)).await;
        self.making_way.remove(&local_id);
        result
    }
    /// The file is no longer this device's to hold: keep any edits as a
    /// conflict copy, then drop the file and its row.
    fn forget(
        &mut self,
        meta: &FileMeta,
        old: Option<FileState>,
        local: Option<Vec<u8>>,
        edited: bool,
        report: &mut SyncReport,
    ) -> Result<()> {
        if edited {
            if let Some(bytes) = &local {
                self.save_conflict(meta, bytes, report)?;
            }
        }
        if let Some(f) = old {
            self.vault.remove(&f.meta.path)?;
            self.index.remove(&meta.id.to_string())?;
        }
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
            && !old_path.is_some_and(|old| self.vault.same_file(old, path).unwrap_or(false))
        {
            bail!("unexpected existing file at target {path}; refusing overwrite");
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
        let base_path = doc.meta.path.clone();
        let mut meta = doc.meta;
        meta.path = target.into();
        let intent = ApplyIntent {
            meta,
            base_path,
            base_hash: self.vault.stage(&doc.content)?,
            local_hash: self.vault.stage(bytes)?,
            state,
            old_path: old_path.map(str::to_owned),
            old_hash: old_path
                .map(|p| self.vault.read(p))
                .transpose()?
                .flatten()
                .as_deref()
                .map(hash),
        };
        self.vault
            .write_state(PENDING_APPLY, &serde_json::to_vec(&intent)?)?;
        self.recover_pending()
    }
    /// Complete interrupted file/index installs before scanning can mistake a pull for a new UUID.
    fn recover_pending(&mut self) -> Result<()> {
        self.recover_eviction()?;
        let Some(raw) = self.vault.read_state(PENDING_APPLY)? else {
            return Ok(());
        };
        let intent: ApplyIntent = serde_json::from_slice(&raw)
            .context("invalid pending apply intent; files preserved")?;
        path::normalize(&intent.meta.path)?;
        path::normalize(&intent.base_path)?;
        if intent.meta.content_hash != intent.base_hash {
            bail!("pending apply base hash mismatch");
        }
        let base = self.vault.staged(&intent.base_hash)?;
        let working = self.vault.staged(&intent.local_hash)?;
        let target = &intent.meta.path;
        let target_hash = self.vault.read(target)?.as_deref().map(hash);
        if target_hash.as_deref() != Some(&intent.local_hash) {
            let untouched = target_hash.is_none()
                || (intent.old_path.as_deref() == Some(target) && target_hash == intent.old_hash);
            if !untouched {
                bail!("pending apply target was edited after interruption; files and staged revisions preserved (docs/RECOVERY.md)");
            }
            self.vault.write(target, &working)?;
        }
        if let Some(old) = &intent.old_path {
            if old != target && !self.vault.same_file(old, target)? {
                let old_hash = self.vault.read(old)?.as_deref().map(hash);
                if old_hash.is_some() && old_hash != intent.old_hash {
                    bail!("pending rename source changed; both files preserved (docs/RECOVERY.md)");
                }
                self.vault.remove(old)?;
            }
        }
        self.vault
            .set_readonly(target, intent.meta.role == Role::Read)?;
        self.index.save_with_working(
            &FileState {
                meta: intent.meta,
                base_path: intent.base_path,
                base_content: base,
                local_hash: intent.local_hash,
                state: intent.state,
            },
            &working,
        )?;
        self.vault.remove_state(PENDING_APPLY)?;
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
        if kind == Kind::List
            && std::str::from_utf8(&content)
                .ok()
                .and_then(|s| List::parse(s).ok())
                .is_none()
        {
            kind = Kind::Note;
        }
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
        // Your own copy, beside your other notes or lists, even when the
        // original is in someone's shared folder.
        let root = if kind == Kind::List { LISTS } else { NOTES };
        let mut path = format!(
            "{root}/{stem} (conflict, {}, {}-{}).{extension}",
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
                "{root}/{stem} (conflict, {}, {}-{}).{extension}",
                self.device,
                original.modified_at,
                Uuid::new_v4()
            );
        }
        if self.vault.read(&path)?.as_ref() != Some(&content) {
            self.vault.write(&path, &content)?;
        }
        if self.index.by_path(&path)?.is_none() {
            self.index
                .save_with_working(&new_state(&path, kind, &content), &content)?;
        }
        self.index
            .record_conflict(&path, &original.id.to_string())?;
        report.conflicts += 1;
        Ok(())
    }
    async fn push(&mut self, mut file: FileState, report: &mut SyncReport) -> Result<()> {
        for _ in 0..4 {
            let bytes = self.vault.read(&file.meta.path)?;
            if !file.meta.role.can_write()
                || (file.meta.role != Role::Owner
                    && (file.state == State::PendingDelete || file.meta.path != file.base_path))
            {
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
                        file.meta.version,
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
                    .delete(
                        &file.meta.id.to_string(),
                        file.meta.revision,
                        file.meta.version,
                    )
                    .await
            };
            match result {
                Ok(doc) => {
                    if doc.meta.id != file.meta.id
                        || doc.meta.kind != file.meta.kind
                        || doc.meta.revision < file.meta.revision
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
                            self.index.save_with_working(
                                &FileState {
                                    meta,
                                    base_path,
                                    base_content: doc.content,
                                    local_hash: hash(current.as_deref().unwrap()),
                                    state: State::Dirty,
                                },
                                current.as_deref().unwrap(),
                            )?;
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

/// What this device does with one remote image of a file.
///
/// The server journals each person's view of a file as a small machine
/// (vJournal `syncjournal.Seen`): UNSEEN -> VISIBLE <-> DELETED, either ->
/// REVOKED and back again. These are the receiving side's moves, decided from
/// the image, what this device holds, and whether it holds edits;
/// `Engine::apply_remote` carries them out.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Step {
    /// Older than what's held: a replay, or a reordered page.
    Stale,
    /// REVOKED, or DELETED with nothing of ours to restore: edits go to a
    /// conflict copy, then the file and its row go.
    Forget,
    /// DELETED, but this device owns it and holds edits: they win, so push
    /// them back with an explicit restore.
    Restore,
    /// VISIBLE under a name fine elsewhere that this system can't hold (e.g.
    /// `?` on Windows): skip only this file, and any local copy stays put.
    Skip,
    /// VISIBLE, and nothing this device holds would change.
    Unchanged,
    /// VISIBLE, bytes/path/role unchanged, only metadata (e.g. tags) changed.
    RefreshMeta,
    /// VISIBLE outside the selected folders: hold its metadata only.
    Track,
    /// VISIBLE: fetch the revision, then install or merge it.
    Fetch,
}

/// `selected` is whether the image's path is in the selected folders, `None`
/// if the path can't be judged.
fn step(
    old: Option<&FileState>,
    meta: &FileMeta,
    edited: bool,
    selected: Option<bool>,
) -> Result<Step> {
    if old.is_some_and(|f| {
        if f.meta.version > 0 && meta.version > 0 {
            f.meta.version > meta.version
        } else {
            f.meta.revision > meta.revision
        }
    }) {
        return Ok(Step::Stale);
    }
    if meta.role == Role::Revoked {
        return Ok(Step::Forget);
    }
    if meta.deleted {
        return Ok(if edited && meta.role == Role::Owner {
            Step::Restore
        } else {
            Step::Forget
        });
    }
    // A path unsafe everywhere (`..`, `.vj`) still stops the sync, at fetch.
    if path::normalize(&meta.path).is_err() && path::safe(&meta.path).is_ok() {
        return Ok(Step::Skip);
    }
    if old.is_some_and(|f| {
        f.meta.revision == meta.revision && f.meta.content_hash != meta.content_hash
    }) {
        bail!("server mutated content hash without a revision increment");
    }
    if old.is_some_and(|f| {
        f.meta.revision == meta.revision
            && f.meta.version == meta.version
            && f.meta.role == meta.role
            && f.base_path == meta.path
            && f.meta.tags == meta.tags
            && (f.state != State::MetadataOnly || !selected.unwrap_or(true))
    }) {
        return Ok(Step::Unchanged);
    }
    if old.is_some_and(|f| {
        f.state != State::MetadataOnly
            && f.meta.revision == meta.revision
            && f.meta.content_hash == meta.content_hash
            && f.meta.role == meta.role
            && f.base_path == meta.path
    }) {
        return Ok(Step::RefreshMeta);
    }
    if old.is_none_or(|f| f.state == State::MetadataOnly) {
        match selected {
            Some(false) => return Ok(Step::Track),
            Some(true) => {}
            None => bail!("invalid server path {}", meta.path),
        }
    }
    Ok(Step::Fetch)
}
/// A file this device has never synced, as a scan first finds it.
fn new_row(path: &str, kind: Kind, local_hash: &str) -> Listed {
    let state = new_state(path, kind, b"");
    Listed {
        meta: state.meta,
        base_path: state.base_path,
        local_hash: local_hash.into(),
        state: state.state,
    }
}
/// Initial dirty index state for a brand-new local file (`revision == 0`).
pub fn new_state(path: &str, kind: Kind, bytes: &[u8]) -> FileState {
    FileState {
        meta: FileMeta {
            title: None,
            version: 0,
            id: Uuid::new_v4(),
            path: path.into(),
            kind,
            revision: 0,
            content_hash: hash(b""),
            modified_at: now(),
            role: Role::Write,
            deleted: false,
            tags: Vec::new(),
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
pub const NOTES: &str = "Notes";
pub const LISTS: &str = "Lists";
pub const SHARED: &str = "Shared";
/// Whether the server keeps a file of this kind at this path (the server's
/// `apps/files/paths.py` layout): `Notes/<name>` for notes and attachments,
/// `Lists/<name>` for lists, or inside a shared folder,
/// `Shared/<owner>/<folder>/…/<name>`. Folders are only for sharing.
pub fn fits_layout(path: &str, kind: Kind) -> bool {
    let parts: Vec<&str> = path.split('/').collect();
    match parts.as_slice() {
        [root, _] if *root == NOTES => kind != Kind::List,
        [root, _] if *root == LISTS => kind == Kind::List,
        [root, ..] if *root == SHARED => parts.len() >= 4,
        _ => false,
    }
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

#[cfg(test)]
mod recovery_tests {
    use super::*;
    fn api() -> Client {
        Client::new("http://127.0.0.1:1", None).unwrap()
    }
    fn document(path: &str) -> Document {
        let content = b"agreed base\n".to_vec();
        Document {
            meta: FileMeta {
                title: None,
                version: 0,
                id: Uuid::new_v4(),
                path: path.into(),
                kind: Kind::Note,
                revision: 1,
                content_hash: hash(&content),
                modified_at: 1,
                role: Role::Write,
                deleted: false,
                tags: Vec::new(),
            },
            content,
        }
    }
    fn write_intent(
        e: &Engine,
        doc: Document,
        target: &str,
        working: &[u8],
        old: Option<&str>,
    ) -> ApplyIntent {
        let base_path = doc.meta.path.clone();
        let mut meta = doc.meta;
        meta.path = target.into();
        let intent = ApplyIntent {
            meta,
            base_path,
            base_hash: e.vault.stage(&doc.content).unwrap(),
            local_hash: e.vault.stage(working).unwrap(),
            state: State::Clean,
            old_path: old.map(str::to_owned),
            old_hash: old
                .and_then(|p| e.vault.read(p).unwrap())
                .as_deref()
                .map(hash),
        };
        e.vault
            .write_state(PENDING_APPLY, &serde_json::to_vec(&intent).unwrap())
            .unwrap();
        intent
    }
    #[test]
    fn create_recovers_after_disk_write_before_index_commit() {
        let d = tempfile::tempdir().unwrap();
        let id;
        {
            let mut e = Engine::open(d.path(), api(), "test").unwrap();
            let doc = document("New.md");
            id = doc.meta.id;
            write_intent(&e, doc, "New.md", b"agreed base\n", None);
            e.vault.write("New.md", b"agreed base\n").unwrap();
            assert!(e.index.all().unwrap().is_empty());
        }
        let mut e = Engine::open(d.path(), api(), "test").unwrap();
        e.scan().unwrap();
        assert_eq!(e.index.all().unwrap().len(), 1);
        assert_eq!(e.index.all().unwrap()[0].meta.id, id);
        assert!(e.vault.read_state(PENDING_APPLY).unwrap().is_none());
    }
    #[test]
    fn rename_recovers_after_target_write_before_source_remove() {
        let d = tempfile::tempdir().unwrap();
        let id;
        {
            let mut e = Engine::open(d.path(), api(), "test").unwrap();
            let doc = document("Old.md");
            id = doc.meta.id;
            e.install(doc.clone(), None, State::Clean).unwrap();
            let mut moved = doc;
            moved.meta.path = "folder/New.md".into();
            moved.meta.revision = 2;
            write_intent(&e, moved, "folder/New.md", b"agreed base\n", Some("Old.md"));
            e.vault.write("folder/New.md", b"agreed base\n").unwrap();
        }
        let e = Engine::open(d.path(), api(), "test").unwrap();
        assert!(e.vault.read("Old.md").unwrap().is_none());
        assert_eq!(e.index.all().unwrap()[0].meta.id, id);
        assert_eq!(e.index.all().unwrap()[0].meta.path, "folder/New.md");
    }
    #[test]
    fn incomplete_install_resumes_before_disk_write() {
        let d = tempfile::tempdir().unwrap();
        {
            let e = Engine::open(d.path(), api(), "test").unwrap();
            write_intent(&e, document("New.md"), "New.md", b"agreed base\n", None);
        }
        let e = Engine::open(d.path(), api(), "test").unwrap();
        assert_eq!(e.vault.read("New.md").unwrap().unwrap(), b"agreed base\n");
        assert_eq!(e.index.all().unwrap().len(), 1);
    }
    #[test]
    fn external_edit_after_interruption_is_not_overwritten() {
        let d = tempfile::tempdir().unwrap();
        {
            let mut e = Engine::open(d.path(), api(), "test").unwrap();
            let doc = document("N.md");
            e.install(doc.clone(), None, State::Clean).unwrap();
            write_intent(&e, doc, "N.md", b"merged work", Some("N.md"));
            std::fs::write(d.path().join("N.md"), b"post-crash edit").unwrap();
        }
        assert!(Engine::open(d.path(), api(), "test").is_err());
        assert_eq!(
            std::fs::read(d.path().join("N.md")).unwrap(),
            b"post-crash edit"
        );
        assert!(d.path().join(".vj/pending-apply.json").exists());
    }
    #[test]
    fn corrupted_staged_blob_fails_closed() {
        let d = tempfile::tempdir().unwrap();
        {
            let e = Engine::open(d.path(), api(), "test").unwrap();
            let intent = write_intent(&e, document("N.md"), "N.md", b"agreed base\n", None);
            std::fs::write(
                e.vault.state_dir().join("recovery").join(intent.base_hash),
                b"corrupt",
            )
            .unwrap();
        }
        assert!(Engine::open(d.path(), api(), "test").is_err());
        assert!(!d.path().join("N.md").exists());
    }
}

#[cfg(test)]
mod step_tests {
    use super::*;
    fn image(f: impl FnOnce(&mut FileMeta)) -> FileMeta {
        let mut meta = FileMeta {
            title: None,
            version: 5,
            id: Uuid::nil(),
            path: "Plan.md".into(),
            kind: Kind::Note,
            revision: 2,
            content_hash: hash(b"base"),
            modified_at: 0,
            role: Role::Owner,
            deleted: false,
            tags: Vec::new(),
        };
        f(&mut meta);
        meta
    }
    fn held(state: State) -> FileState {
        FileState {
            meta: image(|_| {}),
            base_path: "Plan.md".into(),
            base_content: b"base".to_vec(),
            local_hash: hash(b"base"),
            state,
        }
    }
    #[test]
    fn step_table() {
        use Step::*;
        let clean = held(State::Clean);
        let lazy = held(State::MetadataOnly);
        let newer = |m: &mut FileMeta| {
            m.version = 6;
            m.revision = 3;
            m.content_hash = hash(b"new");
        };
        let cases = [
            // UNSEEN on this device
            (None, image(|_| {}), false, Some(true), Fetch),
            (None, image(|_| {}), false, Some(false), Track),
            (None, image(|m| m.deleted = true), false, None, Forget),
            (None, image(|m| m.role = Role::Revoked), false, None, Forget),
            // A name vJournal doesn't allow (the server never sends one now):
            // skipped, not a stopped sync.
            (
                None,
                image(|m| m.path = "Who dis?.md".into()),
                false,
                Some(true),
                Skip,
            ),
            // A name only Windows can't hold.
            (
                None,
                image(|m| m.path = "Notes/CON.md".into()),
                false,
                Some(true),
                if cfg!(windows) { Skip } else { Fetch },
            ),
            // held, and the image is VISIBLE
            (Some(&clean), image(|_| {}), false, Some(true), Unchanged),
            (Some(&clean), image(newer), false, Some(true), Fetch),
            (
                Some(&clean),
                image(|m| m.version = 4),
                false,
                Some(true),
                Stale,
            ),
            (
                Some(&clean),
                image(|m| m.role = Role::Read),
                false,
                Some(true),
                Fetch,
            ),
            (Some(&lazy), image(|_| {}), false, Some(false), Unchanged),
            (Some(&lazy), image(|_| {}), false, Some(true), Fetch),
            (Some(&lazy), image(newer), false, Some(false), Track),
            // held, and the image is DELETED or REVOKED
            (
                Some(&clean),
                image(|m| m.deleted = true),
                true,
                None,
                Restore,
            ),
            (
                Some(&clean),
                image(|m| {
                    m.deleted = true;
                    m.role = Role::Write;
                }),
                true,
                None,
                Forget,
            ),
            (
                Some(&clean),
                image(|m| m.role = Role::Revoked),
                true,
                None,
                Forget,
            ),
        ];
        for (old, meta, edited, selected, want) in cases {
            assert_eq!(
                step(old, &meta, edited, selected).unwrap(),
                want,
                "{meta:?}"
            );
        }
    }
    #[test]
    fn step_refuses_a_changed_hash_at_the_same_revision() {
        let clean = held(State::Clean);
        let meta = image(|m| m.content_hash = hash(b"other"));
        assert!(step(Some(&clean), &meta, false, Some(true)).is_err());
        // Unsafe everywhere: never skipped quietly, so the sync stops.
        let meta = image(|m| m.path = "../Plan.md".into());
        assert!(step(None, &meta, false, None).is_err());
    }
}
