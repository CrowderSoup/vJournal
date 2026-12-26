//! Rebuildable SQLite index and durable sync journal; base bytes are never reserialized.
use anyhow::{bail, Context, Result};
use rusqlite::{params, Connection, OptionalExtension};
use serde::{Deserialize, Serialize};
use std::path::Path;
use vj_model::{collections::Collection, list, note, path, pins, FileMeta};

/// Where a search snippet's match starts and ends. Control characters, not
/// markup, so whoever shows the snippet escapes the note's text as text.
pub const MARK_START: char = '\u{2}';
pub const MARK_END: char = '\u{3}';
/// What one search result shows besides its file: a snippet around the
/// matches, as the note's text with its line breaks (empty for an empty query), the file's tags, and for a list its
/// items as (left to do, all).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Hit {
    pub id: String,
    pub title: String,
    pub snippet: String,
    pub tags: Vec<String>,
    pub items: Option<(u32, u32)>,
    /// A note on a list item: its frontmatter has `list:`.
    pub item_note: bool,
}

#[derive(Serialize, Deserialize)]
struct StoredPins {
    pins: Vec<String>,
    dirty: bool,
}
/// Where one file stands between this device and the server.
///
/// ```text
///                      scan: bytes differ from the base,
///          install     renamed, or never uploaded
///   (pull) ------> CLEAN -----------------------> DIRTY
///                    ^  <-----------------------   |  \
///                    |   scan: back to the base    |   \ scan: gone from disk
///                    |                         push |    v
///                    +------------------------------+  PENDING_DELETE --push--> (row removed)
///                    |
///                    | materialize (folder selected, or opened)
///                    |
///              METADATA_ONLY  <--evict (clean, unselected)-- CLEAN
///                             <--pull outside the selected folders
/// ```
///
/// A pull that merges remote bytes under local edits installs DIRTY directly.
/// A revoked or deleted remote image removes the row from any state. Change
/// CLEAN/DIRTY only through [`State::scanned`]; the others are set by the
/// engine step named on each arrow.
#[derive(Debug, Clone, Copy, PartialEq, Eq, serde::Serialize, serde::Deserialize)]
pub enum State {
    Clean,
    Dirty,
    PendingDelete,
    MetadataOnly,
}
impl State {
    /// What a scan that found the file's bytes on disk makes of it.
    pub fn scanned(meta: &FileMeta, base_path: &str, local_hash: &str) -> Self {
        if local_hash != meta.content_hash || meta.revision == 0 || meta.path != base_path {
            Self::Dirty
        } else {
            Self::Clean
        }
    }
    /// Waiting to be pushed.
    pub fn is_queued(self) -> bool {
        matches!(self, Self::Dirty | Self::PendingDelete)
    }
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Clean => "clean",
            Self::Dirty => "dirty",
            Self::PendingDelete => "pending_delete",
            Self::MetadataOnly => "metadata_only",
        }
    }
    fn parse(s: &str) -> Result<Self> {
        Ok(match s {
            "clean" => Self::Clean,
            // Never written; an old row reading it is still queued work.
            "dirty" | "conflicted" => Self::Dirty,
            "pending_delete" => Self::PendingDelete,
            "metadata_only" => Self::MetadataOnly,
            _ => bail!("unknown sync state {s}"),
        })
    }
}
/// A row without its agreed bytes: what a listing needs, cheaply.
#[derive(Debug, Clone)]
pub struct Listed {
    pub meta: FileMeta,
    pub base_path: String,
    pub local_hash: String,
    pub state: State,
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
        if version > 4 {
            bail!("index schema {version} is newer than this client");
        }
        if version == 0 {
            let tx = conn.transaction()?;
            tx.execute_batch("CREATE TABLE files (id TEXT PRIMARY KEY, path TEXT NOT NULL, path_key TEXT NOT NULL UNIQUE,
                meta TEXT NOT NULL, base_path TEXT NOT NULL, base_content BLOB NOT NULL, local_hash TEXT NOT NULL, state TEXT NOT NULL
                CHECK(state IN ('clean','dirty','conflicted','pending_delete','metadata_only')));
                CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
                INSERT INTO settings VALUES ('cursor','0');
                CREATE VIRTUAL TABLE search USING fts5(id UNINDEXED,title,body);
                CREATE TABLE links (source TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,target TEXT NOT NULL,embed INTEGER NOT NULL DEFAULT 0,PRIMARY KEY(source,target));
                CREATE TABLE tags (source TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,tag TEXT NOT NULL,PRIMARY KEY(source,tag));
                CREATE TABLE conflicts (path TEXT PRIMARY KEY, original_id TEXT NOT NULL);
                PRAGMA user_version=4;")?;
            tx.commit()?;
        }
        if version == 1 {
            // Rebuild only the CHECK-constrained table; preserve link/tag/FTS rows.
            conn.execute_batch("PRAGMA foreign_keys=OFF;")?;
            let tx = conn.transaction()?;
            tx.execute_batch("CREATE TABLE files_v2 (id TEXT PRIMARY KEY,path TEXT NOT NULL,path_key TEXT NOT NULL UNIQUE,
                meta TEXT NOT NULL,base_path TEXT NOT NULL,base_content BLOB NOT NULL,local_hash TEXT NOT NULL,state TEXT NOT NULL
                CHECK(state IN ('clean','dirty','conflicted','pending_delete','metadata_only')));
                INSERT INTO files_v2 SELECT * FROM files;
                DROP TABLE files;
                ALTER TABLE files_v2 RENAME TO files;
                PRAGMA user_version=2;")?;
            tx.commit()?;
            conn.execute_batch("PRAGMA foreign_keys=ON;")?;
        }
        if version == 1 || version == 2 {
            // Paths moved to Notes/, Lists/ and Shared/<owner>/ (vTodo #362):
            // folder picks name folders that no longer exist, so sync
            // everything until new ones are picked.
            conn.execute_batch("DELETE FROM settings WHERE key='folders'; PRAGMA user_version=3;")?;
        }
        if version > 0 && version < 4 {
            // v4: align note tag/link extraction with server notefmt.py
            // (frontmatter tags, no pure-digit tags, proper code masking,
            // embed-only tag inheritance) and refresh stored attachment/list
            // tags on next sync for pre-tag-sync databases.
            let tx = conn.transaction()?;
            let has_embed: bool = {
                let mut stmt = tx.prepare("PRAGMA table_info(links)")?;
                let cols: Vec<String> = stmt
                    .query_map([], |r| r.get(1))?
                    .collect::<rusqlite::Result<Vec<_>>>()?;
                cols.iter().any(|c| c == "embed")
            };
            if !has_embed {
                tx.execute_batch("ALTER TABLE links ADD COLUMN embed INTEGER NOT NULL DEFAULT 0;")?;
            }
            tx.execute_batch("DELETE FROM links; DELETE FROM tags;")?;
            let rows: Vec<(String, String, Vec<u8>)> = {
                let mut stmt = tx.prepare("SELECT id, meta, base_content FROM files")?;
                let rows = stmt
                    .query_map([], |r| Ok((r.get(0)?, r.get(1)?, r.get(2)?)))?
                    .collect::<rusqlite::Result<Vec<_>>>()?;
                drop(stmt);
                rows
            };
            for (id, meta_json, base_content) in rows {
                let meta: FileMeta = serde_json::from_str(&meta_json)?;
                let stored_tags =
                    matches!(meta.kind, vj_model::Kind::Attachment | vj_model::Kind::List);
                if stored_tags {
                    for tag in &meta.tags {
                        tx.execute(
                            "INSERT OR IGNORE INTO tags VALUES (?1,?2)",
                            params![id, tag],
                        )?;
                    }
                } else {
                    let raw = String::from_utf8_lossy(&base_content);
                    let refs = note::references(&raw);
                    for target in &refs.links {
                        let embed = i32::from(refs.embeds.contains(target));
                        tx.execute(
                            "INSERT INTO links VALUES (?1,?2,?3)",
                            params![id, target, embed],
                        )?;
                    }
                    for tag in &refs.tags {
                        tx.execute("INSERT INTO tags VALUES (?1,?2)", params![id, tag])?;
                    }
                }
            }
            let cursor: String = tx
                .query_row("SELECT value FROM settings WHERE key='cursor'", [], |r| {
                    r.get(0)
                })
                .optional()?
                .unwrap_or_else(|| "0".into());
            if cursor != "0" {
                tx.execute(
                    "INSERT INTO settings VALUES ('need_resnapshot','1') ON CONFLICT(key) DO UPDATE SET value='1'",
                    [],
                )?;
            }
            tx.execute_batch("PRAGMA user_version=4;")?;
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
    /// Every row, as [`Index::all`] but without reading the agreed bytes.
    pub fn list(&self) -> Result<Vec<Listed>> {
        let mut stmt = self
            .conn
            .prepare("SELECT meta,local_hash,state,base_path FROM files ORDER BY path")?;
        let rows = stmt.query_map([], |r| {
            Ok((
                r.get::<_, String>(0)?,
                r.get::<_, String>(1)?,
                r.get::<_, String>(2)?,
                r.get::<_, String>(3)?,
            ))
        })?;
        rows.map(|r| {
            let (m, h, s, p) = r?;
            Ok(Listed {
                meta: serde_json::from_str(&m)?,
                base_path: p,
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
            .or(file.meta.title.as_deref())
            .unwrap_or(&file.meta.path);
        let attachment = file.meta.kind == vj_model::Kind::Attachment;
        let stored_tags = matches!(
            file.meta.kind,
            vj_model::Kind::Attachment | vj_model::Kind::List
        );
        // An attachment has no text: its stored tags are what search finds
        // besides its name. Lists also carry stored tags in FileMeta.
        let tag_words = file
            .meta
            .tags
            .iter()
            .map(|t| format!("#{t} {}", t.replace('/', " ")))
            .collect::<Vec<_>>()
            .join(" ");
        let body = if attachment {
            tag_words.as_str()
        } else {
            raw.as_ref()
        };
        let mut refs = note::references(if stored_tags { "" } else { body });
        if stored_tags {
            refs.tags = file.meta.tags.iter().cloned().collect();
        }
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
        for target in &refs.links {
            let embed = i32::from(refs.embeds.contains(target));
            tx.execute(
                "INSERT INTO links VALUES (?1,?2,?3)",
                params![id, target, embed],
            )?;
        }
        for tag in refs.tags {
            tx.execute("INSERT INTO tags VALUES (?,?)", params![id, tag])?;
        }
        tx.commit()?;
        Ok(())
    }
    /// No agreed bytes exist for metadata-only files; absence on disk is not deletion.
    pub fn save_metadata(&mut self, meta: &FileMeta) -> Result<()> {
        self.save_with_working(
            &FileState {
                meta: meta.clone(),
                base_path: meta.path.clone(),
                base_content: Vec::new(),
                local_hash: String::new(),
                state: State::MetadataOnly,
            },
            b"",
        )
    }
    pub fn setting(&self, key: &str) -> Result<Option<String>> {
        Ok(self
            .conn
            .query_row("SELECT value FROM settings WHERE key=?", [key], |r| {
                r.get(0)
            })
            .optional()?)
    }
    pub fn set_setting(&self, key: &str, value: &str) -> Result<()> {
        self.conn.execute(
            "INSERT INTO settings VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            params![key, value],
        )?;
        Ok(())
    }
    /// None = every folder, Some([]) = metadata only (except private conflict copies).
    pub fn folder_picks(&self) -> Result<Option<Vec<String>>> {
        self.setting("folders")?
            .map(|raw| serde_json::from_str(&raw))
            .transpose()
            .map(Option::flatten)
            .map_err(Into::into)
    }
    pub fn set_folder_picks(&self, picks: Option<Vec<String>>) -> Result<()> {
        let picks = picks
            .map(|picks| -> Result<Vec<String>> {
                if picks.len() > 256 {
                    bail!("at most 256 folder picks");
                }
                let mut normalized = std::collections::BTreeMap::new();
                for pick in picks {
                    let pick = path::normalize(pick.trim_end_matches('/'))?;
                    normalized
                        .entry(path::collision_key(&pick)?)
                        .or_insert(pick);
                }
                Ok(normalized.into_values().collect())
            })
            .transpose()?;
        self.set_setting("folders", &serde_json::to_string(&picks)?)
    }
    /// The home screen's pins as last synced or set here, and whether they
    /// were set here since (and still need sending). Before the first sync,
    /// what a new account has: today's note.
    pub fn home_pins(&self) -> Result<(Vec<String>, bool)> {
        Ok(match self.setting("home_pins")? {
            Some(raw) => {
                let stored: StoredPins = serde_json::from_str(&raw)?;
                (stored.pins, stored.dirty)
            }
            None => (pins::default_pins(), false),
        })
    }
    /// Keep pins: `dirty` when set here, clean when they came from the server.
    pub fn set_home_pins(&self, raw: &[String], dirty: bool) -> Result<Vec<String>> {
        let Some(pins) = pins::normalize(raw) else {
            bail!("invalid home pins");
        };
        self.set_setting(
            "home_pins",
            &serde_json::to_string(&StoredPins {
                pins: pins.clone(),
                dirty,
            })?,
        )?;
        Ok(pins)
    }
    /// Collections as last fetched from the server.
    pub fn collections(&self) -> Result<Vec<Collection>> {
        Ok(match self.setting("collections")? {
            Some(raw) => serde_json::from_str(&raw)?,
            None => Vec::new(),
        })
    }
    pub fn set_collections(&self, collections: &[Collection]) -> Result<()> {
        self.set_setting("collections", &serde_json::to_string(collections)?)
    }
    pub fn selected(&self, raw: &str) -> Result<bool> {
        let key = path::collision_key(raw)?;
        if self
            .conn
            .query_row("SELECT 1 FROM conflicts WHERE path=?", [raw], |_| Ok(()))
            .optional()?
            .is_some()
        {
            return Ok(true);
        }
        Ok(match self.folder_picks()? {
            None => true,
            Some(picks) => picks.iter().any(|prefix| {
                path::collision_key(prefix).is_ok_and(|prefix| key.starts_with(&(prefix + "/")))
            }),
        })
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
    /// Results for the search view. An empty query is every file, in no
    /// particular order (the caller sorts by when they changed); otherwise
    /// FTS5 matches, best first, up to `limit`.
    pub fn search_hits(&self, query: &str, limit: usize) -> Result<Vec<Hit>> {
        let marks = format!("snippet(search,2,'{MARK_START}','{MARK_END}','…',14)");
        let kind = "json_extract(f.meta,'$.kind')";
        let typed = !query.trim().is_empty();
        let sql = if typed {
            format!("SELECT search.id,search.title,{marks},CASE WHEN {kind} IN ('list','note') THEN search.body END,{kind} FROM search JOIN files f ON f.id=search.id WHERE search MATCH ?1 ORDER BY rank LIMIT ?2")
        } else {
            format!("SELECT search.id,search.title,'',CASE WHEN {kind} IN ('list','note') THEN search.body END,{kind} FROM search JOIN files f ON f.id=search.id")
        };
        let mut stmt = self.conn.prepare(&sql)?;
        let rows = if typed {
            stmt.query_map(params![query, limit as i64], hit_row)?
                .collect::<rusqlite::Result<Vec<_>>>()?
        } else {
            stmt.query_map([], hit_row)?
                .collect::<rusqlite::Result<Vec<_>>>()?
        };
        let mut tags = self
            .conn
            .prepare("SELECT tag FROM tags WHERE source=? ORDER BY tag")?;
        rows.into_iter()
            .map(|(id, title, snippet, body, kind)| {
                let mut tags = tags
                    .query_map([&id], |r| r.get(0))?
                    .collect::<rusqlite::Result<Vec<String>>>()?;
                for tag in self.inherited_tags(&id)? {
                    if !tags.iter().any(|t| t.to_lowercase() == tag.to_lowercase()) {
                        tags.push(tag);
                    }
                }
                let is_list = kind.as_deref() == Some("list");
                let item_note = kind.as_deref() == Some("note")
                    && body.as_deref().is_some_and(note::is_item_note);
                let items = body.filter(|_| is_list).and_then(|body| {
                    let list = list::List::parse_with_missing_ids(&body, true).ok()?;
                    let left = list.items.iter().filter(|i| !i.checked).count();
                    Some((left as u32, list.items.len() as u32))
                });
                Ok(Hit {
                    id,
                    title,
                    snippet,
                    tags,
                    items,
                    item_note,
                })
            })
            .collect()
    }
    /// The tags an attachment gets from the notes that link to or embed it,
    /// as on the server (apps.files.tags.inherited): a photo in a #trip note
    /// is a #trip photo. Links are stored as written, so they're matched by
    /// path or name, which is unique per person. Empty for anything else.
    pub fn inherited_tags(&self, id: &str) -> Result<Vec<String>> {
        let path: Option<String> = self
            .conn
            .query_row(
                "SELECT path FROM files WHERE id=? AND json_extract(meta,'$.kind')='attachment'",
                [id],
                |r| r.get(0),
            )
            .optional()?;
        let Some(path) = path else {
            return Ok(Vec::new());
        };
        let name = path.rsplit('/').next().unwrap_or(&path).to_lowercase();
        let mut stmt = self.conn.prepare(
            "SELECT DISTINCT t.tag FROM links l JOIN tags t ON t.source=l.source JOIN files s ON s.id=l.source \
             WHERE l.embed=1 AND json_extract(s.meta,'$.kind')='note' AND json_extract(s.meta,'$.deleted')=0 \
             AND (lower(l.target)=?1 OR lower(l.target)=?2 OR ?1 LIKE '%/' || lower(l.target)) ORDER BY t.tag",
        )?;
        let mut out: Vec<String> = Vec::new();
        for tag in stmt.query_map(params![path.to_lowercase(), name], |r| {
            r.get::<_, String>(0)
        })? {
            let tag = tag?;
            if !out.iter().any(|t| t.to_lowercase() == tag.to_lowercase()) {
                out.push(tag);
            }
        }
        Ok(out)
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
    /// A conflict copy the person deleted is dealt with.
    pub fn forget_conflict(&self, path: &str) -> Result<()> {
        self.conn
            .execute("DELETE FROM conflicts WHERE path=?", [path])?;
        Ok(())
    }
    /// A renamed conflict copy is still one.
    pub fn move_conflict(&self, path: &str, new: &str) -> Result<()> {
        self.conn.execute(
            "UPDATE OR REPLACE conflicts SET path=? WHERE path=?",
            [new, path],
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
/// id, title, snippet, and a list's text (None for anything else).
type HitRow = (String, String, String, Option<String>, Option<String>);
fn hit_row(r: &rusqlite::Row<'_>) -> rusqlite::Result<HitRow> {
    Ok((r.get(0)?, r.get(1)?, r.get(2)?, r.get(3)?, r.get(4)?))
}
#[cfg(test)]
mod tests {
    use super::*;
    use vj_model::{hash, Kind, Role};
    fn file(p: &str) -> FileState {
        let content = b"---\ntitle: Hello\n---\nA searchable body [[World]] #tag".to_vec();
        FileState {
            meta: FileMeta {
                title: None,
                version: 0,
                id: uuid::Uuid::new_v4(),
                path: p.into(),
                kind: Kind::Note,
                revision: 1,
                content_hash: hash(&content),
                modified_at: 1,
                role: Role::Write,
                deleted: false,
                tags: Vec::new(),
            },
            base_path: p.into(),
            local_hash: hash(&content),
            base_content: content,
            state: State::Clean,
        }
    }
    #[test]
    fn migration_v3_forgets_folder_picks_from_the_old_layout() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("db");
        {
            let db = Index::open(&p).unwrap();
            db.set_cursor(7).unwrap();
            db.set_folder_picks(Some(vec!["Projects".into()])).unwrap();
            db.conn.execute_batch("PRAGMA user_version=2").unwrap();
        }
        let db = Index::open(&p).unwrap();
        assert_eq!(db.schema_version().unwrap(), 4);
        assert_eq!(db.folder_picks().unwrap(), None);
        assert_eq!(db.cursor().unwrap(), 7);
    }
    #[test]
    fn migrations_cursor_and_restart() {
        let dir = tempfile::tempdir().unwrap();
        let p = dir.path().join("db");
        {
            let db = Index::open(&p).unwrap();
            assert_eq!(db.schema_version().unwrap(), 4);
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
    fn search_hits_have_snippets_tags_and_list_items() {
        let mut db = Index::memory().unwrap();
        let note = file("A.md");
        db.save(&note).unwrap();
        let mut groceries = file("Groceries.list");
        groceries.meta.kind = Kind::List;
        db.save_with_working(
            &groceries,
            b"---\ntype: list\ntitle: Groceries\n---\n- [ ] Milk ^aaaaaa\n- [x] Eggs ^bbbbbb\n- [ ] Rice ^cccccc\n",
        )
        .unwrap();

        let hits = db.search_hits("searchable", 10).unwrap();
        assert_eq!(hits.len(), 1);
        assert_eq!(hits[0].id, note.meta.id.to_string());
        assert!(hits[0]
            .snippet
            .contains(&format!("A {MARK_START}searchable{MARK_END} body")));
        assert_eq!(hits[0].tags, ["tag"]);
        assert_eq!(hits[0].items, None);

        let list = &db.search_hits("milk", 10).unwrap()[0];
        assert_eq!(list.id, groceries.meta.id.to_string());
        assert_eq!(list.items, Some((2, 3)));

        // Nothing typed: everything, without snippets.
        let all = db.search_hits("", 10).unwrap();
        assert_eq!(all.len(), 2);
        assert!(all.iter().all(|h| h.snippet.is_empty()));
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
            db.conn.execute_batch("PRAGMA user_version=999").unwrap();
        }
        assert!(Index::open(&p).is_err());
        let c = Connection::open(&p).unwrap();
        assert_eq!(
            c.query_row("PRAGMA user_version", [], |r| r.get::<_, i64>(0))
                .unwrap(),
            999
        );
    }
    #[test]
    fn metadata_only_search_has_title_but_no_body_base_or_links() {
        let mut db = Index::memory().unwrap();
        let mut meta = file("Other/N.md").meta;
        meta.title = Some("Metadata titleword".into());
        db.save_metadata(&meta).unwrap();
        let stored = db.get(&meta.id.to_string()).unwrap().unwrap();
        assert_eq!(stored.state, State::MetadataOnly);
        assert!(!stored.state.is_queued());
        assert!(stored.base_content.is_empty());
        assert!(stored.local_hash.is_empty());
        assert_eq!(db.search("titleword").unwrap().len(), 1);
        assert!(db.search("searchable").unwrap().is_empty());
        assert!(db.backlinks("World").unwrap().is_empty());
    }
    #[test]
    fn home_pins_start_with_today_and_remember_who_set_them() {
        let db = Index::memory().unwrap();
        assert_eq!(db.home_pins().unwrap(), (vec!["today".to_string()], false));
        let id = "6F1C2B4E-0000-4000-8000-000000000001".to_string();
        let kept = db
            .set_home_pins(&[id.clone(), "today".into(), id.clone()], true)
            .unwrap();
        assert_eq!(kept, vec![id.to_lowercase(), "today".to_string()]);
        assert_eq!(db.home_pins().unwrap(), (kept, true));
        db.set_home_pins(&[], false).unwrap();
        assert_eq!(db.home_pins().unwrap(), (vec![], false));
        assert!(db.set_home_pins(&["tomorrow".into()], true).is_err());
        assert_eq!(db.home_pins().unwrap(), (vec![], false));
    }
    #[test]
    fn folder_policy_is_normalized_persisted_and_conflicts_stay_selected() {
        let db = Index::memory().unwrap();
        assert!(db.selected("Any/N.md").unwrap());
        db.set_folder_picks(Some(vec![
            "Notes/".into(),
            "notes".into(),
            "Cafe\u{301}".into(),
        ]))
        .unwrap();
        assert_eq!(db.folder_picks().unwrap().unwrap().len(), 2);
        assert!(db.selected("NOTES/N.md").unwrap());
        assert!(db.selected("Café/N.md").unwrap());
        assert!(!db.selected("Notes-other/N.md").unwrap());
        db.set_folder_picks(Some(vec![])).unwrap();
        assert!(!db.selected("N.md").unwrap());
        let conflict = "Notes/N (conflict, d, 1-abc).md";
        assert!(!db.selected(conflict).unwrap());
        db.record_conflict(conflict, "id").unwrap();
        assert!(db.selected(conflict).unwrap());
        assert!(db.set_folder_picks(Some(vec!["../unsafe".into()])).is_err());
        db.set_folder_picks(None).unwrap();
        assert!(db.selected("N.md").unwrap());
    }
    #[test]
    fn migration_v1_preserves_bytes_cursor_search_links_and_foreign_keys() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("index.sqlite");
        let f = file("N.md");
        {
            let mut db = Index::open(&path).unwrap();
            db.save(&f).unwrap();
            db.set_cursor(17).unwrap();
            db.record_conflict("Conflicts/N.md", &f.meta.id.to_string())
                .unwrap();
            let sql: String = db
                .conn
                .query_row(
                    "SELECT sql FROM sqlite_master WHERE name='files'",
                    [],
                    |r| r.get(0),
                )
                .unwrap();
            let legacy = sql
                .replace("CREATE TABLE files", "CREATE TABLE legacy_files")
                .replace(",'metadata_only'", "");
            db.conn.execute_batch(&format!("PRAGMA foreign_keys=OFF;{legacy};INSERT INTO legacy_files SELECT * FROM files;DROP TABLE files;ALTER TABLE legacy_files RENAME TO files;PRAGMA user_version=1;")).unwrap();
        }
        let mut db = Index::open(&path).unwrap();
        assert_eq!(db.schema_version().unwrap(), 4);
        assert_eq!(db.cursor().unwrap(), 17);
        assert_eq!(
            db.get(&f.meta.id.to_string())
                .unwrap()
                .unwrap()
                .base_content,
            f.base_content
        );
        assert_eq!(db.search("searchable").unwrap().len(), 1);
        assert_eq!(db.backlinks("World").unwrap().len(), 1);
        assert_eq!(db.conflicts().unwrap().len(), 1);
        let fk_errors: usize = db
            .conn
            .prepare("PRAGMA foreign_key_check")
            .unwrap()
            .query_map([], |_| Ok(()))
            .unwrap()
            .count();
        assert_eq!(fk_errors, 0);
        db.remove(&f.meta.id.to_string()).unwrap();
        assert!(db.backlinks("World").unwrap().is_empty());
    }
    #[test]
    fn attachments_have_stored_tags_and_the_tags_of_notes_linking_them() {
        let dir = tempfile::tempdir().unwrap();
        let mut idx = Index::open(dir.path().join("db")).unwrap();
        let mut pic = file("Photos/beach.jpg");
        pic.meta.kind = Kind::Attachment;
        pic.meta.tags = vec!["Summer".into()];
        idx.save_metadata(&pic.meta).unwrap();
        let mut trip = file("Trip.md");
        trip.base_content = b"# Trip\n#travel\n![[beach.jpg]]\n".to_vec();
        idx.save(&trip).unwrap();
        let mut other = file("Other.md");
        other.base_content = b"#private [[elsewhere.jpg]]".to_vec();
        idx.save(&other).unwrap();
        let id = pic.meta.id.to_string();
        assert_eq!(idx.inherited_tags(&id).unwrap(), vec!["travel".to_string()]);
        let hits = idx.search_hits("", 100).unwrap();
        let hit = hits.iter().find(|h| h.id == id).unwrap();
        assert_eq!(hit.tags, vec!["Summer".to_string(), "travel".to_string()]);
        // Its stored tags are searchable words.
        assert!(idx
            .search_hits("summer", 10)
            .unwrap()
            .iter()
            .any(|h| h.id == id));
        assert!(idx
            .inherited_tags(&trip.meta.id.to_string())
            .unwrap()
            .is_empty());
        // Plain [[links]] to an attachment do not lend tags; only ![[embeds]] do.
        let mut plain = file("Plain.md");
        plain.base_content = b"#ignored [[beach.jpg]]".to_vec();
        idx.save(&plain).unwrap();
        assert_eq!(idx.inherited_tags(&id).unwrap(), vec!["travel".to_string()]);
    }
    #[test]
    fn migration_v4_rebuilds_tags_from_frontmatter_and_drops_numeric_tags() {
        let dir = tempfile::tempdir().unwrap();
        let path = dir.path().join("db");
        let mut n = file("Notes/Ticket.md");
        n.base_content =
            b"---\ntags:\n  - dreams\n  - homelab\n---\nWorking on #1 and (#280) and #real\n"
                .to_vec();
        let id = n.meta.id.to_string();
        {
            let mut db = Index::open(&path).unwrap();
            db.set_cursor(12).unwrap();
            db.save(&n).unwrap();
            // Simulate a v3 database (no embed column, stale numeric tags, missing frontmatter tags).
            db.conn
                .execute_batch(
                    "DROP TABLE links;
                     CREATE TABLE links (source TEXT NOT NULL REFERENCES files(id) ON DELETE CASCADE,target TEXT NOT NULL,PRIMARY KEY(source,target));
                     DELETE FROM tags;",
                )
                .unwrap();
            db.conn
                .execute("INSERT INTO tags VALUES (?1,'1')", [&id])
                .unwrap();
            db.conn
                .execute("INSERT INTO tags VALUES (?1,'280')", [&id])
                .unwrap();
            db.conn.execute_batch("PRAGMA user_version=3;").unwrap();
        }
        let db = Index::open(&path).unwrap();
        assert_eq!(db.schema_version().unwrap(), 4);
        assert_eq!(db.setting("need_resnapshot").unwrap().as_deref(), Some("1"));
        let hits = db.search_hits("", 10).unwrap();
        let hit = hits.iter().find(|h| h.id == id).unwrap();
        assert_eq!(
            hit.tags,
            vec![
                "dreams".to_string(),
                "homelab".to_string(),
                "real".to_string()
            ]
        );
    }
}
