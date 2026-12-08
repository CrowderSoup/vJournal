//! A note's frontmatter read the way the server reads it: a port of
//! `apps.files.notefmt.parse_frontmatter`, its small YAML subset (key: value,
//! quoted strings, [flow, lists], block lists, nested maps, | and > blocks).
//! Lines outside the subset make the frontmatter not valid, never an error,
//! so a note the server files by editing its frontmatter is one this files
//! the same way. Held to the server by `tests/server-retag-fixtures.json`.
//!
//! This is not the strict YAML `note::parse` uses for merging: notes whose
//! frontmatter only this reads are still notes.
use crate::pyunicode::{casefold, py_isspace, py_strip};
use regex::Regex;
use std::sync::LazyLock;

/// A value, as Python holds it after `parse_frontmatter`.
#[derive(Debug, Clone, PartialEq)]
pub enum Yaml {
    Null,
    Bool(bool),
    /// An int, as `str(int(...))` writes it.
    Int(String),
    Float(f64),
    Str(String),
    List(Vec<Yaml>),
    /// A dict: keys in first-seen order, the last value for a repeated key.
    Map(Vec<(String, Yaml)>),
}

impl Yaml {
    /// Python's `str()` of a scalar.
    pub fn py_str(&self) -> String {
        match self {
            Yaml::Null => "None".into(),
            Yaml::Bool(true) => "True".into(),
            Yaml::Bool(false) => "False".into(),
            Yaml::Int(s) | Yaml::Str(s) => s.clone(),
            Yaml::Float(f) => py_float_repr(*f),
            Yaml::List(_) | Yaml::Map(_) => String::new(),
        }
    }
}

fn insert(map: &mut Vec<(String, Yaml)>, key: String, value: Yaml) {
    match map.iter_mut().find(|(k, _)| *k == key) {
        Some(slot) => slot.1 = value,
        None => map.push((key, value)),
    }
}

/// Python would raise past its recursion limit, and `parse_frontmatter`
/// then reports `({}, False)`. Nesting this deep is not a note's.
const MAX_DEPTH: usize = 400;
/// Python 3.13 won't turn a longer run of digits into an int.
const MAX_INT_DIGITS: usize = 4300;

struct Failed;

struct Reader {
    valid: bool,
}

impl Reader {
    fn invalid(&mut self) {
        self.valid = false;
    }
}

/// (the data, whether every line was understood). Never fails.
pub fn parse(block: &str) -> (Vec<(String, Yaml)>, bool) {
    let lines = split(block);
    let mut reader = Reader { valid: true };
    match mapping(&lines, &mut reader, 0) {
        Ok(data) => (data, reader.valid),
        Err(Failed) => (Vec::new(), false),
    }
}

/// (key, first line, line after its value) per top-level key, in lines of
/// `block.split('\n')` (`notefmt.frontmatter_keys`).
pub fn keys(block: &str) -> Vec<(String, usize, usize)> {
    let lines = split(block);
    entries(&lines, &mut Reader { valid: true })
        .into_iter()
        .map(|e| (e.key, e.start, e.end))
        .collect()
}

/// The tags in frontmatter (`notefmt.frontmatter_tags`).
pub fn tags(data: &[(String, Yaml)]) -> Vec<String> {
    let mut names = Vec::new();
    for (key, value) in data {
        let k = casefold(key);
        if k != "tags" && k != "tag" {
            continue;
        }
        let items = match value {
            Yaml::List(items) => items.as_slice(),
            other => std::slice::from_ref(other),
        };
        for item in items {
            if matches!(item, Yaml::Null | Yaml::List(_) | Yaml::Map(_)) {
                continue;
            }
            for part in item.py_str().split(|c: char| c == ',' || py_isspace(c)) {
                let part = py_strip(part).trim_start_matches('#').trim_end_matches('/');
                if !part.is_empty() {
                    names.push(part.to_string());
                }
            }
        }
    }
    names
}

/// Whether `- name` reads back as exactly `name` (`tags._yaml_item`).
pub fn plain_item(name: &str) -> bool {
    let mut reader = Reader { valid: true };
    let line = format!("- {name}");
    match sequence(&[line.as_str()], &mut reader, 0) {
        Ok(items) => {
            reader.valid && items == [Yaml::Str(name.to_string())] && !name.starts_with('#')
        }
        Err(Failed) => false,
    }
}

