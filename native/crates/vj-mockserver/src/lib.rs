//! In-memory, loopback-only development server. Not a Django implementation or production service.
use axum::{
    extract::{DefaultBodyLimit, Path, Query, State},
    http::{HeaderMap, StatusCode},
    response::{
        sse::{Event, KeepAlive, Sse},
        IntoResponse, Response,
    },
    routing::{get, post},
    Json, Router,
};
use serde::Deserialize;
use std::{
    collections::{BTreeMap, BTreeSet},
    convert::Infallible,
    sync::{Arc, Mutex},
    time::{SystemTime, UNIX_EPOCH},
};
use tokio::sync::broadcast;
use uuid::Uuid;
use vj_model::*;
#[derive(Default)]
struct Store {
    files: BTreeMap<Uuid, Document>,
    revisions: BTreeMap<(Uuid, u64), Document>,
    changes: Vec<Change>,
    seq: u64,
    retained_after: u64,
    unauthorized: bool,
    require_auth: bool,
    deny_refresh: bool,
    refresh_count: usize,
    content_reads: usize,
    acks: usize,
    pin_reads: usize,
    access: BTreeSet<String>,
    refresh: BTreeMap<String, String>,
    devices: Vec<DeviceState>,
    codes: BTreeMap<String, String>,
    next_write_gate: Option<Arc<WriteGate>>,
    /// None until set: a new account's pins (today's note).
    home_pins: Option<Vec<String>>,
    collections: Vec<vj_model::collections::Collection>,
}
/// Deterministic library-only fault control for edits made while a PUT is in flight.
#[derive(Default)]
pub struct WriteGate {
    pub started: tokio::sync::Notify,
    pub resume: tokio::sync::Notify,
}
#[derive(Clone)]
pub struct MockServer {
    store: Arc<Mutex<Store>>,
    events: broadcast::Sender<u64>,
}
#[derive(Debug)]
pub struct GcReport {
    pub floor: u64,
    pub events_removed: usize,
    pub revisions_removed: usize,
}
impl Default for MockServer {
    fn default() -> Self {
        Self::new()
    }
}
impl MockServer {
    pub fn new() -> Self {
        let (events, _) = broadcast::channel(64);
        Self {
            store: Arc::new(Mutex::new(Store::default())),
            events,
        }
    }
    /// Library-only test GC: serialized with writers; no automatic or HTTP trigger.
    pub fn gc(&self) -> GcReport {
        let mut s = self.store.lock().unwrap();
        let floor = s
            .devices
            .iter()
            .filter(|d| !d.revoked)
            .map(|d| d.ack_seq)
            .min()
            .unwrap_or(s.retained_after)
            .max(s.retained_after);
        let before = s.changes.len();
        s.changes.retain(|event| event.seq > floor);
        let events_removed = before - s.changes.len();
        s.retained_after = floor;
        let mut keep: BTreeSet<_> = s
            .files
            .values()
            .map(|d| (d.meta.id, d.meta.revision))
            .collect();
        keep.extend(s.changes.iter().map(|c| (c.file.id, c.file.revision)));
        keep.extend(
            s.devices
                .iter()
                .filter(|d| !d.revoked)
                .flat_map(|d| d.bases.iter().map(|p| (p.id, p.revision))),
        );
        let before = s.revisions.len();
        s.revisions.retain(|key, _| keep.contains(key));
        GcReport {
            floor,
            events_removed,
            revisions_removed: before - s.revisions.len(),
        }
    }
    pub fn content_reads(&self) -> usize {
        self.store.lock().unwrap().content_reads
    }
    /// Device ACKs received.
    pub fn acks(&self) -> usize {
        self.store.lock().unwrap().acks
    }
    /// Times a client asked for the home pins.
    pub fn pin_reads(&self) -> usize {
        self.store.lock().unwrap().pin_reads
    }
    pub fn pause_next_write(&self) -> Arc<WriteGate> {
        let gate = Arc::new(WriteGate::default());
        self.store.lock().unwrap().next_write_gate = Some(gate.clone());
        gate
    }
    pub fn require_auth(&self, yes: bool) {
        self.store.lock().unwrap().require_auth = yes;
    }
    pub fn expire_access(&self) {
        self.store.lock().unwrap().access.clear();
    }
    pub fn deny_refresh(&self, yes: bool) {
        self.store.lock().unwrap().deny_refresh = yes;
    }
    /// The account's home pins, as another device or the web set them.
    pub fn home_pins(&self) -> Vec<String> {
        let s = self.store.lock().unwrap();
        s.home_pins.clone().unwrap_or_else(pins::default_pins)
    }
    pub fn set_home_pins(&self, pins: Vec<String>) {
        self.store.lock().unwrap().home_pins = Some(pins);
    }
    pub fn refresh_count(&self) -> usize {
        self.store.lock().unwrap().refresh_count
    }
    pub fn router(&self) -> Router {
        Router::new()
            .route("/api/sync/changes", get(changes))
            .route("/api/sync/snapshot", get(snapshot))
            .route("/api/sync/stream", get(stream))
            .route(
                "/api/files/:id",
                get(file).put(put_file).delete(delete_file),
            )
            .route("/api/files/:id/revisions/:rev", get(revision))
            .route("/api/files/:id/tags", axum::routing::patch(patch_tags))
            .route("/api/files/:id/related", get(related))
            .route("/api/devices", post(register_device))
            .route("/api/pins", get(get_home_pins).put(put_home_pins))
            .route(
                "/api/collections",
                get(get_collections).post(post_collection),
            )
            .route(
                "/api/collections/:id",
                get(get_collection)
                    .patch(patch_collection)
                    .delete(delete_collection),
            )
            .route("/api/collections/:id/shares", post(post_collection_share))
            .route(
                "/api/collections/:id/shares/:username",
                axum::routing::delete(delete_collection_share),
            )
            .route("/api/devices/:id", get(device_state).delete(revoke_device))
            .route("/api/devices/:id/ack", post(acknowledge))
            .route("/o/device-authorization/", post(device_code))
            .route("/o/token/", post(poll_token))
            .layer(axum::middleware::from_fn_with_state(
                self.clone(),
                authorize_request,
            ))
            .layer(DefaultBodyLimit::max(36 * 1024 * 1024))
            .with_state(self.clone())
    }
    pub fn seed(&self, path: &str, kind: Kind, content: &[u8]) -> Document {
        let mut s = self.store.lock().unwrap();
        let meta = FileMeta {
            title: Some(content_title(path, kind, content)),
            version: 0,
            id: Uuid::new_v4(),
            path: path.into(),
            kind,
            revision: 1,
            content_hash: hash(content),
            modified_at: now(),
            role: Role::Owner,
            deleted: false,
            tags: Vec::new(),
        };
        let doc = Document {
            meta,
            content: content.to_vec(),
        };
        self.commit(&mut s, doc.clone(), Operation::Create);
        s.files[&doc.meta.id].clone()
    }
    pub fn edit(&self, id: Uuid, content: &[u8]) -> Document {
        let mut s = self.store.lock().unwrap();
        let mut doc = s.files[&id].clone();
        doc.content = content.to_vec();
        doc.meta.revision += 1;
        doc.meta.title = Some(content_title(&doc.meta.path, doc.meta.kind, content));
        doc.meta.content_hash = hash(content);
        doc.meta.modified_at = now();
        self.commit(&mut s, doc.clone(), Operation::Update);
        s.files[&doc.meta.id].clone()
    }
    pub fn move_file(&self, id: Uuid, path: &str) {
        let mut s = self.store.lock().unwrap();
        let mut d = s.files[&id].clone();
        d.meta.path = path.into();
        d.meta.modified_at = now();
        self.commit(&mut s, d, Operation::Move);
    }
    pub fn remove(&self, id: Uuid) {
        let mut s = self.store.lock().unwrap();
        let mut d = s.files[&id].clone();
        d.meta.deleted = true;
        d.meta.modified_at = now();
        self.commit(&mut s, d, Operation::Delete);
    }
    pub fn set_role(&self, id: Uuid, role: Role) {
        let mut s = self.store.lock().unwrap();
        let mut d = s.files[&id].clone();
        d.meta.role = role;
        d.meta.modified_at = now();
        self.commit(&mut s, d, Operation::ShareChange);
    }
    /// Tag an attachment on the server, as the web app or an agent would.
    pub fn set_tags(&self, id: Uuid, tags: &[&str]) {
        let mut s = self.store.lock().unwrap();
        let mut d = s.files[&id].clone();
        d.meta.tags = tags.iter().map(|t| t.to_string()).collect();
        self.commit(&mut s, d, Operation::Update);
    }
    pub fn expire_before(&self, cursor: u64) {
        self.store.lock().unwrap().retained_after = cursor;
    }
    pub fn unauthorized(&self, yes: bool) {
        self.store.lock().unwrap().unauthorized = yes;
    }
    pub fn document(&self, id: Uuid) -> Document {
        self.store.lock().unwrap().files[&id].clone()
    }
    pub fn documents(&self) -> Vec<Document> {
        self.store.lock().unwrap().files.values().cloned().collect()
    }
    fn commit(&self, s: &mut Store, mut doc: Document, op: Operation) {
        // Single writer lock: seq allocation, mutation and publication are indivisible.
        s.seq += 1;
        doc.meta.version = s.seq;
        s.revisions
            .insert((doc.meta.id, doc.meta.revision), doc.clone());
        s.files.insert(doc.meta.id, doc.clone());
        s.changes.push(Change {
            seq: s.seq,
            op,
            file: doc.meta,
        });
        let _ = self.events.send(s.seq);
    }
}
fn now() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap()
        .as_millis() as i64
}
fn error(status: StatusCode) -> Response {
    (
        status,
        Json(serde_json::json!({"error":status.canonical_reason()})),
    )
        .into_response()
}
/// `path`, or the first numbered version of it ("Plan 2.md") no other live
/// file has. The server's `names.free_name`, per folder, which is all the
/// tests need.
fn free_path(s: &Store, id: Uuid, path: &str) -> String {
    let taken = |p: &str| {
        let key = path::collision_key(p).ok();
        s.files.values().any(|d| {
            d.meta.id != id && !d.meta.deleted && path::collision_key(&d.meta.path).ok() == key
        })
    };
    if !taken(path) {
        return path.to_owned();
    }
    let (dir, name) = path.rsplit_once('/').map_or(("", path), |(d, n)| (d, n));
    let (stem, suffix) = match name.rfind('.') {
        Some(dot) if dot > 0 => name.split_at(dot),
        _ => (name, ""),
    };
    let (base, start) = match stem.rsplit_once(' ') {
        Some((base, n)) if !base.is_empty() && n.parse::<u32>().is_ok() => {
            (base, n.parse::<u32>().unwrap() + 1)
        }
        _ => (stem, 2),
    };
    (start..)
        .map(|n| {
            let name = format!("{base} {n}{suffix}");
            if dir.is_empty() {
                name
            } else {
                format!("{dir}/{name}")
            }
        })
        .find(|p| !taken(p))
        .unwrap()
}
fn permitted(s: &Store) -> bool {
    !s.unauthorized
}
#[derive(Deserialize)]
struct ChangesQuery {
    #[serde(default)]
    cursor: u64,
    #[serde(default = "default_limit")]
    limit: usize,
}
fn default_limit() -> usize {
    100
}
async fn changes(State(server): State<MockServer>, Query(q): Query<ChangesQuery>) -> Response {
    let s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    if q.cursor < s.retained_after {
        return error(StatusCode::GONE);
    }
    if q.cursor > s.seq || q.limit == 0 {
        return error(StatusCode::BAD_REQUEST);
    }
    let changes: Vec<_> = s
        .changes
        .iter()
        .filter(|c| c.seq > q.cursor)
        .take(q.limit.min(1000))
        .cloned()
        .collect();
    let last = changes.last().map(|c| c.seq).unwrap_or(q.cursor);
    let has_more = last < s.seq;
    Json(ChangeBatch {
        changes,
        cursor: if has_more { last } else { s.seq },
        has_more,
    })
    .into_response()
}
async fn snapshot(State(server): State<MockServer>) -> Response {
    let s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    Json(Snapshot {
        files: s.files.values().map(|d| d.meta.clone()).collect(),
        cursor: s.seq,
    })
    .into_response()
}
async fn file(State(server): State<MockServer>, Path(id): Path<Uuid>) -> Response {
    let mut s = server.store.lock().unwrap();
    s.content_reads += 1;
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    match s.files.get(&id) {
        Some(d) if d.meta.role != Role::Revoked => Json(d).into_response(),
        Some(_) => error(StatusCode::FORBIDDEN),
        None => error(StatusCode::NOT_FOUND),
    }
}
#[derive(Deserialize)]
struct TagPatch {
    #[serde(default)]
    add: Vec<String>,
    #[serde(default)]
    remove: Vec<String>,
}
/// apps.files.syncapi.related, without embeddings: the other notes, by path.
async fn related(State(server): State<MockServer>, Path(id): Path<Uuid>) -> Response {
    let s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    if !s.files.contains_key(&id) {
        return error(StatusCode::NOT_FOUND);
    }
    let files: Vec<_> = s
        .files
        .values()
        .filter(|d| d.meta.id != id && d.meta.kind == Kind::Note && !d.meta.deleted)
        .take(5)
        .map(|d| serde_json::json!({"id": d.meta.id, "path": d.meta.path, "title": d.meta.title}))
        .collect();
    Json(serde_json::json!({ "files": files })).into_response()
}
/// apps.files.syncapi.file_tags: adds and removes an attachment's tags.
async fn patch_tags(
    State(server): State<MockServer>,
    Path(id): Path<Uuid>,
    Json(body): Json<TagPatch>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let Some(mut doc) = s.files.get(&id).cloned() else {
        return error(StatusCode::NOT_FOUND);
    };
    if !matches!(doc.meta.kind, Kind::Attachment | Kind::List) {
        return error(StatusCode::UNPROCESSABLE_ENTITY);
    }
    if !doc.meta.role.can_write() {
        return error(StatusCode::FORBIDDEN);
    }
    let key = |t: &str| t.trim_start_matches('#').to_lowercase();
    for tag in &body.add {
        if !doc.meta.tags.iter().any(|t| key(t) == key(tag)) {
            doc.meta.tags.push(tag.trim_start_matches('#').to_string());
        }
    }
    doc.meta
        .tags
        .retain(|t| !body.remove.iter().any(|r| key(r) == key(t)));
    doc.meta.tags.sort_by_key(|t| key(t));
    server.commit(&mut s, doc, Operation::Update);
    Json(s.files[&id].meta.clone()).into_response()
}
async fn revision(
    State(server): State<MockServer>,
    Path((id, rev)): Path<(Uuid, u64)>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    s.content_reads += 1;
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    if s.files
        .get(&id)
        .is_some_and(|d| d.meta.role == Role::Revoked || d.meta.deleted)
    {
        return error(StatusCode::FORBIDDEN);
    }
    match s.revisions.get(&(id, rev)) {
        Some(d) => Json(d).into_response(),
        None => error(StatusCode::NOT_FOUND),
    }
}
fn if_match(headers: &HeaderMap) -> Option<u64> {
    headers
        .get("If-Match")?
        .to_str()
        .ok()?
        .strip_prefix('"')?
        .strip_suffix('"')?
        .parse()
        .ok()
}
async fn put_file(
    State(server): State<MockServer>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
    Json(mut body): Json<WriteRequest>,
) -> Response {
    let Some(version) = headers
        .get("X-VJ-Version")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse::<u64>().ok())
    else {
        return error(StatusCode::PRECONDITION_REQUIRED);
    };
    let Some(base) = if_match(&headers) else {
        return error(StatusCode::PRECONDITION_REQUIRED);
    };
    let Ok(path) = path::normalize(&body.path) else {
        return error(StatusCode::UNPROCESSABLE_ENTITY);
    };
    if body.content.len() > MAX_ATTACHMENT_BYTES {
        return error(StatusCode::PAYLOAD_TOO_LARGE);
    }
    if body.kind == Kind::List {
        let Ok(raw) = std::str::from_utf8(&body.content) else {
            return error(StatusCode::UNPROCESSABLE_ENTITY);
        };
        let Ok(mut list) = list::List::parse_with_missing_ids(raw, true) else {
            return error(StatusCode::UNPROCESSABLE_ENTITY);
        };
        if list.items.iter().any(|i| i.id.is_empty()) {
            for item in &mut list.items {
                if item.id.is_empty() {
                    item.id = Uuid::new_v4().simple().to_string()[..6].into();
                }
            }
            let Ok(rendered) = list.serialize() else {
                return error(StatusCode::UNPROCESSABLE_ENTITY);
            };
            body.content = rendered.into_bytes();
        }
    }
    let gate = { server.store.lock().unwrap().next_write_gate.take() };
    if let Some(gate) = gate {
        gate.started.notify_one();
        gate.resume.notified().await;
    }
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let old = s.files.get(&id).cloned();
    if old.as_ref().is_some_and(|d| !d.meta.role.can_write()) {
        return error(StatusCode::FORBIDDEN);
    }
    if let Some(old) = &old {
        if old.meta.kind != body.kind {
            return error(StatusCode::UNPROCESSABLE_ENTITY);
        }
        if old.meta.path != path && old.meta.role != Role::Owner {
            return error(StatusCode::FORBIDDEN);
        }
        if old.meta.revision != base || old.meta.version != version {
            return (StatusCode::CONFLICT, Json(old)).into_response();
        }
        if old.meta.deleted && old.meta.role != Role::Owner {
            return error(StatusCode::FORBIDDEN);
        }
        if old.meta.deleted && !body.restore {
            return error(StatusCode::GONE);
        }
    } else if base != 0 {
        return error(StatusCode::NOT_FOUND);
    }
    // As the server's names.free_name: a new, moved or restored file whose
    // name is taken gets a number; a file that stays put keeps its name.
    let stays = old
        .as_ref()
        .is_some_and(|d| d.meta.path == path && !d.meta.deleted);
    let path = if stays {
        path
    } else {
        free_path(&s, id, &path)
    };
    if let Some(old) = &old {
        if !old.meta.deleted && old.meta.path == path && old.content == body.content {
            return Json(old).into_response();
        }
    }
    let op = match &old {
        None => Operation::Create,
        Some(d) if d.meta.path != path => Operation::Move,
        _ => Operation::Update,
    };
    let meta = FileMeta {
        title: Some(content_title(&body.path, body.kind, &body.content)),
        version: 0,
        id,
        path,
        kind: body.kind,
        revision: base + u64::from(old.as_ref().is_none_or(|d| d.content != body.content)),
        content_hash: hash(&body.content),
        modified_at: now(),
        role: old.as_ref().map_or(Role::Owner, |d| d.meta.role),
        deleted: false,
        tags: old
            .as_ref()
            .map(|d| d.meta.tags.clone())
            .unwrap_or_default(),
    };
    let doc = Document {
        meta,
        content: body.content,
    };
    server.commit(&mut s, doc.clone(), op);
    Json(s.files[&id].clone()).into_response()
}
async fn delete_file(
    State(server): State<MockServer>,
    Path(id): Path<Uuid>,
    headers: HeaderMap,
) -> Response {
    let Some(version) = headers
        .get("X-VJ-Version")
        .and_then(|v| v.to_str().ok())
        .and_then(|v| v.parse::<u64>().ok())
    else {
        return error(StatusCode::PRECONDITION_REQUIRED);
    };
    let Some(base) = if_match(&headers) else {
        return error(StatusCode::PRECONDITION_REQUIRED);
    };
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let Some(mut doc) = s.files.get(&id).cloned() else {
        return error(StatusCode::NOT_FOUND);
    };
    if doc.meta.role != Role::Owner {
        return error(StatusCode::FORBIDDEN);
    }
    if base != doc.meta.revision || version != doc.meta.version {
        return (StatusCode::CONFLICT, Json(doc)).into_response();
    }
    doc.meta.deleted = true;
    doc.meta.modified_at = now();
    server.commit(&mut s, doc.clone(), Operation::Delete);
    Json(s.files[&id].clone()).into_response()
}
async fn get_home_pins(State(server): State<MockServer>) -> Response {
    {
        let mut s = server.store.lock().unwrap();
        if !permitted(&s) {
            return error(StatusCode::UNAUTHORIZED);
        }
        s.pin_reads += 1;
    }
    Json(pins::HomePins {
        pins: server.home_pins(),
    })
    .into_response()
}
async fn put_home_pins(
    State(server): State<MockServer>,
    Json(body): Json<pins::HomePins>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let Some(kept) = pins::normalize(&body.pins) else {
        return error(StatusCode::UNPROCESSABLE_ENTITY);
    };
    s.home_pins = Some(kept.clone());
    Json(pins::HomePins { pins: kept }).into_response()
}
async fn get_collections(State(server): State<MockServer>) -> Response {
    let s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    Json(vj_model::collections::CollectionList {
        collections: s.collections.clone(),
    })
    .into_response()
}
async fn post_collection(
    State(server): State<MockServer>,
    Json(body): Json<vj_model::collections::CreateCollection>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let tag = body.tag.trim().trim_start_matches('#').to_string();
    let tag_key = tag.to_lowercase();
    if tag_key.is_empty() || s.collections.iter().any(|c| c.tag_key == tag_key) {
        return error(StatusCode::UNPROCESSABLE_ENTITY);
    }
    let name = if body.name.trim().is_empty() {
        tag.clone()
    } else {
        body.name.trim().to_string()
    };
    let coll = vj_model::collections::Collection {
        id: Uuid::new_v4(),
        tag,
        tag_key,
        name,
        colour: if vj_model::collections::valid_colour(&body.colour) {
            body.colour
        } else {
            "teal".into()
        },
        description: body.description,
        overview_note_id: body.overview_note_id,
        hide_prefix: body.hide_prefix,
        is_archived: false,
        owner: "aaron".into(),
        role: Role::Owner,
        shares: Vec::new(),
        updated_at: now(),
    };
    s.collections.push(coll.clone());
    Json(coll).into_response()
}
async fn get_collection(State(server): State<MockServer>, Path(id): Path<Uuid>) -> Response {
    let s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    match s.collections.iter().find(|c| c.id == id) {
        Some(c) => Json(c.clone()).into_response(),
        None => error(StatusCode::NOT_FOUND),
    }
}
async fn patch_collection(
    State(server): State<MockServer>,
    Path(id): Path<Uuid>,
    Json(body): Json<vj_model::collections::UpdateCollection>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let Some(coll) = s.collections.iter_mut().find(|c| c.id == id) else {
        return error(StatusCode::NOT_FOUND);
    };
    if let Some(name) = body.name {
        coll.name = name;
    }
    if let Some(colour) = body.colour {
        coll.colour = colour;
    }
    if let Some(desc) = body.description {
        coll.description = desc;
    }
    if let Some(ov) = body.overview_note_id {
        coll.overview_note_id = ov;
    }
    if let Some(prefix) = body.hide_prefix {
        coll.hide_prefix = prefix;
    }
    if let Some(arch) = body.is_archived {
        coll.is_archived = arch;
    }
    coll.updated_at = now();
    Json(coll.clone()).into_response()
}
async fn delete_collection(State(server): State<MockServer>, Path(id): Path<Uuid>) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let before = s.collections.len();
    s.collections.retain(|c| c.id != id);
    if s.collections.len() == before {
        return error(StatusCode::NOT_FOUND);
    }
    Json(serde_json::json!({"deleted": true})).into_response()
}
#[derive(Deserialize)]
struct ShareCollectionBody {
    username: String,
    role: Role,
}
async fn post_collection_share(
    State(server): State<MockServer>,
    Path(id): Path<Uuid>,
    Json(body): Json<ShareCollectionBody>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let Some(coll) = s.collections.iter_mut().find(|c| c.id == id) else {
        return error(StatusCode::NOT_FOUND);
    };
    if let Some(existing) = coll
        .shares
        .iter_mut()
        .find(|sh| sh.username.eq_ignore_ascii_case(&body.username))
    {
        existing.role = body.role;
    } else {
        coll.shares.push(vj_model::collections::CollectionShare {
            display_name: body.username.clone(),
            username: body.username,
            role: body.role,
        });
    }
    Json(coll.clone()).into_response()
}
async fn delete_collection_share(
    State(server): State<MockServer>,
    Path((id, username)): Path<(Uuid, String)>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let Some(coll) = s.collections.iter_mut().find(|c| c.id == id) else {
        return error(StatusCode::NOT_FOUND);
    };
    coll.shares
        .retain(|sh| !sh.username.eq_ignore_ascii_case(&username));
    Json(coll.clone()).into_response()
}
#[derive(Deserialize)]
struct Register {
    name: String,
}
async fn register_device(State(server): State<MockServer>, Json(body): Json<Register>) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    let device = Device {
        id: Uuid::new_v4(),
        name: body.name,
    };
    s.devices.push(DeviceState {
        id: device.id,
        name: device.name.clone(),
        ack_seq: 0,
        bases: Vec::new(),
        folders: None,
        revoked: false,
    });
    Json(device).into_response()
}
async fn device_state(State(server): State<MockServer>, Path(id): Path<Uuid>) -> Response {
    let s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    match s.devices.iter().find(|d| d.id == id) {
        Some(device) => Json(device).into_response(),
        None => error(StatusCode::NOT_FOUND),
    }
}
async fn revoke_device(State(server): State<MockServer>, Path(id): Path<Uuid>) -> StatusCode {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return StatusCode::UNAUTHORIZED;
    }
    match s.devices.iter_mut().find(|d| d.id == id) {
        Some(d) => {
            d.revoked = true;
            StatusCode::NO_CONTENT
        }
        None => StatusCode::NOT_FOUND,
    }
}
async fn acknowledge(
    State(server): State<MockServer>,
    Path(id): Path<Uuid>,
    Json(mut body): Json<DeviceAck>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    if !permitted(&s) {
        return error(StatusCode::UNAUTHORIZED);
    }
    s.acks += 1;
    let Some(index) = s.devices.iter().position(|d| d.id == id) else {
        return error(StatusCode::NOT_FOUND);
    };
    if s.devices[index].revoked {
        return error(StatusCode::FORBIDDEN);
    }
    if body.cursor > s.seq {
        return error(StatusCode::BAD_REQUEST);
    }
    if body.cursor < s.devices[index].ack_seq {
        return error(StatusCode::CONFLICT);
    }
    let mut ids = BTreeSet::new();
    if body.bases.len() > 100_000
        || body.bases.iter().any(|pin| {
            !ids.insert(pin.id)
                || pin.revision == 0
                || !s.revisions.contains_key(&(pin.id, pin.revision))
        })
    {
        return error(StatusCode::UNPROCESSABLE_ENTITY);
    }
    if let Some(picks) = &mut body.folders {
        if picks.len() > 256 {
            return error(StatusCode::UNPROCESSABLE_ENTITY);
        }
        let mut folders = BTreeMap::new();
        for folder in picks.iter() {
            let Ok(folder) = path::normalize(folder.trim_end_matches('/')) else {
                return error(StatusCode::UNPROCESSABLE_ENTITY);
            };
            folders
                .entry(path::collision_key(&folder).unwrap())
                .or_insert(folder);
        }
        *picks = folders.into_values().collect();
    }
    body.bases.sort();
    let device = &mut s.devices[index];
    device.ack_seq = body.cursor;
    device.bases = body.bases;
    device.folders = body.folders;
    Json(device).into_response()
}
async fn device_code(State(server): State<MockServer>) -> Json<DeviceCode> {
    let code = Uuid::new_v4().to_string();
    server
        .store
        .lock()
        .unwrap()
        .codes
        .insert(code.clone(), Uuid::new_v4().to_string());
    Json(DeviceCode {
        device_code: code,
        user_code: "MOCK-ONLY".into(),
        verification_uri: "http://127.0.0.1:8788/mock-no-approval-required".into(),
        interval: 1,
        expires_in: 60,
    })
}
async fn poll_token(
    State(server): State<MockServer>,
    axum::Form(body): axum::Form<BTreeMap<String, String>>,
) -> Response {
    let mut s = server.store.lock().unwrap();
    if body.get("grant_type").map(String::as_str) == Some("refresh_token") {
        s.refresh_count += 1;
        if s.deny_refresh {
            return error(StatusCode::UNAUTHORIZED);
        }
        let Some(refresh) = body.get("refresh_token") else {
            return error(StatusCode::BAD_REQUEST);
        };
        let Some(old) = s.refresh.remove(refresh) else {
            return error(StatusCode::UNAUTHORIZED);
        };
        s.access.remove(&old);
    } else {
        let Some(code) = body.get("device_code") else {
            return error(StatusCode::BAD_REQUEST);
        };
        if s.codes.remove(code).is_none() {
            return error(StatusCode::BAD_REQUEST);
        }
    }
    let access_token = Uuid::new_v4().to_string();
    let refresh_token = Uuid::new_v4().to_string();
    s.access.insert(access_token.clone());
    s.refresh
        .insert(refresh_token.clone(), access_token.clone());
    Json(Token {
        access_token,
        refresh_token: Some(refresh_token),
        expires_in: 3600,
        expires_at: None,
    })
    .into_response()
}
async fn authorize_request(
    State(server): State<MockServer>,
    request: axum::extract::Request,
    next: axum::middleware::Next,
) -> Response {
    let authorized = {
        let s = server.store.lock().unwrap();
        !s.require_auth
            || request.uri().path().starts_with("/o/")
            || request
                .headers()
                .get("Authorization")
                .and_then(|h| h.to_str().ok())
                .and_then(|h| h.strip_prefix("Bearer "))
                .is_some_and(|token| s.access.contains(token))
    };
    if !authorized {
        return error(StatusCode::UNAUTHORIZED);
    }
    next.run(request).await
}

