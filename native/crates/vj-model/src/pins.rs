//! The home screen's pins (`GET`/`PUT api/pins`, server `apps/files/pins.py`):
//! "today", meaning whatever today's daily note is, or a note or list's id,
//! in the order they're shown. These are not the revision pins in DeviceAck.
use serde::{Deserialize, Serialize};
use uuid::Uuid;

/// Today's daily note, whichever day it is.
pub const TODAY: &str = "today";
/// The server keeps at most this many.
pub const MAX: usize = 50;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct HomePins {
    pub pins: Vec<String>,
}

/// What a new account starts with, and what to show before the first sync.
pub fn default_pins() -> Vec<String> {
    vec![TODAY.into()]
}

/// Pins ready to send: each "today" or a UUID (written the server's way,
/// lowercase and hyphenated), duplicates dropped, order kept. None if one
/// is neither, or there are too many.
pub fn normalize(pins: &[String]) -> Option<Vec<String>> {
    if pins.len() > MAX {
        return None;
    }
    let mut out: Vec<String> = Vec::with_capacity(pins.len());
    for pin in pins {
        let pin = if pin == TODAY {
            TODAY.to_string()
        } else {
            Uuid::parse_str(pin).ok()?.hyphenated().to_string()
        };
        if !out.contains(&pin) {
            out.push(pin);
        }
    }
    Some(out)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn normalize_keeps_order_and_refuses_what_isnt_a_pin() {
        let id = "6F1C2B4E-0000-4000-8000-000000000001";
        assert_eq!(
            normalize(&[id.into(), TODAY.into(), id.to_lowercase()]),
            Some(vec![id.to_lowercase(), TODAY.into()])
        );
        assert_eq!(normalize(&[]), Some(vec![]));
        assert_eq!(normalize(&["tomorrow".into()]), None);
        assert_eq!(normalize(&vec![TODAY.to_string(); MAX + 1]), None);
    }
}
