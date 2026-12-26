//! One engine owns sync. While it syncs, a second view of the vault and index
//! answers what the app asks that needs no network (reads, and saving a
//! note, as any editor may); the rest waits for the sync to end.
use anyhow::{bail, Result};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet, VecDeque},
    time::Duration,
};
use tokio::time::Instant;
use vj_api::ApiError;
use vj_index::Index;
use vj_ipc::{Call, Conflict, Entry, Event, Note, RpcError, SearchHit, Server, Status, SyncState};
use vj_model::{hash, path, Kind};
use vj_sync::{
    engine::{backoff, kind_for_path},
    Engine,
};
use vj_vault::{Vault, Watch};

/// How many matches a typed search returns. An empty one returns every file.
const SEARCH_LIMIT: usize = 100;
/// How long after a save the sync waits for the next one, so a burst of
/// edits (a list being dragged about) goes up together...
const SETTLE: Duration = Duration::from_millis(150);
/// ...but never longer than this after the first.
const SETTLE_MAX: Duration = Duration::from_secs(1);
/// What the loop reports to whoever hosts it: the CLI prints these, an app
/// can show them.
#[derive(Debug)]
pub enum Notice {
    /// A sync pass is starting; `Synced` or `Paused` follows when it ends.
    Syncing,
    Synced(vj_sync::SyncReport),
    Paused(String),
    WatcherUnavailable,
}
/// Serve IPC and sync until `shutdown` resolves (Ctrl-C for the CLI, app exit
/// for an embedding app).
pub async fn run(
    engine: &mut Engine,
    interval: u64,
    shutdown: impl std::future::Future<Output = ()>,
    notify: impl Fn(Notice),
) -> Result<()> {
    let mut shutdown = std::pin::pin!(shutdown);
    let mut ipc = Server::bind(engine.vault.state_dir())?;
    let mut watcher = match Watch::start(engine.vault.root()) {
        Ok(w) => Some(w),
        Err(_) => {
            notify(Notice::WatcherUnavailable);
            None
        }
    };
    let mut side = Side::open(engine)?;
    let mut nudges = Nudges::start(engine.api.clone(), engine.index.cursor()?);
    let mut pace = Pace::new(Duration::from_secs(interval), Instant::now());
    // Calls that came while syncing and need the engine, in order.
    let mut waiting = VecDeque::new();
    loop {
        while let Some(request) = waiting.pop_front() {
            let soon = saves(&request);
            if dispatch(engine, &ipc, request).await {
                pace.woken(soon, Instant::now());
            }
        }
        if pace.is_due(Instant::now()) {
            let before = images(&engine.index)?;
            let conflicts: BTreeSet<_> = engine
                .index
                .conflicts()?
                .into_iter()
                .map(|(p, _)| p)
                .collect();
            notify(Notice::Syncing);
            ipc.emit(Event::SyncStatus {
                state: SyncState::Syncing,
            });
            // What happened meanwhile, acted on once the sync is done.
            let mut saved = false;
            let mut woken = false;
            let mut nudged = 0;
            let mut changed = Changed::default();
            let result = {
                let mut sync = std::pin::pin!(engine.sync_once());
                loop {
                    tokio::select! {
                        r=&mut sync=>break r,
                        _=&mut shutdown=>return Ok(()),
                        request=ipc.next()=>if let Some(request)=request {
                            if request.is_cancelled() {
                                continue;
                            }
                            let soon = saves(&request);
                            match side.answer(&request.call) {
                                Some(result) => if finish(&ipc, request, result, false, true) {
                                    if soon { saved = true } else { woken = true }
                                },
                                None => waiting.push_back(request),
                            }
                        },
                        seq=nudges.next()=>nudged = nudged.max(seq),
                        paths=watch(&mut watcher)=>changed.add(paths),
                    }
                }
            };
            let synced = result.is_ok();
            match result {
                Ok(report) => {
                    notify(Notice::Synced(report));
                    pace.synced(Instant::now());
                    ipc.emit(Event::SyncStatus {
                        state: SyncState::Idle,
                    });
                }
                Err(error) => {
                    if error.downcast_ref::<ApiError>().is_some_and(|e| {
                        matches!(e, ApiError::Unauthorized | ApiError::CredentialStorage)
                    }) {
                        ipc.emit(Event::SyncStatus {
                            state: SyncState::Paused,
                        });
                        bail!("authorization lost; run vj login again");
                    }
                    // Notify before emitting SyncStatus::Paused so callers reacting
                    // to the IPC event (UI, tray) already see the error text.
                    notify(Notice::Paused(format!("{error:#}")));
                    pace.failed(Instant::now());
                    ipc.emit(Event::SyncStatus {
                        state: SyncState::Paused,
                    });
                }
            }
            for path in changed_paths(before, images(&engine.index)?) {
                ipc.emit(Event::FileChanged { path });
            }
            for (path, _) in engine.index.conflicts()? {
                if !conflicts.contains(&path) {
                    ipc.emit(Event::Conflict { path });
                }
            }
            let now = Instant::now();
            if saved {
                pace.woken(true, now);
            }
            if woken
                || nudged > engine.index.cursor()?
                || !changed.only_echoes(&mut engine.vault, &mut side.vault)
            {
                pace.wake(now);
            }
            if synced && saved && !pace.is_due(now) {
                ipc.emit(Event::SyncStatus {
                    state: SyncState::Queued,
                });
            }
            continue;
        }
        tokio::select! {
            _=&mut shutdown=>return Ok(()),
            _=tokio::time::sleep_until(pace.next())=>{},
            paths=watch(&mut watcher)=>{
                let mut changed = Changed::default();
                changed.add(paths);
                if !changed.only_echoes(&mut engine.vault, &mut side.vault) {
                    pace.wake(Instant::now());
                }
            },
            seq=nudges.next()=>if seq > engine.index.cursor()? {
                pace.wake(Instant::now());
            },
            request=ipc.next()=>if let Some(request)=request {
                let soon = saves(&request);
                if dispatch(engine,&ipc,request).await {
                    pace.woken(soon, Instant::now());
                }
            },
        }
    }
}

/// A save: its sync waits a moment for the next one.
fn saves(request: &vj_ipc::Incoming) -> bool {
    matches!(
        request.call,
        Call::WriteNote { .. } | Call::RetagNote { .. }
    )
}

/// What the watcher saw over a while.
#[derive(Default)]
struct Changed {
    paths: BTreeSet<String>,
    /// It saw something it couldn't name.
    unknown: bool,
}
impl Changed {
    fn add(&mut self, paths: Option<BTreeSet<String>>) {
        match paths {
            Some(paths) => self.paths.extend(paths),
            None => self.unknown = true,
        }
    }
    /// Whether everything seen was this daemon's own writes coming back,
    /// which need no sync for them.
    fn only_echoes(&self, engine: &mut Vault, side: &mut Vault) -> bool {
        !self.unknown
            && self.paths.iter().all(|path| match engine.read(path) {
                Ok(Some(bytes)) => engine.take_echo(path, &bytes) | side.take_echo(path, &bytes),
                _ => false,
            })
    }
}
async fn watch(watcher: &mut Option<Watch>) -> Option<BTreeSet<String>> {
    match watcher {
        Some(w) => w.changed().await,
        None => std::future::pending().await,
    }
}