async fn stream(State(server): State<MockServer>, headers: HeaderMap) -> Response {
    let mut receiver = server.events.subscribe();
    let (current, allowed) = {
        let s = server.store.lock().unwrap();
        (s.seq, permitted(&s))
    };
    if !allowed {
        return error(StatusCode::UNAUTHORIZED);
    }
    let cursor = headers
        .get("Last-Event-ID")
        .and_then(|h| h.to_str().ok())
        .and_then(|h| h.parse::<u64>().ok())
        .unwrap_or(0);
    let events = async_stream::stream! {
        if current>cursor {yield Ok::<_,Infallible>(Event::default().event("change").id(current.to_string()).data(current.to_string()));}
        loop {match receiver.recv().await {Ok(seq)=>yield Ok(Event::default().event("change").id(seq.to_string()).data(seq.to_string())),Err(broadcast::error::RecvError::Lagged(_))=>yield Ok(Event::default().event("change").data("0")),Err(_)=>break}}
    };
    Sse::new(events)
        .keep_alive(KeepAlive::default())
        .into_response()
}
/// Integration-test helper: ephemeral loopback listener; caller aborts the task on drop.
pub async fn spawn(server: MockServer) -> anyhow::Result<(String, tokio::task::JoinHandle<()>)> {
    let listener = tokio::net::TcpListener::bind("127.0.0.1:0").await?;
    let url = format!("http://{}", listener.local_addr()?);
    let router = server.router();
    let task = tokio::spawn(async move {
        let _ = axum::serve(listener, router).await;
    });
    Ok((url, task))
}
