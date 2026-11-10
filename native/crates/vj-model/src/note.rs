use regex::Regex;
use serde_yaml::Value;
use std::{
    collections::{BTreeMap, BTreeSet},
    sync::LazyLock,
};
use thiserror::Error;
pub type Frontmatter = BTreeMap<String, Value>;
struct UniqueFrontmatter(Frontmatter);
impl<'de> serde::Deserialize<'de> for UniqueFrontmatter {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct Strict;
        impl<'de> serde::de::Visitor<'de> for Strict {
            type Value = UniqueFrontmatter;
            fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                f.write_str("frontmatter mapping with unique keys")
            }
            fn visit_map<M: serde::de::MapAccess<'de>>(
                self,
                mut map: M,
            ) -> Result<Self::Value, M::Error> {
                let mut result = Frontmatter::new();
                while let Some((key, value)) = map.next_entry::<String, Value>()? {
                    if result.insert(key, value).is_some() {
                        return Err(serde::de::Error::custom("duplicate frontmatter key"));
                    }
                }
                Ok(UniqueFrontmatter(result))
            }
        }
        deserializer.deserialize_map(Strict)
    }
}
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
                serde_yaml::from_str::<UniqueFrontmatter>(yaml)?.0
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
    let n = parse(raw)?;
    let scalar = serde_yaml::to_string(&Value::String(original.into()))?;
    if !n.has_frontmatter {
        return Ok(format!("---\nconflict_of: {}---\n{}", scalar, raw));
    }
    if let Some(existing) = n.frontmatter.get("conflict_of") {
        if existing.as_str() == Some(original) {
            return Ok(raw.into());
        }
        // Preserve the complete previous conflict rather than rewriting/dropping its metadata.
        return Ok(format!("---\nconflict_of: {}---\n{}", scalar, raw));
    }
    let first = raw.find('\n').ok_or(NoteError::Unterminated)? + 1;
    let key = format!("conflict_of: {}", scalar);
    let key = if raw[..first].ends_with("\r\n") {
        key.replace('\n', "\r\n")
    } else {
        key
    };
    Ok(format!("{}{}{}", &raw[..first], key, &raw[first..]))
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

#[cfg(test)]
mod additional_tests {
    use super::*;
    #[test]
    fn deletion_of_a_frontmatter_key_is_a_real_change() {
        let b = parse("---\na: 1\nb: 2\n---\n").unwrap();
        let l = parse("---\nb: 2\n---\n").unwrap();
        let r = parse("---\na: 1\nb: 3\n---\n").unwrap();
        let m = merge_frontmatter(&b.frontmatter, &l.frontmatter, &r.frontmatter);
        assert!(!m.contains_key("a"));
        assert_eq!(m["b"], Value::Number(3.into()));
    }
    #[test]
    fn duplicate_yaml_keys_rejected() {
        assert!(parse("---\na: 1\na: 2\n---\n").is_err());
    }
    #[test]
    fn scalar_yaml_is_not_frontmatter_mapping() {
        assert!(parse("---\nhello\n---\n").is_err());
        assert!(parse("---\n- a\n---\n").is_err());
    }
    #[test]
    fn references_deduplicate_and_ignore_anchor_only_links() {
        let r = references("[[One|label]] [[One#anchor]] [[#heading]] #tag #tag");
        assert_eq!(r.links, BTreeSet::from(["One".into()]));
        assert_eq!(r.tags, BTreeSet::from(["tag".into()]));
    }
    proptest::proptest! {
        #[test]fn no_panic_on_arbitrary_unicode_text(raw in ".{0,1000}") {let _=parse(&raw);let _=references(&raw);}
        #[test]fn independent_frontmatter_keys_survive(a in "[a-z]{0,60}",b in "[A-Z]{0,60}") {
            let base=Frontmatter::new();let local=Frontmatter::from([("local".into(),Value::String(a.clone()))]);let remote=Frontmatter::from([("remote".into(),Value::String(b.clone()))]);let merged=merge_frontmatter(&base,&local,&remote);
            proptest::prop_assert_eq!(merged.get("local").cloned(),Some(Value::String(a)));proptest::prop_assert_eq!(merged.get("remote").cloned(),Some(Value::String(b)));
        }
    }
}
#[cfg(test)]
mod conflict_lossless_tests {
    use super::*;
    #[test]
    fn conflict_marker_preserves_original_frontmatter_comments_and_crlf() {
        let raw = "---\r\n# Keep this comment\r\ntitle: 'Custom quoting'\r\n---\r\nbody\r\n";
        let copy = conflict_copy(raw, "original").unwrap();
        assert_eq!(copy.replacen("conflict_of: original\r\n", "", 1), raw);
        assert_eq!(
            parse(&copy).unwrap().frontmatter["conflict_of"],
            Value::String("original".into())
        );
    }
    #[test]
    fn copy_of_conflict_retains_every_original_byte() {
        let raw = "---\nconflict_of: previous\ntitle: Test\n---\nbody";
        let copy = conflict_copy(raw, "new-original").unwrap();
        assert!(copy.ends_with(raw));
        assert_eq!(
            parse(&copy).unwrap().frontmatter["conflict_of"],
            Value::String("new-original".into())
        );
    }
}
