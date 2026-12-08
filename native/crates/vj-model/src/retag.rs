//! Adding and removing tags in a note's own text, for filing a note into a
//! collection or taking it out (vTodo #609) without a server: a port of the
//! server's `apps.files.tags.retag`, held to it by
//! `tests/server-retag-fixtures.json` (`server/scripts/collection_fixtures.py`).
//!
//! Added tags go in the frontmatter's `tags:`, rewritten as a block list;
//! the rest of the text is untouched. A removed tag also comes out of the
//! body where it's written as a `#tag`. Frontmatter that isn't a readable
//! YAML mapping gets added tags at the end of the body instead.
use crate::frontmatter;
use crate::note::{body_tag_spans, references, split_frontmatter_loose};
use crate::pyunicode::{casefold, py_all_digits, py_isspace, py_strip};
use std::collections::HashSet;
use thiserror::Error;

#[derive(Debug, Error, PartialEq, Eq)]
pub enum RetagError {
    #[error("{0:?} isn't a tag")]
    NotATag(String),
}

/// A tag's key (`notefmt.tag_key`).
pub fn key(name: &str) -> String {
    casefold(name)
}

fn is_tag_char(c: char) -> bool {
    !py_isspace(c) && !"!\"#$%&'()*+,.:;<=>?@[\\]^`{|}~".contains(c)
}

/// A tag name as a `#tag` in a note's body would be read, without the `#`,
/// or None if it isn't one (`notefmt.clean_tag`).
pub fn clean_tag(raw: &str) -> Option<String> {
    let name = py_strip(raw);
    let name = name.strip_prefix('#').unwrap_or(name).trim_end_matches('/');
    if name.is_empty() || !name.chars().all(is_tag_char) || py_all_digits(name) {
        return None;
    }
    Some(name.to_string())
}

/// The key of a tag being removed (`tags._remove_key`). Not clean_tag: a
/// frontmatter tag can hold what a `#tag` can't (`v1.0`), and it must
/// still come out.
pub fn remove_key(raw: &str) -> String {
    let name = py_strip(raw);
    key(name.strip_prefix('#').unwrap_or(name).trim_end_matches('/'))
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

fn is_tags_key(k: &str) -> bool {
    let k = casefold(k);
    k == "tags" || k == "tag"
}

/// `name` as a block-list item that reads back as that string (`tags._yaml_item`).
fn yaml_item(name: &str) -> String {
    if frontmatter::plain_item(name) {
        name.to_string()
    } else {
        frontmatter::json_quote(name)
    }
}

/// The note's text with `add` added to, and `remove` taken out of, its tags.
pub fn retag(text: &str, add: &[&str], remove: &[&str]) -> Result<String, RetagError> {
    let gone: HashSet<String> = remove.iter().map(|r| remove_key(r)).collect();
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
    // New lines end the way the note's first line does; a BOM stays first.
    let eol = match text.split_once('\n') {
        Some((first, _)) if first.ends_with('\r') => "\r\n",
        _ => "\n",
    };
    let cr = &eol[..eol.len() - 1]; // rows split on \n keep their \r
    let bom = if text.starts_with('\u{feff}') {
        "\u{feff}"
    } else {
        ""
    };
    let (block, _) = split_frontmatter_loose(&text);
    let Some(block) = block.map(str::to_string) else {
        if added.is_empty() {
            return Ok(text);
        }
        let mut out = format!("{bom}---{eol}tags:{eol}");
        for n in &added {
            out.push_str(&format!("  - {}{eol}", yaml_item(n)));
        }
        out.push_str(&format!("---{eol}"));
        out.push_str(&text[bom.len()..]);
        return Ok(out);
    };
    let (data, valid) = frontmatter::parse(&block);
    if !valid {
        if added.is_empty() {
            return Ok(text);
        }
        let hashes: Vec<String> = added.iter().map(|n| format!("#{n}")).collect();
        return Ok(format!(
            "{}{eol}{eol}{}{eol}",
            text.trim_end_matches(['\r', '\n']),
            hashes.join(" ")
        ));
    }
    let listed = frontmatter::tags(&data);
    let current: Vec<String> = listed
        .iter()
        .filter(|n| !gone.contains(&key(n)))
        .cloned()
        .collect();
    if added.is_empty() && current.len() == listed.len() {
        return Ok(text);
    }
    let wanted: Vec<String> = current.into_iter().chain(added.iter().cloned()).collect();
    // Lines split on \n only; the block ends with one, so the last piece is empty.
    let mut rows: Vec<&str> = block.split('\n').collect();
    if rows.last() == Some(&"") {
        rows.pop();
    }
    let spans: Vec<(usize, usize)> = frontmatter::keys(&block)
        .into_iter()
        .filter(|(k, _, _)| is_tags_key(k))
        .map(|(_, s, e)| (s, e))
        .collect();
    let at = match spans.first() {
        None if added.is_empty() => return Ok(text),
        None => rows.len(),
        Some(&(s, _)) => s,
    };
    let dropped = |i: usize| spans.iter().any(|&(s, e)| (s..e).contains(&i));
    let mut kept = String::new();
    for row in &rows[..at] {
        kept.push_str(row);
        kept.push('\n');
    }
    if !wanted.is_empty() {
        kept.push_str(&format!("tags:{cr}\n"));
        for n in &wanted {
            kept.push_str(&format!("  - {}{cr}\n", yaml_item(n)));
        }
    }
    for (i, row) in rows.iter().enumerate().skip(at) {
        if !dropped(i) {
            kept.push_str(row);
            kept.push('\n');
        }
    }
    let start = text.find('\n').map_or(text.len(), |i| i + 1);
    if py_strip(&kept).is_empty() {
        let (_, body_start) = split_frontmatter_loose(&text);
        return Ok(format!("{bom}{}", &text[body_start..]));
    }
    Ok(format!(
        "{}{}{}",
        &text[..start],
        kept,
        &text[start + block.len()..]
    ))
}

/// Whether the note's frontmatter reads as the server reads it
/// (`notefmt.parse_frontmatter`); a note without any reads fine.
pub fn frontmatter_valid(text: &str) -> bool {
    split_frontmatter_loose(text)
        .0
        .is_none_or(|block| frontmatter::parse(block).1)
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
        frontmatter_valid: bool,
        frontmatter_tags: Vec<String>,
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
            let block = split_frontmatter_loose(&case.text).0.unwrap_or("");
            let (data, valid) = frontmatter::parse(block);
            assert_eq!(
                (valid, frontmatter::tags(&data)),
                (case.frontmatter_valid, case.frontmatter_tags),
                "frontmatter mismatch in fixture {}",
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
