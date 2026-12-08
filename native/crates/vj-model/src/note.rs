use regex::Regex;
use serde_yaml::Value;
use std::{
    collections::{BTreeMap, BTreeSet, HashSet},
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
    pub embeds: BTreeSet<String>,
    pub tags: BTreeSet<String>,
}

/// Extract `[[wikilinks]]`, `![[embeds]]`, frontmatter `tags:`/`tag:`, and
/// body `#tags` following the server's `apps.files.notefmt` rules (verified
/// against `tests/server-note-fixtures.json`).
pub fn references(raw: &str) -> References {
    static WIKILINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(!?)\[\[([^\[\]\n]+?)\]\]").unwrap());

    let mut refs = References::default();
    let mut seen_tag_keys: HashSet<String> = HashSet::new();
    let mut push_tag = |name: String| {
        let key = name.to_lowercase();
        if !key.is_empty() && seen_tag_keys.insert(key) {
            refs.tags.insert(name);
        }
    };

    let (block, body_start) = split_frontmatter_loose(raw);
    if let Some(block) = block {
        for name in frontmatter_tags(block) {
            push_tag(name);
        }
    }

    let masked = mask_code(raw, body_start);

    for cap in WIKILINK.captures_iter(&masked) {
        let inner = cap.get(2).unwrap().as_str();
        let target_part = match inner.find('|') {
            Some(bar) => inner[..bar].strip_suffix('\\').unwrap_or(&inner[..bar]),
            None => inner,
        };
        let (path, subpath) = match target_part.find('#') {
            Some(hash) => (target_part[..hash].trim(), target_part[hash + 1..].trim()),
            None => (target_part.trim(), ""),
        };
        if path.is_empty() && subpath.is_empty() {
            continue;
        }
        if !path.is_empty() {
            refs.links.insert(path.to_string());
            if !cap.get(1).unwrap().as_str().is_empty() {
                refs.embeds.insert(path.to_string());
            }
        }
    }

    for (name, _, _) in body_tags_in(raw, &masked, body_start) {
        push_tag(name);
    }

    refs
}

/// Each `#tag` in the note's body as (name, start, end), byte offsets with
/// the `#` included, the way the server's `notefmt.body_tags` finds them:
/// not in frontmatter, code or `[[links]]`.
pub(crate) fn body_tag_spans(raw: &str) -> Vec<(String, usize, usize)> {
    let (_, body_start) = split_frontmatter_loose(raw);
    body_tags_in(raw, &mask_code(raw, body_start), body_start)
}

fn body_tags_in(raw: &str, masked: &str, body_start: usize) -> Vec<(String, usize, usize)> {
    static WIKILINK: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"(!?)\[\[([^\[\]\n]+?)\]\]").unwrap());
    let mut hidden: Vec<(usize, usize)> = Vec::new();
    let bom_len = if raw.starts_with('\u{feff}') {
        '\u{feff}'.len_utf8()
    } else {
        0
    };
    let hide_front = body_start.max(bom_len);
    if hide_front > 0 {
        hidden.push((0, hide_front));
    }
    for m in WIKILINK.find_iter(masked) {
        hidden.push((m.start(), m.end()));
    }
    body_tags(&blank_spans(masked, &hidden))
}

/// Whether a note is the note on a list item: its frontmatter has `list:`
/// (`apps.files.notes.LIST_KEY`), as the server's Inbox reads it.
pub fn is_item_note(raw: &str) -> bool {
    let (Some(block), _) = split_frontmatter_loose(raw) else {
        return false;
    };
    if !block.contains("list") {
        return false;
    }
    match serde_yaml::from_str::<Value>(block) {
        Ok(Value::Mapping(map)) => map.contains_key(Value::String("list".into())),
        _ => block.split('\n').any(|line| {
            line.strip_prefix("list")
                .is_some_and(|rest| rest.trim_start_matches([' ', '\t']).starts_with(':'))
        }),
    }
}