/// The server's nudges, from a stream kept open on its own task: a change
/// on the server reaches this device within its stream's tick, and calls to
/// the daemon don't reopen it.
struct Nudges {
    receiver: tokio::sync::mpsc::Receiver<u64>,
    task: tokio::task::JoinHandle<()>,
}
impl Nudges {
    fn start(api: vj_api::Client, from: u64) -> Self {
        let (sender, receiver) = tokio::sync::mpsc::channel(8);
        let task = tokio::spawn(async move {
            let mut seen = from;
            let mut failures = 0;
            loop {
                let opened = Instant::now();
                match api.next_nudge(seen).await {
                    Ok(seq) => {
                        failures = 0;
                        seen = seen.max(seq);
                        if sender.send(seq).await.is_err() {
                            return;
                        }
                    }
                    // The server closes it every so often: open it again,
                    // unless it closes as soon as it opens.
                    Err(ApiError::StreamClosed) if opened.elapsed() > Duration::from_secs(1) => {
                        failures = 0;
                    }
                    Err(_) => {
                        tokio::time::sleep(backoff(failures)).await;
                        failures = (failures + 1).min(8);
                    }
                }
            }
        });
        Self { receiver, task }
    }
    async fn next(&mut self) -> u64 {
        match self.receiver.recv().await {
            Some(seq) => seq,
            None => std::future::pending().await,
        }
    }
}
impl Drop for Nudges {
    fn drop(&mut self) {
        self.task.abort();
    }
}

/// The vault and index again, for the app while the engine is syncing. Its
/// writes are an editor's, as far as the engine is concerned: the engine
/// already allows for a file changing under it mid-sync, and its next scan
/// takes the change up. Both run on one task, so neither sees the other
/// half-done.
struct Side {
    vault: Vault,
    index: Index,
}
impl Side {
    fn open(engine: &Engine) -> Result<Self> {
        Ok(Self {
            vault: Vault::open(engine.vault.root())?,
            index: Index::open(engine.vault.state_dir().join("index.sqlite"))?,
        })
    }
    /// What can be answered without the engine; None when it has to wait.
    fn answer(&mut self, call: &Call) -> Option<Result<(Value, bool)>> {
        if let Some(result) = answer_from_index(&self.index, call) {
            return Some(result.map(|value| (value, wakes_sync(call))));
        }
        match call {
            Call::ReadNote { path } => {
                // Fetching it from the server is the engine's.
                if self
                    .index
                    .by_path(path)
                    .ok()
                    .flatten()
                    .is_some_and(|f| f.state == vj_index::State::MetadataOnly)
                {
                    return None;
                }
                Some(
                    read_note(&self.vault, &self.index, path)
                        .and_then(|note| Ok((serde_json::to_value(note)?, false))),
                )
            }
            Call::WriteNote {
                path,
                content,
                if_hash,
            } => Some(
                write_text(
                    &mut self.vault,
                    &self.index,
                    path,
                    content,
                    if_hash.as_deref(),
                )
                .and_then(|path| {
                    // Index brand-new files straight away so the app sees them
                    // in `files` and an in-flight pull can call `make_way` on
                    // them. Existing rows stay untouched so `engine` still
                    // detects mid-sync disk edits against `local_hash`.
                    if self.index.by_path(&path)?.is_none() {
                        if let Some(kind) = kind_for_path(&path) {
                            let state = vj_sync::engine::new_state(&path, kind, content.as_bytes());
                            self.index.save_with_working(&state, content.as_bytes())?;
                        }
                    }
                    read_note(&self.vault, &self.index, &path)
                })
                .and_then(|note| Ok((serde_json::to_value(note)?, true))),
            ),
            Call::RetagNote { path, add, remove } => {
                let normalized = match text_path(path) {
                    Ok(p) => p,
                    Err(e) => return Some(Err(e)),
                };
                if self
                    .index
                    .by_path(&normalized)
                    .ok()
                    .flatten()
                    .is_some_and(|f| f.state == vj_index::State::MetadataOnly)
                {
                    return None; // the engine downloads it first
                }
                Some(
                    retag_note(&mut self.vault, &self.index, path, add, remove)
                        .and_then(|note| Ok((serde_json::to_value(note)?, true))),
                )
            }
            _ => None,
        }
    }
}

