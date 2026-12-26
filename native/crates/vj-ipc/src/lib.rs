//! Private, bounded JSON-RPC 2.0 over Unix sockets / Windows local named pipes.
//! The daemon remains the only engine owner. No OAuth credential crosses this channel.
use anyhow::{bail, Context, Result};
use serde::{de::DeserializeOwned, Deserialize, Serialize};
use serde_json::Value;
use std::{
    fs,
    io::Write,
    path::{Path, PathBuf},
    time::Duration,
};
use tokio::{
    io::{
        AsyncBufRead, AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt,
        BufReader,
    },
    sync::{broadcast, mpsc, oneshot, Semaphore},
    task::{JoinHandle, JoinSet},
};
use uuid::Uuid;
use vj_model::{Kind, Role};

const MAX_FRAME: usize = 12 * 1024 * 1024; // 2MB note, worst-case JSON escaping + envelope.
const DEADLINE: Duration = Duration::from_secs(120);
const CONFIG: &str = "ipc.json";
pub const MAX_NOTE_BYTES: usize = 2_000_000;

#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "method", content = "params", rename_all = "snake_case")]
pub enum Call {
    Status,
    SyncNow,
    Conflicts,
    Files,
    GetFolders,
    SetFolders {
        folders: Option<Vec<String>>,
    },
    /// The home screen's pins ("today" or a note or list's id), in order.
    GetHomePins,
    /// Replace them; sent to the server on the next sync.
    SetHomePins {
        pins: Vec<String>,
    },
    /// Cached collections (owned and shared with you).
    GetCollections,
    /// Create a collection on the server.
    CreateCollection {
        tag: String,
        #[serde(default)]
        name: String,
        #[serde(default)]
        colour: String,
        #[serde(default)]
        description: String,
        #[serde(default)]
        overview_note_id: Option<Uuid>,
        #[serde(default)]
        hide_prefix: String,
    },
    /// Update a collection on the server.
    UpdateCollection {
        id: Uuid,
        #[serde(default)]
        name: Option<String>,
        #[serde(default)]
        colour: Option<String>,
        #[serde(default)]
        description: Option<String>,
        #[serde(default)]
        overview_note_id: Option<Option<Uuid>>,
        #[serde(default)]
        hide_prefix: Option<String>,
        #[serde(default)]
        is_archived: Option<bool>,
    },
    /// Delete a collection on the server (files and tags stay).
    DeleteCollection {
        id: Uuid,
    },
    /// Share a collection with someone by username.
    ShareCollection {
        id: Uuid,
        username: String,
        role: String,
    },
    /// Remove someone's access to a collection.
    UnshareCollection {
        id: Uuid,
        username: String,
    },
    Download {
        path: String,
    },
    Evict {
        path: String,
    },
    /// FTS5 query syntax. Empty lists every file (the results view sorts it).
    Search {
        query: String,
    },
    Backlinks {
        target: String,
    },
    ReadNote {
        path: String,
    },
    /// An attachment's tags: its own, and those it gets from the notes
    /// that link to it. With `add` or `remove`, changes its own on the
    /// server first (needs a connection).
    FileTags {
        path: String,
        #[serde(default)]
        add: Vec<String>,
        #[serde(default)]
        remove: Vec<String>,
    },
    /// Notes close in meaning to this note, from the server (it has the
    /// embeddings): `[{id, path, title}]`. 503 when it can't be reached.
    Related {
        path: String,
    },
    /// A free place for a new attachment named `name` ("Notes/beach 2.jpg"
    /// when "beach.jpg" is taken, here or on the server), and where that is
    /// on this computer. For the app shell, which writes the file there.
    NewAttachment {
        name: String,
    },
    /// Where an attachment's bytes are on this computer, downloading it
    /// first if only its metadata is here. For the app shell, which serves
    /// images to the editor; the webview never sees file paths.
    AttachmentPath {
        path: String,
    },
    /// Add tags to, or take them out of, a note's own text and save it, as
    /// the server's `apps.files.tags.retag` does: filing a note into a
    /// collection or out of one (vTodo #609). Works offline; the save syncs
    /// like any other. Answers the saved Note.
    RetagNote {
        path: String,
        #[serde(default)]
        add: Vec<String>,
        #[serde(default)]
        remove: Vec<String>,
    },
    /// None means create-only. Existing notes require their exact last-read hash.
    WriteNote {
        path: String,
        content: String,
        if_hash: Option<String>,
    },
    /// Delete a note or list you own, if it's still what the app last read.
    /// The file goes at once and the server's copy with the next sync, which
    /// keeps it in Recently deleted. Works offline.
    DeleteNote {
        path: String,
        if_hash: String,
    },
    /// Give a note you own another name ("Garden plan", without .md), in the
    /// folder it's in. A name you already use gets a number. Works offline.
    /// Answers the Note at its new path.
    RenameNote {
        path: String,
        name: String,
    },
    /// Who a list of yours is shared with, from the server:
    /// `{shares: [{username, display_name, role}], people: [username]}`.
    FileShares {
        path: String,
    },
    /// Share a list of yours ("edit" or "read"), or change someone's access.
    ShareFile {
        path: String,
        username: String,
        role: String,
    },
    /// Take someone's access to a list away.
    UnshareFile {
        path: String,
        username: String,
    },
    Subscribe,
}
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct Status {
    pub cursor: u64,
    pub files: usize,
    pub queued: usize,
    pub conflicts: usize,
    #[serde(default)]
    pub metadata_only: usize,
}
/// An attachment's tags (Call::FileTags).
#[derive(Debug, Clone, Default, Serialize, Deserialize, PartialEq, Eq)]
pub struct FileTags {
    /// Stored on it: these can be removed.
    pub tags: Vec<String>,
    /// From the notes that link to it, not already among `tags`.
    pub from_notes: Vec<String>,
}
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct Entry {
    pub id: Uuid,
    pub path: String,
    pub kind: Kind,
    pub role: Role,
    pub revision: u64,
    pub state: String,
    #[serde(default = "default_local")]
    pub local: bool,
    #[serde(default)]
    pub title: Option<String>,
    /// Unix milliseconds. Absent from a daemon that predates the sidebar cap.
    #[serde(default)]
    pub modified_at: i64,
}
fn default_local() -> bool {
    true
}
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct Conflict {
    pub path: String,
    pub original_id: String,
}
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct SearchHit {
    pub id: String,
    pub title: String,
    /// Text around the matches, each between U+0002 and U+0003. Empty when
    /// nothing was typed. Absent from a daemon that predates the results view.
    #[serde(default)]
    pub snippet: String,
    #[serde(default)]
    pub tags: Vec<String>,
    /// A list's items: [left to do, all]. None for notes.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub items: Option<[u32; 2]>,
    /// A note on a list item (frontmatter `list:`), which the Inbox leaves out.
    #[serde(default, skip_serializing_if = "std::ops::Not::not")]
    pub item_note: bool,
}
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct Note {
    pub path: String,
    pub content: String,
    pub hash: String,
    pub readonly: bool,
}
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
#[serde(tag = "type", rename_all = "snake_case")]
pub enum Event {
    FileChanged {
        path: String,
    },
    SyncStatus {
        state: SyncState,
    },
    Conflict {
        path: String,
    },
    /// Slow subscribers must re-read status/tree; this is not a replication log.
    Lagged {
        missed: u64,
    },
}
/// The engine's sync loop, as `sync_status` events report it.
///
/// ```text
///   IDLE, PAUSED --a call that wakes sync (edit, sync_now, folders, pins)--> QUEUED
///   IDLE, PAUSED, QUEUED --sync starts (also timer, nudge, file watch)--> SYNCING
///   SYNCING --ok--> IDLE
///   SYNCING --failed--> PAUSED (retried after a backoff, or sooner if woken)
/// ```
///
/// Calls are served between syncs, so QUEUED never interrupts SYNCING.
/// `Disconnected` is never sent by an engine: the app reports it once a
/// subscription ends, and nothing follows on that subscription. A window
/// treats it as final until it connects again.
#[derive(Debug, Clone, Copy, Serialize, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum SyncState {
    Idle,
    Queued,
    Syncing,
    Paused,
    Disconnected,
    /// A state from a newer engine than this app.
    #[serde(other)]
    Unknown,
}
#[derive(Debug, Clone, Serialize, Deserialize, PartialEq, Eq)]
pub struct RpcError {
    pub code: i32,
    pub message: String,
}
impl std::fmt::Display for RpcError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{} ({})", self.message, self.code)
    }
}
impl std::error::Error for RpcError {}
impl RpcError {
    pub fn new(code: i32, message: impl Into<String>) -> Self {
        Self {
            code,
            message: message.into(),
        }
    }
}

