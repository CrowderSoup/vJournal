//! Portable, NFC-normalized paths. Collision keys are Unicode lowercase + NFC.
use thiserror::Error;
use unicode_normalization::UnicodeNormalization;
#[derive(Debug, Error)]
#[error("unsafe or non-portable vault path: {0}")]
pub struct PathError(pub String);
pub fn normalize(input: &str) -> Result<String, PathError> {
    let path: String = input.nfc().collect();
    if path.is_empty()
        || path
            .chars()
            .any(|c| c.is_control() || "\\:*?\"<>|".contains(c))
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
            || part.ends_with(['.', ' '])
            || part.eq_ignore_ascii_case(".vj")
            || part.eq_ignore_ascii_case(".git")
            || reserved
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
    fn traversal_and_windows() {
        for p in [
            "../x",
            "/x",
            "x//a",
            "x/./a",
            "C:\\x",
            "x/NUL.txt",
            "x/a.",
            ".vj/state",
            "a\0b",
            "CON",
            ".git/a",
        ] {
            assert!(normalize(p).is_err(), "{p}");
        }
    }
    proptest::proptest! { #[test] fn idempotent(s in "[a-zA-Z0-9é_-]{1,30}(/[a-zA-Z0-9é_-]{1,20}){0,3}") {
        if let Ok(n) = normalize(&s) { proptest::prop_assert_eq!(normalize(&n).unwrap(), n); }
    } }
}