/// When the loop syncs next.
///
/// ```text
///   WAITING --interval over, or woken--> DUE --ok--> WAITING (a full interval)
///   DUE --failed--> BACKING_OFF (1 s, 2 s, 4 s, ... up to 256 s)
///   BACKING_OFF --backoff over, or woken--> DUE
/// ```
///
/// Being woken (a call, a file change, a server nudge) makes it due at once,
/// even mid-backoff; a save makes it due once saves pause (`SETTLE`, at most
/// `SETTLE_MAX` after the first). Only a successful sync resets the backoff.
struct Pace {
    interval: Duration,
    due: Instant,
    failures: u32,
    /// Since when saves have been settling, and when they'll have settled.
    settle: Option<(Instant, Instant)>,
}
impl Pace {
    fn new(interval: Duration, now: Instant) -> Self {
        Self {
            interval,
            due: now,
            failures: 0,
            settle: None,
        }
    }
    /// When the next sync starts.
    fn next(&self) -> Instant {
        self.settle
            .map_or(self.due, |(_, settled)| settled.min(self.due))
    }
    fn is_due(&self, now: Instant) -> bool {
        now >= self.next()
    }
    fn wake(&mut self, now: Instant) {
        self.due = now;
    }
    fn settle(&mut self, now: Instant) {
        let first = self.settle.map_or(now, |(first, _)| first);
        self.settle = Some((first, (now + SETTLE).min(first + SETTLE_MAX)));
    }
    /// Woken by a call: a save settles, anything else wakes.
    fn woken(&mut self, save: bool, now: Instant) {
        if save {
            self.settle(now)
        } else {
            self.wake(now)
        }
    }
    fn synced(&mut self, now: Instant) {
        self.failures = 0;
        self.settle = None;
        self.due = now + self.interval;
    }
    fn failed(&mut self, now: Instant) {
        self.settle = None;
        self.due = now + backoff(self.failures);
        self.failures = self.failures.saturating_add(1);
    }
}
async fn dispatch(engine: &mut Engine, ipc: &Server, request: vj_ipc::Incoming) -> bool {
    if request.is_cancelled() {
        return false;
    }
    let lazy_read = match &request.call {
        Call::ReadNote { path } | Call::AttachmentPath { path } => engine
            .index
            .by_path(path)
            .ok()
            .flatten()
            .is_some_and(|f| f.state == vj_index::State::MetadataOnly),
        _ => false,
    };
    let result = handle(engine, &request.call).await;
    finish(ipc, request, result, lazy_read, false)
}
/// Answer a call, telling the app what changed; true if it wants a sync.
fn finish(
    ipc: &Server,
    request: vj_ipc::Incoming,
    result: Result<(Value, bool)>,
    lazy_read: bool,
    syncing: bool,
) -> bool {
    match result {
        Ok((result, wake)) => {
            match &request.call {
                Call::WriteNote { path, .. }
                | Call::RetagNote { path, .. }
                | Call::DeleteNote { path, .. }
                | Call::RenameNote { path, .. }
                | Call::Download { path }
                | Call::Evict { path } => ipc.emit(Event::FileChanged { path: path.clone() }),
                Call::ReadNote { path } | Call::AttachmentPath { path } if lazy_read => {
                    ipc.emit(Event::FileChanged { path: path.clone() })
                }
                _ => {}
            }
            if wake && !syncing {
                ipc.emit(Event::SyncStatus {
                    state: SyncState::Queued,
                });
            }
            request.respond(Ok::<_, RpcError>(result));
            wake
        }
        Err(error) => {
            let error = error
                .downcast_ref::<RpcError>()
                .cloned()
                .unwrap_or_else(|| {
                    RpcError::new(
                        -32603,
                        "local operation failed; inspect daemon logs/recovery state",
                    )
                });
            request.respond(Err::<Value, _>(error));
            false
        }
    }
}
pub fn status(index: &Index) -> Result<Status> {
    let files = index.list()?;
    Ok(Status {
        cursor: index.cursor()?,
        files: files
            .iter()
            .filter(|f| f.state != vj_index::State::PendingDelete)
            .count(),
        queued: files.iter().filter(|f| f.state.is_queued()).count(),
        conflicts: index.conflicts()?.len(),
        metadata_only: files
            .iter()
            .filter(|f| f.state == vj_index::State::MetadataOnly)
            .count(),
    })
}
/// The calls only the index is needed for; None for any other.
fn answer_from_index(index: &Index, call: &Call) -> Option<Result<Value>> {
    let value = || -> Result<Value> {
        Ok(match call {
            Call::Status | Call::SyncNow => serde_json::to_value(status(index)?)?,
            Call::Files => serde_json::to_value(
                index
                    .list()?
                    .into_iter()
                    // Deleted here, and only waiting to tell the server.
                    .filter(|f| f.state != vj_index::State::PendingDelete)
                    .map(|f| Entry {
                        id: f.meta.id,
                        path: f.meta.path,
                        kind: f.meta.kind,
                        role: f.meta.role,
                        revision: f.meta.revision,
                        state: f.state.as_str().into(),
                        local: f.state != vj_index::State::MetadataOnly,
                        title: f.meta.title,
                        modified_at: f.meta.modified_at,
                    })
                    .collect::<Vec<_>>(),
            )?,
            Call::Conflicts => serde_json::to_value(
                index
                    .conflicts()?
                    .into_iter()
                    .map(|(path, original_id)| Conflict { path, original_id })
                    .collect::<Vec<_>>(),
            )?,
            Call::Search { query } => serde_json::to_value(
                index
                    .search_hits(query, SEARCH_LIMIT)
                    .map_err(|_| RpcError::new(422, "invalid search query"))?
                    .into_iter()
                    .map(|hit| SearchHit {
                        id: hit.id,
                        title: hit.title,
                        snippet: hit.snippet,
                        tags: hit.tags,
                        items: hit.items.map(|(left, all)| [left, all]),
                        item_note: hit.item_note,
                    })
                    .collect::<Vec<_>>(),
            )?,
            Call::Backlinks { target } => serde_json::to_value(index.backlinks(target)?)?,
            Call::GetFolders => serde_json::to_value(index.folder_picks()?)?,
            Call::GetHomePins => serde_json::to_value(index.home_pins()?.0)?,
            Call::GetCollections => serde_json::to_value(index.collections()?)?,
            _ => unreachable!(),
        })
    };
    matches!(
        call,
        Call::Status
            | Call::SyncNow
            | Call::Files
            | Call::Conflicts
            | Call::Search { .. }
            | Call::Backlinks { .. }
            | Call::GetFolders
            | Call::GetHomePins
            | Call::GetCollections
    )
    .then(value)
}
async fn handle(engine: &mut Engine, call: &Call) -> Result<(Value, bool)> {
    if let Some(result) = answer_from_index(&engine.index, call) {
        return Ok((result?, wakes_sync(call)));
    }
    let result = match call {
        Call::SetFolders { folders } => {
            engine
                .index
                .set_folder_picks(folders.clone())
                .map_err(|_| RpcError::new(422, "invalid folder picks"))?;
            serde_json::to_value(engine.index.folder_picks()?)?
        }
        Call::SetHomePins { pins } => serde_json::to_value(
            engine
                .index
                .set_home_pins(pins, true)
                .map_err(|_| RpcError::new(422, "invalid home pins"))?,
        )?,
        Call::CreateCollection {
            tag,
            name,
            colour,
            description,
            overview_note_id,
            hide_prefix,
        } => {
            let body = vj_model::collections::CreateCollection {
                tag: tag.clone(),
                name: name.clone(),
                colour: if colour.is_empty() {
                    "teal".into()
                } else {
                    colour.clone()
                },
                description: description.clone(),
                overview_note_id: *overview_note_id,
                hide_prefix: hide_prefix.clone(),
            };
            let created = engine
                .create_collection(&body)
                .await
                .map_err(collection_rpc_error)?;
            serde_json::to_value(created)?
        }
        Call::UpdateCollection {
            id,
            name,
            colour,
            description,
            overview_note_id,
            hide_prefix,
            is_archived,
        } => {
            let body = vj_model::collections::UpdateCollection {
                name: name.clone(),
                colour: colour.clone(),
                description: description.clone(),
                overview_note_id: *overview_note_id,
                hide_prefix: hide_prefix.clone(),
                is_archived: *is_archived,
            };
            let updated = engine
                .update_collection(&id.to_string(), &body)
                .await
                .map_err(collection_rpc_error)?;
            serde_json::to_value(updated)?
        }
        Call::DeleteCollection { id } => {
            engine
                .delete_collection(&id.to_string())
                .await
                .map_err(collection_rpc_error)?;
            serde_json::json!({"deleted": true})
        }
        Call::ShareCollection { id, username, role } => {
            let updated = engine
                .share_collection(&id.to_string(), username, role)
                .await
                .map_err(collection_rpc_error)?;
            serde_json::to_value(updated)?
        }
        Call::UnshareCollection { id, username } => {
            let updated = engine
                .unshare_collection(&id.to_string(), username)
                .await
                .map_err(collection_rpc_error)?;
            serde_json::to_value(updated)?
        }
        Call::FileShares { path } => {
            let id = shareable(&engine.index, path)?;
            let shares = engine.api.file_shares(&id).await;
            serde_json::to_value(shares.map_err(share_rpc_error)?)?
        }
        Call::ShareFile {
            path,
            username,
            role,
        } => {
            let id = shareable(&engine.index, path)?;
            let shares = engine.api.share_file(&id, username, role).await;
            serde_json::to_value(shares.map_err(share_rpc_error)?)?
        }
        Call::UnshareFile { path, username } => {
            let id = shareable(&engine.index, path)?;
            let shares = engine.api.unshare_file(&id, username).await;
            serde_json::to_value(shares.map_err(share_rpc_error)?)?
        }
        Call::Download { path } => serde_json::to_value(engine.download(path).await?)?,
        Call::Evict { path } => {
            engine.evict(path)?;
            serde_json::to_value(status(&engine.index)?)?
        }
        Call::ReadNote { path } => {
            if engine
                .index
                .by_path(path)?
                .is_some_and(|f| f.state == vj_index::State::MetadataOnly)
            {
                engine.download(path).await?;
            }
            serde_json::to_value(read_note(&engine.vault, &engine.index, path)?)?
        }
        Call::FileTags { path, add, remove } => {
            let path = path::normalize(path).map_err(|_| RpcError::new(422, "invalid path"))?;
            let file = engine
                .index
                .by_path(&path)?
                .ok_or_else(|| RpcError::new(404, "file not found"))?;
            if !matches!(file.meta.kind, Kind::Attachment | Kind::List) {
                return Err(RpcError::new(422, "a note's tags are in its text").into());
            }
            let meta = if add.is_empty() && remove.is_empty() {
                file.meta
            } else {
                engine.tag_file(&path, add, remove).await.map_err(|error| {
                    match error.downcast_ref::<ApiError>() {
                        Some(ApiError::Status(s)) if s.as_u16() == 403 => {
                            RpcError::new(403, "it's shared with you read-only")
                        }
                        Some(ApiError::Status(s)) if s.as_u16() == 422 => {
                            RpcError::new(422, "that isn't a tag")
                        }
                        _ => RpcError::new(503, "tagging needs a connection to the server"),
                    }
                })?
            };
            let own: Vec<String> = meta.tags;
            let from_notes = engine
                .index
                .inherited_tags(&meta.id.to_string())?
                .into_iter()
                .filter(|t| !own.iter().any(|o| o.to_lowercase() == t.to_lowercase()))
                .collect();
            serde_json::to_value(vj_ipc::FileTags {
                tags: own,
                from_notes,
            })?
        }
        Call::Related { path } => {
            let file = engine
                .index
                .by_path(path)?
                .ok_or_else(|| RpcError::new(404, "note not found"))?;
            if file.meta.kind != Kind::Note || file.meta.revision == 0 {
                // Not a note, or not on the server yet: nothing to compare.
                return Ok((serde_json::json!([]), false));
            }
            let related = engine
                .api
                .related(&file.meta.id.to_string())
                .await
                .map_err(|_| {
                    RpcError::new(503, "notes like this need a connection to the server")
                })?;
            serde_json::to_value(related.files)?
        }
        Call::NewAttachment { name } => {
            engine.scan()?;
            let name = name.rsplit(['/', '\\']).next().unwrap_or("").trim();
            let first = path::normalize(&format!("{}/{name}", vj_sync::engine::NOTES))
                .map_err(|_| RpcError::new(422, "that name can't be used"))?;
            if kind_for_path(&first) != Some(Kind::Attachment) {
                return Err(RpcError::new(422, "only images and PDFs can be attached").into());
            }
            let (stem, ext) = first.rsplit_once('.').unwrap_or((&first, ""));
            let mut candidate = first.clone();
            let mut n = 2;
            while engine.index.by_path(&candidate)?.is_some()
                || engine.vault.resolve(&candidate)?.exists()
            {
                if n > 999 {
                    return Err(RpcError::new(409, "too many files with that name").into());
                }
                candidate = format!("{stem} {n}.{ext}");
                n += 1;
            }
            let file = engine.vault.resolve(&candidate)?;
            serde_json::json!({ "path": candidate, "file": file })
        }
        Call::AttachmentPath { path } => {
            let path = path::normalize(path).map_err(|_| RpcError::new(422, "invalid path"))?;
            if kind_for_path(&path) != Some(Kind::Attachment) {
                return Err(RpcError::new(422, "not an attachment").into());
            }
            match engine.index.by_path(&path)? {
                None => return Err(RpcError::new(404, "attachment not found").into()),
                Some(f) if f.state == vj_index::State::MetadataOnly => {
                    engine.download(&path).await?;
                }
                Some(_) => {}
            }
            let full = engine.vault.resolve(&path)?;
            if !full.is_file() {
                return Err(RpcError::new(404, "attachment not found").into());
            }
            serde_json::to_value(full)?
        }
        Call::WriteNote {
            path,
            content,
            if_hash,
        } => {
            engine.scan()?;
            let path = write_text(
                &mut engine.vault,
                &engine.index,
                path,
                content,
                if_hash.as_deref(),
            )?;
            engine.scan()?;
            serde_json::to_value(read_note(&engine.vault, &engine.index, &path)?)?
        }
        Call::DeleteNote { path, if_hash } => {
            engine.scan()?;
            delete_note(engine, path, if_hash)?;
            serde_json::json!({"deleted": true})
        }
        Call::RenameNote { path, name } => {
            engine.scan()?;
            let path = rename_note(engine, path, name)?;
            serde_json::to_value(read_note(&engine.vault, &engine.index, &path)?)?
        }
        Call::RetagNote { path, add, remove } => {
            engine.scan()?;
            let path = text_path(path)?;
            if engine
                .index
                .by_path(&path)?
                .is_some_and(|f| f.state == vj_index::State::MetadataOnly)
            {
                engine.download(&path).await?;
            }
            let note = retag_note(&mut engine.vault, &engine.index, &path, add, remove)?;
            engine.scan()?;
            serde_json::to_value(note)?
        }
        Call::Status
        | Call::SyncNow
        | Call::Files
        | Call::Conflicts
        | Call::Search { .. }
        | Call::Backlinks { .. }
        | Call::GetFolders
        | Call::GetHomePins
        | Call::GetCollections => unreachable!("answered from the index"),
        Call::Subscribe => {
            return Err(RpcError::new(-32601, "subscribe is a transport operation").into())
        }
    };
    Ok((result, wakes_sync(call)))
}
fn collection_rpc_error(error: anyhow::Error) -> anyhow::Error {
    match error.downcast_ref::<ApiError>() {
        Some(ApiError::Status(s)) if s.as_u16() == 403 => {
            RpcError::new(403, "only the owner can change this collection").into()
        }
        Some(ApiError::Status(s)) if s.as_u16() == 404 => {
            RpcError::new(404, "collection not found").into()
        }
        Some(ApiError::Status(s)) if s.as_u16() == 422 => {
            RpcError::new(422, "invalid collection settings or duplicate tag").into()
        }
        _ => RpcError::new(503, "collections need a connection to the server").into(),
    }
}

