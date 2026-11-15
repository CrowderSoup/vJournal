//! The daemon, as an app talks to it: a save is answered while a sync is
//! still waiting on the server, and goes up once that sync is done.
use std::time::Duration;
use vj_mockserver::{spawn, MockServer};
use vj_sync::Engine;

#[tokio::test]
async fn a_save_is_not_held_up_by_a_sync() {
    let server = MockServer::new();
    let (url, task) = spawn(server.clone()).await.unwrap();
    let dir = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(dir.path().join("Notes")).unwrap();
    std::fs::write(dir.path().join("Notes/N.md"), b"first").unwrap();
    let mut engine =
        Engine::open(dir.path(), vj_api::Client::new(&url, None).unwrap(), "test").unwrap();
    let state = engine.vault.state_dir();
    // The first sync stops in the middle of sending N.md.
    let gate = server.pause_next_write();
    let (stop, stopped) = tokio::sync::oneshot::channel::<()>();
    let daemon = vj_daemon::run(
        &mut engine,
        3600,
        async {
            let _ = stopped.await;
        },
        |_| {},
    );
    let app = async {
        tokio::time::timeout(Duration::from_secs(5), gate.started.notified())
            .await
            .expect("the sync reached the server");
        let client = vj_ipc::Client::open(&state).unwrap();
        let note = client.read_note("Notes/N.md").await.unwrap();
        let saved = tokio::time::timeout(
            Duration::from_secs(2),
            client.write_note("Notes/N.md", "saved mid-sync", Some(note.hash)),
        )
        .await
        .expect("answered while the sync waits")
        .unwrap();
        assert_eq!(saved.content, "saved mid-sync");
        gate.resume.notify_one();
        // That sync sends "first"; the save goes up with the next.
        let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
        loop {
            let up = server
                .documents()
                .iter()
                .any(|d| d.content == b"saved mid-sync");
            if up {
                break;
            }
            assert!(tokio::time::Instant::now() < deadline, "the save went up");
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        let _ = stop.send(());
    };
    let (result, ()) = tokio::join!(daemon, app);
    result.unwrap();
    task.abort();
}
