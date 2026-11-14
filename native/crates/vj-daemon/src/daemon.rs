//! One engine owns all app writes. RPC is serviced between durable sync batches.
use anyhow::{bail, Result};
use serde_json::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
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
use vj_vault::Watch;

/// How many matches a typed search returns. An empty one returns every file.
const SEARCH_LIMIT: usize = 100;
/// What the loop reports to whoever hosts it: the CLI prints these, an app
/// can show them.
#[derive(Debug)]
pub enum Notice {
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
    let mut pace = Pace::new(Duration::from_secs(interval), Instant::now());
    loop {
        if pace.is_due(Instant::now()) {
            let before = images(&engine.index)?;
            let conflicts: BTreeSet<_> = engine
                .index
                .conflicts()?
                .into_iter()
                .map(|(p, _)| p)
                .collect();
            ipc.emit(Event::SyncStatus {
                state: SyncState::Syncing,
            });
            let result = tokio::select! {r=engine.sync_once()=>r,_=&mut shutdown=>return Ok(())};
            match result {
                Ok(report) => {
                    notify(Notice::Synced(report));
                    pace.synced(Instant::now());
                    ipc.emit(Event::SyncStatus {
                        state: SyncState::Idle,
                    });
                }
                Err(error) => {
                    ipc.emit(Event::SyncStatus {
                        state: SyncState::Paused,
                    });
                    if error.downcast_ref::<ApiError>().is_some_and(|e| {
                        matches!(e, ApiError::Unauthorized | ApiError::CredentialStorage)
                    }) {
                        bail!("authorization lost; run vj login again");
                    }
                    notify(Notice::Paused(format!("{error:#}")));
                    pace.failed(Instant::now());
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
        }
        let api = engine.api.clone();
        let cursor = engine.index.cursor()?;
        tokio::select! {
            _=&mut shutdown=>return Ok(()),
            _=tokio::time::sleep_until(pace.due)=>{},
            _=async {if let Some(w)=&mut watcher {w.changed().await;}else {std::future::pending::<()>().await;}}=>pace.wake(Instant::now()),
            nudge=api.next_nudge(cursor)=>{
                if nudge.is_ok() {pace.wake(Instant::now());}
                else { // Avoid hot reconnect loops while still servicing IPC during backoff.
                    pace.within_interval(Instant::now());
                    tokio::select! {
                        _=&mut shutdown=>return Ok(()),
                        _=tokio::time::sleep_until(pace.due)=>{},
                        request=ipc.next()=>if let Some(request)=request {if dispatch(engine,&ipc,request).await {pace.wake(Instant::now());}},
                    }
                }
            },
            request=ipc.next()=>if let Some(request)=request {if dispatch(engine,&ipc,request).await {pace.wake(Instant::now());}},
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
/// Being woken (an edit, a call, a file change, a server nudge) makes it due
/// at once, even mid-backoff. Only a successful sync resets the backoff.
struct Pace {
    interval: Duration,
    due: Instant,
    failures: u32,
}
impl Pace {
    fn new(interval: Duration, now: Instant) -> Self {
        Self {
            interval,
            due: now,
            failures: 0,
        }
    }
    fn is_due(&self, now: Instant) -> bool {
        now >= self.due
    }
    fn wake(&mut self, now: Instant) {
        self.due = now;
    }
    fn synced(&mut self, now: Instant) {
        self.failures = 0;
        self.due = now + self.interval;
    }
    fn failed(&mut self, now: Instant) {
        self.due = now + backoff(self.failures);
        self.failures = self.failures.saturating_add(1);
    }
    /// The nudge stream dropped: sync no later than an interval from now.
    fn within_interval(&mut self, now: Instant) {
        self.due = self.due.min(now + self.interval);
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
    match handle(engine, &request.call).await {
        Ok((result, wake)) => {
            match &request.call {
                Call::WriteNote { path, .. } | Call::Download { path } | Call::Evict { path } => {
                    ipc.emit(Event::FileChanged { path: path.clone() })
                }
                Call::ReadNote { path } | Call::AttachmentPath { path } if lazy_read => {
                    ipc.emit(Event::FileChanged { path: path.clone() })
                }
                _ => {}
            }
            if wake {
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
    let files = index.all()?;
    Ok(Status {
        cursor: index.cursor()?,
        files: files.len(),
        queued: files.iter().filter(|f| f.state.is_queued()).count(),
        conflicts: index.conflicts()?.len(),
        metadata_only: files
            .iter()
            .filter(|f| f.state == vj_index::State::MetadataOnly)
            .count(),
    })
}
async fn handle(engine: &mut Engine, call: &Call) -> Result<(Value, bool)> {
    let result = match call {
        Call::Status | Call::SyncNow => serde_json::to_value(status(&engine.index)?)?,
        Call::Files => serde_json::to_value(
            engine
                .index
                .all()?
                .into_iter()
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
            engine
                .index
                .conflicts()?
                .into_iter()
                .map(|(path, original_id)| Conflict { path, original_id })
                .collect::<Vec<_>>(),
        )?,
        Call::Search { query } => serde_json::to_value(
            engine
                .index
                .search_hits(query, SEARCH_LIMIT)
                .map_err(|_| RpcError::new(422, "invalid search query"))?
                .into_iter()
                .map(|hit| SearchHit {
                    id: hit.id,
                    title: hit.title,
                    snippet: hit.snippet,
                    tags: hit.tags,
                    items: hit.items.map(|(left, all)| [left, all]),
                })
                .collect::<Vec<_>>(),
        )?,
        Call::Backlinks { target } => serde_json::to_value(engine.index.backlinks(target)?)?,
        Call::GetFolders => serde_json::to_value(engine.index.folder_picks()?)?,
        Call::SetFolders { folders } => {
            engine
                .index
                .set_folder_picks(folders.clone())
                .map_err(|_| RpcError::new(422, "invalid folder picks"))?;
            serde_json::to_value(engine.index.folder_picks()?)?
        }
        Call::GetHomePins => serde_json::to_value(engine.index.home_pins()?.0)?,
        Call::SetHomePins { pins } => serde_json::to_value(
            engine
                .index
                .set_home_pins(pins, true)
                .map_err(|_| RpcError::new(422, "invalid home pins"))?,
        )?,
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
            serde_json::to_value(read_note(engine, path)?)?
        }
        Call::FileTags { path, add, remove } => {
            let path = path::normalize(path).map_err(|_| RpcError::new(422, "invalid path"))?;
            let file = engine
                .index
                .by_path(&path)?
                .ok_or_else(|| RpcError::new(404, "file not found"))?;
            if file.meta.kind != Kind::Attachment {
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
            let path = text_path(path)?;
            if content.len() > vj_ipc::MAX_NOTE_BYTES {
                return Err(
                    RpcError::new(413, "note exceeds 2,000,000 byte app editing limit").into(),
                );
            }
            if kind_for_path(&path) == Some(Kind::List) {
                vj_model::list::List::parse_with_missing_ids(content, true)
                    .map_err(|_| RpcError::new(422, "invalid list"))?;
            } else {
                vj_model::note::parse(content)
                    .map_err(|_| RpcError::new(422, "invalid note frontmatter"))?;
            }
            if let Some(file) = engine.index.by_path(&path)? {
                if file.state == vj_index::State::MetadataOnly {
                    return Err(RpcError::new(
                        409,
                        "download/read this existing note before editing",
                    )
                    .into());
                }
                if !file.meta.role.can_write() {
                    return Err(RpcError::new(403, "note is read-only").into());
                }
                if file.meta.path != path && !engine.vault.same_file(&file.meta.path, &path)? {
                    return Err(RpcError::new(422, "portable path collision").into());
                }
            }
            let current = engine.vault.read(&path)?;
            let matches = match (&current, if_hash) {
                (None, None) => true,
                (Some(bytes), Some(expected)) => hash(bytes) == *expected,
                _ => false,
            };
            if !matches {
                return Err(RpcError::new(
                    409,
                    "note changed; re-read before writing (buffer retained)",
                )
                .into());
            }
            engine.vault.write(&path, content.as_bytes())?;
            engine.scan()?;
            serde_json::to_value(read_note(engine, &path)?)?
        }
        Call::Subscribe => {
            return Err(RpcError::new(-32601, "subscribe is a transport operation").into())
        }
    };
    Ok((result, wakes_sync(call)))
}
fn wakes_sync(call: &Call) -> bool {
    matches!(
        call,
        Call::SyncNow
            | Call::WriteNote { .. }
            | Call::SetFolders { .. }
            | Call::SetHomePins { .. }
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
fn read_note(engine: &Engine, path: &str) -> Result<Note> {
    let path = text_path(path)?;
    let bytes = engine
        .vault
        .read(&path)?
        .ok_or_else(|| RpcError::new(404, "note not found"))?;
    if bytes.len() > vj_ipc::MAX_NOTE_BYTES {
        return Err(RpcError::new(413, "note exceeds app editing limit").into());
    }
    let hash = hash(&bytes);
    let content = String::from_utf8(bytes).map_err(|_| RpcError::new(422, "note is not UTF-8"))?;
    let readonly = engine
        .index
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
        .all()?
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
        assert_eq!(read_note(&e, "N.md").unwrap(), note);
        assert_eq!(e.index.search("localword").unwrap().len(), 1);
        assert_eq!(e.index.backlinks("Ref").unwrap().len(), 1);
        let updated = write(&mut e, "N.md", "updated", Some(note.hash.clone()))
            .await
            .unwrap();
        let error = write(&mut e, "N.md", "stale", Some(note.hash))
            .await
            .unwrap_err();
        assert_eq!(error.downcast_ref::<RpcError>().unwrap().code, 409);
        assert_eq!(read_note(&e, "N.md").unwrap(), updated);
        assert!(write(&mut e, "N.md", "blind overwrite", None)
            .await
            .is_err());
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
        assert!(read_note(&e, "Raw.md").is_err());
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
        pace.within_interval(now);
        assert_eq!(pace.due - now, backoff(0), "never later");
        pace.synced(now);
        pace.within_interval(now + Duration::from_secs(60));
        assert_eq!(pace.due - now, interval, "never later than it was");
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
}