/// The ID of a list this person can share: their own, on the server.
fn shareable(index: &Index, path: &str) -> Result<String> {
    let file = index
        .by_path(path)?
        .filter(|f| f.state != vj_index::State::PendingDelete)
        .ok_or_else(|| RpcError::new(404, "list not found"))?;
    if file.meta.kind != Kind::List {
        return Err(RpcError::new(422, "only lists are shared on their own").into());
    }
    if file.meta.revision == 0 {
        return Err(RpcError::new(503, "it hasn't synced yet; try again once it has").into());
    }
    if file.meta.role != vj_model::Role::Owner {
        return Err(RpcError::new(403, "only its owner can share it").into());
    }
    Ok(file.meta.id.to_string())
}
fn share_rpc_error(error: ApiError) -> anyhow::Error {
    match error {
        ApiError::Status(s) if s.as_u16() == 403 => {
            RpcError::new(403, "only its owner can share it")
        }
        ApiError::Status(s) if s.as_u16() == 422 => RpcError::new(
            422,
            "nobody to share with has that username (they need to have signed in to vJournal once)",
        ),
        _ => RpcError::new(503, "sharing needs a connection to the server"),
    }
    .into()
}

fn wakes_sync(call: &Call) -> bool {
    matches!(
        call,
        Call::SyncNow
            | Call::WriteNote { .. }
            | Call::RetagNote { .. }
            | Call::DeleteNote { .. }
            | Call::RenameNote { .. }
            | Call::SetFolders { .. }
            | Call::SetHomePins { .. }
            | Call::ShareCollection { .. }
            | Call::UnshareCollection { .. }
            | Call::Download { .. }
            | Call::Evict { .. }
    )
}

