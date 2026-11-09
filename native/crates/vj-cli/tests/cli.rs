//! Exercises the actual built CLI executable, not an alternate test-only API.
use std::{
    fs,
    process::{Command, Output, Stdio},
    time::{Duration, Instant},
};
use tempfile::TempDir;
use vj_mockserver::{spawn, MockServer};
use vj_model::Kind;
struct ChildGuard(Option<std::process::Child>);
impl Drop for ChildGuard {
    fn drop(&mut self) {
        if let Some(child) = self.0.as_mut() {
            let _ = child.kill();
            let _ = child.wait();
        }
    }
}
struct Harness {
    server: MockServer,
    url: String,
    vault: TempDir,
    task: tokio::task::JoinHandle<()>,
}
impl Harness {
    async fn new() -> Self {
        let server = MockServer::new();
        let (url, task) = spawn(server.clone()).await.unwrap();
        Self {
            server,
            url,
            vault: TempDir::new().unwrap(),
            task,
        }
    }
    fn command(&self) -> Command {
        let mut c = Command::new(env!("CARGO_BIN_EXE_vj"));
        c.args([
            "--vault",
            self.vault.path().to_str().unwrap(),
            "--server",
            &self.url,
        ]);
        c
    }
    fn run(&self, args: &[&str]) -> Output {
        let o = self.command().args(args).output().unwrap();
        assert!(
            o.status.success(),
            "CLI failed: {}",
            String::from_utf8_lossy(&o.stderr)
        );
        o
    }
}
impl Drop for Harness {
    fn drop(&mut self) {
        self.task.abort();
    }
}
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn quickstart_pull_edit_push_status_search_and_conflicts() {
    let h = Harness::new().await;
    let doc = h.server.seed("Welcome.md", Kind::Note, b"welcome\n");
    h.run(&["sync"]);
    assert_eq!(
        fs::read(h.vault.path().join("Welcome.md")).unwrap(),
        b"welcome\n"
    );
    fs::write(
        h.vault.path().join("Welcome.md"),
        b"workingword [[Backlink]]\n",
    )
    .unwrap();
    let status = h.run(&["status", "--scan"]);
    assert!(String::from_utf8_lossy(&status.stdout).contains("queued=1"));
    let search = h.run(&["search", "workingword"]);
    assert!(String::from_utf8_lossy(&search.stdout).contains("Welcome.md"));
    h.run(&["sync"]);
    assert_eq!(
        h.server.document(doc.meta.id).content,
        b"workingword [[Backlink]]\n"
    );
    assert!(h.run(&["conflicts"]).stdout.is_empty());
}
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn mock_login_persists_config_without_printing_credentials() {
    let h = Harness::new().await;
    let output = h.run(&["login", "--name", "test-laptop", "--allow-file-storage"]);
    let stdout = String::from_utf8_lossy(&output.stdout);
    assert!(stdout.contains("Logged in"));
    assert!(!stdout.contains("access_token"));
    assert!(!stdout.contains("refresh_token"));
    let config = fs::read_to_string(h.vault.path().join(".vj/config.json")).unwrap();
    assert!(config.contains("test-laptop"));
    assert!(!config.contains("access_token"));
    h.run(&["sync"]);
}
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn daemon_pushes_watcher_edits_without_self_wake_storm() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    let child = h
        .command()
        .args(["sync", "--daemon", "--interval", "10"])
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let mut guard = ChildGuard(Some(child));
    let start = Instant::now();
    while !h.vault.path().join("N.md").exists() {
        assert!(start.elapsed() < Duration::from_secs(10));
        std::thread::sleep(Duration::from_millis(20));
    }
    // The watcher starts before initial sync, so the first file event is safe too.
    fs::write(h.vault.path().join("N.md"), b"watcher edit").unwrap();
    let start = Instant::now();
    while h.server.document(doc.meta.id).content != b"watcher edit" {
        assert!(start.elapsed() < Duration::from_secs(8));
        std::thread::sleep(Duration::from_millis(20));
    }
    let status = h.run(&["status"]);
    assert!(String::from_utf8_lossy(&status.stdout).contains("files=1"));
    std::thread::sleep(Duration::from_millis(1300));
    let mut child = guard.0.take().unwrap();
    child.kill().unwrap();
    let output = child.wait_with_output().unwrap();
    let lines = String::from_utf8_lossy(&output.stdout).lines().count();
    assert!(
        lines < 8,
        "internal .vj writes caused a wake storm ({lines} syncs)"
    );
    // OS-released advisory lock permits a new engine after abrupt termination.
    h.run(&["sync"]);
}
#[test]
fn help_and_invalid_interval() {
    assert!(Command::new(env!("CARGO_BIN_EXE_vj"))
        .arg("--help")
        .output()
        .unwrap()
        .status
        .success());
    assert!(!Command::new(env!("CARGO_BIN_EXE_vj"))
        .args(["sync", "--daemon", "--interval", "0"])
        .output()
        .unwrap()
        .status
        .success());
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn daemon_ipc_edits_search_events_conflicts_and_restart() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base\n");
    let spawn_daemon = || {
        h.command()
            .args(["sync", "--daemon", "--interval", "10"])
            .stdout(Stdio::null())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap()
    };
    let mut guard = ChildGuard(Some(spawn_daemon()));
    let start = Instant::now();
    while !h.vault.path().join("N.md").exists() || !h.vault.path().join(".vj/ipc.json").exists() {
        assert!(start.elapsed() < Duration::from_secs(10));
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    let client = vj_ipc::Client::open(h.vault.path().join(".vj")).unwrap();
    assert_eq!(client.status().await.unwrap().files, 1);
    assert_eq!(client.files().await.unwrap()[0].id, doc.meta.id);
    let note = client.read_note("N.md").await.unwrap();
    let mut events = client.events().await.unwrap();
    let gate = h.server.pause_next_write();
    client
        .write_note("N.md", "localword [[Ref]]\n", Some(note.hash.clone()))
        .await
        .unwrap();
    tokio::time::timeout(Duration::from_secs(5), gate.started.notified())
        .await
        .unwrap();
    h.server.edit(doc.meta.id, b"webword\n");
    gate.resume.notify_one();
    tokio::time::timeout(Duration::from_secs(5), async {
        loop {
            if matches!(
                events.next().await.unwrap(),
                Some(vj_ipc::Event::Conflict { .. })
            ) {
                break;
            }
        }
    })
    .await
    .unwrap();
    assert_eq!(client.conflicts().await.unwrap().len(), 1);
    assert_eq!(client.search("localword").await.unwrap().len(), 1);
    assert!(!client.backlinks("Ref").await.unwrap().is_empty());
    assert_eq!(client.read_note("N.md").await.unwrap().content, "webword\n");
    let error = client
        .write_note("N.md", "stale\n", Some(note.hash))
        .await
        .unwrap_err();
    assert_eq!(error.downcast_ref::<vj_ipc::RpcError>().unwrap().code, 409);
    client.sync_now().await.unwrap();
    // Abrupt death releases both engine and IPC locks; new capability + stale socket cleanup.
    let mut child = guard.0.take().unwrap();
    child.kill().unwrap();
    child.wait().unwrap();
    guard.0 = Some(spawn_daemon());
    let start = Instant::now();
    loop {
        if let Ok(fresh) = vj_ipc::Client::open(h.vault.path().join(".vj")) {
            if fresh.status().await.is_ok() {
                break;
            }
        }
        assert!(start.elapsed() < Duration::from_secs(10));
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
}

#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn selective_cli_metadata_search_download_and_clean_eviction() {
    let h = Harness::new().await;
    h.server.seed("Notes/A.md", Kind::Note, b"selected");
    let other = h.server.seed(
        "Other/B.md",
        Kind::Note,
        b"---\ntitle: Searchtitleword\n---\nbodyword",
    );
    h.run(&["folders", "Notes"]);
    h.run(&["sync"]);
    assert!(h.vault.path().join("Notes/A.md").exists());
    assert!(!h.vault.path().join("Other/B.md").exists());
    assert!(
        String::from_utf8_lossy(&h.run(&["search", "Searchtitleword"]).stdout)
            .contains("Other/B.md")
    );
    let status = h.run(&["status"]);
    assert!(String::from_utf8_lossy(&status.stdout).contains("metadata_only=1"));
    h.run(&["download", "Other/B.md"]);
    assert!(h.vault.path().join("Other/B.md").exists());
    h.run(&["evict", "Other/B.md"]);
    h.run(&["sync"]);
    assert!(!h.vault.path().join("Other/B.md").exists());
    assert!(!h.server.document(other.meta.id).meta.deleted);
    h.run(&["folders", "--none"]);
    fs::write(h.vault.path().join("Notes/A.md"), b"dirty").unwrap();
    assert!(!h
        .command()
        .args(["evict", "Notes/A.md"])
        .output()
        .unwrap()
        .status
        .success());
    assert_eq!(
        fs::read(h.vault.path().join("Notes/A.md")).unwrap(),
        b"dirty"
    );
}
#[tokio::test(flavor = "multi_thread", worker_threads = 2)]
async fn daemon_selective_read_downloads_on_open_and_cli_routes_to_ipc() {
    let h = Harness::new().await;
    let a = h.server.seed("Notes/A.md", Kind::Note, b"selected");
    let b = h.server.seed("Other/B.md", Kind::Note, b"bodyword");
    h.run(&["folders", "--none"]);
    let child = h
        .command()
        .args(["sync", "--daemon", "--interval", "10"])
        .stdout(Stdio::null())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    let _guard = ChildGuard(Some(child));
    let start = Instant::now();
    let client = loop {
        if let Ok(client) = vj_ipc::Client::open(h.vault.path().join(".vj")) {
            if client
                .status()
                .await
                .is_ok_and(|status| status.metadata_only == 2)
            {
                break client;
            }
        }
        assert!(start.elapsed() < Duration::from_secs(10));
        tokio::time::sleep(Duration::from_millis(20)).await;
    };
    assert_eq!(h.server.content_reads(), 0);
    assert!(client.files().await.unwrap().iter().all(|f| !f.local));
    assert_eq!(client.folder_picks().await.unwrap(), Some(vec![]));
    assert_eq!(
        client.read_note("Other/B.md").await.unwrap().content,
        "bodyword"
    );
    assert_eq!(h.server.content_reads(), 1);
    assert!(
        client
            .files()
            .await
            .unwrap()
            .into_iter()
            .find(|f| f.id == b.meta.id)
            .unwrap()
            .local
    );
    h.run(&["folders", "Notes"]); // Must not attempt a second engine while the daemon owns it.
    let start = Instant::now();
    while !h.vault.path().join("Notes/A.md").exists() {
        assert!(start.elapsed() < Duration::from_secs(5));
        tokio::time::sleep(Duration::from_millis(20)).await;
    }
    assert!(
        client
            .files()
            .await
            .unwrap()
            .into_iter()
            .find(|f| f.id == a.meta.id)
            .unwrap()
            .local
    );
    h.run(&["evict", "Other/B.md"]);
    assert!(!h.vault.path().join("Other/B.md").exists());
    h.run(&["download", "Other/B.md"]);
    assert!(h.vault.path().join("Other/B.md").exists());
    assert!(!h.server.document(b.meta.id).meta.deleted);
}
