use std::fs;
use tempfile::TempDir;
use vj_api::{ApiError, Client};
use vj_mockserver::{spawn, MockServer};
use vj_model::{Kind, Role, WriteRequest};
use vj_sync::Engine;
struct Harness {
    server: MockServer,
    url: String,
    task: tokio::task::JoinHandle<()>,
}
impl Harness {
    async fn new() -> Self {
        let server = MockServer::new();
        let (url, task) = spawn(server.clone()).await.unwrap();
        Self { server, url, task }
    }
    fn engine(&self, d: &TempDir) -> Engine {
        Engine::open(d.path(), self.client(), "test-device").unwrap()
    }
    fn client(&self) -> Client {
        Client::new(&self.url, None).unwrap()
    }
}
impl Drop for Harness {
    fn drop(&mut self) {
        self.task.abort();
    }
}
#[tokio::test]
async fn initial_snapshot_pull_and_local_push() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    let r = e.sync_once().await.unwrap();
    assert!(r.snapshot);
    assert_eq!(fs::read(d.path().join("Note.md")).unwrap(), b"base\n");
    fs::write(d.path().join("Note.md"), b"local edit\n").unwrap();
    let r = e.sync_once().await.unwrap();
    assert_eq!(r.pushed, 1);
    assert_eq!(h.server.document(doc.meta.id).content, b"local edit\n");
    assert_eq!(
        e.sync_once().await.unwrap().pushed,
        0,
        "watcher echo should not create another revision"
    );
}
#[tokio::test]
async fn two_devices_nonoverlapping_merge() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"one\ntwo\nthree\n");
    let a = TempDir::new().unwrap();
    let b = TempDir::new().unwrap();
    let mut ea = h.engine(&a);
    let mut eb = h.engine(&b);
    ea.sync_once().await.unwrap();
    eb.sync_once().await.unwrap();
    fs::write(a.path().join("Note.md"), b"ONE\ntwo\nthree\n").unwrap();
    fs::write(b.path().join("Note.md"), b"one\ntwo\nTHREE\n").unwrap();
    ea.sync_once().await.unwrap();
    eb.sync_once().await.unwrap();
    ea.sync_once().await.unwrap();
    assert_eq!(h.server.document(doc.meta.id).content, b"ONE\ntwo\nTHREE\n");
    assert_eq!(
        fs::read(a.path().join("Note.md")).unwrap(),
        fs::read(b.path().join("Note.md")).unwrap()
    );
}
#[tokio::test]
async fn conflicting_notes_preserve_local_and_remote() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("Note.md"), b"LOCAL\n").unwrap();
    h.server.edit(doc.meta.id, b"REMOTE\n");
    let r = e.sync_once().await.unwrap();
    assert_eq!(r.conflicts, 1);
    assert_eq!(fs::read(d.path().join("Note.md")).unwrap(), b"REMOTE\n");
    let conflicts = e.index.conflicts().unwrap();
    assert_eq!(conflicts.len(), 1);
    let text = fs::read_to_string(d.path().join(&conflicts[0].0)).unwrap();
    assert!(text.contains("LOCAL"));
    assert!(text.contains(&format!("conflict_of: {}", doc.meta.id)));
    e.sync_once().await.unwrap();
    assert_eq!(
        e.index.conflicts().unwrap().len(),
        1,
        "replay must not duplicate conflict copies"
    );
}
#[tokio::test]
async fn expired_cursor_snapshot_merges_offline_edits() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"one\ntwo\nthree\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("Note.md"), b"ONE\ntwo\nthree\n").unwrap();
    h.server.edit(doc.meta.id, b"one\ntwo\nTHREE\n");
    h.server.expire_before(2);
    let r = e.sync_once().await.unwrap();
    assert!(r.snapshot);
    assert_eq!(h.server.document(doc.meta.id).content, b"ONE\ntwo\nTHREE\n");
}
#[tokio::test]
async fn local_edit_beats_remote_delete() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("Note.md"), b"keep my edit\n").unwrap();
    h.server.remove(doc.meta.id);
    e.sync_once().await.unwrap();
    let remote = h.server.document(doc.meta.id);
    assert!(!remote.meta.deleted);
    assert_eq!(remote.content, b"keep my edit\n");
}
#[tokio::test]
async fn remote_edit_beats_local_delete() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::remove_file(d.path().join("Note.md")).unwrap();
    h.server.edit(doc.meta.id, b"remote edit\n");
    e.sync_once().await.unwrap();
    assert_eq!(
        fs::read(d.path().join("Note.md")).unwrap(),
        b"remote edit\n"
    );
    assert!(!h.server.document(doc.meta.id).meta.deleted);
}
#[tokio::test]
async fn clean_remote_delete_removes_local() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    h.server.remove(doc.meta.id);
    e.sync_once().await.unwrap();
    assert!(!d.path().join("Note.md").exists());
    assert!(e.index.all().unwrap().is_empty());
}
#[tokio::test]
async fn local_delete_pushes_tombstone() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::remove_file(d.path().join("Note.md")).unwrap();
    e.sync_once().await.unwrap();
    assert!(h.server.document(doc.meta.id).meta.deleted);
}
#[tokio::test]
async fn a_deleted_note_is_not_mistaken_for_a_new_one_with_the_same_text() {
    let h = Harness::new().await;
    let doc = h.server.seed("Notes/Old.md", Kind::Note, b"");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    e.delete("Notes/Old.md").unwrap();
    // Another blank note, before the delete has reached the server.
    fs::write(d.path().join("Notes/New.md"), b"").unwrap();
    e.sync_once().await.unwrap();
    let old = h.server.document(doc.meta.id);
    assert!(old.meta.deleted);
    assert_eq!(old.meta.path, "Notes/Old.md");
    assert_ne!(
        e.index.by_path("Notes/New.md").unwrap().unwrap().meta.id,
        doc.meta.id
    );
}
#[tokio::test]
async fn a_deleted_conflict_copy_is_no_longer_a_conflict() {
    let h = Harness::new().await;
    h.server.seed("Notes/Copy.md", Kind::Note, b"mine\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    e.index
        .record_conflict("Notes/Copy.md", "original")
        .unwrap();
    assert_eq!(e.index.conflicts().unwrap().len(), 1);
    e.delete("Notes/Copy.md").unwrap();
    assert!(e.index.conflicts().unwrap().is_empty());
    e.sync_once().await.unwrap();
    assert!(e.index.conflicts().unwrap().is_empty());
}
#[tokio::test]
async fn read_only_delete_recreate_is_preserved_and_reverted() {
    let h = Harness::new().await;
    let doc = h
        .server
        .seed("Shared/owner/Note.md", Kind::Note, b"shared\n");
    h.server.set_role(doc.meta.id, Role::Read);
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    let path = d.path().join("Shared/owner/Note.md");
    e.vault.set_readonly("Shared/owner/Note.md", false).unwrap();
    fs::remove_file(&path).unwrap();
    fs::write(&path, b"not allowed but keep this\n").unwrap();
    e.sync_once().await.unwrap();
    assert_eq!(fs::read(&path).unwrap(), b"shared\n");
    let conflicts = e.index.conflicts().unwrap();
    assert_eq!(conflicts.len(), 1);
    assert!(conflicts[0].0.starts_with("Notes/Note (conflict, "));
    assert!(fs::read_to_string(d.path().join(&conflicts[0].0))
        .unwrap()
        .contains("not allowed but keep this"));
}
#[tokio::test]
async fn revoked_share_preserves_dirty_copy() {
    let h = Harness::new().await;
    let doc = h.server.seed("Shared/Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("Shared/Note.md"), b"LOCAL\n").unwrap();
    h.server.set_role(doc.meta.id, Role::Revoked);
    e.sync_once().await.unwrap();
    assert!(!d.path().join("Shared/Note.md").exists());
    assert_eq!(e.index.conflicts().unwrap().len(), 1);
}
#[tokio::test]
async fn remote_move_uses_same_id() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    h.server.move_file(doc.meta.id, "folder/New.md");
    e.sync_once().await.unwrap();
    assert!(!d.path().join("Note.md").exists());
    assert_eq!(fs::read(d.path().join("folder/New.md")).unwrap(), b"base\n");
    assert_eq!(e.index.all().unwrap()[0].meta.id, doc.meta.id);
}
#[tokio::test]
async fn local_move_uses_same_id() {
    let h = Harness::new().await;
    let doc = h.server.seed("Notes/Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::rename(
        d.path().join("Notes/Note.md"),
        d.path().join("Notes/Renamed.md"),
    )
    .unwrap();
    e.sync_once().await.unwrap();
    assert_eq!(h.server.document(doc.meta.id).meta.path, "Notes/Renamed.md");
    assert_eq!(h.server.documents().len(), 1);
}
#[tokio::test]
async fn a_rename_keeps_the_id_even_when_only_the_case_changes() {
    let h = Harness::new().await;
    let doc = h.server.seed("Notes/Note.md", Kind::Note, b"");
    h.server.seed("Notes/Other.md", Kind::Note, b"");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    for (old, new) in [
        ("Notes/Note.md", "Notes/NOTE.md"),
        ("Notes/NOTE.md", "Notes/Renamed.md"),
    ] {
        e.rename(old, new).unwrap();
        e.sync_once().await.unwrap();
        assert_eq!(h.server.document(doc.meta.id).meta.path, new);
        let row = e.index.by_path(new).unwrap().unwrap();
        assert_eq!(
            (row.meta.id, row.state),
            (doc.meta.id, vj_index::State::Clean)
        );
    }
    assert_eq!(h.server.documents().len(), 2);
    assert!(!d.path().join("Notes/Note.md").exists());
}
#[tokio::test]
async fn optimistic_conflict_and_revision_history() {
    let h = Harness::new().await;
    let d = h.server.seed("N.md", Kind::Note, b"base");
    let current = h.server.edit(d.meta.id, b"remote");
    let c = h.client();
    let result = c
        .put(
            &d.meta.id.to_string(),
            1,
            d.meta.version,
            &WriteRequest {
                path: "N.md".into(),
                kind: Kind::Note,
                content: b"local".to_vec(),
                restore: false,
            },
        )
        .await;
    assert!(matches!(result,Err(ApiError::Conflict(r)) if *r==current));
    assert_eq!(
        c.revision(&d.meta.id.to_string(), 1).await.unwrap().content,
        b"base"
    );
}
#[tokio::test]
async fn attachment_conflict_preserves_exact_binary() {
    let h = Harness::new().await;
    let doc = h.server.seed("photo.png", Kind::Attachment, &[0, 1, 2]);
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("photo.png"), [0, 255, 2]).unwrap();
    h.server.edit(doc.meta.id, &[3, 0, 7]);
    e.sync_once().await.unwrap();
    let conflicts = e.index.conflicts().unwrap();
    assert_eq!(
        fs::read(d.path().join(&conflicts[0].0)).unwrap(),
        [0, 255, 2]
    );
    assert_eq!(fs::read(d.path().join("photo.png")).unwrap(), [3, 0, 7]);
}
#[tokio::test]
async fn list_pull_is_byte_identical_and_server_assigns_missing_id() {
    let h = Harness::new().await;
    let raw = b"---\r\ntype: list\r\ntitle: Shop\r\n---\r\n\r\n## Items\r\n- [ ] Milk ^abc123";
    let doc = h.server.seed("Shop.list", Kind::List, raw);
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    assert_eq!(fs::read(d.path().join("Shop.list")).unwrap(), raw);
    fs::write(
        d.path().join("Shop.list"),
        b"---\ntype: list\ntitle: Shop\n---\n## Items\n- [ ] Milk ^abc123\n- [ ] Eggs\n",
    )
    .unwrap();
    e.sync_once().await.unwrap();
    let text = String::from_utf8(h.server.document(doc.meta.id).content).unwrap();
    let parsed = vj_model::list::List::parse(&text).unwrap();
    assert_eq!(parsed.items.len(), 2);
    assert_eq!(parsed.items[1].id.len(), 6);
}
#[tokio::test]
async fn failed_pull_does_not_advance_cursor_or_discard_edits() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    let cursor = e.index.cursor().unwrap();
    fs::write(d.path().join("Note.md"), b"local\n").unwrap();
    h.server.edit(doc.meta.id, b"remote\n");
    h.server.unauthorized(true);
    assert!(e.sync_once().await.is_err());
    assert_eq!(e.index.cursor().unwrap(), cursor);
    assert_eq!(fs::read(d.path().join("Note.md")).unwrap(), b"local\n");
}
#[tokio::test]
async fn path_collision_fails_closed_without_overwrite() {
    let h = Harness::new().await;
    h.server.seed("Note.md", Kind::Note, b"remote\n");
    let d = TempDir::new().unwrap();
    fs::write(d.path().join("note.md"), b"local\n").unwrap();
    let mut e = h.engine(&d);
    assert!(e.sync_once().await.is_err());
    assert_eq!(e.index.cursor().unwrap(), 0);
    assert_eq!(fs::read(d.path().join("note.md")).unwrap(), b"local\n");
}
/// Today's note made here while another device made its own: the server
/// keeps both, numbering the later one, so neither device is stuck.
#[tokio::test]
async fn new_local_file_makes_way_for_a_remote_one_at_its_path() {
    let h = Harness::new().await;
    h.server.seed("Notes/Other.md", Kind::Note, b"other\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("Notes/2026-11-18.md"), b"from the phone\n").unwrap();
    let remote = h
        .server
        .seed("Notes/2026-11-18.md", Kind::Note, b"from the desktop\n");
    let r = e.sync_once().await.unwrap();
    assert_eq!(r.pushed, 1);
    assert_eq!(
        fs::read(d.path().join("Notes/2026-11-18.md")).unwrap(),
        b"from the desktop\n"
    );
    assert_eq!(
        fs::read(d.path().join("Notes/2026-11-18 2.md")).unwrap(),
        b"from the phone\n"
    );
    assert_eq!(
        h.server.document(remote.meta.id).content,
        b"from the desktop\n"
    );
    assert_eq!(e.sync_once().await.unwrap().pushed, 0, "settled");
}
/// If the user edits today's note while `make_way`'s first upload is in flight,
/// the edit is preserved on disk and the next sync moves it to the numbered
/// path instead of wedging permanently at `revision == 1`.
#[tokio::test]
async fn make_way_recovers_after_edit_during_first_upload() {
    let h = Harness::new().await;
    h.server.seed("Notes/Other.md", Kind::Note, b"other\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    let today = d.path().join("Notes/2026-11-20.md");
    fs::write(&today, b"").unwrap();
    let remote = h
        .server
        .seed("Notes/2026-11-20.md", Kind::Note, b"from the web\n");
    let gate = h.server.pause_next_write();
    let edit = async {
        gate.started.notified().await;
        fs::write(&today, b"typed mid-put\n").unwrap();
        gate.resume.notify_one();
    };
    let (first, ()) = tokio::join!(e.sync_once(), edit);
    assert!(
        first.is_err(),
        "first sync refuses to overwrite the mid-PUT edit"
    );
    assert_eq!(fs::read(&today).unwrap(), b"typed mid-put\n");
    // The next sync pushes the edited note to its numbered path and pulls remote.
    let second = e.sync_once().await.unwrap();
    assert_eq!(second.pushed, 1);
    assert_eq!(fs::read(&today).unwrap(), b"from the web\n");
    assert_eq!(
        fs::read(d.path().join("Notes/2026-11-20 2.md")).unwrap(),
        b"typed mid-put\n"
    );
    assert_eq!(h.server.document(remote.meta.id).content, b"from the web\n");
    assert_eq!(e.sync_once().await.unwrap().pushed, 0, "settled");
}
/// A locally renamed file colliding with an incoming remote file also makes way.
#[tokio::test]
async fn locally_renamed_file_makes_way_for_remote_at_same_path() {
    let h = Harness::new().await;
    let draft = h.server.seed("Notes/Draft.md", Kind::Note, b"draft\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::rename(
        d.path().join("Notes/Draft.md"),
        d.path().join("Notes/2026-11-20.md"),
    )
    .unwrap();
    let remote = h
        .server
        .seed("Notes/2026-11-20.md", Kind::Note, b"from the web\n");
    e.sync_once().await.unwrap();
    assert_eq!(
        fs::read(d.path().join("Notes/2026-11-20.md")).unwrap(),
        b"from the web\n"
    );
    assert_eq!(
        fs::read(d.path().join("Notes/2026-11-20 2.md")).unwrap(),
        b"draft\n"
    );
    assert_eq!(
        h.server.document(draft.meta.id).meta.path,
        "Notes/2026-11-20 2.md"
    );
    assert_eq!(
        h.server.document(remote.meta.id).meta.path,
        "Notes/2026-11-20.md"
    );
    assert_eq!(e.sync_once().await.unwrap().pushed, 0, "settled");
}
/// A file moved or deleted on the server whose old path was reused by another
/// file must be applied first, even if a later edit moves its seq after the
/// newcomer in the same batch, or if a snapshot lists them in arbitrary order.
#[tokio::test]
async fn reused_path_in_same_batch_and_snapshot_applies_vacating_file_first() {
    let h = Harness::new().await;
    let first = h.server.seed("Notes/2026-11-20.md", Kind::Note, b"first\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    // Move `first` away, create `second` at its old path, then edit `first` so
    // `first`'s latest seq is greater than `second`'s seq in the same batch.
    h.server.move_file(first.meta.id, "Notes/Archived.md");
    let second = h
        .server
        .seed("Notes/2026-11-20.md", Kind::Note, b"second\n");
    h.server.edit(first.meta.id, b"first edited\n");
    e.sync_once().await.unwrap();
    assert_eq!(
        fs::read(d.path().join("Notes/2026-11-20.md")).unwrap(),
        b"second\n"
    );
    assert_eq!(
        fs::read(d.path().join("Notes/Archived.md")).unwrap(),
        b"first edited\n"
    );
    // Same scenario over a 410 resnapshot: delete `second` and reuse its path.
    h.server.remove(second.meta.id);
    h.server.seed("Notes/2026-11-20.md", Kind::Note, b"third\n");
    let cursor = e.index.cursor().unwrap();
    h.server.expire_before(cursor + 1);
    let report = e.sync_once().await.unwrap();
    assert!(report.snapshot);
    assert_eq!(
        fs::read(d.path().join("Notes/2026-11-20.md")).unwrap(),
        b"third\n"
    );
}
#[tokio::test]
async fn sse_nudge_and_paginated_committed_watermark() {
    let h = Harness::new().await;
    for i in 0..3 {
        h.server.seed(&format!("{i}.md"), Kind::Note, b"x");
    }
    let client = h.client();
    let first = client.changes(0, 2).await.unwrap();
    assert!(first.has_more);
    assert_eq!(first.cursor, 2);
    let last = client.changes(first.cursor, 2).await.unwrap();
    assert!(!last.has_more);
    assert_eq!(last.cursor, 3);
    assert_eq!(
        tokio::time::timeout(std::time::Duration::from_secs(2), client.next_nudge(0))
            .await
            .unwrap()
            .unwrap(),
        3
    );
}
#[tokio::test]
async fn restart_preserves_dirty_base_and_cursor() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base\n");
    let d = TempDir::new().unwrap();
    {
        let mut e = h.engine(&d);
        e.sync_once().await.unwrap();
        fs::write(d.path().join("N.md"), b"offline\n").unwrap();
        e.scan().unwrap();
    }
    h.server.edit(doc.meta.id, b"remote\n");
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    let conflicts = e.index.conflicts().unwrap();
    assert_eq!(conflicts.len(), 1);
    assert!(fs::read_to_string(d.path().join(&conflicts[0].0))
        .unwrap()
        .contains("offline"));
}
#[tokio::test]
async fn devices_and_mock_device_code() {
    let h = Harness::new().await;
    let c = h.client();
    let device = c.register_device("test").await.unwrap();
    assert_eq!(device.name, "test");
    c.revoke_device(&device.id.to_string()).await.unwrap();
    let code = c.device_code().await.unwrap();
    let token = c.poll_token(&code.device_code).await.unwrap();
    assert!(!token.access_token.is_empty());
}

#[tokio::test]
async fn case_only_remote_rename_does_not_leave_two_files() {
    let h = Harness::new().await;
    let doc = h.server.seed("Note.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    h.server.move_file(doc.meta.id, "note.md");
    e.sync_once().await.unwrap();
    assert_eq!(e.vault.scan().unwrap().len(), 1);
    assert_eq!(e.index.all().unwrap()[0].meta.path, "note.md");
    e.sync_once().await.unwrap();
    assert_eq!(h.server.documents().len(), 1);
}
#[tokio::test]
async fn invalid_utf8_conflict_preserves_exact_bytes() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    let local = [0xff, 0x00, 0xfe];
    fs::write(d.path().join("N.md"), local).unwrap();
    h.server.edit(doc.meta.id, b"remote");
    e.sync_once().await.unwrap();
    let conflicts = e.index.conflicts().unwrap();
    assert_eq!(fs::read(d.path().join(&conflicts[0].0)).unwrap(), local);
}

#[tokio::test]
async fn dirty_working_text_is_searchable_offline_without_changing_merge_base() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("N.md"), b"offlineword [[NewTarget]]").unwrap();
    e.scan().unwrap();
    assert_eq!(e.index.search("offlineword").unwrap().len(), 1);
    assert_eq!(
        e.index.backlinks("NewTarget").unwrap(),
        [doc.meta.id.to_string()]
    );
    assert_eq!(e.index.all().unwrap()[0].base_content, b"base");
}
#[tokio::test]
async fn permission_revocation_does_not_get_stuck_behind_historical_updates() {
    let h = Harness::new().await;
    let doc = h.server.seed("Shared/N.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("Shared/N.md"), b"LOCAL").unwrap();
    h.server.edit(doc.meta.id, b"newer");
    h.server.set_role(doc.meta.id, Role::Revoked);
    e.sync_once().await.unwrap();
    assert!(!d.path().join("Shared/N.md").exists());
    assert_eq!(e.index.conflicts().unwrap().len(), 1);
}
#[tokio::test]
async fn revision_403_at_a_page_boundary_is_treated_as_revocation() {
    let h = Harness::new().await;
    let doc = h.server.seed("Shared/N.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    h.server.edit(doc.meta.id, b"newer");
    for i in 0..100 {
        h.server.seed(&format!("Other/{i}.md"), Kind::Note, b"x");
    }
    h.server.set_role(doc.meta.id, Role::Revoked);
    e.sync_once().await.unwrap();
    assert!(!d.path().join("Shared/N.md").exists());
    assert_eq!(e.index.cursor().unwrap(), 103);
}

#[tokio::test]
async fn decomposed_unicode_local_name_uploads_to_nfc_without_losing_bytes() {
    let h = Harness::new().await;
    let d = TempDir::new().unwrap();
    fs::create_dir(d.path().join("Notes")).unwrap();
    fs::write(d.path().join("Notes/Cafe\u{301}.md"), b"unicode content").unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    let docs = h.server.documents();
    assert_eq!(docs[0].meta.path, "Notes/Café.md");
    assert_eq!(docs[0].content, b"unicode content");
    assert_eq!(e.vault.scan().unwrap().len(), 1);
    assert_eq!(
        e.sync_once().await.unwrap().pushed,
        0,
        "NFC/NFD filesystem equivalence must not cause perpetual rename pushes"
    );
}
#[tokio::test]
async fn concurrent_if_match_writers_cannot_both_commit() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    let c = h.client();
    let id = doc.meta.id.to_string();
    let body = |text: &[u8]| WriteRequest {
        path: "N.md".into(),
        kind: Kind::Note,
        content: text.to_vec(),
        restore: false,
    };
    let a = body(b"A");
    let b = body(b"B");
    let (a, b) = tokio::join!(
        c.put(&id, 1, doc.meta.version, &a),
        c.put(&id, 1, doc.meta.version, &b)
    );
    assert_ne!(a.is_ok(), b.is_ok());
    assert_eq!(h.server.document(doc.meta.id).meta.revision, 2);
    let changes = c.changes(0, 100).await.unwrap();
    assert_eq!(changes.changes.len(), 2);
    assert_eq!(changes.cursor, 2);
}
#[tokio::test]
async fn oversized_local_attachment_is_not_loaded_or_uploaded() {
    let h = Harness::new().await;
    let d = TempDir::new().unwrap();
    let file = fs::File::create(d.path().join("big.pdf")).unwrap();
    file.set_len(vj_model::MAX_ATTACHMENT_BYTES as u64 + 1)
        .unwrap();
    let mut e = h.engine(&d);
    assert!(e.sync_once().await.is_err());
    assert!(h.server.documents().is_empty());
    assert_eq!(e.index.cursor().unwrap(), 0);
}
#[tokio::test]
async fn traversal_from_remote_never_escapes_vault() {
    let h = Harness::new().await;
    h.server.seed("../escape.md", Kind::Note, b"no");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    assert!(e.sync_once().await.is_err());
    assert!(e.vault.scan().unwrap().is_empty());
    assert_eq!(e.index.cursor().unwrap(), 0);
}

#[tokio::test]
async fn inconsistent_retention_floor_stops_instead_of_busy_looping() {
    let h = Harness::new().await;
    h.server.seed("N.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    h.server.expire_before(100);
    let result = tokio::time::timeout(std::time::Duration::from_secs(2), e.sync_once()).await;
    assert!(result.unwrap().is_err());
}

#[tokio::test]
async fn directory_case_only_remote_move_remains_stable_after_rescan() {
    let h = Harness::new().await;
    let doc = h.server.seed("Folder/N.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    h.server.move_file(doc.meta.id, "folder/N.md");
    e.sync_once().await.unwrap();
    assert_eq!(e.index.all().unwrap()[0].meta.path, "folder/N.md");
    assert_eq!(e.sync_once().await.unwrap().pushed, 0);
    assert_eq!(h.server.document(doc.meta.id).meta.path, "folder/N.md");
}

#[tokio::test]
async fn edits_during_put_remain_dirty_and_searchable_after_response() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    let path = d.path().join("N.md");
    fs::write(&path, b"firstword").unwrap();
    let gate = h.server.pause_next_write();
    let editor = tokio::spawn(async move {
        tokio::time::timeout(std::time::Duration::from_secs(5), gate.started.notified())
            .await
            .unwrap();
        fs::write(path, b"secondword [[CurrentTarget]]").unwrap();
        gate.resume.notify_one();
    });
    e.sync_once().await.unwrap();
    editor.await.unwrap();
    assert_eq!(h.server.document(doc.meta.id).content, b"firstword");
    assert_eq!(
        fs::read(d.path().join("N.md")).unwrap(),
        b"secondword [[CurrentTarget]]"
    );
    assert_eq!(e.index.all().unwrap()[0].base_content, b"firstword");
    assert_eq!(e.index.all().unwrap()[0].state, vj_index::State::Dirty);
    e.scan().unwrap();
    assert_eq!(e.index.search("secondword").unwrap().len(), 1);
    assert_eq!(
        e.index.backlinks("CurrentTarget").unwrap(),
        [doc.meta.id.to_string()]
    );
    e.sync_once().await.unwrap();
    assert_eq!(
        h.server.document(doc.meta.id).content,
        b"secondword [[CurrentTarget]]"
    );
}

async fn refresh_client(h: &Harness, sink: vj_api::TokenSink) -> Client {
    let c = h.client();
    let code = c.device_code().await.unwrap();
    let token = c.poll_token(&code.device_code).await.unwrap();
    Client::new(&h.url, None).unwrap().with_session(token, sink)
}
async fn expiring_client(h: &Harness, sink: vj_api::TokenSink) -> Client {
    let c = h.client();
    let code = c.device_code().await.unwrap();
    let mut token = c.poll_token(&code.device_code).await.unwrap();
    assert!(
        token.expires_at.is_some(),
        "a token response records when it expires"
    );
    token.expires_at = Some(0);
    Client::new(&h.url, None).unwrap().with_session(token, sink)
}
#[tokio::test]
async fn expiring_access_refreshes_before_the_request_and_persists() {
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let h = Harness::new().await;
    h.server.seed("N.md", Kind::Note, b"base");
    h.server.require_auth(true);
    let saved = Arc::new(AtomicUsize::new(0));
    let count = saved.clone();
    let c = expiring_client(
        &h,
        Arc::new(move |_| {
            count.fetch_add(1, Ordering::SeqCst);
            Ok(())
        }),
    )
    .await;
    assert_eq!(c.snapshot().await.unwrap().files.len(), 1);
    assert_eq!(h.server.refresh_count(), 1);
    assert_eq!(saved.load(Ordering::SeqCst), 1);
    // The refreshed token is used as-is until it, too, nears expiry.
    c.snapshot().await.unwrap();
    assert_eq!(h.server.refresh_count(), 1);
}
#[tokio::test]
async fn concurrent_expiring_requests_share_one_refresh() {
    let h = Harness::new().await;
    h.server.seed("N.md", Kind::Note, b"base");
    h.server.require_auth(true);
    let c = expiring_client(&h, std::sync::Arc::new(|_| Ok(()))).await;
    let other = c.clone();
    let (a, b) = tokio::join!(c.snapshot(), other.next_nudge(0));
    a.unwrap();
    assert_eq!(b.unwrap(), 1);
    assert_eq!(h.server.refresh_count(), 1);
}
#[tokio::test]
async fn expired_access_refreshes_once_and_persists_before_write_retry() {
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    h.server.require_auth(true);
    let saved = Arc::new(AtomicUsize::new(0));
    let count = saved.clone();
    let c = refresh_client(
        &h,
        Arc::new(move |_| {
            count.fetch_add(1, Ordering::SeqCst);
            Ok(())
        }),
    )
    .await;
    h.server.expire_access();
    c.put(
        &doc.meta.id.to_string(),
        1,
        doc.meta.version,
        &WriteRequest {
            path: "N.md".into(),
            kind: Kind::Note,
            content: b"new".to_vec(),
            restore: false,
        },
    )
    .await
    .unwrap();
    assert_eq!(h.server.document(doc.meta.id).meta.revision, 2);
    assert_eq!(saved.load(Ordering::SeqCst), 1);
    assert_eq!(h.server.refresh_count(), 1);
}
#[tokio::test]
async fn concurrent_clones_share_refresh_for_http_and_sse() {
    let h = Harness::new().await;
    h.server.seed("N.md", Kind::Note, b"base");
    h.server.require_auth(true);
    let c = refresh_client(&h, std::sync::Arc::new(|_| Ok(()))).await;
    let other = c.clone();
    h.server.expire_access();
    let (a, b) = tokio::join!(c.snapshot(), other.next_nudge(0));
    a.unwrap();
    assert_eq!(b.unwrap(), 1);
    assert_eq!(h.server.refresh_count(), 1);
}
#[tokio::test]
async fn refresh_denied_or_missing_is_terminal_without_recursion() {
    let h = Harness::new().await;
    h.server.require_auth(true);
    let c = refresh_client(&h, std::sync::Arc::new(|_| Ok(()))).await;
    h.server.expire_access();
    h.server.deny_refresh(true);
    assert!(matches!(c.snapshot().await, Err(ApiError::Unauthorized)));
    assert_eq!(h.server.refresh_count(), 1);
    assert!(matches!(
        h.client().snapshot().await,
        Err(ApiError::Unauthorized)
    ));
    assert_eq!(h.server.refresh_count(), 1);
}
#[tokio::test]
async fn second_401_does_not_refresh_a_second_time() {
    let h = Harness::new().await;
    h.server.require_auth(true);
    let c = refresh_client(&h, std::sync::Arc::new(|_| Ok(()))).await;
    h.server.unauthorized(true);
    assert!(matches!(c.snapshot().await, Err(ApiError::Unauthorized)));
    assert_eq!(h.server.refresh_count(), 1);
}
#[tokio::test]
async fn failed_refresh_persistence_does_not_retry_or_publish_new_session() {
    let h = Harness::new().await;
    h.server.require_auth(true);
    let c = refresh_client(&h, std::sync::Arc::new(|_| Err("fixture failure".into()))).await;
    h.server.expire_access();
    assert!(matches!(
        c.snapshot().await,
        Err(ApiError::CredentialStorage)
    ));
    assert_eq!(h.server.refresh_count(), 1);
}

#[tokio::test]
async fn metadata_cas_prevents_inflight_push_from_undoing_remote_move() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base\n");
    let dir = TempDir::new().unwrap();
    let mut e = h.engine(&dir);
    e.sync_once().await.unwrap();
    fs::write(dir.path().join("N.md"), b"local edit\n").unwrap();
    let gate = h.server.pause_next_write();
    let (result, ()) = tokio::join!(e.sync_once(), async {
        gate.started.notified().await;
        h.server.move_file(doc.meta.id, "Moved.md");
        assert_eq!(h.server.document(doc.meta.id).meta.revision, 1);
        gate.resume.notify_one();
    });
    result.unwrap();
    assert_eq!(h.server.document(doc.meta.id).meta.path, "Moved.md");
    assert_eq!(h.server.document(doc.meta.id).content, b"local edit\n");
    assert!(!dir.path().join("N.md").exists());
    assert_eq!(e.sync_once().await.unwrap().pushed, 0);
}

#[tokio::test]
async fn metadata_cas_rejects_stale_delete_without_content_revision_change() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    h.server.move_file(doc.meta.id, "Moved.md");
    let current = h.server.document(doc.meta.id);
    assert_eq!(current.meta.revision, doc.meta.revision);
    assert!(current.meta.version > doc.meta.version);
    assert!(matches!(
        h.client()
            .delete(
                &doc.meta.id.to_string(),
                doc.meta.revision,
                doc.meta.version
            )
            .await,
        Err(ApiError::Conflict(_))
    ));
    assert!(!h.server.document(doc.meta.id).meta.deleted);
}