fn is_fm_delimiter(line: &str) -> bool {
    line.strip_prefix("---")
        .is_some_and(|rest| rest.bytes().all(|b| b == b' ' || b == b'\t'))
}

/// Split lines on `\n` only, returning `(line_without_cr, start, after)`.
fn split_lines(text: &str, mut pos: usize) -> Vec<(&str, usize, usize)> {
    let mut out = Vec::new();
    let len = text.len();
    while pos < len {
        let (end, after) = match text[pos..].find('\n') {
            Some(rel) => (pos + rel, pos + rel + 1),
            None => (len, len),
        };
        let line = text[pos..end].strip_suffix('\r').unwrap_or(&text[pos..end]);
        out.push((line, pos, after));
        pos = after;
    }
    out
}

pub(crate) fn split_frontmatter_loose(text: &str) -> (Option<&str>, usize) {
    let start_pos = if text.starts_with('\u{feff}') {
        '\u{feff}'.len_utf8()
    } else {
        0
    };
    let lines = split_lines(text, start_pos);
    let Some((first, _, block_start)) = lines.first().copied() else {
        return (None, 0);
    };
    if !is_fm_delimiter(first) {
        return (None, 0);
    }
    for (line, start, after) in lines.into_iter().skip(1) {
        if is_fm_delimiter(line) {
            return (Some(&text[block_start..start]), after);
        }
    }
    (None, 0)
}

fn is_yaml_item(line: &str) -> bool {
    line == "-" || line.starts_with("- ")
}

fn is_yaml_comment(line: &str) -> bool {
    line.trim_start().starts_with('#')
}

fn unquote_key(key: &str) -> &str {
    let k = key.trim();
    if k.len() >= 2
        && ((k.starts_with('"') && k.ends_with('"')) || (k.starts_with('\'') && k.ends_with('\'')))
    {
        &k[1..k.len() - 1]
    } else {
        k
    }
}

fn parse_yaml_key_line(line: &str) -> Option<(&str, &str)> {
    static KEY_RE: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"^(?P<key>"[^"]*"|'[^']*'|[^\s#'"][^\n]*?)[ \t]*:(?:[ \t]+(?P<value>.*))?$"#)
            .unwrap()
    });
    let cap = KEY_RE.captures(line)?;
    let key = cap.name("key")?.as_str();
    let val = cap.name("value").map_or("", |m| m.as_str());
    Some((key, val))
}

