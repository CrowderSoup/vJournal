use regex::Regex;
use serde_yaml::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::LazyLock,
};
use thiserror::Error;
pub type Frontmatter = BTreeMap<String, Value>;
#[derive(Debug, Error)]
pub enum NoteError {
    #[error("unterminated frontmatter")]
    Unterminated,
    #[error("invalid YAML frontmatter: {0}")]
    Yaml(#[from] serde_yaml::Error),
}
#[derive(Debug, Clone)]
pub struct Note<'a> {
    pub frontmatter: Frontmatter,
    pub body: &'a str,
    pub has_frontmatter: bool,
}
pub fn parse(raw: &str) -> Result<Note<'_>, NoteError> {
    let Some(first) = raw.lines().next() else {
        return Ok(Note {
            frontmatter: BTreeMap::new(),
            body: raw,
            has_frontmatter: false,
        });
    };
    if first != "---" {
        return Ok(Note {
            frontmatter: BTreeMap::new(),
            body: raw,
            has_frontmatter: false,
        });
    }
    let start = raw.find('\n').ok_or(NoteError::Unterminated)? + 1;
    let mut offset = start;
    for line in raw[start..].split_inclusive('\n') {
        if line.trim_end_matches(['\r', '\n']) == "---" {
            let yaml = &raw[start..offset];
            let frontmatter = if yaml.trim().is_empty() {
                BTreeMap::new()
            } else {
                serde_yaml::from_str(yaml)?
            };
            return Ok(Note {
                frontmatter,
                body: &raw[offset + line.len()..],
                has_frontmatter: true,
            });
        }
        offset += line.len();
    }
    Err(NoteError::Unterminated)
}
pub fn render(frontmatter: &Frontmatter, body: &str) -> Result<String, NoteError> {
    Ok(format!(
        "---\n{}---\n{}",
        serde_yaml::to_string(frontmatter)?,
        body
    ))
}
/// Per-key three-way merge. Remote wins only if both changed the same key.
pub fn merge_frontmatter(
    base: &Frontmatter,
    local: &Frontmatter,
    remote: &Frontmatter,
) -> Frontmatter {
    let keys: BTreeSet<_> = base
        .keys()
        .chain(local.keys())
        .chain(remote.keys())
        .cloned()
        .collect();
    keys.into_iter()
        .filter_map(|k| {
            let b = base.get(&k);
            let l = local.get(&k);
            let r = remote.get(&k);
            let chosen = if l == b || l == r {
                r
            } else if r == b {
                l
            } else {
                r
            };
            chosen.map(|v| (k, v.clone()))
        })
        .collect()
}
pub fn conflict_copy(raw: &str, original: &str) -> Result<String, NoteError> {
    let mut n = parse(raw)?;
    n.frontmatter
        .insert("conflict_of".into(), Value::String(original.into()));
    render(&n.frontmatter, n.body)
}
#[derive(Debug, Default, PartialEq, Eq)]
pub struct References {
    pub links: BTreeSet<String>,
    pub tags: BTreeSet<String>,
}
pub fn references(raw: &str) -> References {
    static LINKS: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"\[\[([^\]\n]+)\]\]").unwrap());
    static TAGS: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(?:^|[\s(])#([\p{L}\p{N}_][\p{L}\p{N}_/-]*)").unwrap());
    let mut refs = References::default();
    // Ignore fenced code and inline code; this is not a full CommonMark renderer.
    let mut fenced = false;
    for line in raw.lines() {
        if line.trim_start().starts_with("```") || line.trim_start().starts_with("~~~") {
            fenced = !fenced;
            continue;
        }
        if fenced {
            continue;
        }
        for segment in line.split('`').step_by(2) {
            for c in LINKS.captures_iter(segment) {
                let target = c[1]
                    .split('|')
                    .next()
                    .unwrap_or("")
                    .split('#')
                    .next()
                    .unwrap_or("")
                    .trim();
                if !target.is_empty() {
                    refs.links.insert(target.into());
                }
            }
            for c in TAGS.captures_iter(segment) {
                refs.tags.insert(c[1].into());
            }
        }
    }
    refs
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn yaml_and_crlf() {
        let n = parse("---\r\ntitle: Hello\r\n---\r\nBody\r\n").unwrap();
        assert_eq!(n.body, "Body\r\n");
        assert_eq!(n.frontmatter["title"], Value::String("Hello".into()));
    }
    #[test]
    fn plain() {
        assert_eq!(parse("hello\n").unwrap().body, "hello\n");
    }
    #[test]
    fn invalid() {
        assert!(parse("---\nx: [\n---\n").is_err());
        assert!(parse("---\nx: a").is_err());
    }
    #[test]
    fn per_key_and_delete() {
        let b = parse("---\na: 1\nb: 2\n---\n").unwrap();
        let l = parse("---\na: 3\nb: 2\nc: yes\n---\n").unwrap();
        let r = parse("---\na: 4\n---\n").unwrap();
        let m = merge_frontmatter(&b.frontmatter, &l.frontmatter, &r.frontmatter);
        assert_eq!(m["a"], Value::Number(4.into()));
        assert!(!m.contains_key("b"));
        assert!(m.contains_key("c"));
    }
    #[test]
    fn links_tags() {
        let r =
            references("[[Note#head|alias]] #tag/sub `#no [[bad]]`\n```\n[[skip]]\n```\n#héllo");
        assert_eq!(r.links, BTreeSet::from(["Note".into()]));
        assert_eq!(r.tags, BTreeSet::from(["tag/sub".into(), "héllo".into()]));
    }
    #[test]
    fn conflict_metadata() {
        assert!(conflict_copy("body", "uuid")
            .unwrap()
            .contains("conflict_of: uuid"));
    }
    proptest::proptest! { #[test] fn unchanged_keys(s in "[a-z]{0,30}") { let f=BTreeMap::from([("title".into(),Value::String(s))]); proptest::prop_assert_eq!(merge_frontmatter(&f,&f,&f),f); } }
}
