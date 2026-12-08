//! Adding and removing tags in a note's own text, for filing a note into a
//! collection or taking it out (vTodo #609) without a server: a port of the
//! server's `apps.files.tags.retag`, held to it by
//! `tests/server-retag-fixtures.json` (`server/scripts/collection_fixtures.py`).
//!
//! Added tags go in the frontmatter's `tags:`, rewritten as a block list;
//! the rest of the text is untouched. A removed tag also comes out of the
//! body where it's written as a `#tag`. Frontmatter that isn't a readable
//! YAML mapping gets added tags at the end of the body instead.
use crate::note::{body_tag_spans, frontmatter_tags, references, split_frontmatter_loose};
use serde_yaml::Value;
use std::collections::HashSet;
use thiserror::Error;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum RetagError {
    #[error("{0:?} isn't a tag")]
    NotATag(String),
}

fn key(name: &str) -> String {
    name.to_lowercase()
}

fn is_tag_char(c: char) -> bool {
    !c.is_whitespace() && !"!\"#$%&'()*+,.:;<=>?@[\\]^`{|}~".contains(c)
}

/// A tag name as a `#tag` in a note's body would be read, without the `#`,
/// or None if it isn't one (`notefmt.clean_tag`).
pub fn clean_tag(raw: &str) -> Option<String> {
    let name = raw.trim();
    let name = name.strip_prefix('#').unwrap_or(name).trim_end_matches('/');
    if name.is_empty() || !name.chars().all(is_tag_char) || name.chars().all(|c| c.is_ascii_digit())
    {
        return None;
    }
    Some(name.to_string())
}

/// `{key: name}` in order, first spelling wins.
fn names(raw: &[&str]) -> Result<Vec<(String, String)>, RetagError> {
    let mut out: Vec<(String, String)> = Vec::new();
    for r in raw {
        let name = clean_tag(r).ok_or_else(|| RetagError::NotATag((*r).to_string()))?;
        let k = key(&name);
        if !out.iter().any(|(have, _)| *have == k) {
            out.push((k, name));
        }
    }
    Ok(out)
}

fn frontmatter_valid(block: &str) -> bool {
    if block.trim().is_empty() {
        return true;
    }
    matches!(serde_yaml::from_str::<Value>(block), Ok(Value::Mapping(_)))
}

fn is_tags_key(line: &str) -> bool {
    // `(?i)(tags|tag)\s*:` at the start of the line.
    let lower = line.to_lowercase();
    for k in ["tags", "tag"] {
        if let Some(rest) = lower.strip_prefix(k) {
            if rest.trim_start().starts_with(':') {
                return true;
            }
        }
    }
    false
}

/// Split keeping each line's `\n`.
fn lines_keepends(text: &str) -> Vec<String> {
    text.split_inclusive('\n').map(str::to_string).collect()
}