// Deliberately no Debug: endpoint authentication is private runtime state.
#[derive(Serialize, Deserialize)]
struct Endpoint {
    version: u32,
    address: String,
    capability: String,
}
#[derive(Serialize, Deserialize)]
struct Request {
    jsonrpc: String,
    id: u64,
    auth: String,
    #[serde(flatten)]
    call: Call,
}
#[derive(Serialize, Deserialize)]
struct Response {
    jsonrpc: String,
    id: u64,
    #[serde(
        default,
        deserialize_with = "present_result",
        skip_serializing_if = "Option::is_none"
    )]
    result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<RpcError>,
}
fn present_result<'de, D: serde::Deserializer<'de>>(
    d: D,
) -> std::result::Result<Option<Value>, D::Error> {
    Value::deserialize(d).map(Some)
}
#[derive(Serialize, Deserialize)]
struct Notification {
    jsonrpc: String,
    method: String,
    params: Event,
}

async fn read_frame<T: DeserializeOwned>(reader: &mut (impl AsyncBufRead + Unpin)) -> Result<T> {
    let bytes = read_bounded(reader, MAX_FRAME).await?;
    serde_json::from_slice(&bytes).map_err(|_| anyhow::anyhow!("invalid IPC JSON"))
}
async fn read_bounded(reader: &mut (impl AsyncBufRead + Unpin), limit: usize) -> Result<Vec<u8>> {
    let mut bytes = Vec::new();
    reader
        .take(limit as u64 + 1)
        .read_until(b'\n', &mut bytes)
        .await?;
    if bytes.is_empty() {
        return Err(std::io::Error::from(std::io::ErrorKind::UnexpectedEof).into());
    }
    if bytes.len() > limit || bytes.last() != Some(&b'\n') {
        bail!("IPC frame too large or incomplete");
    }
    Ok(bytes)
}
async fn write_frame(writer: &mut (impl AsyncWrite + Unpin), value: &impl Serialize) -> Result<()> {
    let mut bytes = serde_json::to_vec(value)?;
    bytes.push(b'\n');
    if bytes.len() > MAX_FRAME {
        bail!("IPC frame too large");
    }
    writer.write_all(&bytes).await?;
    writer.flush().await?;
    Ok(())
}
fn private_state(state: &Path) -> Result<PathBuf> {
    if state.symlink_metadata()?.file_type().is_symlink() {
        bail!("IPC state must not be symlink");
    }
    let state = fs::canonicalize(state)?;
    if !state.is_dir() {
        bail!("IPC state is not a directory");
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if state.metadata()?.permissions().mode() & 0o077 != 0 {
            bail!("IPC state directory must be private (0700)");
        }
    }
    Ok(state)
}
fn load_endpoint(state: &Path) -> Result<Endpoint> {
    let path = state.join(CONFIG);
    let meta = path.symlink_metadata()?;
    if !meta.is_file() || meta.file_type().is_symlink() || meta.len() > 4096 {
        bail!("unsafe IPC endpoint file");
    }
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        if meta.permissions().mode() & 0o077 != 0 {
            bail!("IPC endpoint must be private (0600)");
        }
    }
    let value: Endpoint =
        serde_json::from_slice(&fs::read(path)?).context("invalid IPC endpoint")?;
    if value.version != 1
        || !value.address.starts_with("vj-")
        || !matches!(value.address.len(), 23 | 35)
        || !value.address[3..].bytes().all(|b| b.is_ascii_hexdigit())
        || Uuid::parse_str(&value.capability).is_err()
    {
        bail!("invalid IPC endpoint");
    }
    Ok(value)
}
fn save_endpoint(state: &Path, endpoint: &Endpoint) -> Result<()> {
    let path = state.join(CONFIG);
    if path
        .symlink_metadata()
        .is_ok_and(|m| !m.is_file() || m.file_type().is_symlink())
    {
        bail!("unsafe IPC endpoint destination");
    }
    let mut file = tempfile::NamedTempFile::new_in(state)?;
    #[cfg(unix)]
    {
        use std::os::unix::fs::PermissionsExt;
        file.as_file()
            .set_permissions(fs::Permissions::from_mode(0o600))?;
    }
    file.write_all(&serde_json::to_vec(endpoint)?)?;
    file.as_file().sync_all()?;
    file.persist(path).map_err(|e| e.error)?;
    #[cfg(unix)]
    fs::File::open(state)?.sync_all()?;
    Ok(())
}
#[cfg(unix)]
type Stream = tokio::net::UnixStream;
#[cfg(windows)]
type Stream = tokio::net::windows::named_pipe::NamedPipeClient;
async fn connect_stream(state: &Path, address: &str) -> Result<Stream> {
    #[cfg(unix)]
    {
        Ok(Stream::connect(state.join(address)).await?)
    }
    #[cfg(windows)]
    {
        let _ = state;
        let deadline = tokio::time::Instant::now() + Duration::from_secs(5);
        loop {
            match tokio::net::windows::named_pipe::ClientOptions::new()
                .open(format!(r"\\.\pipe\{address}"))
            {
                Ok(pipe) => return Ok(pipe),
                Err(e)
                    if e.raw_os_error() == Some(231) && tokio::time::Instant::now() < deadline =>
                {
                    tokio::time::sleep(Duration::from_millis(20)).await
                }
                Err(e) => return Err(e.into()),
            }
        }
    }
}
/// Reopen endpoint per new Client so a restarted daemon never reuses a stale capability.
pub struct Client {
    state: PathBuf,
    endpoint: Endpoint,
}
impl Client {
    pub fn open(state: impl AsRef<Path>) -> Result<Self> {
        let state = private_state(state.as_ref())?;
        let endpoint = load_endpoint(&state)?;
        Ok(Self { state, endpoint })
    }
    async fn handshake(&self, call: Call) -> Result<BufReader<Stream>> {
        let stream = connect_stream(&self.state, &self.endpoint.address).await?;
        let mut reader = BufReader::new(stream);
        let request = Request {
            jsonrpc: "2.0".into(),
            id: 1,
            auth: self.endpoint.capability.clone(),
            call,
        };
        write_frame(reader.get_mut(), &request).await?;
        Ok(reader)
    }
    pub async fn request(&self, call: Call) -> Result<Value> {
        if matches!(call, Call::Subscribe) {
            bail!("use events() for subscriptions");
        }
        tokio::time::timeout(DEADLINE, async {
            let mut reader = self.handshake(call).await?;
            response(&mut reader).await
        })
        .await
        .context("IPC request timed out")?
    }
    async fn typed<T: DeserializeOwned>(&self, call: Call) -> Result<T> {
        serde_json::from_value(self.request(call).await?).context("invalid typed IPC result")
    }
    pub async fn status(&self) -> Result<Status> {
        self.typed(Call::Status).await
    }
    pub async fn sync_now(&self) -> Result<Status> {
        self.typed(Call::SyncNow).await
    }
    pub async fn files(&self) -> Result<Vec<Entry>> {
        self.typed(Call::Files).await
    }
    pub async fn folder_picks(&self) -> Result<Option<Vec<String>>> {
        self.typed(Call::GetFolders).await
    }
    pub async fn set_folder_picks(
        &self,
        folders: Option<Vec<String>>,
    ) -> Result<Option<Vec<String>>> {
        self.typed(Call::SetFolders { folders }).await
    }
    pub async fn home_pins(&self) -> Result<Vec<String>> {
        self.typed(Call::GetHomePins).await
    }
    pub async fn set_home_pins(&self, pins: Vec<String>) -> Result<Vec<String>> {
        self.typed(Call::SetHomePins { pins }).await
    }
    pub async fn collections(&self) -> Result<Vec<vj_model::collections::Collection>> {
        self.typed(Call::GetCollections).await
    }
    pub async fn download(&self, path: &str) -> Result<vj_model::FileMeta> {
        self.typed(Call::Download { path: path.into() }).await
    }
    pub async fn evict(&self, path: &str) -> Result<Status> {
        self.typed(Call::Evict { path: path.into() }).await
    }
    pub async fn conflicts(&self) -> Result<Vec<Conflict>> {
        self.typed(Call::Conflicts).await
    }
    pub async fn search(&self, query: &str) -> Result<Vec<SearchHit>> {
        self.typed(Call::Search {
            query: query.into(),
        })
        .await
    }
    pub async fn backlinks(&self, target: &str) -> Result<Vec<String>> {
        self.typed(Call::Backlinks {
            target: target.into(),
        })
        .await
    }
    pub async fn read_note(&self, path: &str) -> Result<Note> {
        self.typed(Call::ReadNote { path: path.into() }).await
    }
    pub async fn delete_note(&self, path: &str, if_hash: &str) -> Result<Value> {
        self.typed(Call::DeleteNote {
            path: path.into(),
            if_hash: if_hash.into(),
        })
        .await
    }
    pub async fn write_note(
        &self,
        path: &str,
        content: &str,
        if_hash: Option<String>,
    ) -> Result<Note> {
        self.typed(Call::WriteNote {
            path: path.into(),
            content: content.into(),
            if_hash,
        })
        .await
    }
    pub async fn events(&self) -> Result<Subscription> {
        tokio::time::timeout(Duration::from_secs(5), async {
            let mut reader = self.handshake(Call::Subscribe).await?;
            response(&mut reader).await?;
            Ok(Subscription { reader })
        })
        .await
        .context("IPC subscribe timed out")?
    }
}
async fn response(reader: &mut BufReader<Stream>) -> Result<Value> {
    let response: Response = read_frame(reader).await?;
    if response.jsonrpc != "2.0" || response.id != 1 {
        bail!("invalid IPC response");
    }
    match (response.result, response.error) {
        (Some(value), None) => Ok(value),
        (None, Some(error)) => Err(error.into()),
        _ => bail!("invalid IPC result/error envelope"),
    }
}
pub struct Subscription {
    reader: BufReader<Stream>,
}
impl Subscription {
    pub async fn next(&mut self) -> Result<Option<Event>> {
        match read_frame::<Notification>(&mut self.reader).await {
            Ok(n) if n.jsonrpc == "2.0" && n.method == "event" => Ok(Some(n.params)),
            Ok(_) => bail!("invalid IPC event"),
            Err(e)
                if e.downcast_ref::<std::io::Error>().is_some_and(|e| {
                    matches!(
                        e.kind(),
                        std::io::ErrorKind::UnexpectedEof
                            | std::io::ErrorKind::BrokenPipe
                            | std::io::ErrorKind::ConnectionReset
                            | std::io::ErrorKind::ConnectionAborted
                    )
                }) =>
            {
                Ok(None)
            }
            Err(e) => Err(e),
        }
    }
}
pub struct Incoming {
    pub call: Call,
    reply: oneshot::Sender<std::result::Result<Value, RpcError>>,
}
impl Incoming {
    /// A timed-out queue entry must not perform a later surprise write.
    pub fn is_cancelled(&self) -> bool {
        self.reply.is_closed()
    }
    pub fn respond(self, result: std::result::Result<impl Serialize, RpcError>) {
        let result = result.and_then(|v| {
            serde_json::to_value(v)
                .map_err(|_| RpcError::new(-32603, "IPC result serialization failed"))
        });
        let _ = self.reply.send(result);
    }
}
/// Caller must own the vault's single-engine lock before binding. Drop closes all clients.
pub struct Server {
    requests: mpsc::Receiver<Incoming>,
    events: broadcast::Sender<Event>,
    task: JoinHandle<()>,
    state: PathBuf,
    address: String,
    _lock: fs::File,
}
impl Server {
    pub fn bind(state: impl AsRef<Path>) -> Result<Self> {
        let state = private_state(state.as_ref())?;
        let lock_path = state.join("ipc.lock");
        if lock_path
            .symlink_metadata()
            .is_ok_and(|m| !m.is_file() || m.file_type().is_symlink())
        {
            bail!("unsafe IPC lock path");
        }
        let lock = fs::OpenOptions::new()
            .create(true)
            .truncate(false)
            .read(true)
            .write(true)
            .open(lock_path)?;
        fs2::FileExt::try_lock_exclusive(&lock).context("another IPC server owns this vault")?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::FileTypeExt;
            // Only stale sockets from this protocol, never arbitrary files/symlinks.
            for entry in fs::read_dir(&state)? {
                let entry = entry?;
                let name = entry.file_name();
                let name = name.to_string_lossy();
                if name.starts_with("vj-")
                    && matches!(name.len(), 23 | 35)
                    && name[3..].bytes().all(|b| b.is_ascii_hexdigit())
                    && entry.file_type()?.is_socket()
                {
                    fs::remove_file(entry.path())?;
                }
            }
        }
        let endpoint = Endpoint {
            version: 1,
            address: format!("vj-{}", &Uuid::new_v4().simple().to_string()[..20]),
            capability: Uuid::new_v4().to_string(),
        };
        #[cfg(unix)]
        let listener = tokio::net::UnixListener::bind(state.join(&endpoint.address))
            .context("bind private IPC socket (Unix paths have a platform length limit)")?;
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(
                state.join(&endpoint.address),
                fs::Permissions::from_mode(0o600),
            )?;
        }
        #[cfg(windows)]
        let listener = tokio::net::windows::named_pipe::ServerOptions::new()
            .first_pipe_instance(true)
            .reject_remote_clients(true)
            .create(format!(r"\\.\pipe\{}", endpoint.address))?;
        save_endpoint(&state, &endpoint)?;
        let (sender, requests) = mpsc::channel(32);
        let (events, _) = broadcast::channel(128);
        let outgoing = events.clone();
        let address = endpoint.address.clone();
        let task = tokio::spawn(async move {
            let permits = std::sync::Arc::new(Semaphore::new(16));
            let mut connections = JoinSet::new();
            #[cfg(windows)]
            let mut listener = listener;
            loop {
                #[cfg(unix)]
                let accepted = tokio::select! {
                    result=listener.accept()=>result.map(|(s,_)|s),
                    _=connections.join_next(),if !connections.is_empty()=>continue,
                };
                #[cfg(windows)]
                let accepted = tokio::select! {
                    result=listener.connect()=>match result {
                        Ok(())=>match tokio::net::windows::named_pipe::ServerOptions::new().reject_remote_clients(true).create(format!(r"\\.\pipe\{}",endpoint.address)) {
                            Ok(next)=>Ok(std::mem::replace(&mut listener,next)), Err(_)=>break,
                        },
                        Err(e)=>Err(e),
                    },
                    _=connections.join_next(),if !connections.is_empty()=>continue,
                };
                let Ok(stream) = accepted else { break };
                let Ok(permit) = permits.clone().try_acquire_owned() else {
                    continue;
                };
                let auth = endpoint.capability.clone();
                let sender = sender.clone();
                let events = outgoing.clone();
                connections.spawn(async move {
                    let _permit = permit;
                    let _ = connection(stream, &auth, sender, events).await;
                });
            }
        });
        Ok(Self {
            requests,
            events,
            task,
            state,
            address,
            _lock: lock,
        })
    }
    pub async fn next(&mut self) -> Option<Incoming> {
        self.requests.recv().await
    }
    pub fn emit(&self, event: Event) {
        let _ = self.events.send(event);
    }
}
impl Drop for Server {
    fn drop(&mut self) {
        self.task.abort();
        if load_endpoint(&self.state).is_ok_and(|e| e.address == self.address) {
            let _ = fs::remove_file(self.state.join(CONFIG));
        }
        #[cfg(unix)]
        let _ = fs::remove_file(self.state.join(&self.address));
    }
}
async fn connection<S: AsyncRead + AsyncWrite + Unpin>(
    stream: S,
    auth: &str,
    sender: mpsc::Sender<Incoming>,
    events: broadcast::Sender<Event>,
) -> Result<()> {
    let mut stream = BufReader::new(stream);
    let request: Request =
        tokio::time::timeout(Duration::from_secs(5), read_frame(&mut stream)).await??;
    let id = request.id;
    let error = if request.jsonrpc != "2.0" {
        Some(RpcError::new(-32600, "JSON-RPC 2.0 required"))
    } else if request.auth != auth {
        Some(RpcError::new(-32001, "IPC authorization required"))
    } else {
        None
    };
    if let Some(error) = error {
        return write_frame(
            stream.get_mut(),
            &Response {
                jsonrpc: "2.0".into(),
                id,
                result: None,
                error: Some(error),
            },
        )
        .await;
    }
    if request.call == Call::Subscribe {
        let mut subscriber = events.subscribe();
        write_frame(
            stream.get_mut(),
            &Response {
                jsonrpc: "2.0".into(),
                id,
                result: Some(serde_json::json!({"subscribed":true})),
                error: None,
            },
        )
        .await?;
        loop {
            let event = match subscriber.recv().await {
                Ok(event) => event,
                Err(broadcast::error::RecvError::Lagged(missed)) => Event::Lagged { missed },
                Err(broadcast::error::RecvError::Closed) => return Ok(()),
            };
            tokio::time::timeout(
                Duration::from_secs(5),
                write_frame(
                    stream.get_mut(),
                    &Notification {
                        jsonrpc: "2.0".into(),
                        method: "event".into(),
                        params: event,
                    },
                ),
            )
            .await??;
        }
    }
    let (reply, receiver) = oneshot::channel();
    let result = match sender.try_send(Incoming {
        call: request.call,
        reply,
    }) {
        Ok(()) => match tokio::time::timeout(DEADLINE, receiver).await {
            Ok(Ok(result)) => result,
            _ => Err(RpcError::new(-32002, "daemon busy or unavailable")),
        },
        Err(_) => Err(RpcError::new(-32002, "daemon request queue full")),
    };
    let (result, error) = match result {
        Ok(value) => (Some(value), None),
        Err(error) => (None, Some(error)),
    };
    tokio::time::timeout(
        Duration::from_secs(5),
        write_frame(
            stream.get_mut(),
            &Response {
                jsonrpc: "2.0".into(),
                id,
                result,
                error,
            },
        ),
    )
    .await??;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    fn state() -> tempfile::TempDir {
        let dir = tempfile::tempdir().unwrap();
        #[cfg(unix)]
        {
            use std::os::unix::fs::PermissionsExt;
            fs::set_permissions(dir.path(), fs::Permissions::from_mode(0o700)).unwrap();
        }
        dir
    }
    #[tokio::test]
    async fn typed_status_and_error_roundtrip() {
        let state = state();
        let mut server = Server::bind(state.path()).unwrap();
        let client = Client::open(state.path()).unwrap();
        let (done, finished) = oneshot::channel();
        let service = tokio::spawn(async move {
            let request = server.next().await.unwrap();
            assert_eq!(request.call, Call::Status);
            request.respond(Ok::<_, RpcError>(Status {
                cursor: 12,
                ..Status::default()
            }));
            let request = server.next().await.unwrap();
            assert!(matches!(request.call, Call::ReadNote { .. }));
            request.respond(Err::<Note, _>(RpcError::new(404, "note not found")));
            let _ = finished.await;
        });
        assert_eq!(client.status().await.unwrap().cursor, 12);
        let error = client.read_note("Missing.md").await.unwrap_err();
        assert_eq!(error.downcast_ref::<RpcError>().unwrap().code, 404);
        let _ = done.send(());
        service.await.unwrap();
    }
    #[tokio::test]
    async fn events_and_cleanup() {
        let state = state();
        let server = Server::bind(state.path()).unwrap();
        let client = Client::open(state.path()).unwrap();
        let mut events = client.events().await.unwrap();
        let expected = [
            Event::FileChanged {
                path: "é.md".into(),
            },
            Event::SyncStatus {
                state: SyncState::Idle,
            },
            Event::Conflict {
                path: "Conflicts/A.md".into(),
            },
        ];
        for event in expected {
            server.emit(event.clone());
            assert_eq!(events.next().await.unwrap(), Some(event));
        }
        drop(server);
        assert!(!state.path().join(CONFIG).exists());
        assert!(tokio::time::timeout(Duration::from_secs(1), events.next())
            .await
            .unwrap()
            .unwrap()
            .is_none());
    }
    #[tokio::test]
    async fn rejects_wrong_capability_without_dispatching() {
        let state = state();
        let server = Server::bind(state.path()).unwrap();
        let mut client = Client::open(state.path()).unwrap();
        client.endpoint.capability = Uuid::new_v4().to_string();
        let error = client.status().await.unwrap_err();
        assert_eq!(error.downcast_ref::<RpcError>().unwrap().code, -32001);
        assert!(server.requests.is_empty());
    }
    #[test]
    fn sync_states_keep_their_wire_names() {
        for (state, name) in [
            (SyncState::Idle, "idle"),
            (SyncState::Queued, "queued"),
            (SyncState::Syncing, "syncing"),
            (SyncState::Paused, "paused"),
            (SyncState::Disconnected, "disconnected"),
        ] {
            let event = serde_json::json!({"type": "sync_status", "state": name});
            assert_eq!(
                serde_json::to_value(Event::SyncStatus { state }).unwrap(),
                event
            );
            assert_eq!(
                serde_json::from_value::<Event>(event).unwrap(),
                Event::SyncStatus { state }
            );
        }
        let newer = serde_json::json!({"type": "sync_status", "state": "indexing"});
        assert_eq!(
            serde_json::from_value::<Event>(newer).unwrap(),
            Event::SyncStatus {
                state: SyncState::Unknown
            }
        );
    }
    #[tokio::test]
    async fn unicode_and_escaped_note_payload_roundtrip() {
        let state = state();
        let mut server = Server::bind(state.path()).unwrap();
        let client = Client::open(state.path()).unwrap();
        let content = format!("é\r\n{}", "\0".repeat(MAX_NOTE_BYTES - 4));
        let expected = content.clone();
        let (done, finished) = oneshot::channel();
        let service = tokio::spawn(async move {
            let request = server.next().await.unwrap();
            match &request.call {
                Call::WriteNote {
                    path,
                    content,
                    if_hash,
                } => {
                    assert_eq!(path, "日記.md");
                    assert_eq!(content, &expected);
                    assert!(if_hash.is_none());
                }
                _ => panic!("wrong call"),
            }
            request.respond(Ok::<_, RpcError>(Note {
                path: "日記.md".into(),
                content: expected,
                hash: "test".into(),
                readonly: false,
            }));
            let _ = finished.await;
        });
        assert_eq!(
            client
                .write_note("日記.md", &content, None)
                .await
                .unwrap()
                .content,
            content
        );
        let _ = done.send(());
        service.await.unwrap();
    }
    #[tokio::test]
    async fn bounded_framing_rejects_overlong_and_incomplete_lines() {
        for bytes in [b"123456789\n".as_slice(), b"123".as_slice()] {
            let mut reader = BufReader::new(bytes);
            assert!(read_bounded(&mut reader, 8).await.is_err());
        }
        let mut reader = BufReader::new(b"12\n".as_slice());
        assert_eq!(read_bounded(&mut reader, 8).await.unwrap(), b"12\n");
    }
    #[tokio::test]
    async fn second_server_cannot_replace_live_endpoint() {
        let state = state();
        let server = Server::bind(state.path()).unwrap();
        assert!(Server::bind(state.path()).is_err());
        let endpoint = Client::open(state.path()).unwrap();
        assert_eq!(endpoint.endpoint.address, server.address);
        drop(server);
        assert!(Server::bind(state.path()).is_ok());
    }
    #[tokio::test]
    async fn null_result_is_a_valid_json_rpc_result() {
        let state = state();
        let mut server = Server::bind(state.path()).unwrap();
        let client = Client::open(state.path()).unwrap();
        let (done, finished) = oneshot::channel();
        let service = tokio::spawn(async move {
            server.next().await.unwrap().respond(Ok::<_, RpcError>(()));
            let _ = finished.await;
        });
        assert!(client.request(Call::Status).await.unwrap().is_null());
        let _ = done.send(());
        service.await.unwrap();
    }
    #[tokio::test]
    async fn slow_subscribers_get_explicit_gap_event() {
        let state = state();
        let server = Server::bind(state.path()).unwrap();
        let client = Client::open(state.path()).unwrap();
        let mut events = client.events().await.unwrap();
        for _ in 0..200 {
            server.emit(Event::SyncStatus {
                state: SyncState::Syncing,
            });
        }
        assert!(matches!(events.next().await.unwrap(),Some(Event::Lagged {missed}) if missed>0));
    }
    #[test]
    fn timed_out_queue_entry_is_cancelled() {
        let (reply, receiver) = oneshot::channel();
        let incoming = Incoming {
            call: Call::Status,
            reply,
        };
        assert!(!incoming.is_cancelled());
        drop(receiver);
        assert!(incoming.is_cancelled());
    }
    #[cfg(unix)]
    #[tokio::test]
    async fn mac_style_canonical_temp_vault_path_fits_socket_limit() {
        use std::os::unix::{ffi::OsStrExt, fs::PermissionsExt};
        let base = state();
        let root = fs::canonicalize(base.path()).unwrap();
        let length = root.as_os_str().as_bytes().len();
        let nested = root.join("x".repeat(75 - length - 1));
        fs::create_dir(&nested).unwrap();
        fs::set_permissions(&nested, fs::Permissions::from_mode(0o700)).unwrap();
        let server = Server::bind(&nested).unwrap();
        assert!(nested.join(&server.address).as_os_str().as_bytes().len() < 104);
    }
    #[test]
    fn endpoint_validation_rejects_arbitrary_addresses() {
        let state = state();
        save_endpoint(
            state.path(),
            &Endpoint {
                version: 1,
                address: "../../other".into(),
                capability: Uuid::new_v4().to_string(),
            },
        )
        .unwrap();
        assert!(Client::open(state.path()).is_err());
    }
    #[cfg(unix)]
    #[test]
    fn endpoint_permissions_and_symlinks() {
        use std::os::unix::fs::{symlink, PermissionsExt};
        let state = state();
        let target = state.path().join("target");
        fs::write(&target, b"private").unwrap();
        symlink(&target, state.path().join(CONFIG)).unwrap();
        let endpoint = Endpoint {
            version: 1,
            address: format!("vj-{}", &Uuid::new_v4().simple().to_string()[..20]),
            capability: Uuid::new_v4().to_string(),
        };
        assert!(save_endpoint(state.path(), &endpoint).is_err());
        assert!(Client::open(state.path()).is_err());
        fs::remove_file(state.path().join(CONFIG)).unwrap();
        save_endpoint(state.path(), &endpoint).unwrap();
        assert_eq!(
            fs::metadata(state.path().join(CONFIG))
                .unwrap()
                .permissions()
                .mode()
                & 0o777,
            0o600
        );
        fs::set_permissions(state.path(), fs::Permissions::from_mode(0o755)).unwrap();
        assert!(Client::open(state.path()).is_err());
    }
}
