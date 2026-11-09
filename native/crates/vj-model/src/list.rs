//! ASSUMED grammar; verify against Django apps/files/listfmt.py before production.
//! Unmodified serialization is byte-exact, including CRLF and final newline.
use crate::note::{self, Frontmatter};
use std::collections::BTreeSet;
use thiserror::Error;
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Item {
    pub id: String,
    pub text: String,
    pub checked: bool,
    pub section: String,
    pub order: usize,
}
#[derive(Debug, Clone)]
pub struct List {
    source: String,
    pub frontmatter: Frontmatter,
    pub sections: Vec<String>,
    pub items: Vec<Item>,
}
#[derive(Debug, Error)]
#[error("invalid .list: {0}")]
pub struct ListError(pub String);
impl List {
    pub fn parse(raw: &str) -> Result<Self, ListError> {
        Self::parse_with_missing_ids(raw, false)
    }
    /// Draft mode accepts id-less hand-added lines; only the server assigns permanent IDs.
    pub fn parse_with_missing_ids(raw: &str, allow_missing: bool) -> Result<Self, ListError> {
        let note = note::parse(raw).map_err(|e| ListError(e.to_string()))?;
        if !note.has_frontmatter {
            return Err(ListError("frontmatter required".into()));
        }
        let mut sections = Vec::new();
        let mut items = Vec::new();
        let mut seen = BTreeSet::new();
        let mut current = String::new();
        for (n, line) in note.body.lines().enumerate() {
            if line.is_empty() {
                continue;
            }
            if let Some(name) = line.strip_prefix("## ") {
                if name.trim().is_empty() || sections.contains(&name.to_owned()) {
                    return Err(ListError(format!(
                        "empty/duplicate section on line {}",
                        n + 1
                    )));
                }
                current = name.into();
                sections.push(current.clone());
                continue;
            }
            let (checked, rest) = if let Some(x) = line.strip_prefix("- [ ] ") {
                (false, x)
            } else if let Some(x) = line.strip_prefix("- [x] ") {
                (true, x)
            } else {
                return Err(ListError(format!("checkbox expected on line {}", n + 1)));
            };
            if current.is_empty() {
                return Err(ListError("item before section".into()));
            }
            let (text, id) = match rest.rsplit_once(" ^") {
                Some((text, id))
                    if id.len() == 6
                        && id
                            .bytes()
                            .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit()) =>
                {
                    (text, id)
                }
                _ if allow_missing && !rest.contains(" ^") => (rest, ""),
                _ => {
                    return Err(ListError(format!(
                        "six-character ^id required on line {}",
                        n + 1
                    )))
                }
            };
            if text.trim().is_empty() {
                return Err(ListError("empty item".into()));
            }
            if !id.is_empty() && !seen.insert(id.to_owned()) {
                return Err(ListError(format!("duplicate id {id}")));
            }
            items.push(Item {
                id: id.into(),
                text: text.into(),
                checked,
                section: current.clone(),
                order: items.len(),
            });
        }
        Ok(Self {
            source: raw.into(),
            frontmatter: note.frontmatter,
            sections,
            items,
        })
    }
    pub fn to_source(&self) -> &str {
        &self.source
    }
}
/// Only use when constructing a newly merged revision, never for a clean pull.
pub fn render(
    frontmatter: &Frontmatter,
    sections: &[String],
    items: &[Item],
) -> Result<String, ListError> {
    let mut body = String::new();
    for section in sections {
        body.push_str(&format!("\n## {section}\n"));
        for item in items.iter().filter(|i| &i.section == section) {
            body.push_str(&format!(
                "- [{}] {} ^{}\n",
                if item.checked { "x" } else { " " },
                item.text,
                item.id
            ));
        }
    }
    let raw = note::render(frontmatter, &body).map_err(|e| ListError(e.to_string()))?;
    List::parse(&raw)?;
    Ok(raw)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn byte_exact() {
        for s in [
            "---\ntitle: Shop\n---\n\n## Food\n- [ ] Milk ^abc123\n",
            "---\r\n{}\r\n---\r\n## Food\r\n- [x] Milk ^abc123",
        ] {
            let l = List::parse(s).unwrap();
            assert_eq!(l.to_source().as_bytes(), s.as_bytes());
        }
    }
    #[test]
    fn reject_bad() {
        for s in [
            "## X\n- [ ] Milk ^abc123",
            "---\n---\n## X\nMilk",
            "---\n---\n## X\n- [ ] Milk ^ABCD12",
            "---\n---\n## X\n- [ ] Milk ^abc123\n- [x] Eggs ^abc123",
            "---\n---\n- [ ] Milk ^abc123",
        ] {
            assert!(List::parse(s).is_err(), "{s}");
        }
    }
    #[test]
    fn draft() {
        let s = "---\n---\n## X\n- [ ] Milk\n";
        assert!(List::parse(s).is_err());
        assert_eq!(
            List::parse_with_missing_ids(s, true).unwrap().items[0].id,
            ""
        );
    }
    proptest::proptest! { #[test] fn lossless(text in "[a-zA-Z0-9 ]{1,60}", id in "[a-z0-9]{6}", crlf in proptest::bool::ANY) {
        proptest::prop_assume!(!text.trim().is_empty());
        let raw=format!("---\ntitle: Test\n---\n\n## Items\n- [ ] {text} ^{id}\n"); let raw=if crlf { raw.replace('\n',"\r\n") } else {raw};
        let parsed=List::parse(&raw).unwrap(); proptest::prop_assert_eq!(parsed.to_source(),raw.as_str());
    } }
}

#[cfg(test)]
mod grammar_tests {
    use super::*;
    #[test]
    fn malformed_lines_cannot_hide_in_valid_list() {
        for bad in [
            "prose",
            "# heading",
            "### nested",
            "- item",
            "- [X] Upper ^abc123",
            "- [ ] Missing",
            "- [ ] Wrong ^abc12",
            "- [ ] Long ^abc1234",
            "- [ ] Upper ^Abc123",
            "- [ ] Punctuation ^ab-c12",
            "- [ ]  ^abc123",
        ] {
            assert!(
                List::parse(&format!("---\n---\n## Items\n{bad}\n")).is_err(),
                "{bad}"
            );
        }
    }
    #[test]
    fn duplicate_sections_rejected() {
        assert!(List::parse("---\n---\n## A\n## A\n").is_err());
    }
    #[test]
    fn edited_renderer_validates_injection() {
        let items = [Item {
            id: "abc123".into(),
            text: "Milk\ninjected prose".into(),
            checked: false,
            section: "A".into(),
            order: 0,
        }];
        assert!(render(&Frontmatter::new(), &["A".into()], &items).is_err());
    }
    proptest::proptest! {
        #[test]fn arbitrary_input_never_panics(raw in ".{0,1500}") {let _=List::parse(&raw);let _=List::parse_with_missing_ids(&raw,true);}
    }
}