/// The note's text with `add` added to, and `remove` taken out of, its tags.
pub fn retag(text: &str, add: &[&str], remove: &[&str]) -> Result<String, RetagError> {
    let gone: HashSet<String> = names(remove)?.into_iter().map(|(k, _)| k).collect();
    let have: HashSet<String> = references(text).tags.iter().map(|t| key(t)).collect();
    let added: Vec<String> = names(add)?
        .into_iter()
        .filter(|(k, _)| !have.contains(k) && !gone.contains(k))
        .map(|(_, n)| n)
        .collect();
    let mut text = text.to_string();
    if !gone.is_empty() {
        text = remove_body_tags(&text, &gone);
    }
    let (block, _) = split_frontmatter_loose(&text);
    let Some(block) = block.map(str::to_string) else {
        if added.is_empty() {
            return Ok(text);
        }
        let mut out = String::from("---\ntags:\n");
        for n in &added {
            out.push_str("  - ");
            out.push_str(n);
            out.push('\n');
        }
        out.push_str("---\n");
        out.push_str(&text);
        return Ok(out);
    };
    if !frontmatter_valid(&block) {
        if added.is_empty() {
            return Ok(text);
        }
        let hashes: Vec<String> = added.iter().map(|n| format!("#{n}")).collect();
        return Ok(format!(
            "{}\n\n{}\n",
            text.trim_end_matches('\n'),
            hashes.join(" ")
        ));
    }
    let listed = frontmatter_tags(&block);
    let current: Vec<String> = listed
        .iter()
        .filter(|n| !gone.contains(&key(n)))
        .cloned()
        .collect();
    if added.is_empty() && current.len() == listed.len() {
        return Ok(text);
    }
    let wanted: Vec<String> = current.into_iter().chain(added.iter().cloned()).collect();
    let mut lines = lines_keepends(&block);
    let (at, end) = match lines.iter().position(|l| is_tags_key(l)) {
        None => {
            if added.is_empty() {
                return Ok(text);
            }
            (lines.len(), lines.len())
        }
        Some(at) => {
            let mut end = at + 1;
            while end < lines.len()
                && !lines[end].trim().is_empty()
                && lines[end].starts_with([' ', '\t', '-'])
            {
                end += 1;
            }
            (at, end)
        }
    };
    if let Some(last) = lines.last_mut() {
        if !last.ends_with('\n') {
            last.push('\n');
        }
    }
    let mut kept = String::new();
    for l in &lines[..at] {
        kept.push_str(l);
    }
    if !wanted.is_empty() {
        kept.push_str("tags:\n");
        for n in &wanted {
            kept.push_str(&format!("  - {n}\n"));
        }
    }
    for l in &lines[end..] {
        kept.push_str(l);
    }
    let start = text.find('\n').map_or(text.len(), |i| i + 1);
    if kept.trim().is_empty() {
        let (_, body_start) = split_frontmatter_loose(&text);
        return Ok(text[body_start..].to_string());
    }
    Ok(format!(
        "{}{}{}",
        &text[..start],
        kept,
        &text[start + block.len()..]
    ))
}

fn remove_body_tags(text: &str, keys: &HashSet<String>) -> String {
    let mut text = text.to_string();
    for (name, start, end) in body_tag_spans(&text.clone()).into_iter().rev() {
        if !keys.contains(&key(&name)) {
            continue;
        }
        let (mut start, mut end) = (start, end);
        let line_start = text[..start].rfind('\n').map_or(0, |i| i + 1);
        let line_end = text[end..].find('\n').map_or(text.len(), |i| end + i + 1);
        let around = format!("{}{}", &text[line_start..start], &text[end..line_end]);
        if around.trim().is_empty() {
            (start, end) = (line_start, line_end); // the tag was the whole line
        } else if text[end..].starts_with(' ') {
            end += 1; // so "a #tag b" doesn't leave two spaces
        }
        text.replace_range(start..end, "");
    }
    text
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde::Deserialize;

    #[derive(Deserialize)]
    struct Case {
        name: String,
        text: String,
        add: Vec<String>,
        remove: Vec<String>,
        result: String,
        item_note: bool,
    }

    #[test]
    fn matches_server_retag_fixtures() {
        let cases: Vec<Case> =
            serde_json::from_str(include_str!("../tests/server-retag-fixtures.json")).unwrap();
        assert!(!cases.is_empty());
        for case in cases {
            let add: Vec<&str> = case.add.iter().map(String::as_str).collect();
            let remove: Vec<&str> = case.remove.iter().map(String::as_str).collect();
            assert_eq!(
                retag(&case.text, &add, &remove).unwrap(),
                case.result,
                "retag mismatch in fixture {}",
                case.name
            );
            assert_eq!(
                crate::note::is_item_note(&case.text),
                case.item_note,
                "item note mismatch in fixture {}",
                case.name
            );
        }
    }

    #[test]
    fn refuses_what_isnt_a_tag() {
        assert_eq!(
            retag("Body\n", &["two words"], &[]),
            Err(RetagError::NotATag("two words".into()))
        );
        assert_eq!(clean_tag("#Health/Cardio/"), Some("Health/Cardio".into()));
        assert_eq!(clean_tag("123"), None);
    }
}
