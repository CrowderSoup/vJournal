//! Crash and error reports to GlitchTip (errors.crowder.cloud).
//!
//! On only in builds made with `VJ_SENTRY_DSN` set at compile time (CI
//! release builds), so local builds report nothing. Sentry lives here, in the
//! app process, and the webview never talks to the network: its errors come
//! in through `report_ui_error`.
//!
//! Sent: panics on any thread (the embedded sync engine included), and
//! errors the webview catches (message and stack). Not sent: note text,
//! vault paths, the server URL, tokens, or the device's name.
use std::sync::atomic::{AtomicU32, Ordering};

/// Compiled in by CI; empty means off.
const DSN: Option<&str> = option_env!("VJ_SENTRY_DSN");
/// One broken render loop shouldn't send thousands of reports.
const MAX_UI_REPORTS: u32 = 25;
const MAX_TEXT: usize = 2000;

static UI_REPORTS: AtomicU32 = AtomicU32::new(0);

/// Starts reporting. Keep the guard for the life of the app: dropping it
/// flushes what's queued and stops.
pub fn init() -> Option<sentry::ClientInitGuard> {
    let dsn = DSN.filter(|d| !d.trim().is_empty())?;
    let mut options = sentry::ClientOptions::default();
    options.release = Some(concat!("vjournal-native@", env!("CARGO_PKG_VERSION")).into());
    options.environment = Some(
        if cfg!(debug_assertions) {
            "debug"
        } else {
            "production"
        }
        .into(),
    );
    options.send_default_pii = false;
    // Not the computer's or phone's name.
    options.server_name = None;
    options.before_send = Some(std::sync::Arc::new(|mut event| {
        event.server_name = None;
        Some(event)
    }));
    let guard = sentry::init((dsn, options));
    sentry::configure_scope(|scope| {
        scope.set_tag(
            "component",
            if cfg!(mobile) { "android" } else { "desktop" },
        );
    });
    Some(guard)
}

fn clip(text: &str) -> String {
    match text.char_indices().nth(MAX_TEXT) {
        Some((at, _)) => format!("{}…", &text[..at]),
        None => text.to_owned(),
    }
}

/// The webview reports an error it didn't handle (window.onerror,
/// unhandledrejection). Ignored when reporting is off or the cap is reached.
#[tauri::command]
pub fn report_ui_error(window: tauri::WebviewWindow, message: String, stack: Option<String>) {
    if window.label() != "main" || DSN.is_none_or(|d| d.trim().is_empty()) {
        return;
    }
    if UI_REPORTS.fetch_add(1, Ordering::Relaxed) >= MAX_UI_REPORTS {
        return;
    }
    sentry::with_scope(
        |scope| {
            scope.set_tag("source", "webview");
            if let Some(stack) = &stack {
                scope.set_extra("stack", clip(stack).into());
            }
        },
        || sentry::capture_message(&clip(&message), sentry::Level::Error),
    );
}

#[cfg(test)]
mod tests {
    use super::clip;

    #[test]
    fn long_text_is_clipped_on_a_char_boundary() {
        let long = "é".repeat(3000);
        let clipped = clip(&long);
        assert_eq!(clipped.chars().count(), 2001);
        assert!(clipped.ends_with('…'));
        assert_eq!(clip("short"), "short");
    }
}
