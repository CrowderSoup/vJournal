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

#[tokio::test]
async fn creating_todays_note_mid_sync_is_visible_and_reconciles() {
    let server = MockServer::new();
    let (url, task) = spawn(server.clone()).await.unwrap();
    let dir = tempfile::tempdir().unwrap();
    std::fs::create_dir_all(dir.path().join("Notes")).unwrap();
    std::fs::write(dir.path().join("Notes/Other.md"), b"other").unwrap();
    let mut engine =
        Engine::open(dir.path(), vj_api::Client::new(&url, None).unwrap(), "test").unwrap();
    let state = engine.vault.state_dir();
    // Pause the first sync while pushing Other.md so the app can create today's
    // note mid-sync, and seed the server's own copy of today's note too.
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
        let mut events = client.events().await.unwrap();
        // Server creates today's note while our first sync is still in flight.
        server.seed("Notes/2026-11-20.md", vj_model::Kind::Note, b"from web\n");
        // User taps Today's note mid-sync: creates an empty local note.
        let made = client
            .write_note("Notes/2026-11-20.md", "", None)
            .await
            .unwrap();
        assert_eq!(made.path, "Notes/2026-11-20.md");
        // The brand-new file is immediately visible in `files` so the UI can open it.
        let files = client.files().await.unwrap();
        assert!(
            files.iter().any(|f| f.path == "Notes/2026-11-20.md"),
            "new file created mid-sync is listed immediately"
        );
        // Creating/saving mid-sync must not downgrade `Syncing` to `Queued`.
        let mut saw_queued_mid_sync = false;
        while let Ok(Ok(Some(ev))) =
            tokio::time::timeout(Duration::from_millis(50), events.next()).await
        {
            if matches!(
                ev,
                vj_ipc::Event::SyncStatus {
                    state: vj_ipc::SyncState::Queued
                }
            ) {
                saw_queued_mid_sync = true;
            }
        }
        assert!(
            !saw_queued_mid_sync,
            "must not emit Queued while a sync is still running"
        );
        gate.resume.notify_one();
        // Sync finishes and reconciles both notes without getting stuck.
        let deadline = tokio::time::Instant::now() + Duration::from_secs(10);
        loop {
            let local_today = std::fs::read(dir.path().join("Notes/2026-11-20.md")).ok();
            let local_second = std::fs::read(dir.path().join("Notes/2026-11-20 2.md")).ok();
            if local_today.as_deref() == Some(b"from web\n") && local_second.as_deref() == Some(b"")
            {
                break;
            }
            assert!(
                tokio::time::Instant::now() < deadline,
                "both notes reconciled: today={local_today:?}, second={local_second:?}"
            );
            tokio::time::sleep(Duration::from_millis(50)).await;
        }
        let _ = stop.send(());
    };
    let (result, ()) = tokio::join!(daemon, app);
    result.unwrap();
    task.abort();
}