fn text_path(raw: &str) -> Result<String> {
    let path = path::normalize(raw).map_err(|_| RpcError::new(422, "invalid note path"))?;
    if !matches!(kind_for_path(&path), Some(Kind::Note | Kind::List)) {
        return Err(RpcError::new(422, "only markdown/list text can be edited").into());
    }
    Ok(path)
}
/// Check a save and make it, if the file is still what the app read
/// (`if_hash`; None for a new file). Returns the normalized path.
fn write_text(
    vault: &mut Vault,
    index: &Index,
    path: &str,
    content: &str,
    if_hash: Option<&str>,
) -> Result<String> {
    write_text_checked(vault, index, path, content, if_hash, true)
}
/// `write_text`, with the note's frontmatter held to strict YAML only when
/// `strict`: a retag leaves frontmatter that was already outside it alone
/// (the server reads it, and filing must work on it as it does there).
fn write_text_checked(
    vault: &mut Vault,
    index: &Index,
    path: &str,
    content: &str,
    if_hash: Option<&str>,
    strict: bool,
) -> Result<String> {
    let path = text_path(path)?;
    if content.len() > vj_ipc::MAX_NOTE_BYTES {
        return Err(RpcError::new(413, "note exceeds 2,000,000 byte app editing limit").into());
    }
    if kind_for_path(&path) == Some(Kind::List) {
        vj_model::list::List::parse_with_missing_ids(content, true)
            .map_err(|_| RpcError::new(422, "invalid list"))?;
    } else if strict {
        vj_model::note::parse(content)
            .map_err(|_| RpcError::new(422, "invalid note frontmatter"))?;
    }
    if let Some(file) = index.by_path(&path)? {
        if file.state == vj_index::State::MetadataOnly {
            return Err(
                RpcError::new(409, "download/read this existing note before editing").into(),
            );
        }
        if !file.meta.role.can_write() {
            return Err(RpcError::new(403, "note is read-only").into());
        }
        if file.meta.path != path && !vault.same_file(&file.meta.path, &path)? {
            return Err(RpcError::new(422, "portable path collision").into());
        }
    }
    let current = vault.read(&path)?;
    let matches = match (&current, if_hash) {
        (None, None) => true,
        (Some(bytes), Some(expected)) => hash(bytes) == expected,
        _ => false,
    };
    if !matches {
        return Err(RpcError::new(
            409,
            "note changed; re-read before writing (buffer retained)",
        )
        .into());
    }
    vault.write(&path, content.as_bytes())?;
    Ok(path)
}
/// Delete a note or list, if it's still what the app read (`if_hash`): words
/// from another device are never deleted unseen.
fn delete_note(engine: &mut Engine, path: &str, if_hash: &str) -> Result<()> {
    let path = text_path(path)?;
    let file = engine
        .index
        .by_path(&path)?
        .filter(|f| f.state != vj_index::State::PendingDelete)
        .ok_or_else(|| RpcError::new(404, "note not found"))?;
    // The server refuses anyone else's, and the sync would bring it back. One
    // it hasn't seen yet was made here, whatever its role says until then.
    if file.meta.revision > 0 && file.meta.role != vj_model::Role::Owner {
        return Err(RpcError::new(403, "only its owner can delete it").into());
    }
    if file.state == vj_index::State::MetadataOnly {
        return Err(RpcError::new(409, "download/read this note before deleting it").into());
    }
    let current = engine.vault.read(&path)?;
    if current.as_deref().map(hash).as_deref() != Some(if_hash) {
        return Err(RpcError::new(409, "note changed; re-read before deleting").into());
    }
    engine.delete(&path)
}
/// Rename a note in the folder it's in. Returns its new path.
fn rename_note(engine: &mut Engine, path: &str, name: &str) -> Result<String> {
    let path = text_path(path)?;
    if kind_for_path(&path) != Some(Kind::Note) {
        return Err(RpcError::new(422, "a list's name is its title").into());
    }
    let file = engine
        .index
        .by_path(&path)?
        .filter(|f| f.state != vj_index::State::PendingDelete)
        .ok_or_else(|| RpcError::new(404, "note not found"))?;
    if file.meta.revision > 0 && file.meta.role != vj_model::Role::Owner {
        return Err(RpcError::new(403, "only its owner can rename it").into());
    }
    if file.state == vj_index::State::MetadataOnly {
        return Err(RpcError::new(409, "download/read this note before renaming it").into());
    }
    let bad = || RpcError::new(422, "that name can't be used");
    let name = name.trim();
    let stem = match name.len().checked_sub(3).and_then(|at| name.get(at..)) {
        Some(end) if end.eq_ignore_ascii_case(".md") => name[..name.len() - 3].trim(),
        _ => name,
    };
    let folder = file.meta.path.rsplit_once('/').map_or("", |(dir, _)| dir);
    let at = |stem: &str| {
        let path = if folder.is_empty() {
            format!("{stem}.md")
        } else {
            format!("{folder}/{stem}.md")
        };
        // The server takes only names every platform can hold.
        path::normalize_for(&path, true)
    };
    // 240: room for a number and .md in the 255 bytes a file name can have.
    if stem.is_empty() || stem.len() > 240 || stem.contains(['/', '\\']) {
        return Err(bad().into());
    }
    let wanted = at(stem).map_err(|_| bad())?;
    if vj_vault::ignored(std::path::Path::new(&wanted)) {
        return Err(bad().into());
    }
    if wanted == file.meta.path {
        return Ok(wanted);
    }
    // Names are unique per person, in any folder: the first free one, as the
    // server's (names.free_name), which has the last word when it syncs.
    let last = |p: &str| p.rsplit('/').next().unwrap_or(p).to_lowercase();
    let taken: BTreeSet<String> = engine
        .index
        .list()?
        .into_iter()
        .filter(|f| f.meta.id != file.meta.id)
        .filter(|f| f.meta.role == vj_model::Role::Owner || f.meta.revision == 0)
        .map(|f| last(&f.meta.path))
        .collect();
    let (base, mut n) = match stem.rsplit_once(' ') {
        Some((base, n)) if !base.trim().is_empty() => match n.parse::<u32>() {
            Ok(n) => (base, n.saturating_add(1)),
            Err(_) => (stem, 2),
        },
        _ => (stem, 2),
    };
    let mut new = wanted;
    while taken.contains(&last(&new))
        || (engine.vault.resolve(&new)?.exists()
            && !engine.vault.same_file(&new, &file.meta.path)?)
    {
        new = at(&format!("{base} {n}")).map_err(|_| bad())?;
        n = n.checked_add(1).ok_or_else(bad)?;
    }
    engine.rename(&file.meta.path, &new)?;
    Ok(new)
}
/// Retag a note's text and save it from the exact bytes read, so an edit
/// made in between is never overwritten (the save fails with 409 instead).
fn retag_note(
    vault: &mut Vault,
    index: &Index,
    path: &str,
    add: &[String],
    remove: &[String],
) -> Result<Note> {
    let path = text_path(path)?;
    if kind_for_path(&path) != Some(Kind::Note) {
        return Err(RpcError::new(422, "only a note's text holds its tags").into());
    }
    let note = read_note(vault, index, &path)?;
    if note.readonly {
        return Err(RpcError::new(403, "it's shared with you read-only").into());
    }
    let add: Vec<&str> = add.iter().map(String::as_str).collect();
    let remove: Vec<&str> = remove.iter().map(String::as_str).collect();
    let content = vj_model::retag::retag(&note.content, &add, &remove)
        .map_err(|e| RpcError::new(422, e.to_string()))?;
    // Frontmatter retag can't rewrite safely keeps its tags: say so rather
    // than report a note taken out that isn't (collections.remove_from_collection).
    let gone: BTreeSet<String> = remove
        .iter()
        .map(|r| vj_model::retag::remove_key(r))
        .collect();
    if let Some(left) = vj_model::note::references(&content)
        .tags
        .into_iter()
        .find(|t| gone.contains(&vj_model::retag::key(t)))
    {
        return Err(RpcError::new(
            422,
            format!("Couldn't take #{left} out of {path} safely. Edit the note to remove it."),
        )
        .into());
    }
    if content == note.content {
        return Ok(note);
    }
    // Strict YAML only if it was before: retag doesn't make it worse, and a
    // note the server reads (and files) must file here too.
    let strict = vj_model::note::parse(&note.content).is_ok();
    let path = write_text_checked(vault, index, &path, &content, Some(&note.hash), strict)?;
    read_note(vault, index, &path)
}
fn read_note(vault: &Vault, index: &Index, path: &str) -> Result<Note> {
    let path = text_path(path)?;
    let bytes = vault
        .read(&path)?
        .ok_or_else(|| RpcError::new(404, "note not found"))?;
    if bytes.len() > vj_ipc::MAX_NOTE_BYTES {
        return Err(RpcError::new(413, "note exceeds app editing limit").into());
    }
    let hash = hash(&bytes);
    let content = String::from_utf8(bytes).map_err(|_| RpcError::new(422, "note is not UTF-8"))?;
    let readonly = index
        .by_path(&path)?
        .is_some_and(|f| !f.meta.role.can_write());
    Ok(Note {
        path,
        content,
        hash,
        readonly,
    })
}
type Images = BTreeMap<String, (String, u64, String)>;
fn images(index: &Index) -> Result<Images> {
    Ok(index
        .list()?
        .into_iter()
        .map(|f| {
            (
                f.meta.path,
                (f.local_hash, f.meta.version, f.state.as_str().into()),
            )
        })
        .collect())
}
fn changed_paths(before: Images, after: Images) -> Vec<String> {
    before
        .keys()
        .chain(after.keys())
        .filter(|p| before.get(*p) != after.get(*p))
        .cloned()
        .collect::<BTreeSet<_>>()
        .into_iter()
        .collect()
}
#[cfg(test)]
mod tests {
    use super::*;
    fn engine() -> (tempfile::TempDir, Engine) {
        let dir = tempfile::tempdir().unwrap();
        let e = Engine::open(
            dir.path(),
            vj_api::Client::new("http://127.0.0.1:8788", None).unwrap(),
            "test",
        )
        .unwrap();
        (dir, e)
    }
    async fn write(e: &mut Engine, path: &str, body: &str, hash: Option<String>) -> Result<Note> {
        let (value, _) = handle(
            e,
            &Call::WriteNote {
                path: path.into(),
                content: body.into(),
                if_hash: hash,
            },
        )
        .await?;
        Ok(serde_json::from_value(value)?)
    }
    #[tokio::test]
    async fn create_read_cas_and_working_index() {
        let (_dir, mut e) = engine();
        let note = write(&mut e, "N.md", "é\r\nlocalword [[Ref]]", None)
            .await
            .unwrap();
        assert_eq!(read_note(&e.vault, &e.index, "N.md").unwrap(), note);
        assert_eq!(e.index.search("localword").unwrap().len(), 1);
        assert_eq!(e.index.backlinks("Ref").unwrap().len(), 1);
        let updated = write(&mut e, "N.md", "updated", Some(note.hash.clone()))
            .await
            .unwrap();
        let error = write(&mut e, "N.md", "stale", Some(note.hash))
            .await
            .unwrap_err();
        assert_eq!(error.downcast_ref::<RpcError>().unwrap().code, 409);
        assert_eq!(read_note(&e.vault, &e.index, "N.md").unwrap(), updated);
        assert!(write(&mut e, "N.md", "blind overwrite", None)
            .await
            .is_err());
    }
    #[tokio::test]
    async fn deletes_only_what_was_read_and_only_your_own() {
        let (_dir, mut e) = engine();
        let code =
            |r: Result<(Value, bool)>| r.unwrap_err().downcast_ref::<RpcError>().unwrap().code;
        let call = |if_hash: &str| Call::DeleteNote {
            path: "N.md".into(),
            if_hash: if_hash.into(),
        };
        assert_eq!(code(handle(&mut e, &call("x")).await), 404);
        let old = write(&mut e, "N.md", "old", None).await.unwrap();
        let new = write(&mut e, "N.md", "new", Some(old.hash.clone()))
            .await
            .unwrap();
        assert_eq!(code(handle(&mut e, &call(&old.hash)).await), 409);
        let mut file = e.index.by_path("N.md").unwrap().unwrap();
        file.meta.revision = 1;
        for role in [vj_model::Role::Write, vj_model::Role::Read] {
            file.meta.role = role;
            e.index.save(&file).unwrap();
            assert_eq!(code(handle(&mut e, &call(&new.hash)).await), 403);
        }
        assert_eq!(e.vault.read("N.md").unwrap().unwrap(), b"new");
        file.meta.role = vj_model::Role::Owner;
        e.index.save(&file).unwrap();
        let (_, wake) = handle(&mut e, &call(&new.hash)).await.unwrap();
        assert!(wake);
        assert!(e.vault.read("N.md").unwrap().is_none());
        let (files, _) = handle(&mut e, &Call::Files).await.unwrap();
        assert_eq!(files, serde_json::json!([]));
        // A copy of what it said stays in local recovery.
        assert_eq!(e.vault.staged(&new.hash).unwrap(), b"new");
        // One the server hasn't seen yet is yours to delete too.
        let fresh = write(&mut e, "Fresh.md", "oops", None).await.unwrap();
        let call = Call::DeleteNote {
            path: "Fresh.md".into(),
            if_hash: fresh.hash,
        };
        handle(&mut e, &call).await.unwrap();
        assert!(e.index.by_path("Fresh.md").unwrap().is_none());
    }
    #[tokio::test]
    async fn renames_only_your_own_and_never_over_another() {
        let (_dir, mut e) = engine();
        let code =
            |r: Result<(Value, bool)>| r.unwrap_err().downcast_ref::<RpcError>().unwrap().code;
        let call = |path: &str, name: &str| Call::RenameNote {
            path: path.into(),
            name: name.into(),
        };
        write(&mut e, "Notes/A.md", "", None).await.unwrap();
        write(&mut e, "Notes/Plan.md", "", None).await.unwrap();
        let id = e.index.by_path("Notes/A.md").unwrap().unwrap().meta.id;
        assert_eq!(code(handle(&mut e, &call("Notes/No.md", "X")).await), 404);
        for bad in ["", " ", ".md", "a/b", "a\\b", "../x", ".x", "what?", "con"] {
            assert_eq!(
                code(handle(&mut e, &call("Notes/A.md", bad)).await),
                422,
                "{bad}"
            );
        }
        let mut now = "Notes/A.md".to_string();
        // Taken gets a number, whatever its case; its own name in another
        // case is free, and .md can be typed or not.
        for (name, path) in [
            ("plan", "Notes/plan 2.md"),
            ("PLAN 2.md", "Notes/PLAN 2.md"),
            ("Garden", "Notes/Garden.md"),
            ("Garden", "Notes/Garden.md"),
        ] {
            let (value, wake) = handle(&mut e, &call(&now, name)).await.unwrap();
            assert!(wake);
            now = serde_json::from_value::<Note>(value).unwrap().path;
            assert_eq!(now, path);
            assert_eq!(e.index.by_path(path).unwrap().unwrap().meta.id, id);
        }
        assert_eq!(
            e.vault.scan().unwrap(),
            vec!["Notes/Garden.md", "Notes/Plan.md"]
        );
        let mut file = e.index.by_path("Notes/Garden.md").unwrap().unwrap();
        file.meta.revision = 1;
        file.meta.role = vj_model::Role::Write;
        e.index.save(&file).unwrap();
        assert_eq!(
            code(handle(&mut e, &call("Notes/Garden.md", "Mine")).await),
            403
        );
    }
    #[tokio::test]
    async fn read_only_and_case_collision_fail_before_write() {
        let (_dir, mut e) = engine();
        let note = write(&mut e, "N.md", "base", None).await.unwrap();
        assert!(write(&mut e, "n.md", "new", None).await.is_err());
        assert_eq!(e.vault.scan().unwrap(), vec!["N.md"]);
        let mut file = e.index.by_path("N.md").unwrap().unwrap();
        file.meta.role = vj_model::Role::Read;
        e.index.save(&file).unwrap();
        let error = write(&mut e, "N.md", "forbidden", Some(note.hash))
            .await
            .unwrap_err();
        assert_eq!(error.downcast_ref::<RpcError>().unwrap().code, 403);
        assert_eq!(e.vault.read("N.md").unwrap().unwrap(), b"base");
    }
    #[tokio::test]
    async fn invalid_paths_lists_and_large_text_never_write() {
        let (_dir, mut e) = engine();
        for path in ["../escape.md", ".vj/private.md", "photo.png"] {
            assert!(write(&mut e, path, "bad", None).await.is_err());
        }
        assert!(write(&mut e, "Bad.list", "not a valid list", None)
            .await
            .is_err());
        assert!(write(
            &mut e,
            "Large.md",
            &"x".repeat(vj_ipc::MAX_NOTE_BYTES + 1),
            None
        )
        .await
        .is_err());
        assert!(e.vault.scan().unwrap().is_empty());
    }
    #[tokio::test]
    async fn read_rejects_invalid_utf8_without_loss() {
        let (_dir, mut e) = engine();
        e.vault.write("Raw.md", b"\xff").unwrap();
        assert!(read_note(&e.vault, &e.index, "Raw.md").is_err());
        assert_eq!(e.vault.read("Raw.md").unwrap().unwrap(), b"\xff");
    }
    #[tokio::test]
    async fn sync_now_is_queued_ack_and_events_include_moves() {
        let (_dir, mut e) = engine();
        let (_, wake) = handle(&mut e, &Call::SyncNow).await.unwrap();
        assert!(wake);
        assert!(wakes_sync(&Call::Evict {
            path: "N.md".into()
        }));
        assert!(wakes_sync(&Call::SetFolders {
            folders: Some(vec![])
        }));
        assert!(wakes_sync(&Call::SetHomePins { pins: vec![] }));
        assert!(!wakes_sync(&Call::GetHomePins));
        assert!(!wakes_sync(&Call::Status));
        assert_eq!(
            changed_paths(
                BTreeMap::from([("Old.md".into(), ("hash".into(), 1, "clean".into()))]),
                BTreeMap::from([("New.md".into(), ("hash".into(), 2, "clean".into()))])
            ),
            vec!["New.md", "Old.md"]
        );
    }
    #[tokio::test]
    async fn home_pins_are_kept_for_the_next_sync() {
        let (_dir, mut e) = engine();
        let (value, _) = handle(&mut e, &Call::GetHomePins).await.unwrap();
        assert_eq!(value, serde_json::json!(["today"]));
        let id = uuid::Uuid::new_v4().to_string();
        let (value, wake) = handle(
            &mut e,
            &Call::SetHomePins {
                pins: vec![id.clone(), "today".into(), id.clone()],
            },
        )
        .await
        .unwrap();
        assert!(wake);
        assert_eq!(value, serde_json::json!([id, "today"]));
        assert!(e.index.home_pins().unwrap().1, "still to send");
        let error = handle(
            &mut e,
            &Call::SetHomePins {
                pins: vec!["tomorrow".into()],
            },
        )
        .await
        .unwrap_err();
        assert_eq!(error.downcast_ref::<RpcError>().unwrap().code, 422);
    }
    #[test]
    fn pace_backs_off_until_a_sync_succeeds_or_it_is_woken() {
        let interval = Duration::from_secs(300);
        let now = Instant::now();
        let mut pace = Pace::new(interval, now);
        assert!(pace.is_due(now));
        pace.failed(now);
        pace.failed(now);
        assert_eq!(pace.due - now, backoff(1));
        assert!(!pace.is_due(now));
        pace.wake(now);
        assert!(pace.is_due(now));
        pace.failed(now);
        assert_eq!(pace.due - now, backoff(2), "waking keeps the backoff");
        pace.synced(now);
        assert_eq!(pace.due - now, interval);
        pace.failed(now);
        assert_eq!(pace.due - now, backoff(0));
    }
    #[test]
    fn saves_settle_before_their_sync_but_not_forever() {
        let now = Instant::now();
        let ms = Duration::from_millis;
        let mut pace = Pace::new(Duration::from_secs(300), now);
        pace.synced(now);
        pace.woken(true, now);
        assert_eq!(pace.next(), now + SETTLE);
        pace.woken(true, now + ms(100));
        assert_eq!(
            pace.next(),
            now + ms(100) + SETTLE,
            "another save waits again"
        );
        for n in 2..20 {
            pace.woken(true, now + ms(100 * n));
        }
        assert_eq!(pace.next(), now + SETTLE_MAX, "but only so long");
        pace.woken(false, now + ms(50));
        assert_eq!(pace.next(), now + ms(50), "anything else wakes it at once");
        pace.synced(now + SETTLE_MAX);
        assert_eq!(pace.next(), now + SETTLE_MAX + Duration::from_secs(300));
        pace.failed(now);
        pace.woken(true, now);
        assert_eq!(
            pace.next(),
            now + SETTLE,
            "a save doesn't wait out a backoff"
        );
    }
    #[tokio::test]
    async fn metadata_only_create_attempt_never_installs_a_fake_base() {
        let (_dir, mut e) = engine();
        let meta = vj_model::FileMeta {
            title: Some("Remote".into()),
            id: uuid::Uuid::new_v4(),
            path: "N.md".into(),
            version: 1,
            kind: Kind::Note,
            revision: 1,
            content_hash: hash(b"remote"),
            modified_at: 0,
            role: vj_model::Role::Owner,
            deleted: false,
            tags: Vec::new(),
        };
        e.index.save_metadata(&meta).unwrap();
        let error = write(&mut e, "N.md", "must not create over remote", None)
            .await
            .unwrap_err();
        assert_eq!(error.downcast_ref::<RpcError>().unwrap().code, 409);
        assert!(e.vault.read("N.md").unwrap().is_none());
    }
    #[tokio::test]
    async fn attachment_path_is_for_the_shell_and_only_for_attachments() {
        let (dir, mut e) = engine();
        e.vault.write("Trips/beach.png", b"\x89PNG").unwrap();
        e.scan().unwrap();
        let code =
            |r: Result<(Value, bool)>| r.unwrap_err().downcast_ref::<RpcError>().unwrap().code;
        let call = |path: &str| Call::AttachmentPath { path: path.into() };
        let (value, _) = handle(&mut e, &call("Trips/beach.png")).await.unwrap();
        let found: std::path::PathBuf = serde_json::from_value(value).unwrap();
        assert_eq!(std::fs::read(&found).unwrap(), b"\x89PNG");
        assert!(found.starts_with(dir.path()));
        assert_eq!(code(handle(&mut e, &call("Trips/missing.png")).await), 404);
        write(&mut e, "N.md", "note", None).await.unwrap();
        assert_eq!(code(handle(&mut e, &call("N.md")).await), 422);
        assert_eq!(code(handle(&mut e, &call("../outside.png")).await), 422);
    }
    #[tokio::test]
    async fn file_tags_are_its_own_and_its_notes() {
        let (_dir, mut e) = engine();
        e.vault.write("beach.png", b"\x89PNG").unwrap();
        e.scan().unwrap();
        let mut pic = e.index.by_path("beach.png").unwrap().unwrap();
        pic.meta.tags = vec!["Summer".into()];
        e.index.save(&pic).unwrap();
        write(&mut e, "Trip.md", "#travel #summer ![[beach.png]]", None)
            .await
            .unwrap();
        let call = |path: &str| Call::FileTags {
            path: path.into(),
            add: vec![],
            remove: vec![],
        };
        let (value, _) = handle(&mut e, &call("beach.png")).await.unwrap();
        let tags: vj_ipc::FileTags = serde_json::from_value(value).unwrap();
        assert_eq!(tags.tags, vec!["Summer".to_string()]);
        assert_eq!(tags.from_notes, vec!["travel".to_string()]);
        let error = handle(&mut e, &call("Trip.md")).await.unwrap_err();
        assert_eq!(error.downcast_ref::<RpcError>().unwrap().code, 422);
    }
    #[tokio::test]
    async fn retag_note_files_a_note_in_and_out_offline() {
        let (_dir, mut e) = engine();
        write(&mut e, "Plan.md", "Body #cpu\n", None).await.unwrap();
        let call = |add: &[&str], remove: &[&str]| Call::RetagNote {
            path: "Plan.md".into(),
            add: add.iter().map(|s| s.to_string()).collect(),
            remove: remove.iter().map(|s| s.to_string()).collect(),
        };
        let (value, wake) = handle(&mut e, &call(&["vfitness/spec"], &[]))
            .await
            .unwrap();
        assert!(wake, "the save syncs");
        let note: Note = serde_json::from_value(value).unwrap();
        assert_eq!(
            note.content,
            "---\ntags:\n  - vfitness/spec\n---\nBody #cpu\n"
        );
        let hits = e.index.search_hits("", 10).unwrap();
        let tags = &hits.iter().find(|h| h.title.contains("Plan")).unwrap().tags;
        assert!(tags.iter().any(|t| t == "vfitness/spec"), "{tags:?}");
        let (value, _) = handle(&mut e, &call(&[], &["vfitness/spec", "cpu"]))
            .await
            .unwrap();
        let note: Note = serde_json::from_value(value).unwrap();
        assert_eq!(note.content, "Body \n");
        let code =
            |r: Result<(Value, bool)>| r.unwrap_err().downcast_ref::<RpcError>().unwrap().code;
        assert_eq!(code(handle(&mut e, &call(&["two words"], &[])).await), 422);
        let list = Call::RetagNote {
            path: "Groceries.list".into(),
            add: vec!["x".into()],
            remove: vec![],
        };
        assert_eq!(code(handle(&mut e, &list).await), 422);

        // Frontmatter strict YAML refuses but the server reads: filed in
        // the body, and saved.
        write(&mut e, "Odd.md", "---\ntitle: A: B\n---\nBody\n", None)
            .await
            .unwrap_err();
        std::fs::write(
            e.vault.resolve("Odd.md").unwrap(),
            "---\ntitle: A: B\n---\nBody\n",
        )
        .unwrap();
        e.scan().unwrap();
        let odd = |add: &[&str], remove: &[&str]| Call::RetagNote {
            path: "Odd.md".into(),
            add: add.iter().map(|s| s.to_string()).collect(),
            remove: remove.iter().map(|s| s.to_string()).collect(),
        };
        let (value, _) = handle(&mut e, &odd(&["vfitness"], &[])).await.unwrap();
        let note: Note = serde_json::from_value(value).unwrap();
        assert_eq!(
            note.content,
            "---\ntitle: A: B\ntags:\n  - vfitness\n---\nBody\n"
        );
        // A frontmatter tag that isn't a #tag still comes out.
        std::fs::write(
            e.vault.resolve("Odd.md").unwrap(),
            "---\ntags: [v1.0]\n---\nBody\n",
        )
        .unwrap();
        e.scan().unwrap();
        let (value, _) = handle(&mut e, &odd(&[], &["v1.0"])).await.unwrap();
        let note: Note = serde_json::from_value(value).unwrap();
        assert_eq!(note.content, "Body\n");
        // A tag retag can't take out safely is an error, not a quiet no-op.
        let stuck = "---\ntags:\n  - a\n# why\n  - b\n---\nBody\n";
        std::fs::write(e.vault.resolve("Odd.md").unwrap(), stuck).unwrap();
        e.scan().unwrap();
        assert_eq!(code(handle(&mut e, &odd(&[], &["a"])).await), 422);
        assert_eq!(
            std::fs::read_to_string(e.vault.resolve("Odd.md").unwrap()).unwrap(),
            stuck
        );
    }
    #[tokio::test]
    async fn search_hits_flag_item_notes() {
        let (_dir, mut e) = engine();
        write(
            &mut e,
            "Tent.md",
            "---\nlist: \"[[Camping trip]]\"\n---\nPoles\n",
            None,
        )
        .await
        .unwrap();
        write(&mut e, "Plan.md", "Body\n", None).await.unwrap();
        let hits = e.index.search_hits("", 10).unwrap();
        let flag = |name: &str| {
            hits.iter()
                .find(|h| h.title.contains(name))
                .unwrap()
                .item_note
        };
        assert!(flag("Tent"));
        assert!(!flag("Plan"));
    }
    #[tokio::test]
    async fn new_attachments_get_a_free_name_in_notes() {
        let (dir, mut e) = engine();
        let call = |name: &str| Call::NewAttachment { name: name.into() };
        let (value, _) = handle(&mut e, &call("beach.jpg")).await.unwrap();
        assert_eq!(value["path"], "Notes/beach.jpg");
        assert!(std::path::Path::new(value["file"].as_str().unwrap()).starts_with(dir.path()));
        e.vault.write("Notes/beach.jpg", b"x").unwrap();
        e.vault.write("Notes/Beach 2.jpg", b"x").unwrap();
        e.scan().unwrap();
        let (value, _) = handle(&mut e, &call("../../BEACH.jpg")).await.unwrap();
        assert_eq!(value["path"], "Notes/BEACH 3.jpg");
        let code =
            |r: Result<(Value, bool)>| r.unwrap_err().downcast_ref::<RpcError>().unwrap().code;
        assert_eq!(code(handle(&mut e, &call("notes.md")).await), 422);
        assert_eq!(code(handle(&mut e, &call("")).await), 422);
    }
    #[tokio::test]
    async fn while_syncing_saves_and_reads_are_answered_and_the_rest_waits() {
        let (_dir, mut e) = engine();
        let note = write(&mut e, "N.md", "base", None).await.unwrap();
        let mut side = Side::open(&e).unwrap();
        let (value, wake) = side
            .answer(&Call::WriteNote {
                path: "N.md".into(),
                content: "while syncing".into(),
                if_hash: Some(note.hash.clone()),
            })
            .unwrap()
            .unwrap();
        assert!(wake);
        let saved: Note = serde_json::from_value(value).unwrap();
        assert_eq!(saved.hash, hash(b"while syncing"));
        let stale = side
            .answer(&Call::WriteNote {
                path: "N.md".into(),
                content: "stale".into(),
                if_hash: Some(note.hash),
            })
            .unwrap()
            .unwrap_err();
        assert_eq!(stale.downcast_ref::<RpcError>().unwrap().code, 409);
        let (value, _) = side
            .answer(&Call::ReadNote {
                path: "N.md".into(),
            })
            .unwrap()
            .unwrap();
        assert_eq!(value["content"], "while syncing");
        assert!(side.answer(&Call::Status).is_some());
        assert!(side
            .answer(&Call::Download {
                path: "N.md".into()
            })
            .is_none());
        assert!(side.answer(&Call::SetHomePins { pins: vec![] }).is_none());
        // The engine's next scan takes the save up.
        e.scan().unwrap();
        assert_eq!(
            e.index.by_path("N.md").unwrap().unwrap().local_hash,
            hash(b"while syncing")
        );
    }
    #[tokio::test]
    async fn the_daemons_own_writes_are_not_news() {
        let (_dir, mut e) = engine();
        let mut side = Side::open(&e).unwrap();
        e.vault.write("A.md", b"engine's").unwrap();
        side.vault.write("B.md", b"app's").unwrap();
        let seen = |paths: &[&str]| Changed {
            paths: paths.iter().map(|p| p.to_string()).collect(),
            unknown: false,
        };
        assert!(seen(&["A.md", "B.md"]).only_echoes(&mut e.vault, &mut side.vault));
        assert!(
            !seen(&["A.md"]).only_echoes(&mut e.vault, &mut side.vault),
            "once: a later change there is someone else's"
        );
        std::fs::write(e.vault.root().join("B.md"), b"an editor's").unwrap();
        assert!(!seen(&["B.md"]).only_echoes(&mut e.vault, &mut side.vault));
        assert!(!Changed {
            paths: BTreeSet::new(),
            unknown: true
        }
        .only_echoes(&mut e.vault, &mut side.vault));
    }
}
