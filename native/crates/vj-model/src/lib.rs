//! Shared wire models and lossless text parsing. No I/O lives here.
pub mod collections;
pub mod exif;
pub mod frontmatter;
pub mod list;
pub mod note;
pub mod path;
pub mod pins;
pub mod pyunicode;
#[rustfmt::skip]
mod pyunicode_tables;
pub mod retag;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use uuid::Uuid;

pub const MAX_ATTACHMENT_BYTES: usize = 25 * 1024 * 1024;
pub fn hash(bytes: &[u8]) -> String {
    format!("{:x}", Sha256::digest(bytes))
}
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Kind {
    Note,
    List,
    Attachment,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Role {
    Read,
    #[serde(rename = "edit", alias = "write")]
    Write,
    Owner,
    Revoked,
}
impl Role {
    pub fn can_write(self) -> bool {
        matches!(self, Self::Owner | Self::Write)
    }
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct FileMeta {
    /// Recipient-specific metadata CAS version; independent of immutable content revisions.
    #[serde(default)]
    pub version: u64,
    pub id: Uuid,
    pub path: String,
    /// Optional display title for metadata-only search (not the source of truth).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
    pub kind: Kind,
    pub revision: u64,
    pub content_hash: String,
    pub modified_at: i64,
    pub role: Role,
    pub deleted: bool,
    /// An attachment's stored tags (a note's are in its text). Absent when
    /// it has none; `PATCH api/files/{id}/tags` changes them.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub tags: Vec<String>,
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Document {
    pub meta: FileMeta,
    #[serde(with = "base64_bytes")]
    pub content: Vec<u8>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct WriteRequest {
    pub path: String,
    pub kind: Kind,
    #[serde(with = "base64_bytes")]
    pub content: Vec<u8>,
    #[serde(default)]
    pub restore: bool,
}
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Operation {
    Create,
    Update,
    Move,
    Delete,
    ShareChange,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Change {
    pub seq: u64,
    pub op: Operation,
    pub file: FileMeta,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ChangeBatch {
    pub changes: Vec<Change>,
    pub cursor: u64,
    pub has_more: bool,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Snapshot {
    pub files: Vec<FileMeta>,
    pub cursor: u64,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct Device {
    pub id: Uuid,
    pub name: String,
}
#[derive(Debug, Clone, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
pub struct RevisionPin {
    pub id: Uuid,
    pub revision: u64,
}
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct DeviceAck {
    pub cursor: u64,
    pub bases: Vec<RevisionPin>,
    pub folders: Option<Vec<String>>,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeviceState {
    pub id: Uuid,
    pub name: String,
    pub ack_seq: u64,
    pub bases: Vec<RevisionPin>,
    pub folders: Option<Vec<String>>,
    pub revoked: bool,
}
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct DeviceCode {
    pub device_code: String,
    pub user_code: String,
    pub verification_uri: String,
    pub interval: u64,
    pub expires_in: u64,
}
#[derive(Clone, Serialize, Deserialize)]
pub struct Token {
    pub access_token: String,
    #[serde(default)]
    pub refresh_token: Option<String>,
    pub expires_in: u64,
    /// Unix seconds at which the access token expires, when known. Persisted
    /// with the token so a restart can refresh before its first request.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub expires_at: Option<u64>,
}
mod base64_bytes {
    use base64::{engine::general_purpose::STANDARD, Engine};
    use serde::{Deserialize, Deserializer, Serializer};
    pub fn serialize<S: Serializer>(v: &[u8], s: S) -> Result<S::Ok, S::Error> {
        s.serialize_str(&STANDARD.encode(v))
    }
    pub fn deserialize<'de, D: Deserializer<'de>>(d: D) -> Result<Vec<u8>, D::Error> {
        STANDARD
            .decode(String::deserialize(d)?)
            .map_err(serde::de::Error::custom)
    }
}

/// Display-only hint, bounded to 200 Unicode characters; never rewrites source bytes.
pub fn content_title(path: &str, kind: Kind, bytes: &[u8]) -> String {
    let title = std::str::from_utf8(bytes)
        .ok()
        .and_then(|raw| match kind {
            Kind::List => list::List::parse_with_missing_ids(raw, true)
                .ok()
                .map(|list| list.title),
            Kind::Note => note::parse(raw).ok().and_then(|note| {
                note.frontmatter
                    .get("title")
                    .and_then(|v| v.as_str())
                    .map(str::to_owned)
            }),
            Kind::Attachment => None,
        })
        .filter(|title| !title.trim().is_empty())
        .unwrap_or_else(|| {
            let name = path.rsplit('/').next().unwrap_or(path);
            if kind != Kind::Attachment {
                std::path::Path::new(name)
                    .file_stem()
                    .and_then(|p| p.to_str())
                    .unwrap_or(name)
                    .to_owned()
            } else {
                name.to_owned()
            }
        });
    title.trim().chars().take(200).collect()
}
#[cfg(test)]
mod title_tests {
    use super::*;
    #[test]
    fn display_titles_do_not_require_content_download_on_the_client() {
        assert_eq!(
            content_title("N.md", Kind::Note, b"---\ntitle: Actual title\n---\nbody"),
            "Actual title"
        );
        assert_eq!(content_title("Folder/N.md", Kind::Note, b"no title"), "N");
        assert_eq!(
            content_title("photo.png", Kind::Attachment, b"\xff"),
            "photo.png"
        );
        assert_eq!(
            content_title(
                "L.list",
                Kind::List,
                b"---\ntype: list\ntitle: Groceries\n---\n"
            ),
            "Groceries"
        );
    }
    #[test]
    fn display_title_boundaries_are_unicode_characters() {
        let raw = format!("---\ntitle: {}\n---\n", "日".repeat(250));
        assert_eq!(
            content_title("N.md", Kind::Note, raw.as_bytes())
                .chars()
                .count(),
            200
        );
    }
}
#[cfg(test)]
mod token_tests {
    use super::Token;
    #[test]
    fn token_expiry_survives_credential_storage() {
        let token = Token {
            access_token: "access".into(),
            refresh_token: Some("refresh".into()),
            expires_in: 3600,
            expires_at: Some(1_800_000_000),
        };
        let stored = serde_json::to_string(&token).unwrap();
        let restored: Token = serde_json::from_str(&stored).unwrap();
        assert_eq!(restored.expires_at, Some(1_800_000_000));
        assert_eq!(restored.expires_in, 3600);
    }
    #[test]
    fn an_older_token_without_expiry_still_loads() {
        let token: Token =
            serde_json::from_str(r#"{"access_token":"a","refresh_token":"r","expires_in":3600}"#)
                .unwrap();
        assert_eq!(token.expires_at, None);
    }
}