/// `json.dumps(s, ensure_ascii=False)`.
pub fn json_quote(s: &str) -> String {
    let mut out = String::from("\"");
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            '\u{8}' => out.push_str("\\b"),
            '\u{c}' => out.push_str("\\f"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

fn split(block: &str) -> Vec<&str> {
    block
        .split('\n')
        .map(|l| l.strip_suffix('\r').unwrap_or(l))
        .collect()
}

fn is_item(line: &str) -> bool {
    line == "-" || line.starts_with("- ")
}

fn is_comment(line: &str) -> bool {
    py_strip_start(line).starts_with('#')
}

fn py_strip_start(s: &str) -> &str {
    s.trim_start_matches(py_isspace)
}

fn blank(line: &str) -> bool {
    py_strip(line).is_empty()
}

fn indented(line: &str) -> bool {
    line.starts_with([' ', '\t'])
}

/// `line[n:]`, in characters.
fn drop_chars(line: &str, n: usize) -> &str {
    match line.char_indices().nth(n) {
        Some((i, _)) => &line[i..],
        None => "",
    }
}

fn key_line(line: &str) -> Option<(&str, &str)> {
    static KEY: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r#"^(?P<key>"[^"]*"|'[^']*'|[^\s#'"][^\n]*?)[ \t]*:(?:[ \t]+(?P<value>.*))?$"#)
            .unwrap()
    });
    let cap = KEY.captures(line)?;
    Some((
        cap.name("key")?.as_str(),
        cap.name("value").map_or("", |m| m.as_str()),
    ))
}

fn unquote_key(key: &str) -> String {
    let k = py_strip(key);
    let mut chars = k.chars();
    if let (Some(first), Some(last)) = (chars.next(), chars.next_back()) {
        if first == last && (first == '"' || first == '\'') {
            return chars.as_str().to_string();
        }
    }
    k.to_string()
}

struct Entry<'a> {
    key: String,
    value: &'a str,
    child: Vec<&'a str>,
    start: usize,
    end: usize,
}

fn entries<'a>(lines: &[&'a str], reader: &mut Reader) -> Vec<Entry<'a>> {
    let mut out = Vec::new();
    let mut i = 0;
    while i < lines.len() {
        let line = lines[i];
        let start = i;
        i += 1;
        if blank(line) || is_comment(line) {
            continue;
        }
        let Some((key, value)) = key_line(line) else {
            reader.invalid();
            continue;
        };
        if indented(line) || is_item(line) {
            reader.invalid();
            continue;
        }
        let key = unquote_key(key);
        let mut value = py_strip(value);
        if value.starts_with('#') {
            value = ""; // `tags: #idea` is a YAML comment, so no value
        }
        let mut j = i;
        while j < lines.len() && (blank(lines[j]) || indented(lines[j]) || is_item(lines[j])) {
            j += 1;
        }
        while j > i && blank(lines[j - 1]) {
            j -= 1;
        }
        out.push(Entry {
            key,
            value,
            child: lines[i..j].to_vec(),
            start,
            end: j,
        });
        i = j;
    }
    out
}

