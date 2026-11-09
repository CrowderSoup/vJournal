//! Rebuildable SQLite index and durable sync journal; base bytes are never reserialized.
use anyhow::{bail, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use std::path::Path;
use vj_model::{note, path, FileMeta};
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub enum State {
    Clean,
    Dirty,
    Conflicted,
    PendingDelete,
}
impl State {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Clean => "clean",
            Self::Dirty => "dirty",
            Self::Conflicted => "conflicted",
            Self::PendingDelete => "pending_delete",
        }
    }
    fn parse(s: &str) -> Result<Self> {
        Ok(match s {
            "clean" => Self::Clean,
            "dirty" => Self::Dirty,
            "conflicted" => Self::Conflicted,
            "pending_delete" => Self::PendingDelete,
            _ => bail!("unknown sync state {s}"),
        })
    }
}
#[derive(Debug, Clone)]
pub struct FileState {
    pub meta: FileMeta,
    pub base_path: String,
    pub base_content: Vec<u8>,
    pub local_hash: String,
    pub state: State,
}
pub struct Index {
    conn: Connection,
}
impl Index {
    pub fn open(path: impl AsRef<Path>) -> Result<Self> {
        if path
            .as_ref()
            .symlink_metadata()
            .is_ok_and(|m| m.file_type().is_symlink())
        {
            bail!("index must not be a symlink");
        }
        Self::from_connection(Connection::open(path)?)
    }
    pub fn memory() -> Result<Self> {
        Self::from_connection(Connection::open_in_memory()?)
    }
    fn from_connection(mut conn: Connection) -> Result<Self> {
        conn.busy_timeout(std::time::Duration::from_secs(5))?;
        conn.execute_batch(
            "PRAGMA foreign_keys=ON; PRAGMA journal_mode=WAL; PRAGMA synchronous=FULL;",
        )?;
        let version: i64 = conn.query_row("PRAGMA user_version", [], |r| r.get(0))?;
        if version > 1 {
            bail!("index schema {version} is newer than this client");
        }
        if version == 0 {
            let tx = conn.transaction()?;
            tx.execute_batch("CREATE TABLE files (id TEXT PRIMARY KEY, path TEXT NOT NULL, path_key TEXT NOT NULL UNIQUE,
                meta TEXT NOT NULL, base_path TEXT NOT NULL, base_content BLOB NOT NULL, local_hash TEXT NOT NULL, state TEXT NOT NULL
                CHECK(state IN ('clean','dirty','conflicted','pending_delete')));
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO settings VALUES ('cursor','0');
                CREATE VIRTUAL TABLE search USING fts5(id UNINDEXED,title,body);
                CREATE TABLE links (source TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,target TEXT NOT NULL,PRIMARY KEY(source,target));
                CREATE TABLE tags (source TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,tag TEXT NOT NULL,PRIMARY KEY(source,tag));
                CREATE TABLE conflicts (path TEXT PRIMARY KEY, original_id TEXT NOT NULL);
                PRAGMA user_version=1;")?;
            tx.commit()?;
        }
        Ok(Self { conn })
    }
    pub fn cursor(&self) -> Result<u64> {
        let v: String =
            self.conn
                .query_row("SELECT value FROM settings WHERE key='cursor'", [], |r| {
                    r.get(0)
                })?;
        Ok(v.parse()?)
    }
    /// Caller must finish applying every change before committing this cursor.
    pub fn set_cursor(&self, cursor: u64) -> Result<()> {
        self.conn.execute(
            "UPDATE settings SET value=? WHERE key='cursor'",
            [cursor.to_string()],
        )?;
        Ok(())
    }
    pub fn all(&self) -> Result<Vec<FileState>> {
        let mut stmt = self.conn.prepare(
            "SELECT meta,base_content,local_hash,state,base_path FROM files ORDER BY path",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, Vec<u8>>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
                r.get::<_, String>(4)?,
            ))
        })?;
        rows.map(|r| {
            let (m, b, h, s, p) = r?;
            Ok(FileState {
                meta: serde_json::from_str(&m)?,
                base_path: p,
                base_content: b,
                local_hash: h,
                state: State::parse(&s)?,
            })
        })
        .collect()
    }
    pub fn get(&self, id: &str) -> Result<Option<FileState>> {
        self.find(
            "SELECT meta,base_content,local_hash,state,base_path FROM files WHERE id=?",
            id,
        )
    }
    pub fn by_path(&self, p: &str) -> Result<Option<FileState>> {
        self.find(
            "SELECT meta,base_content,local_hash,state,base_path FROM files WHERE path_key=?",
            &path::collision_key(p)?,
        )
    }
    fn find(&self, sql: &str, key: &str) -> Result<Option<FileState>> {
        let row = self
            .conn
            .query_row(sql, [key], |r| {
                Ok((
                    r.get::<_, String>(0)?,
                    r.get::<_, Vec<u8>>(1)?,
                    r.get::<_, String>(2)?,
                    r.get::<_, String>(3)?,
                    r.get::<_, String>(4)?,
                ))
            })
            .optional()?;
        row.map(|(m, b, h, s, p)| {
            Ok(FileState {
                meta: serde_json::from_str(&m)?,
                base_content: b,
                local_hash: h,
                state: State::parse(&s)?,
                base_path: p,
            })
        })
        .transpose()
    }
    pub fn save(&mut self, file: &FileState) -> Result<()> {
        self.save_with_working(file, &file.base_content)
    }
    /// Search/link data follows working bytes; agreed base bytes remain immutable until sync.
    pub fn save_with_working(&mut self, file: &FileState, working: &[u8]) -> Result<()> {
        let key = path::collision_key(&file.meta.path)?;
        let raw = String::from_utf8_lossy(working);
        let parsed = note::parse(&raw).ok();
        let title = parsed
            .as_ref()
            .and_then(|n| n.frontmatter.get("title"))
            .and_then(|v| v.as_str())
            .unwrap_or(&file.meta.path);
        let body = if file.meta.kind == vj_model::Kind::Attachment {
            ""
        } else {
            raw.as_ref()
        };
        let refs = note::references(body);
        let id = file.meta.id.to_string();
        let tx = self.conn.transaction()?;
        tx.execute("INSERT INTO files VALUES (?1,?2,?3,?4,?5,?6,?7,?8) ON CONFLICT(id) DO UPDATE SET path=excluded.path,path_key=excluded.path_key,meta=excluded.meta,base_path=excluded.base_path,base_content=excluded.base_content,local_hash=excluded.local_hash,state=excluded.state",
            params![id,file.meta.path,key,serde_json::to_string(&file.meta)?,file.base_path,file.base_content,file.local_hash,file.state.as_str()]).context("path collision or index write failure")?;
        tx.execute("DELETE FROM search WHERE id=?", [&id])?;
        tx.execute(
            "INSERT INTO search VALUES (?1,?2,?3)",
            params![id, title, body],
        )?;
        tx.execute("DELETE FROM links WHERE source=?", [&id])?;
        tx.execute("DELETE FROM tags WHERE source=?", [&id])?;
        for target in refs.links {
            tx.execute("INSERT INTO links VALUES (?,?)", params![id, target])?;
        }
        for tag in refs.tags {
            tx.execute("INSERT INTO tags VALUES (?,?)", params![id, tag])?;
        }
        tx.commit()?;
        Ok(())
    }
    pub fn remove(&mut self, id: &str) -> Result<()> {
        let tx = self.conn.transaction()?;
        tx.execute("DELETE FROM search WHERE id=?", [id])?;
        tx.execute("DELETE FROM files WHERE id=?", [id])?;
        tx.commit()?;
        Ok(())
    }
    pub fn search(&self, query: &str) -> Result<Vec<(String, String)>> {
        let mut stmt = self
            .conn
            .prepare("SELECT id,title FROM search WHERE search MATCH ? ORDER BY rank LIMIT 100")?;
        let result = stmt
            .query_map([query], |r| Ok((r.get(0)?, r.get(1)?)))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        Ok(result)
    }
    pub fn backlinks(&self, target: &str) -> Result<Vec<String>> {
        let mut stmt = self
            .conn
            .prepare("SELECT source FROM links WHERE target=? ORDER BY source")?;
        let rows = stmt
            .query_map([target], |r| r.get(0))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        Ok(rows)
    }
    pub fn record_conflict(&self, path: &str, id: &str) -> Result<()> {
        self.conn.execute(
            "INSERT OR IGNORE INTO conflicts VALUES (?,?)",
            params![path, id],
        )?;
        Ok(())
    }
    pub fn conflicts(&self) -> Result<Vec<(String, String)>> {
        let mut s = self
            .conn
            .prepare("SELECT path,original_id FROM conflicts ORDER BY path")?;
        let r = s
            .query_map([], |r| Ok((r.get(0)?, r.get(1)?)))?
            .collect::<rusqlite::Result<Vec<_>>>()?;
        Ok(r)
    }
    pub fn schema_version(&self) -> Result<i64> {
        Ok(self
            .conn
            .query_row("PRAGMA user_version", [], |r| r.get(0))
            .optional()?
            .unwrap_or(0))
    }
}
#[cfg(test)]
mod tests {
    use super::*;
    use vj_model::{hash, Kind, Role};
    fn file(p: &str) -> FileState {
        let content = b"---\ntitle: Hello\n---\nA searchable body [[World]] #tag".to_vec();
        FileState {
            meta: FileMeta {
                version: 0,
                id: uuid::Uuid::new_v4(),
                path: p.into(),
                kind: Kind::Note,
                revision: 1,
                content_hash: hash(&content),
                modified_at: 1,
                role: Role::Write,
                deleted: false,
            },
            base_path: p.into(),
            local_hash: hash(&content),
            base_content: content,
            state: State::Clean,
        }
    }
    #[test]
    fn migrations_cursor_and_restart() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("db");
        {
            let db = Index::open(&p).unwrap();
            assert_eq!(db.schema_version().unwrap(), 1);
            db.set_cursor(42).unwrap();
        }
        assert_eq!(Index::open(&p).unwrap().cursor().unwrap(), 42);
    }
    #[test]
    fn search_and_links() {
        let mut db = Index::memory().unwrap();
        let f = file("A.md");
        db.save(&f).unwrap();
        assert_eq!(db.search("searchable").unwrap().len(), 1);
        assert_eq!(db.backlinks("World").unwrap(), [f.meta.id.to_string()]);
        db.remove(&f.meta.id.to_string()).unwrap();
        assert!(db.search("searchable").unwrap().is_empty());
    }
    #[test]
    fn collision() {
        let mut db = Index::memory().unwrap();
        db.save(&file("A.md")).unwrap();
        assert!(db.save(&file("a.md")).is_err());
    }
    #[test]
    fn point_lookup_uses_portable_key_and_preserves_base_bytes() {
        let mut db = Index::memory().unwrap();
        let mut f = file("Café.md");
        f.base_content = vec![0, 255, 13, 10];
        db.save(&f).unwrap();
        assert_eq!(
            db.get(&f.meta.id.to_string())
                .unwrap()
                .unwrap()
                .base_content,
            f.base_content
        );
        assert_eq!(
            db.by_path("CAFE\u{301}.MD").unwrap().unwrap().meta.id,
            f.meta.id
        );
        assert!(db.get("missing").unwrap().is_none());
    }
    #[test]
    fn failed_collision_rolls_back_search_and_links() {
        let mut db = Index::memory().unwrap();
        let f = file("A.md");
        db.save(&f).unwrap();
        let mut other = file("a.md");
        other.base_content = b"differentword [[Elsewhere]]".to_vec();
        assert!(db.save(&other).is_err());
        assert_eq!(db.search("searchable").unwrap().len(), 1);
        assert!(db.search("differentword").unwrap().is_empty());
        assert_eq!(db.backlinks("World").unwrap(), [f.meta.id.to_string()]);
        assert!(db.backlinks("Elsewhere").unwrap().is_empty());
    }
    #[test]
    fn refuses_newer_schema_without_resetting_database() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("db");
        {
            let db = Index::open(&p).unwrap();
            db.conn.execute_batch("PRAGMA user_version=2").unwrap();
        }
        assert!(Index::open(&p).is_err());
        let c = Connection::open(&p).unwrap();
        assert_eq!(
            c.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
                .unwrap(),
            2
        );
    }
}