fn is_block_scalar_header(value: &str) -> Option<(char, bool)> {
    static BLOCK_SCALAR: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^([|>])([-+]?)\d?[-+]?(?:[ \t]+#.*)?$").unwrap());
    let cap = BLOCK_SCALAR.captures(value)?;
    let kind = cap[1].chars().next()?;
    let strip = &cap[2] == "-";
    Some((kind, strip))
}

fn parse_block_scalar(kind: char, strip: bool, lines: &[&str]) -> String {
    let indent = lines
        .iter()
        .filter(|l| !l.trim().is_empty())
        .map(|l| l.len() - l.trim_start_matches([' ', '\t']).len())
        .min()
        .unwrap_or(0);
    let stripped: Vec<&str> = lines
        .iter()
        .map(|l| if l.len() >= indent { &l[indent..] } else { "" })
        .collect();
    let mut text = if kind == '|' {
        stripped.join("\n")
    } else {
        stripped
            .join("\n")
            .split("\n\n")
            .map(|p| p.replace('\n', " "))
            .collect::<Vec<_>>()
            .join("\n")
    };
    while text.ends_with('\n') {
        text.pop();
    }
    if !strip {
        text.push('\n');
    }
    text
}

fn closing_bracket(v: &str) -> Option<usize> {
    let mut depth = 0usize;
    let mut quote: Option<char> = None;
    let mut escaped = false;
    for (i, c) in v.char_indices() {
        if let Some(q) = quote {
            if escaped {
                escaped = false;
            } else if c == '\\' && q == '"' {
                escaped = true;
            } else if c == q {
                quote = None;
            }
        } else if c == '"' || c == '\'' {
            quote = Some(c);
        } else if c == '[' || c == '{' {
            depth += 1;
        } else if c == ']' || c == '}' {
            depth = depth.saturating_sub(1);
            if depth == 0 {
                return Some(i);
            }
        }
    }
    None
}

fn split_flow(inner: &str) -> Vec<&str> {
    let mut parts = Vec::new();
    let mut depth = 0usize;
    let mut quote: Option<char> = None;
    let mut escaped = false;
    let mut start = 0usize;
    for (i, c) in inner.char_indices() {
        if let Some(q) = quote {
            if escaped {
                escaped = false;
            } else if c == '\\' && q == '"' {
                escaped = true;
            } else if c == q {
                quote = None;
            }
        } else if c == '"' || c == '\'' {
            quote = Some(c);
        } else if c == '[' || c == '{' {
            depth += 1;
        } else if c == ']' || c == '}' {
            depth = depth.saturating_sub(1);
        } else if c == ',' && depth == 0 {
            parts.push(&inner[start..i]);
            start = i + 1;
        }
    }
    parts.push(&inner[start..]);
    parts
}

fn unescape_double_quoted(inner: &str) -> String {
    let mut out = String::with_capacity(inner.len());
    let mut chars = inner.chars();
    while let Some(c) = chars.next() {
        if c == '\\' {
            match chars.next() {
                Some('"') => out.push('"'),
                Some('\\') => out.push('\\'),
                Some('/') => out.push('/'),
                Some('n') => out.push('\n'),
                Some('r') => out.push('\r'),
                Some('t') => out.push('\t'),
                Some(other) => {
                    out.push('\\');
                    out.push(other);
                }
                None => out.push('\\'),
            }
        } else {
            out.push(c);
        }
    }
    out
}

enum FmScalar {
    Null,
    Text(String),
    List(Vec<FmScalar>),
    Nested,
}

fn parse_yaml_scalar(raw: &str) -> FmScalar {
    let v = raw.trim();
    if v.is_empty() {
        return FmScalar::Null;
    }
    if let Some(rest) = v.strip_prefix('"') {
        let mut escaped = false;
        let mut end = None;
        for (i, c) in rest.char_indices() {
            if escaped {
                escaped = false;
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                end = Some(i);
                break;
            }
        }
        return match end {
            Some(i) => FmScalar::Text(unescape_double_quoted(&rest[..i])),
            None => FmScalar::Text(v.to_string()),
        };
    }
    if let Some(rest) = v.strip_prefix('\'') {
        let mut chars = rest.char_indices().peekable();
        let mut out = String::new();
        while let Some((_, c)) = chars.next() {
            if c == '\'' {
                if chars.peek().is_some_and(|&(_, next)| next == '\'') {
                    chars.next();
                    out.push('\'');
                } else {
                    return FmScalar::Text(out);
                }
            } else {
                out.push(c);
            }
        }
        return FmScalar::Text(v.to_string());
    }
    if v.starts_with('[') || v.starts_with('{') {
        let Some(end) = closing_bracket(v) else {
            return FmScalar::Text(v.to_string());
        };
        if v.starts_with('{') {
            return FmScalar::Nested;
        }
        let inner = &v[1..end];
        let items = split_flow(inner)
            .into_iter()
            .filter(|p| !p.trim().is_empty())
            .map(parse_yaml_scalar)
            .collect();
        return FmScalar::List(items);
    }
    // Strip inline comment (` #...` or `\t#...`).
    let mut cut = v.len();
    for (i, c) in v.char_indices() {
        if (c == ' ' || c == '\t') && v[i + 1..].starts_with('#') {
            cut = i;
            break;
        }
    }
    let trimmed = v[..cut].trim_end();
    if matches!(trimmed, "~" | "null" | "Null" | "NULL") {
        return FmScalar::Null;
    }
    FmScalar::Text(trimmed.to_string())
}

fn collect_fm_tag_strings(val: FmScalar, out: &mut Vec<String>) {
    let push_split = |s: &str, out: &mut Vec<String>| {
        for part in s.split(|c: char| c == ',' || c.is_whitespace()) {
            let cleaned = part.trim().trim_start_matches('#').trim_end_matches('/');
            if !cleaned.is_empty() {
                out.push(cleaned.to_string());
            }
        }
    };
    match val {
        FmScalar::Null | FmScalar::Nested => {}
        FmScalar::Text(s) => push_split(&s, out),
        FmScalar::List(items) => {
            for item in items {
                if let FmScalar::Text(s) = item {
                    push_split(&s, out);
                }
            }
        }
    }
}

fn parse_yaml_block_for_tags(lines: &[&str]) -> FmScalar {
    let content: Vec<&&str> = lines
        .iter()
        .filter(|l| !l.trim().is_empty() && !is_yaml_comment(l))
        .collect();
    if content.is_empty() {
        return FmScalar::Null;
    }
    let indent = content
        .iter()
        .map(|l| l.len() - l.trim_start_matches([' ', '\t']).len())
        .min()
        .unwrap_or(0);
    let dedented: Vec<&str> = lines
        .iter()
        .map(|l| {
            if !l.trim().is_empty() && l.len() >= indent {
                &l[indent..]
            } else {
                ""
            }
        })
        .collect();
    let Some(first) = dedented
        .iter()
        .copied()
        .find(|l| !l.trim().is_empty() && !is_yaml_comment(l))
    else {
        return FmScalar::Null;
    };
    if !is_yaml_item(first) {
        return FmScalar::Nested;
    }
    let mut items: Vec<Vec<&str>> = Vec::new();
    for line in dedented {
        if line.trim().is_empty() || is_yaml_comment(line) {
            continue;
        }
        if is_yaml_item(line) {
            items.push(vec![if line.len() >= 2 { &line[2..] } else { "" }]);
        } else if line.starts_with([' ', '\t']) {
            if let Some(last) = items.last_mut() {
                last.push(line);
            }
        }
    }
    let mut out = Vec::new();
    for item in items {
        let head = item[0].trim();
        let rest = &item[1..];
        if head.is_empty()
            || is_yaml_item(head)
            || (!head.starts_with(['\'', '"', '[', '{', '#'])
                && parse_yaml_key_line(head).is_some())
        {
            out.push(FmScalar::Nested);
        } else if !rest.is_empty() {
            let mut joined = vec![head];
            joined.extend(rest.iter().map(|r| r.trim()).filter(|r| !r.is_empty()));
            out.push(parse_yaml_scalar(&joined.join(" ")));
        } else {
            out.push(parse_yaml_scalar(head));
        }
    }
    FmScalar::List(out)
}

pub(crate) fn frontmatter_tags(block: &str) -> Vec<String> {
    let lines: Vec<&str> = block
        .split('\n')
        .map(|l| l.strip_suffix('\r').unwrap_or(l))
        .collect();
    let mut out = Vec::new();
    let mut i = 0;
    while i < lines.len() {
        let line = lines[i];
        i += 1;
        if line.trim().is_empty() || is_yaml_comment(line) {
            continue;
        }
        if line.starts_with([' ', '\t']) || is_yaml_item(line) {
            continue;
        }
        let Some((raw_key, raw_val)) = parse_yaml_key_line(line) else {
            continue;
        };
        let key = unquote_key(raw_key);
        let mut value = raw_val.trim();
        if value.starts_with('#') {
            value = "";
        }

        let mut j = i;
        while j < lines.len()
            && (lines[j].trim().is_empty()
                || lines[j].starts_with([' ', '\t'])
                || is_yaml_item(lines[j]))
        {
            j += 1;
        }
        while j > i && lines[j - 1].trim().is_empty() {
            j -= 1;
        }
        let child = &lines[i..j];
        i = j;

        if !matches!(key.to_lowercase().as_str(), "tags" | "tag") {
            continue;
        }
        let parsed = if let Some((kind, strip)) = is_block_scalar_header(value) {
            FmScalar::Text(parse_block_scalar(kind, strip, child))
        } else if !value.is_empty() {
            if !child.is_empty() {
                let mut parts = vec![value];
                parts.extend(child.iter().map(|c| c.trim()).filter(|c| !c.is_empty()));
                parse_yaml_scalar(&parts.join(" "))
            } else {
                parse_yaml_scalar(value)
            }
        } else if !child.is_empty() {
            parse_yaml_block_for_tags(child)
        } else {
            FmScalar::Null
        };
        collect_fm_tag_strings(parsed, &mut out);
    }
    out
}

fn strip_fence_prefix(mut line: &str) -> &str {
    loop {
        let trimmed = line.trim_start_matches([' ', '\t']);
        if let Some(rest) = trimmed.strip_prefix('>') {
            line = rest;
        } else {
            return trimmed;
        }
    }
}

fn mask_code(text: &str, start: usize) -> String {
    let mut spans: Vec<(usize, usize)> = Vec::new();
    let mut prose: Vec<(usize, usize)> = Vec::new();
    let mut segment = start;
    let mut fence: Option<(u8, usize, usize)> = None; // (char, length, start_offset)

    for (line, line_start, after) in split_lines(text, start) {
        let stripped = strip_fence_prefix(line);
        if let Some((fch, flen, fstart)) = fence {
            let run = stripped.bytes().take_while(|&b| b == fch).count();
            if run >= flen && stripped[run..].bytes().all(|b| b == b' ' || b == b'\t') {
                spans.push((fstart, after));
                fence = None;
                segment = after;
            }
        } else if let Some(&first) = stripped.as_bytes().first() {
            if first == b'`' || first == b'~' {
                let run = stripped.bytes().take_while(|&b| b == first).count();
                if run >= 3 {
                    let info = &stripped[run..];
                    if !(first == b'`' && info.contains('`')) {
                        prose.push((segment, line_start));
                        fence = Some((first, run, line_start));
                    }
                }
            }
        }
    }
    if let Some((_, _, fstart)) = fence {
        spans.push((fstart, text.len()));
    } else {
        prose.push((segment, text.len()));
    }

    for (a, b) in prose {
        for (pa, pb) in paragraphs(text, a, b) {
            inline_code_spans(text, pa, pb, &mut spans);
        }
    }
    blank_spans(text, &spans)
}

fn paragraphs(text: &str, a: usize, b: usize) -> Vec<(usize, usize)> {
    let mut out = Vec::new();
    let mut pos = a;
    let bytes = text.as_bytes();
    let mut i = a;
    while i < b {
        if bytes[i] == b'\n' {
            let mut j = i + 1;
            while j < b && matches!(bytes[j], b' ' | b'\t' | b'>' | b'\r') {
                j += 1;
            }
            if j < b && bytes[j] == b'\n' {
                out.push((pos, i));
                pos = j;
                i = j;
                continue;
            }
        }
        i += 1;
    }
    out.push((pos, b));
    out
}

fn inline_code_spans(text: &str, a: usize, b: usize, out: &mut Vec<(usize, usize)>) {
    let bytes = text.as_bytes();
    let mut pos = a;
    while pos < b {
        let Some(rel) = text[pos..b].find('`') else {
            break;
        };
        let open_start = pos + rel;
        let mut open_end = open_start;
        while open_end < b && bytes[open_end] == b'`' {
            open_end += 1;
        }
        let n = open_end - open_start;
        let mut search = open_end;
        let mut matched = None;
        while search < b {
            let Some(crel) = text[search..b].find('`') else {
                break;
            };
            let cs = search + crel;
            let mut ce = cs;
            while ce < b && bytes[ce] == b'`' {
                ce += 1;
            }
            if ce - cs == n {
                matched = Some(ce);
                break;
            }
            search = ce;
        }
        if let Some(close_end) = matched {
            out.push((open_start, close_end));
            pos = close_end;
        } else {
            pos = open_end;
        }
    }
}

fn blank_spans(text: &str, spans: &[(usize, usize)]) -> String {
    if spans.is_empty() {
        return text.to_string();
    }
    let mut sorted = spans.to_vec();
    sorted.sort_unstable();
    let mut merged: Vec<(usize, usize)> = Vec::with_capacity(sorted.len());
    for (a, b) in sorted {
        if a >= b {
            continue;
        }
        if let Some(last) = merged.last_mut() {
            if a <= last.1 {
                last.1 = last.1.max(b);
                continue;
            }
        }
        merged.push((a, b));
    }
    let mut out = String::with_capacity(text.len());
    let mut idx = 0usize;
    for (pos, ch) in text.char_indices() {
        while idx < merged.len() && merged[idx].1 <= pos {
            idx += 1;
        }
        let in_span = idx < merged.len() && pos >= merged[idx].0 && pos < merged[idx].1;
        if in_span && ch != '\n' {
            out.push(' ');
        } else {
            out.push(ch);
        }
    }
    out
}

fn is_tag_punct(c: char) -> bool {
    matches!(
        c,
        '!' | '"'
            | '#'
            | '$'
            | '%'
            | '&'
            | '\''
            | '('
            | ')'
            | '*'
            | '+'
            | ','
            | '.'
            | ':'
            | ';'
            | '<'
            | '='
            | '>'
            | '?'
            | '@'
            | '['
            | '\\'
            | ']'
            | '^'
            | '`'
            | '{'
            | '|'
            | '}'
            | '~'
    )
}

fn body_tags(body: &str) -> Vec<(String, usize, usize)> {
    let mut out = Vec::new();
    let mut chars = body.char_indices().peekable();
    let mut prev_is_ws = true;
    while let Some((pos, ch)) = chars.next() {
        if ch == '#' && prev_is_ws {
            let start = pos + '#'.len_utf8();
            let mut end = start;
            while let Some(&(next_pos, next_ch)) = chars.peek() {
                if next_ch.is_whitespace() || is_tag_punct(next_ch) {
                    break;
                }
                end = next_pos + next_ch.len_utf8();
                chars.next();
            }
            let name = body[start..end].trim_end_matches('/');
            if !name.is_empty() && !name.chars().all(|c| c.is_ascii_digit()) {
                out.push((name.to_string(), pos, end));
            }
            prev_is_ws = false;
        } else {
            prev_is_ws = ch.is_whitespace();
        }
    }
    out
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

    #[derive(serde::Deserialize)]
    struct ServerNoteFixture {
        name: String,
        text: String,
        tags: Vec<String>,
        links: Vec<String>,
        embeds: Vec<String>,
    }

    #[test]
    fn matches_server_note_fixtures() {
        let cases: Vec<ServerNoteFixture> =
            serde_json::from_str(include_str!("../tests/server-note-fixtures.json")).unwrap();
        assert!(!cases.is_empty());
        for case in cases {
            let got = references(&case.text);
            let got_tags: Vec<String> = got.tags.into_iter().collect();
            let got_links: Vec<String> = got.links.into_iter().collect();
            let got_embeds: Vec<String> = got.embeds.into_iter().collect();
            assert_eq!(
                got_tags, case.tags,
                "tags mismatch in fixture {}",
                case.name
            );
            assert_eq!(
                got_links, case.links,
                "links mismatch in fixture {}",
                case.name
            );
            assert_eq!(
                got_embeds, case.embeds,
                "embeds mismatch in fixture {}",
                case.name
            );
        }
    }
}
