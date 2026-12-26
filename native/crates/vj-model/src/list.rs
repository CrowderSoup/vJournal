//! Port of the server's apps/files/listfmt.py. The fixtures in tests/ are computed from
//! it (server/scripts/list_fixtures.py), so the two cannot drift unnoticed.
//! Raw round trips preserve bytes; `serialize` explicitly emits the server's canonical format.
use crate::note::Frontmatter;
use regex::Regex;
use serde_yaml::Value;
use std::{collections::BTreeSet, sync::LazyLock};
use thiserror::Error;
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Item {
    pub id: String,
    pub text: String,
    pub checked: bool,
    pub section: String,
    pub note: Option<String>,
    pub order: usize,
}
#[derive(Debug, Clone)]
pub struct List {
    source: String,
    pub frontmatter: Frontmatter,
    pub title: String,
    pub extra_order: Vec<String>,
    pub sections: Vec<String>,
    pub items: Vec<Item>,
}
#[derive(Debug, Error)]
#[error("invalid .list: {0}")]
pub struct ListError(pub String);
fn fail(s: &str) -> ListError {
    ListError(s.into())
}
impl List {
    /// Matches Python parse: accepts hand-written missing IDs, assigning fresh six-character IDs.
    pub fn parse(raw: &str) -> Result<Self, ListError> {
        Self::parse_with_missing_ids(raw, false)
    }
    /// Draft mode leaves missing IDs empty so the authoritative server can assign them on PUT.
    pub fn parse_with_missing_ids(raw: &str, leave_missing: bool) -> Result<Self, ListError> {
        static META: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"^([A-Za-z_][A-Za-z0-9_-]*):(?: (.*))?$").unwrap());
        static ITEM: LazyLock<Regex> =
            LazyLock::new(|| Regex::new(r"^- \[( |x|X)\] (.*?)(?: \^([a-z0-9]+))?$").unwrap());
        static NOTE: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(r"^(.*?)\s*\[\[([^\[\]|#^\n]+)(?:\|[^\[\]\n]*)?\]\]$").unwrap()
        });
        let normalized = raw.replace("\r\n", "\n");
        let lines: Vec<_> = normalized.split('\n').collect();
        if lines.first().is_none_or(|s| s.trim() != "---") {
            return Err(fail("a list starts with frontmatter (---)"));
        }
        let end = (1..lines.len())
            .find(|i| lines[*i].trim() == "---")
            .ok_or_else(|| fail("frontmatter isn't closed with ---"))?;
        let mut frontmatter = Frontmatter::new();
        let mut extra_order = Vec::new();
        for line in &lines[1..end] {
            if line.trim().is_empty() {
                continue;
            }
            let c = META
                .captures(line)
                .ok_or_else(|| fail("frontmatter must be key: value"))?;
            let key = c[1].to_owned();
            if key != "type" && key != "title" && !extra_order.contains(&key) {
                extra_order.push(key.clone());
            }
            frontmatter.insert(
                key,
                Value::String(c.get(2).map(|m| m.as_str()).unwrap_or("").trim().into()),
            );
        }
        if frontmatter.get("type").and_then(Value::as_str) != Some("list") {
            return Err(fail("frontmatter must say type: list"));
        }
        let title = frontmatter
            .get("title")
            .and_then(Value::as_str)
            .ok_or_else(|| fail("frontmatter must have a title"))?;
        let title = clean_title(&unquote(title))?;
        frontmatter.insert("title".into(), Value::String(title.clone()));
        let mut items = Vec::new();
        let mut sections = Vec::new();
        let mut section = String::new();
        let mut ids = BTreeSet::new();
        for line in &lines[end + 1..] {
            if line.trim().is_empty() {
                continue;
            }
            if let Some(name) = line.strip_prefix("## ").filter(|s| !s.is_empty()) {
                section = clean_section(name)?;
                if !section.is_empty() && !sections.contains(&section) {
                    sections.push(section.clone());
                }
                continue;
            }
            let c = ITEM
                .captures(line)
                .ok_or_else(|| fail("a list can only hold - [ ] items and ## sections"))?;
            let mut text = c[2].trim().to_owned();
            let mut note = None;
            if let Some(linked) = NOTE.captures(&text) {
                if !linked[1].trim().is_empty() {
                    note = (!linked[2].trim().is_empty()).then(|| linked[2].trim().into());
                    text = linked[1].trim().into();
                }
            }
            if text.is_empty() {
                return Err(fail("item has no text"));
            }
            let id = c.get(3).map(|m| m.as_str()).unwrap_or("").to_owned();
            if !id.is_empty() && !ids.insert(id.clone()) {
                return Err(fail("item id is used twice"));
            }
            items.push(Item {
                id,
                text,
                note,
                checked: &c[1] != " ",
                section: section.clone(),
                order: items.len(),
            });
        }
        if !leave_missing {
            for item in &mut items {
                if item.id.is_empty() {
                    loop {
                        let mut n = uuid::Uuid::new_v4().as_u128();
                        let id: String = (0..6)
                            .map(|_| {
                                let c = b"abcdefghijklmnopqrstuvwxyz0123456789"[(n % 36) as usize]
                                    as char;
                                n /= 36;
                                c
                            })
                            .collect();
                        if ids.insert(id.clone()) {
                            item.id = id;
                            break;
                        }
                    }
                }
            }
        }
        Ok(Self {
            source: raw.into(),
            frontmatter,
            title,
            extra_order,
            sections,
            items,
        })
    }
    pub fn to_source(&self) -> &str {
        &self.source
    }
    pub fn serialize(&self) -> Result<String, ListError> {
        render_ordered(
            &self.frontmatter,
            &self.extra_order,
            &self.sections,
            &self.items,
        )
    }
}
pub fn clean_title(s: &str) -> Result<String, ListError> {
    let s = s.trim();
    if s.is_empty() || s.contains(['\n', '\r']) || s.chars().count() > 200 {
        return Err(fail(
            "invalid title (empty, multiline or over 200 characters)",
        ));
    }
    Ok(s.into())
}
pub fn clean_section(s: &str) -> Result<String, ListError> {
    let s = s.trim();
    if s.contains(['\n', '\r']) || s.chars().count() > 100 {
        return Err(fail("invalid section"));
    }
    Ok(s.into())
}
pub fn clean_text(s: &str) -> Result<String, ListError> {
    let s = s.trim();
    static ID: LazyLock<Regex> = LazyLock::new(|| Regex::new(r" \^[a-z0-9]+$").unwrap());
    if s.is_empty() || s.contains(['\n', '\r']) || s.chars().count() > 500 || ID.is_match(s) {
        return Err(fail("invalid item text"));
    }
    Ok(s.into())
}
pub fn clean_note(s: Option<&str>) -> Result<Option<String>, ListError> {
    let Some(s) = s else { return Ok(None) };
    let mut s = s.trim().trim_matches('/');
    if s.starts_with("[[") && s.ends_with("]]") {
        s = s[2..s.len() - 2].trim();
    }
    if s.is_empty() {
        return Ok(None);
    }
    if s.contains(['[', ']', '|', '#', '^', '\n', '\r']) || s.chars().count() > 400 {
        return Err(fail("invalid linked note path"));
    }
    Ok(Some(s.into()))
}
fn unquote(s: &str) -> String {
    if s.len() >= 2 && s.starts_with('"') && s.ends_with('"') {
        s[1..s.len() - 1]
            .replace("\\\"", "\"")
            .replace("\\\\", "\\")
    } else if s.len() >= 2 && s.starts_with('\'') && s.ends_with('\'') {
        s[1..s.len() - 1].replace("''", "'")
    } else {
        s.into()
    }
}
fn quote(s: &str) -> String {
    if s.chars().any(|c| ":#[]{}&*!|>'\"%@`".contains(c))
        || s.starts_with(['-', '?'])
        || s.starts_with(char::is_whitespace)
        || s.ends_with(char::is_whitespace)
    {
        format!("\"{}\"", s.replace('\\', "\\\\").replace('"', "\\\""))
    } else {
        s.into()
    }
}
pub fn render(fm: &Frontmatter, sections: &[String], items: &[Item]) -> Result<String, ListError> {
    let keys: Vec<_> = fm.keys().cloned().collect();
    render_ordered(fm, &keys, sections, items)
}
pub fn render_ordered(
    fm: &Frontmatter,
    extras: &[String],
    sections: &[String],
    items: &[Item],
) -> Result<String, ListError> {
    let title = clean_title(
        fm.get("title")
            .and_then(Value::as_str)
            .ok_or_else(|| fail("missing title"))?,
    )?;
    if fm.get("type").and_then(Value::as_str) != Some("list") {
        return Err(fail("frontmatter must say type: list"));
    }
    let mut out = format!("---\ntype: list\ntitle: {}\n", quote(&title));
    let mut seen = BTreeSet::new();
    for key in extras.iter().chain(fm.keys()) {
        if key == "type" || key == "title" || !seen.insert(key.clone()) {
            continue;
        }
        if let Some(v) = fm.get(key) {
            let v = v
                .as_str()
                .map(str::to_owned)
                .unwrap_or_else(|| serde_yaml::to_string(v).unwrap_or_default().trim().into());
            if v.is_empty() {
                out.push_str(&format!("{key}:\n"));
            } else {
                out.push_str(&format!("{key}: {v}\n"));
            }
        }
    }
    out.push_str("---\n");
    let mut groups = vec![String::new()];
    for s in sections.iter().chain(items.iter().map(|i| &i.section)) {
        if !groups.contains(s) {
            groups.push(s.clone());
        }
    }
    for section in groups {
        let peers: Vec<_> = items.iter().filter(|i| i.section == section).collect();
        if !section.is_empty() {
            out.push_str(&format!("## {section}\n"));
        }
        for item in peers {
            out.push_str(&format!(
                "- [{}] {}{}{}\n",
                if item.checked { "x" } else { " " },
                item.text,
                item.note
                    .as_ref()
                    .map(|n| format!(" [[{n}]]"))
                    .unwrap_or_default(),
                if item.id.is_empty() {
                    String::new()
                } else {
                    format!(" ^{}", item.id)
                }
            ));
        }
    }
    List::parse_with_missing_ids(&out, true)?;
    Ok(out)
}
#[cfg(test)]
mod tests {
    use super::*;
    const GROCERIES:&str="---\ntype: list\ntitle: Groceries\n---\n- [ ] Paper towels ^k3m9qa\n## Produce\n- [ ] Bananas ^a1b2c3\n- [x] Spinach ^c3d4e5\n## Dairy\n- [ ] Milk ^e5f6g7\n";
    #[test]
    fn canonical_server_fixture_roundtrip() {
        let l = List::parse(GROCERIES).unwrap();
        assert_eq!(l.to_source(), GROCERIES);
        assert_eq!(l.serialize().unwrap(), GROCERIES);
        assert_eq!(l.items[0].section, "");
    }
    #[test]
    fn server_accepts_variable_existing_ids_and_uppercase_check() {
        let l =
            List::parse("---\ntype: list\ntitle: T\n---\n- [X] A ^a\n- [ ] B ^longexistingid123\n")
                .unwrap();
        assert_eq!(l.items[0].id, "a");
        assert!(l.items[0].checked);
    }
    #[test]
    fn missing_ids_generated_or_left_for_server() {
        let raw = "---\ntype: list\ntitle: T\n---\n- [ ] A\n- [X] B\n";
        let l = List::parse(raw).unwrap();
        assert_eq!(l.items[0].id.len(), 6);
        assert_ne!(l.items[0].id, l.items[1].id);
        assert_eq!(
            List::parse_with_missing_ids(raw, true).unwrap().items[0].id,
            ""
        );
    }
    #[test]
    fn linked_note_is_separate_field_alias_removed() {
        let l=List::parse("---\ntype: list\ntitle: T\n---\n- [ ] Tent [[Trips/Plan|alias]] ^a\n- [ ] [[Plan]] ^b\n").unwrap();
        assert_eq!(l.items[0].text, "Tent");
        assert_eq!(l.items[0].note.as_deref(), Some("Trips/Plan"));
        assert_eq!(l.items[1].text, "[[Plan]]");
        assert_eq!(l.items[1].note, None);
    }
    #[test]
    fn flat_frontmatter_not_general_yaml_and_last_duplicate_wins() {
        assert!(List::parse("---\ntype: list\ntitle: T\n# comment\n---\n").is_err());
        let l = List::parse("---\ntype: list\ntitle: Old\ntitle: New\n---\n").unwrap();
        assert_eq!(l.title, "New");
    }
    #[test]
    fn repeated_sections_allowed_and_empty_sections_kept() {
        let l = List::parse(
            "---\ntype: list\ntitle: T\n---\n## Empty\n## A\n- [ ] One ^a\n## A\n- [ ] Two ^b\n",
        )
        .unwrap();
        assert_eq!(l.sections, ["Empty", "A"]);
        assert!(l.serialize().unwrap().contains("## Empty\n## A\n"));
    }
    #[test]
    fn edit_limits_differ_from_parser_limits_like_python() {
        let text = "x".repeat(501);
        let raw = format!("---\ntype: list\ntitle: T\n---\n- [ ] {text} ^a\n");
        assert!(List::parse(&raw).is_ok());
        assert!(clean_text(&text).is_err());
        assert!(clean_text("trailing ^id").is_err());
        assert!(clean_note(Some("bad#heading")).is_err());
    }
    #[test]
    fn invalid_forms() {
        for s in [
            "- [ ] no frontmatter",
            "---\ntype: note\ntitle: T\n---\n",
            "---\ntype: list\n---\n",
            "---\ntype: list\ntitle: T\n---\nprose\n",
            "---\ntype: list\ntitle: T\n---\n  - [ ] Nested\n",
            "---\ntype: list\ntitle: T\n---\n- [ ] A ^a\n- [ ] B ^a\n",
        ] {
            assert!(List::parse(s).is_err(), "{s}");
        }
    }
    #[test]
    fn supplied_python_differential_fixtures() {
        let fixtures: serde_json::Value =
            serde_json::from_str(include_str!("../tests/server-list-fixtures.json")).unwrap();
        for f in fixtures.as_array().unwrap() {
            let raw = f["source"].as_str().unwrap();
            let got = List::parse(raw);
            if f["valid"] == false {
                assert!(got.is_err(), "{raw}");
                continue;
            }
            let l = got.unwrap();
            assert_eq!(l.to_source(), raw);
            assert_eq!(l.title, f["title"].as_str().unwrap());
            assert_eq!(l.serialize().unwrap(), f["canonical"].as_str().unwrap());
            assert_eq!(serde_json::json!(l.sections), f["sections"]);
            assert_eq!(l.items.len(), f["items"].as_array().unwrap().len());
            for (i, want) in l.items.iter().zip(f["items"].as_array().unwrap()) {
                assert_eq!(i.id, want["id"].as_str().unwrap());
                assert_eq!(i.text, want["text"].as_str().unwrap());
                assert_eq!(i.checked, want["checked"].as_bool().unwrap());
                assert_eq!(i.section, want["section"].as_str().unwrap_or(""));
                assert_eq!(i.note.as_deref(), want["note"].as_str());
            }
        }
    }
    proptest::proptest! {
        #[test]fn raw_crlf_roundtrip(text in "[a-zA-Z0-9 ]{1,60}",id in "[a-z0-9]{1,20}",crlf in proptest::bool::ANY) {proptest::prop_assume!(!text.trim().is_empty());let raw=format!("---\ntype: list\ntitle: Test\n---\n- [ ] {text} ^{id}\n");let raw=if crlf {raw.replace('\n',"\r\n")}else{raw};let parsed=List::parse(&raw).unwrap();proptest::prop_assert_eq!(parsed.to_source(),raw.as_str());}
        #[test]fn arbitrary_input_never_panics(raw in ".{0,1500}") {let _=List::parse(&raw);}
    }
}
