//! The Python string methods the server's tag rules use, for every
//! character: `casefold()` (a tag's key), `isdigit()` (`#1984` isn't a
//! tag) and `isspace()` (`strip()`, `split()`). The tables are generated
//! from the server's Python (`server/scripts/pyunicode_tables.py`).
use crate::pyunicode_tables::{CASEFOLD, DIGITS, SPACES};

/// `s.casefold()`.
pub fn casefold(s: &str) -> String {
    let mut out = String::with_capacity(s.len());
    for c in s.chars() {
        match CASEFOLD.binary_search_by_key(&c, |&(k, _)| k) {
            Ok(i) => out.push_str(CASEFOLD[i].1),
            Err(_) => out.extend(c.to_lowercase()),
        }
    }
    out
}

/// `c.isdigit()`.
pub fn py_isdigit(c: char) -> bool {
    DIGITS
        .binary_search_by(|&(a, b)| {
            if b < c {
                std::cmp::Ordering::Less
            } else if a > c {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

/// `s.isdigit()`: not empty, and every char a digit.
pub fn py_all_digits(s: &str) -> bool {
    !s.is_empty() && s.chars().all(py_isdigit)
}

/// `c.isspace()`.
pub fn py_isspace(c: char) -> bool {
    SPACES.binary_search(&c).is_ok()
}

/// `s.strip()`.
pub fn py_strip(s: &str) -> &str {
    s.trim_matches(py_isspace)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_python() {
        assert_eq!(casefold("Straße"), "strasse");
        assert_eq!(casefold("ΣΊΣΥΦΟΣ"), "σίσυφοσ");
        assert_eq!(casefold("ﬁ"), "fi");
        assert!(py_all_digits("١٢٣"));
        assert!(py_all_digits("²"));
        assert!(!py_all_digits("½"));
        assert!(!py_all_digits(""));
        assert!(py_isspace('\u{1c}'));
        assert_eq!(py_strip("\u{85} a \u{a0}"), "a");
    }
}