#[tokio::test]
async fn shared_editor_cannot_restore_owner_deleted_file_and_keeps_private_edit() {
    let h = Harness::new().await;
    let doc = h.server.seed("Shared/owner/N.md", Kind::Note, b"base");
    h.server.set_role(doc.meta.id, Role::Write);
    let dir = TempDir::new().unwrap();
    let mut e = h.engine(&dir);
    e.sync_once().await.unwrap();
    fs::write(dir.path().join("Shared/owner/N.md"), b"my unsynced edit").unwrap();
    h.server.remove(doc.meta.id);
    e.sync_once().await.unwrap();
    assert!(h.server.document(doc.meta.id).meta.deleted);
    assert!(!dir.path().join("Shared/owner/N.md").exists());
    assert!(h
        .server
        .documents()
        .iter()
        .any(|d| d.meta.path.starts_with("Notes/N (conflict, ")
            && String::from_utf8_lossy(&d.content).contains("my unsynced edit")));
}

#[tokio::test]
async fn excluded_metadata_is_searchable_without_content_reads_or_false_deletes() {
    let h = Harness::new().await;
    let doc = h.server.seed(
        "Other/N.md",
        Kind::Note,
        b"---\ntitle: Metadata titleword\n---\nbodyword\n",
    );
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.index.set_folder_picks(Some(vec![])).unwrap();
    assert_eq!(e.sync_once().await.unwrap().pulled, 0);
    assert!(!d.path().join("Other/N.md").exists());
    assert_eq!(h.server.content_reads(), 0);
    let state = e.index.get(&doc.meta.id.to_string()).unwrap().unwrap();
    assert_eq!(state.state, vj_index::State::MetadataOnly);
    assert!(state.base_content.is_empty());
    assert_eq!(e.index.search("titleword").unwrap().len(), 1);
    assert!(e.index.search("bodyword").unwrap().is_empty());
    assert_eq!(e.sync_once().await.unwrap().pushed, 0);
    assert!(!h.server.document(doc.meta.id).meta.deleted);
    h.server.edit(
        doc.meta.id,
        b"---\ntitle: Updated newtitle\n---\nbodyword\n",
    );
    e.sync_once().await.unwrap();
    assert_eq!(e.index.search("newtitle").unwrap().len(), 1);
    assert!(e.index.search("titleword").unwrap().is_empty());
    assert_eq!(h.server.content_reads(), 0);
}
#[tokio::test]
async fn folder_picks_materialize_unchanged_metadata_and_respect_boundaries() {
    let h = Harness::new().await;
    h.server.seed("Notes/N.md", Kind::Note, b"yes");
    h.server.seed("Notes-other/N.md", Kind::Note, b"no");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.index.set_folder_picks(Some(vec![])).unwrap();
    e.sync_once().await.unwrap();
    e.index
        .set_folder_picks(Some(vec!["notes".into()]))
        .unwrap();
    e.sync_once().await.unwrap();
    assert_eq!(fs::read(d.path().join("Notes/N.md")).unwrap(), b"yes");
    assert!(!d.path().join("Notes-other/N.md").exists());
    assert_eq!(h.server.content_reads(), 1);
    e.index.set_folder_picks(Some(vec![])).unwrap();
    e.sync_once().await.unwrap();
    assert!(
        d.path().join("Notes/N.md").exists(),
        "changing picks never silently evicts existing bytes"
    );
}
#[tokio::test]
async fn explicit_download_uses_latest_bytes_and_keeps_them_offline() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"old");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.index.set_folder_picks(Some(vec![])).unwrap();
    e.sync_once().await.unwrap();
    h.server.edit(doc.meta.id, b"latest bodyword");
    let meta = e.download("N.md").await.unwrap();
    assert_eq!(meta.revision, 2);
    assert_eq!(fs::read(d.path().join("N.md")).unwrap(), b"latest bodyword");
    assert_eq!(e.index.search("bodyword").unwrap().len(), 1);
    e.sync_once().await.unwrap();
    assert_eq!(h.server.content_reads(), 1);
    h.server.edit(doc.meta.id, b"newest");
    e.sync_once().await.unwrap();
    assert_eq!(fs::read(d.path().join("N.md")).unwrap(), b"newest");
}
#[tokio::test]
async fn metadata_only_revocation_and_deletion_need_no_content() {
    let h = Harness::new().await;
    let a = h.server.seed("A.md", Kind::Note, b"a");
    let b = h.server.seed("B.md", Kind::Note, b"b");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.index.set_folder_picks(Some(vec![])).unwrap();
    e.sync_once().await.unwrap();
    h.server.set_role(a.meta.id, Role::Revoked);
    h.server.remove(b.meta.id);
    e.sync_once().await.unwrap();
    assert!(e.index.all().unwrap().is_empty());
    assert_eq!(h.server.content_reads(), 0);
}
#[tokio::test]
async fn external_placeholder_file_never_merges_against_an_empty_base() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"remote");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.index.set_folder_picks(Some(vec![])).unwrap();
    e.sync_once().await.unwrap();
    fs::write(d.path().join("N.md"), b"external local").unwrap();
    assert!(e.sync_once().await.is_err());
    assert!(e.download("N.md").await.is_err());
    assert_eq!(fs::read(d.path().join("N.md")).unwrap(), b"external local");
    assert_eq!(h.server.document(doc.meta.id).content, b"remote");
}
#[tokio::test]
async fn ignored_remote_files_stay_metadata_only_and_are_never_deleted() {
    let h = Harness::new().await;
    let doc = h.server.seed(".Hidden.md", Kind::Note, b"hidden");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    e.sync_once().await.unwrap();
    assert_eq!(h.server.content_reads(), 0);
    assert!(!h.server.document(doc.meta.id).meta.deleted);
    assert!(e.download(".Hidden.md").await.is_err());
}
#[tokio::test]
async fn eviction_is_clean_only_and_never_becomes_a_server_delete() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    assert!(e.evict("N.md").is_err(), "selected files cannot be evicted");
    e.index.set_folder_picks(Some(vec![])).unwrap();
    fs::write(d.path().join("N.md"), b"dirty").unwrap();
    assert!(e.evict("N.md").is_err());
    assert_eq!(fs::read(d.path().join("N.md")).unwrap(), b"dirty");
    e.sync_once().await.unwrap();
    e.evict("N.md").unwrap();
    assert!(!d.path().join("N.md").exists());
    assert_eq!(
        e.index
            .get(&doc.meta.id.to_string())
            .unwrap()
            .unwrap()
            .state,
        vj_index::State::MetadataOnly
    );
    assert_eq!(e.sync_once().await.unwrap().pushed, 0);
    assert!(!h.server.document(doc.meta.id).meta.deleted);
}
#[tokio::test]
async fn eviction_recovers_after_unlink_before_index_and_refuses_changed_targets() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    for changed in [false, true] {
        let d = TempDir::new().unwrap();
        let mut e = h.engine(&d);
        e.sync_once().await.unwrap();
        e.index.set_folder_picks(Some(vec![])).unwrap();
        e.vault
            .write_state(
                "pending-evict.json",
                &serde_json::to_vec(&doc.meta).unwrap(),
            )
            .unwrap();
        if changed {
            fs::write(d.path().join("N.md"), b"external after intent").unwrap();
            assert!(e.scan().is_err());
        } else {
            e.vault.remove("N.md").unwrap();
        }
        drop(e);
        let reopened = Engine::open(d.path(), h.client(), "restart");
        if changed {
            assert!(reopened.is_err());
            assert_eq!(
                fs::read(d.path().join("N.md")).unwrap(),
                b"external after intent"
            );
        } else {
            let mut e = reopened.unwrap();
            assert_eq!(
                e.index
                    .get(&doc.meta.id.to_string())
                    .unwrap()
                    .unwrap()
                    .state,
                vj_index::State::MetadataOnly
            );
            e.sync_once().await.unwrap();
            assert!(!h.server.document(doc.meta.id).meta.deleted);
        }
    }
}