fn block_scalar_header(value: &str) -> Option<(char, bool)> {
    static HEADER: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^([|>])([-+]?)\d?[-+]?(?:[ \t]+#.*)?$").unwrap());
    let cap = HEADER.captures(value)?;
    Some((cap[1].chars().next()?, &cap[2] == "-"))
}

fn joined(head: &str, rest: &[&str]) -> String {
    let mut parts = vec![head.to_string()];
    parts.extend(
        rest.iter()
            .filter(|c| !blank(c))
            .map(|c| py_strip(c).to_string()),
    );
    parts.join(" ")
}

fn mapping(
    lines: &[&str],
    reader: &mut Reader,
    depth: usize,
) -> Result<Vec<(String, Yaml)>, Failed> {
    if depth > MAX_DEPTH {
        return Err(Failed);
    }
    let mut out = Vec::new();
    for e in entries(lines, reader) {
        let value = if let Some((kind, strip)) = block_scalar_header(e.value) {
            Yaml::Str(block_scalar(kind, strip, &e.child))
        } else if !e.value.is_empty() {
            if e.child.is_empty() {
                scalar(e.value, reader, depth + 1)?
            } else {
                scalar(&joined(e.value, &e.child), reader, depth + 1)?
            }
        } else if !e.child.is_empty() {
            block(&e.child, reader, depth + 1)?
        } else {
            Yaml::Null
        };
        insert(&mut out, e.key, value);
    }
    Ok(out)
}

fn indent_of(line: &str) -> usize {
    line.len() - line.trim_start_matches([' ', '\t']).len()
}

fn block(lines: &[&str], reader: &mut Reader, depth: usize) -> Result<Yaml, Failed> {
    if depth > MAX_DEPTH {
        return Err(Failed);
    }
    let content: Vec<&&str> = lines
        .iter()
        .filter(|l| !blank(l) && !is_comment(l))
        .collect();
    let Some(indent) = content.iter().map(|l| indent_of(l)).min() else {
        return Ok(Yaml::Null);
    };
    let lines: Vec<&str> = lines
        .iter()
        .map(|l| if blank(l) { "" } else { drop_chars(l, indent) })
        .collect();
    let first = lines.iter().find(|l| !blank(l) && !is_comment(l));
    match first {
        Some(first) if is_item(first) => Ok(Yaml::List(sequence(&lines, reader, depth + 1)?)),
        Some(_) => Ok(Yaml::Map(mapping(&lines, reader, depth + 1)?)),
        // Dedenting by characters turned the last text into a comment:
        // Python's next() raises, and the whole frontmatter isn't read.
        None => Err(Failed),
    }
}

fn sequence(lines: &[&str], reader: &mut Reader, depth: usize) -> Result<Vec<Yaml>, Failed> {
    if depth > MAX_DEPTH {
        return Err(Failed);
    }
    let mut items: Vec<Vec<&str>> = Vec::new();
    for line in lines {
        if blank(line) || is_comment(line) {
            continue;
        }
        if is_item(line) {
            items.push(vec![drop_chars(line, 2)]);
        } else if indented(line) && !items.is_empty() {
            items.last_mut().unwrap().push(line);
        } else {
            reader.invalid();
        }
    }
    let mut out = Vec::new();
    for item in items {
        let head = py_strip(item[0]);
        let rest = &item[1..];
        if head.is_empty() {
            out.push(if rest.is_empty() {
                Yaml::Null
            } else {
                block(rest, reader, depth + 1)?
            });
        } else if is_item(head)
            || (!head.starts_with(['\'', '"', '[', '{'])
                && key_line(head).is_some()
                && !head.starts_with('#'))
        {
            let mut nested = vec![head];
            nested.extend(
                rest.iter()
                    .map(|r| r.strip_prefix("  ").unwrap_or_else(|| py_strip_start(r))),
            );
            out.push(block(&nested, reader, depth + 1)?);
        } else if !rest.is_empty() {
            out.push(scalar(&joined(head, rest), reader, depth + 1)?);
        } else {
            out.push(scalar(head, reader, depth + 1)?);
        }
    }
    Ok(out)
}

fn block_scalar(kind: char, strip: bool, lines: &[&str]) -> String {
    let indent = lines
        .iter()
        .filter(|l| !blank(l))
        .map(|l| indent_of(l))
        .min()
        .unwrap_or(0);
    let lines: Vec<&str> = lines.iter().map(|l| drop_chars(l, indent)).collect();
    let mut text = if kind == '|' {
        lines.join("\n")
    } else {
        lines
            .join("\n")
            .split("\n\n")
            .map(|p| p.split('\n').collect::<Vec<_>>().join(" "))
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

fn after_value(rest: &str, reader: &mut Reader) {
    let rest = py_strip(rest);
    if !rest.is_empty() && !rest.starts_with('#') {
        reader.invalid();
    }
}

fn scalar(raw: &str, reader: &mut Reader, depth: usize) -> Result<Yaml, Failed> {
    if depth > MAX_DEPTH {
        return Err(Failed);
    }
    let v = py_strip(raw);
    if v.is_empty() {
        return Ok(Yaml::Null);
    }
    if let Some(rest) = v.strip_prefix('"') {
        // "((?:[^"\\]|\\.)*)"
        let mut escaped = false;
        let mut end = None;
        for (i, c) in rest.char_indices() {
            if escaped {
                escaped = false; // lines hold no newline for `.` to miss
            } else if c == '\\' {
                escaped = true;
            } else if c == '"' {
                end = Some(i);
                break;
            }
        }
        let Some(end) = end else {
            reader.invalid();
            return Ok(Yaml::Str(v.to_string()));
        };
        after_value(&rest[end + 1..], reader);
        let inner = &rest[..end];
        return Ok(Yaml::Str(
            json_unquote(inner).unwrap_or_else(|| inner.to_string()),
        ));
    }
    if let Some(rest) = v.strip_prefix('\'') {
        let mut out = String::new();
        let mut chars = rest.char_indices().peekable();
        while let Some((i, c)) = chars.next() {
            if c == '\'' {
                if chars.peek().is_some_and(|&(_, n)| n == '\'') {
                    chars.next();
                    out.push('\'');
                } else {
                    after_value(&rest[i + 1..], reader);
                    return Ok(Yaml::Str(out));
                }
            } else {
                out.push(c);
            }
        }
        reader.invalid();
        return Ok(Yaml::Str(v.to_string()));
    }
    if v.starts_with(['[', '{']) {
        let Some(end) = closing_bracket(v) else {
            reader.invalid();
            return Ok(Yaml::Str(v.to_string()));
        };
        after_value(&v[end + 1..], reader);
        let parts: Vec<&str> = split_flow(&v[1..end])
            .into_iter()
            .filter(|p| !blank(p))
            .collect();
        if v.starts_with('[') {
            let mut out = Vec::new();
            for p in parts {
                out.push(scalar(p, reader, depth + 1)?);
            }
            return Ok(Yaml::List(out));
        }
        static PAIR: LazyLock<Regex> = LazyLock::new(|| {
            Regex::new(r#"(?s)^\s*("[^"]*"|'[^']*'|[^:]+?)\s*:(?:\s+(.*))?$"#).unwrap()
        });
        let mut out = Vec::new();
        for part in parts {
            let Some(cap) = PAIR.captures(part) else {
                reader.invalid();
                continue;
            };
            let value = scalar(cap.get(2).map_or("", |m| m.as_str()), reader, depth + 1)?;
            insert(&mut out, unquote_key(&cap[1]), value);
        }
        return Ok(Yaml::Map(out));
    }
    // re.split(r"[ \t]#", v, maxsplit=1)[0].rstrip()
    let cut = v
        .char_indices()
        .find(|&(i, c)| (c == ' ' || c == '\t') && v[i + 1..].starts_with('#'))
        .map_or(v.len(), |(i, _)| i);
    let v = v[..cut].trim_end_matches(py_isspace);
    static INT: LazyLock<Regex> =
        LazyLock::new(|| Regex::new(r"^[-+]?(?:0|[1-9][0-9]*)$").unwrap());
    static FLOAT: LazyLock<Regex> = LazyLock::new(|| {
        Regex::new(r"^[-+]?(?:[0-9]+\.[0-9]*|\.[0-9]+)(?:[eE][-+]?[0-9]+)?$").unwrap()
    });
    Ok(match v {
        "~" | "null" | "Null" | "NULL" => Yaml::Null,
        "true" | "True" | "TRUE" => Yaml::Bool(true),
        "false" | "False" | "FALSE" => Yaml::Bool(false),
        _ if INT.is_match(v) => {
            let digits = v.trim_start_matches(['+', '-']);
            if digits.len() > MAX_INT_DIGITS {
                return Err(Failed);
            }
            if digits == "0" || !v.starts_with('-') {
                Yaml::Int(digits.to_string())
            } else {
                Yaml::Int(format!("-{digits}"))
            }
        }
        _ if FLOAT.is_match(v) => Yaml::Float(v.parse().map_err(|_| Failed)?),
        _ => Yaml::Str(v.to_string()),
    })
}

/// `json.loads('"' + inner + '"')`, or None where Python's would raise.
fn json_unquote(inner: &str) -> Option<String> {
    let mut out = String::with_capacity(inner.len());
    let mut chars = inner.chars();
    let mut pending: Option<u32> = None; // a high surrogate waiting for its pair
    let flush = |pending: &mut Option<u32>, out: &mut String| {
        if pending.take().is_some() {
            out.push('\u{fffd}');
        }
    };
    while let Some(c) = chars.next() {
        if (c as u32) < 0x20 {
            return None;
        }
        if c != '\\' {
            flush(&mut pending, &mut out);
            out.push(c);
            continue;
        }
        let e = chars.next()?;
        if e != 'u' {
            flush(&mut pending, &mut out);
        }
        match e {
            '"' => out.push('"'),
            '\\' => out.push('\\'),
            '/' => out.push('/'),
            'b' => out.push('\u{8}'),
            'f' => out.push('\u{c}'),
            'n' => out.push('\n'),
            'r' => out.push('\r'),
            't' => out.push('\t'),
            'u' => {
                let hex: String = (0..4).filter_map(|_| chars.next()).collect();
                if hex.len() != 4 || !hex.chars().all(|h| h.is_ascii_hexdigit()) {
                    return None;
                }
                let n = u32::from_str_radix(&hex, 16).ok()?;
                match (pending.take(), n) {
                    (Some(hi), 0xDC00..=0xDFFF) => {
                        let cp = 0x10000 + ((hi - 0xD800) << 10) + (n - 0xDC00);
                        out.push(char::from_u32(cp)?);
                    }
                    (prev, 0xD800..=0xDBFF) => {
                        if prev.is_some() {
                            out.push('\u{fffd}');
                        }
                        pending = Some(n);
                    }
                    (prev, n) => {
                        if prev.is_some() {
                            out.push('\u{fffd}');
                        }
                        out.push(char::from_u32(n).unwrap_or('\u{fffd}'));
                    }
                }
            }
            _ => return None,
        }
    }
    flush(&mut pending, &mut out);
    Some(out)
}

fn closing_bracket(v: &str) -> Option<usize> {
    let mut depth: isize = 0;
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
            depth -= 1;
            if depth == 0 {
                return Some(i);
            }
        }
    }
    None
}

fn split_flow(inner: &str) -> Vec<&str> {
    let mut parts = Vec::new();
    let mut depth: isize = 0;
    let mut quote: Option<char> = None;
    let mut escaped = false;
    let mut start = 0;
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
            depth -= 1;
        } else if c == ',' && depth == 0 {
            parts.push(&inner[start..i]);
            start = i + 1;
        }
    }
    parts.push(&inner[start..]);
    parts
}

