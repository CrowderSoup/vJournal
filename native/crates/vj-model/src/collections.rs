//! Collections (`GET`/`POST api/collections`, server `apps/files/collections.py`):
//! tags promoted into named home pages that can be shared with other people.

use serde::{Deserialize, Serialize};
use uuid::Uuid;

use crate::Role;

pub const VALID_COLOURS: [&str; 5] = ["teal", "copper", "plum", "moss", "slate"];

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CollectionShare {
    pub username: String,
    #[serde(default)]
    pub display_name: String,
    pub role: Role,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Collection {
    pub id: Uuid,
    pub tag: String,
    pub tag_key: String,
    pub name: String,
    pub colour: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub overview_note_id: Option<Uuid>,
    #[serde(default)]
    pub hide_prefix: String,
    #[serde(default)]
    pub is_archived: bool,
    pub owner: String,
    pub role: Role,
    #[serde(default)]
    pub shares: Vec<CollectionShare>,
    #[serde(default)]
    pub updated_at: i64,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct CollectionList {
    pub collections: Vec<Collection>,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct CreateCollection {
    pub tag: String,
    #[serde(default)]
    pub name: String,
    #[serde(default = "default_colour")]
    pub colour: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub overview_note_id: Option<Uuid>,
    #[serde(default)]
    pub hide_prefix: String,
}

#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct UpdateCollection {
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub colour: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub description: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub overview_note_id: Option<Option<Uuid>>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub hide_prefix: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub is_archived: Option<bool>,
}

fn default_colour() -> String {
    "teal".into()
}

pub fn valid_colour(colour: &str) -> bool {
    VALID_COLOURS.contains(&colour)
}