#[tokio::test]
async fn device_ack_is_monotonic_validated_and_revoke_is_honored() {
    use vj_model::{DeviceAck, RevisionPin};
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"one");
    let api = h.client();
    let device = api.register_device("laptop").await.unwrap();
    let mut ack = DeviceAck {
        cursor: doc.meta.version,
        bases: vec![RevisionPin {
            id: doc.meta.id,
            revision: 1,
        }],
        folders: Some(vec!["Notes/".into()]),
    };
    let state = api.acknowledge(&device.id.to_string(), &ack).await.unwrap();
    assert_eq!(state.ack_seq, doc.meta.version);
    assert_eq!(state.folders, Some(vec!["Notes".into()]));
    ack.cursor = 0;
    assert!(
        matches!(api.acknowledge(&device.id.to_string(),&ack).await,Err(ApiError::Status(s)) if s.as_u16()==409)
    );
    ack.cursor = doc.meta.version + 1;
    assert!(
        matches!(api.acknowledge(&device.id.to_string(),&ack).await,Err(ApiError::Status(s)) if s.as_u16()==400)
    );
    ack.cursor = doc.meta.version;
    ack.bases[0].revision = 99;
    assert!(
        matches!(api.acknowledge(&device.id.to_string(),&ack).await,Err(ApiError::Status(s)) if s.as_u16()==422)
    );
    ack.bases[0].revision = 1;
    ack.bases.push(ack.bases[0].clone());
    assert!(api.acknowledge(&device.id.to_string(), &ack).await.is_err());
    ack.bases.pop();
    api.revoke_device(&device.id.to_string()).await.unwrap();
    assert!(
        api.device_state(&device.id.to_string())
            .await
            .unwrap()
            .revoked
    );
    assert!(matches!(
        api.acknowledge(&device.id.to_string(), &ack).await,
        Err(ApiError::Unauthorized)
    ));
}
#[tokio::test]
async fn mock_gc_keeps_current_pins_and_retained_feed_revisions() {
    use vj_model::{DeviceAck, RevisionPin};
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"one");
    h.server.edit(doc.meta.id, b"two");
    h.server.edit(doc.meta.id, b"three");
    let api = h.client();
    let a = api.register_device("a").await.unwrap();
    let b = api.register_device("b").await.unwrap();
    let cursor = api.snapshot().await.unwrap().cursor;
    let ack = |cursor, revision| DeviceAck {
        cursor,
        bases: vec![RevisionPin {
            id: doc.meta.id,
            revision,
        }],
        folders: None,
    };
    api.acknowledge(&a.id.to_string(), &ack(cursor, 1))
        .await
        .unwrap();
    api.acknowledge(&b.id.to_string(), &ack(1, 1))
        .await
        .unwrap();
    let gc = h.server.gc();
    assert_eq!(gc.floor, 1);
    assert_eq!(gc.revisions_removed, 0);
    api.acknowledge(&b.id.to_string(), &ack(cursor, 3))
        .await
        .unwrap();
    let gc = h.server.gc();
    assert_eq!(gc.floor, cursor);
    assert_eq!(gc.revisions_removed, 1);
    assert_eq!(
        api.revision(&doc.meta.id.to_string(), 1)
            .await
            .unwrap()
            .content,
        b"one"
    );
    assert!(
        matches!(api.revision(&doc.meta.id.to_string(),2).await,Err(ApiError::Status(s)) if s.as_u16()==404)
    );
    api.acknowledge(&a.id.to_string(), &ack(cursor, 3))
        .await
        .unwrap();
    assert_eq!(h.server.gc().revisions_removed, 1);
    assert!(api.revision(&doc.meta.id.to_string(), 1).await.is_err());
    assert_eq!(
        api.file(&doc.meta.id.to_string()).await.unwrap().content,
        b"three"
    );
    assert!(matches!(api.changes(0, 100).await, Err(ApiError::Gone)));
    assert_eq!(api.snapshot().await.unwrap().files.len(), 1);
}
#[tokio::test]
async fn engine_ack_pins_only_durable_bases_and_publishes_device_folders() {
    let h = Harness::new().await;
    let a = h.server.seed("Notes/A.md", Kind::Note, b"a");
    let b = h.server.seed("Other/B.md", Kind::Note, b"b");
    let device = h.client().register_device("laptop").await.unwrap();
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.set_device(device.id);
    e.index
        .set_folder_picks(Some(vec!["Notes".into()]))
        .unwrap();
    e.sync_once().await.unwrap();
    let state = h
        .client()
        .device_state(&device.id.to_string())
        .await
        .unwrap();
    assert_eq!(state.ack_seq, e.index.cursor().unwrap());
    assert_eq!(state.folders, Some(vec!["Notes".into()]));
    assert_eq!(
        state.bases,
        vec![vj_model::RevisionPin {
            id: a.meta.id,
            revision: 1
        }]
    );
    e.download("Other/B.md").await.unwrap();
    assert_eq!(
        h.client()
            .device_state(&device.id.to_string())
            .await
            .unwrap()
            .bases
            .len(),
        2
    );
    e.evict("Other/B.md").unwrap();
    e.sync_once().await.unwrap();
    let state = h
        .client()
        .device_state(&device.id.to_string())
        .await
        .unwrap();
    assert_eq!(state.bases.len(), 1);
    assert!(state.bases.iter().all(|p| p.id != b.meta.id));
}
#[tokio::test]
async fn failed_pull_never_acknowledges_an_unapplied_batch() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"base");
    let device = h.client().register_device("laptop").await.unwrap();
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.set_device(device.id);
    e.sync_once().await.unwrap();
    let cursor = e.index.cursor().unwrap();
    h.server.move_file(doc.meta.id, "../escape.md");
    assert!(e.sync_once().await.is_err());
    assert_eq!(e.index.cursor().unwrap(), cursor);
    assert_eq!(
        h.client()
            .device_state(&device.id.to_string())
            .await
            .unwrap()
            .ack_seq,
        cursor
    );
    assert_eq!(fs::read(d.path().join("N.md")).unwrap(), b"base");
}
#[tokio::test]
async fn offline_edits_survive_real_mock_gc_and_expired_cursor_snapshot() {
    let h = Harness::new().await;
    let doc = h.server.seed("N.md", Kind::Note, b"one\ntwo\nthree\n");
    let api = h.client();
    let device = api.register_device("offline").await.unwrap();
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.set_device(device.id);
    e.sync_once().await.unwrap();
    fs::write(d.path().join("N.md"), b"LOCAL\ntwo\nthree\n").unwrap();
    h.server.edit(doc.meta.id, b"one\ntwo\nREMOTE\n");
    let current = api.snapshot().await.unwrap().cursor;
    // Simulate an explicitly expired/revoked device. Its locally persisted ancestor
    // still merges safely, even though its server pin is no longer retained.
    api.revoke_device(&device.id.to_string()).await.unwrap();
    let live = api.register_device("live").await.unwrap();
    api.acknowledge(
        &live.id.to_string(),
        &vj_model::DeviceAck {
            cursor: current,
            bases: vec![vj_model::RevisionPin {
                id: doc.meta.id,
                revision: 2,
            }],
            folders: None,
        },
    )
    .await
    .unwrap();
    h.server.gc();
    let replacement = api.register_device("reconnected").await.unwrap();
    e.set_device(replacement.id);
    assert!(e.sync_once().await.unwrap().snapshot);
    assert_eq!(
        h.server.document(doc.meta.id).content,
        b"LOCAL\ntwo\nREMOTE\n"
    );
}
#[tokio::test]
async fn device_ack_401_refreshes_and_retries_exactly_once() {
    use std::sync::{
        atomic::{AtomicUsize, Ordering},
        Arc,
    };
    let h = Harness::new().await;
    h.server.require_auth(true);
    let api = h.client();
    let code = api.device_code().await.unwrap();
    let token = api.poll_token(&code.device_code).await.unwrap();
    let saved = Arc::new(AtomicUsize::new(0));
    let writes = saved.clone();
    let api = api.with_session(
        token,
        Arc::new(move |_| {
            writes.fetch_add(1, Ordering::SeqCst);
            Ok(())
        }),
    );
    let device = api.register_device("laptop").await.unwrap();
    h.server.expire_access();
    api.acknowledge(
        &device.id.to_string(),
        &vj_model::DeviceAck {
            cursor: 0,
            bases: vec![],
            folders: None,
        },
    )
    .await
    .unwrap();
    assert_eq!(h.server.refresh_count(), 1);
    assert_eq!(saved.load(Ordering::SeqCst), 1);
}
#[tokio::test]
async fn stock_engine_stops_on_device_ack_revocation_without_erasing_local_bytes() {
    let h = Harness::new().await;
    h.server.seed("N.md", Kind::Note, b"safe");
    let api = h.client();
    let device = api.register_device("laptop").await.unwrap();
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.set_device(device.id);
    e.sync_once().await.unwrap();
    api.revoke_device(&device.id.to_string()).await.unwrap();
    // An unchanged ACK isn't sent again, and this mock refuses a revoked
    // device only there (vJournal refuses its every call): give it news.
    fs::write(d.path().join("N.md"), b"safe, edited").unwrap();
    assert!(matches!(
        e.sync_once().await.unwrap_err().downcast_ref::<ApiError>(),
        Some(ApiError::Unauthorized)
    ));
    assert_eq!(fs::read(d.path().join("N.md")).unwrap(), b"safe, edited");
}
#[tokio::test]
async fn unrepresentable_server_name_skips_only_that_file() {
    let h = Harness::new().await;
    h.server.seed("Fine.md", Kind::Note, b"fine\n");
    h.server
        .seed("Blog/New job, who dis?.md", Kind::Note, b"question\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    let r = e.sync_once().await.unwrap();
    assert_eq!(fs::read(d.path().join("Fine.md")).unwrap(), b"fine\n");
    // vJournal names never have `?` (the server renames them), so an old
    // one is skipped everywhere, not just on Windows.
    assert_eq!(r.skipped, ["Blog/New job, who dis?.md"]);
    assert!(!d.path().join("Blog/New job, who dis?.md").exists());
    // The skip doesn't wedge later syncs.
    fs::write(d.path().join("Fine.md"), b"edited\n").unwrap();
    assert_eq!(e.sync_once().await.unwrap().pushed, 1);
}

#[tokio::test]
async fn local_name_vjournal_cant_have_stays_put_unsynced() {
    let h = Harness::new().await;
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    if cfg!(windows) {
        return; // Windows can't hold the name at all.
    }
    fs::create_dir(d.path().join("Notes")).unwrap();
    fs::write(d.path().join("Notes/Who dis?.md"), b"local\n").unwrap();
    fs::write(d.path().join("Notes/Fine.md"), b"fine\n").unwrap();
    let r = e.sync_once().await.unwrap();
    assert_eq!(r.pushed, 1);
    assert_eq!(
        fs::read(d.path().join("Notes/Who dis?.md")).unwrap(),
        b"local\n"
    );
}

#[tokio::test]
async fn local_files_outside_the_layout_stay_put_unsynced() {
    let h = Harness::new().await;
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    for dir in ["Notes", "Lists", "Projects", "Notes/Sub"] {
        fs::create_dir_all(d.path().join(dir)).unwrap();
    }
    let list = b"---\ntype: list\ntitle: L\n---\n";
    fs::write(d.path().join("Loose.md"), b"root\n").unwrap();
    fs::write(d.path().join("Projects/Plan.md"), b"own folder\n").unwrap();
    fs::write(d.path().join("Notes/Sub/Deep.md"), b"nested\n").unwrap();
    fs::write(d.path().join("Notes/L.list"), list).unwrap();
    fs::write(d.path().join("Lists/N.md"), b"note in lists\n").unwrap();
    fs::write(d.path().join("Notes/Fine.md"), b"fine\n").unwrap();
    fs::write(d.path().join("Lists/Fine.list"), list).unwrap();
    let r = e.sync_once().await.unwrap();
    assert_eq!(r.pushed, 2);
    let mut skipped = r.skipped.clone();
    skipped.sort();
    assert_eq!(
        skipped,
        [
            "Lists/N.md",
            "Loose.md",
            "Notes/L.list",
            "Notes/Sub/Deep.md",
            "Projects/Plan.md"
        ]
    );
    assert_eq!(fs::read(d.path().join("Loose.md")).unwrap(), b"root\n");
    // Moving one into the layout syncs it.
    fs::rename(d.path().join("Loose.md"), d.path().join("Notes/Loose.md")).unwrap();
    assert_eq!(e.sync_once().await.unwrap().pushed, 1);
    assert!(h
        .server
        .documents()
        .iter()
        .any(|d| d.meta.path == "Notes/Loose.md"));
}

#[tokio::test]
async fn remote_layout_move_moves_the_local_copy() {
    // The first sync after #362: every path changes at once.
    let h = Harness::new().await;
    let note = h.server.seed("Projects/Plan.md", Kind::Note, b"plan\n");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    h.server.move_file(note.meta.id, "Notes/Plan.md");
    let r = e.sync_once().await.unwrap();
    assert_eq!(r.pushed, 0);
    assert!(!d.path().join("Projects/Plan.md").exists());
    assert_eq!(fs::read(d.path().join("Notes/Plan.md")).unwrap(), b"plan\n");
    assert_eq!(h.server.documents().len(), 1);
}
#[tokio::test]
async fn home_pins_come_from_the_server_and_pins_set_here_go_back() {
    let h = Harness::new().await;
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    let id = uuid::Uuid::new_v4().to_string();
    h.server.set_home_pins(vec![id.clone(), "today".into()]);
    e.sync_once().await.unwrap();
    assert_eq!(
        e.index.home_pins().unwrap(),
        (vec![id.clone(), "today".into()], false),
        "taken from the server"
    );
    e.index.set_home_pins(&[id.clone()], true).unwrap();
    e.sync_once().await.unwrap();
    assert_eq!(h.server.home_pins(), vec![id.clone()], "sent");
    assert_eq!(e.index.home_pins().unwrap(), (vec![id], false));
    h.server.set_home_pins(vec![]);
    e.sync_once().await.unwrap();
    assert_eq!(e.index.home_pins().unwrap(), (vec![], false));
}
#[tokio::test]
async fn attachment_tags_come_with_the_feed_and_go_up_on_their_own() {
    let h = Harness::new().await;
    let pic = h.server.seed("beach.png", Kind::Attachment, b"\x89PNG");
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    let path = e
        .index
        .get(&pic.meta.id.to_string())
        .unwrap()
        .unwrap()
        .meta
        .path;
    // Tagged on the web: the app learns it at the same revision.
    h.server.set_tags(pic.meta.id, &["trip"]);
    e.sync_once().await.unwrap();
    let local = e.index.by_path(&path).unwrap().unwrap();
    assert_eq!(local.meta.tags, vec!["trip".to_string()]);
    assert_eq!(local.meta.revision, 1);
    // Tagged in the app: straight to the server, and kept locally.
    let meta = e
        .tag_file(&path, &["Summer".into()], &["trip".into()])
        .await
        .unwrap();
    assert_eq!(meta.tags, vec!["Summer".to_string()]);
    assert_eq!(
        h.server.document(pic.meta.id).meta.tags,
        vec!["Summer".to_string()]
    );
    e.sync_once().await.unwrap();
    assert_eq!(
        e.index.by_path(&path).unwrap().unwrap().meta.tags,
        vec!["Summer".to_string()]
    );
    // A note's tags are in its text.
    h.server.seed("N.md", Kind::Note, b"#x");
    e.sync_once().await.unwrap();
    let note = e
        .index
        .get(
            &h.server
                .documents()
                .iter()
                .find(|d| d.meta.kind == Kind::Note)
                .unwrap()
                .meta
                .id
                .to_string(),
        )
        .unwrap()
        .unwrap();
    assert!(e
        .tag_file(&note.meta.path, &["a".into()], &[])
        .await
        .is_err());
}
#[tokio::test]
async fn related_notes_come_from_the_server() {
    let h = Harness::new().await;
    let run = h.server.seed("Notes/Run.md", Kind::Note, b"# Run\n");
    h.server.seed("Notes/Log.md", Kind::Note, b"# Log\n");
    h.server.seed("Notes/pic.png", Kind::Attachment, b"\x89PNG");
    let related = h.client().related(&run.meta.id.to_string()).await.unwrap();
    assert_eq!(
        related
            .files
            .iter()
            .map(|f| f.path.as_str())
            .collect::<Vec<_>>(),
        vec!["Notes/Log.md"]
    );
}
#[tokio::test]
async fn a_sync_that_pushes_takes_its_own_writes_from_the_feed() {
    let h = Harness::new().await;
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.sync_once().await.unwrap();
    fs::create_dir_all(d.path().join("Notes")).unwrap();
    fs::write(d.path().join("Notes/N.md"), b"mine").unwrap();
    let report = e.sync_once().await.unwrap();
    assert_eq!(report.pushed, 1);
    let server = h.client().changes(0, 100).await.unwrap().cursor;
    assert_eq!(
        e.index.cursor().unwrap(),
        server,
        "caught up, so the server's nudge for it changes nothing"
    );
}
#[tokio::test]
async fn unchanged_acks_and_fresh_pins_are_not_asked_again() {
    let h = Harness::new().await;
    let device = h.client().register_device("laptop").await.unwrap();
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    e.set_device(device.id);
    e.sync_once().await.unwrap();
    assert_eq!((h.server.acks(), h.server.pin_reads()), (1, 1));
    e.sync_once().await.unwrap();
    assert_eq!(h.server.acks(), 1, "nothing new to ACK");
    assert_eq!(h.server.pin_reads(), 2, "a sync with nothing sent asks");
    fs::create_dir_all(d.path().join("Notes")).unwrap();
    fs::write(d.path().join("Notes/N.md"), b"mine").unwrap();
    e.sync_once().await.unwrap();
    assert_eq!(h.server.acks(), 2, "a new base and cursor are ACKed");
    assert_eq!(h.server.pin_reads(), 2, "an edit's sync trusts fresh pins");
    e.index.set_home_pins(&["today".into()], true).unwrap();
    fs::write(d.path().join("Notes/N.md"), b"mine, again").unwrap();
    e.sync_once().await.unwrap();
    assert_eq!(
        h.server.home_pins(),
        vec!["today".to_string()],
        "pins set here go"
    );
}
#[cfg(unix)]
#[tokio::test]
async fn a_rewrite_keeping_size_and_time_is_still_seen() {
    let h = Harness::new().await;
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);
    let file = d.path().join("N.md");
    let old = std::time::SystemTime::now() - std::time::Duration::from_secs(60);
    fs::write(&file, b"aaaa").unwrap();
    fs::File::options()
        .write(true)
        .open(&file)
        .unwrap()
        .set_modified(old)
        .unwrap();
    e.scan().unwrap();
    e.scan().unwrap(); // from its stamp now
    fs::write(&file, b"bbbb").unwrap();
    fs::File::options()
        .write(true)
        .open(&file)
        .unwrap()
        .set_modified(old)
        .unwrap();
    e.scan().unwrap();
    assert_eq!(
        e.index.by_path("N.md").unwrap().unwrap().local_hash,
        vj_model::hash(b"bbbb")
    );
}
#[tokio::test]
async fn collections_and_list_tags_sync_between_devices() {
    let h = Harness::new().await;
    let d1 = TempDir::new().unwrap();
    let d2 = TempDir::new().unwrap();
    let mut e1 = h.engine(&d1);
    let mut e2 = h.engine(&d2);

    h.server.seed(
        "Lists/Launch.list",
        Kind::List,
        b"---\ntype: list\ntitle: Launch\n---\n- [ ] Ship ^a1b2c3\n",
    );
    e1.sync_once().await.unwrap();
    let meta = e1
        .tag_file("Lists/Launch.list", &["vfitness".into()], &[])
        .await
        .unwrap();
    assert_eq!(meta.tags, vec!["vfitness".to_string()]);

    let created = e1
        .create_collection(&vj_model::collections::CreateCollection {
            tag: "vfitness".into(),
            name: "vFitness".into(),
            colour: "teal".into(),
            description: "Specs".into(),
            overview_note_id: None,
            hide_prefix: "vFitness - ".into(),
        })
        .await
        .unwrap();
    assert_eq!(created.name, "vFitness");
    let shared = e1
        .share_collection(&created.id.to_string(), "avery", "edit")
        .await
        .unwrap();
    assert_eq!(shared.shares.len(), 1);

    e2.sync_once().await.unwrap();
    let colls = e2.index.collections().unwrap();
    assert_eq!(colls.len(), 1);
    assert_eq!(colls[0].name, "vFitness");
    assert_eq!(colls[0].shares.len(), 1);
    let hits = e2.index.search_hits("", 50).unwrap();
    let list_hit = hits.iter().find(|h| h.title == "Launch").unwrap();
    assert_eq!(list_hit.tags, vec!["vfitness".to_string()]);

    e1.delete_collection(&created.id.to_string()).await.unwrap();
    e2.sync_once().await.unwrap();
    assert!(e2.index.collections().unwrap().is_empty());
}