/// Python's `repr(float)`: the shortest round-trip digits, in exponent
/// form (`1e+16`, `1.5e-07`) below 1e-4 and from 1e16.
fn py_float_repr(f: f64) -> String {
    if f.is_nan() {
        return "nan".into();
    }
    if f.is_infinite() {
        return if f > 0.0 { "inf".into() } else { "-inf".into() };
    }
    let s = format!("{f:e}"); // shortest digits: "1.5e-7", "1e16", "0e0"
    let (mantissa, exp) = s.split_once('e').unwrap();
    let exp: i32 = exp.parse().unwrap();
    if f != 0.0 && !(-4..16).contains(&exp) {
        let sign = if exp < 0 { '-' } else { '+' };
        return format!("{mantissa}e{sign}{:02}", exp.abs());
    }
    let negative = mantissa.starts_with('-');
    let digits: String = mantissa.chars().filter(char::is_ascii_digit).collect();
    let point = exp + 1; // digits before the point
    let mut out = String::new();
    if negative {
        out.push('-');
    }
    if point <= 0 {
        out.push_str("0.");
        out.push_str(&"0".repeat((-point) as usize));
        out.push_str(&digits);
    } else if point as usize >= digits.len() {
        out.push_str(&digits);
        out.push_str(&"0".repeat(point as usize - digits.len()));
        out.push_str(".0");
    } else {
        out.push_str(&digits[..point as usize]);
        out.push('.');
        out.push_str(&digits[point as usize..]);
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn floats_print_as_python() {
        for (f, want) in [
            (1.5, "1.5"),
            (1.0, "1.0"),
            (0.0001, "0.0001"),
            (0.00001, "1e-05"),
            (1e16, "1e+16"),
            (1.5e16, "1.5e+16"),
            (123456.789, "123456.789"),
            (-0.0, "-0.0"),
            (-2.5e-7, "-2.5e-07"),
            (1e15, "1000000000000000.0"),
        ] {
            assert_eq!(py_float_repr(f), want, "{f}");
        }
    }

    #[test]
    fn reads_the_servers_subset() {
        let (data, valid) = parse("title: A: B\ntags: [true, 1.50, +3]\n\"tag\": x\n");
        assert!(valid);
        assert_eq!(tags(&data), ["True", "1.5", "3", "x"]);
        let (data, valid) = parse("a: 1\na: 2\n");
        assert!(valid);
        assert_eq!(data, [("a".into(), Yaml::Int("2".into()))]);
        assert!(!parse("tags: [\n  a,\n]\n").1);
        assert!(!parse("\ttitle: x\n").1);
        assert!(parse("# only a comment\n").1);
        let deep = format!("x: {}{}\n", "[".repeat(5000), "]".repeat(5000));
        assert_eq!(parse(&deep), (Vec::new(), false));
    }

    #[test]
    fn items_quote_what_would_read_back_otherwise() {
        assert!(plain_item("vfitness/spec"));
        for name in ["true", "-", "-1", "null", "#x", "'q", "a: b"] {
            assert!(!plain_item(name), "{name}");
        }
        assert_eq!(json_quote("a\"b\u{1}"), "\"a\\\"b\\u0001\"");
    }
}
