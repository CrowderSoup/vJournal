//! Safe, NFC-normalized paths. Collision keys are Unicode lowercase + NFC.
//!
//! Every platform refuses traversal, empty segments, control characters,
//! backslashes and `.vj`/`.git`. Windows also refuses what its file system
//! can't hold (`:*?"<>|`, reserved device names, trailing dots and spaces);
//! elsewhere those are ordinary file names, e.g. a note titled "Who dis?".
use thiserror::Error;
use unicode_normalization::UnicodeNormalization;
#[derive(Debug, Error)]
#[error("unsafe or non-portable vault path: {0}")]
pub struct PathError(pub String);
pub fn normalize(input: &str) -> Result<String, PathError> {
    normalize_for(input, cfg!(windows))
}
/// `windows` applies the Windows file-name rules; tests check both sets anywhere.
pub fn normalize_for(input: &str, windows: bool) -> Result<String, PathError> {
    let path: String = input.nfc().collect();
    if path.is_empty()
        || path
            .chars()
            .any(|c| c.is_control() || c == '\\' || (windows && ":*?\"<>|".contains(c)))
    {
        return Err(PathError(input.into()));
    }
    for part in path.split('/') {
        let stem = part.split('.').next().unwrap_or("").to_uppercase();
        let reserved = ["CON", "PRN", "AUX", "NUL"].contains(&stem.as_str())
            || (stem.len() == 4
                && (stem.starts_with("COM") || stem.starts_with("LPT"))
                && matches!(stem.as_bytes()[3], b'1'..=b'9'));
        if part.is_empty()
            || part == "."
            || part == ".."
            || part.eq_ignore_ascii_case(".vj")
            || part.eq_ignore_ascii_case(".git")
            || (windows && (reserved || part.ends_with(['.', ' '])))
        {
            return Err(PathError(input.into()));
        }
    }
    Ok(path)
}
pub fn collision_key(input: &str) -> Result<String, PathError> {
    Ok(normalize(input)?.to_lowercase().nfc().collect())
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn canonical_unicode() {
        assert_eq!(normalize("Cafe\u{301}/A.md").unwrap(), "Café/A.md");
    }
    #[test]
    fn collisions() {
        assert_eq!(
            collision_key("Café/A.md").unwrap(),
            collision_key("Cafe\u{301}/a.md").unwrap()
        );
    }
    #[test]
    fn unsafe_everywhere() {
        for p in [
            "../x",
            "/x",
            "x//a",
            "x/./a",
            "C:\\x",
            "a\\b",
            ".vj/state",
            "a\0b",
            ".git/a",
        ] {
            assert!(normalize_for(p, false).is_err(), "{p}");
            assert!(normalize_for(p, true).is_err(), "{p}");
        }
    }
    #[test]
    fn windows_only_names() {
        for p in [
            "Blog Posts/New job, who dis?.md",
            "a:b.md",
            "x/NUL.txt",
            "x/a.",
            "CON",
            "x/trailing /y.md",
        ] {
            assert!(normalize_for(p, false).is_ok(), "{p}");
            assert!(normalize_for(p, true).is_err(), "{p}");
        }
    }
    proptest::proptest! { #[test] fn idempotent(s in "[a-zA-Z0-9é_-]{1,30}(/[a-zA-Z0-9é_-]{1,20}){0,3}") {
        if let Ok(n) = normalize(&s) { proptest::prop_assert_eq!(normalize(&n).unwrap(), n); }
    } }
}