#[tokio::test]
async fn need_resnapshot_refreshes_missing_attachment_tags() {
    let h = Harness::new().await;
    let d = TempDir::new().unwrap();
    let mut e = h.engine(&d);

    let pic = h.server.seed("Notes/pic.png", Kind::Attachment, b"\x89PNG");
    h.server.set_tags(pic.meta.id, &["blog-posts/images"]);
    e.sync_once().await.unwrap();

    // Simulate a pre-tag-sync local DB that had the same revision/version but lacked meta.tags.
    let mut local = e.index.get(&pic.meta.id.to_string()).unwrap().unwrap();
    local.meta.tags.clear();
    e.index.save(&local).unwrap();
    e.index.set_setting("need_resnapshot", "1").unwrap();

    let report = e.sync_once().await.unwrap();
    assert!(report.snapshot);
    assert_eq!(
        e.index.setting("need_resnapshot").unwrap().as_deref(),
        Some("0")
    );
    let refreshed = e.index.get(&pic.meta.id.to_string()).unwrap().unwrap();
    assert_eq!(refreshed.meta.tags, vec!["blog-posts/images".to_string()]);
    let hits = e.index.search_hits("", 50).unwrap();
    let hit = hits
        .iter()
        .find(|hit| hit.id == pic.meta.id.to_string())
        .unwrap();
    assert_eq!(hit.tags, vec!["blog-posts/images".to_string()]);
}
