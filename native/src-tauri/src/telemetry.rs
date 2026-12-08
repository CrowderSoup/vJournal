//! Crash and error reports to GlitchTip (errors.crowder.cloud).
//!
//! On only in builds made with `VJ_SENTRY_DSN` set at compile time (CI
//! release builds), so local builds report nothing. Sentry lives here, in the
//! app process, and the webview never talks to the network: its errors come
//! in through `report_ui_error`.
//!
//! Sent: panics on any thread (the embedded sync engine included), errors
//! the webview catches (message and stack), a sync that keeps failing
//! (the engine's error text, as it would show on screen), and a timed
//! transaction per sync pass that moved something or failed (and one idle
//! pass in ten), with its counts: how long a sync takes on real phones and
//! computers. Not sent: note
//! text, the vault's folder, the server URL, tokens, or the device's name.
use std::collections::HashSet;
use std::sync::atomic::{AtomicU32, Ordering};

/// Compiled in by CI; empty means off.
const DSN: Option<&str> = option_env!("VJ_SENTRY_DSN");
/// The commit CI built from, compiled in by the release workflows. Absent in
/// local builds (and in CI sweeps that don't build the Tauri shell).
const BUILD_SHA: Option<&str> = option_env!("VJ_BUILD_SHA");
/// One broken render loop shouldn't send thousands of reports.
const MAX_UI_REPORTS: u32 = 25;
const MAX_TEXT: usize = 2000;

fn release_from(version: &str, sha: Option<&str>) -> String {
    match sha.map(str::trim).filter(|sha| !sha.is_empty()) {
        Some(sha) => {
            let short: String = sha.chars().take(12).collect();
            format!("vjournal-native@{version}+{short}")
        }
        None => format!("vjournal-native@{version}"),
    }
}

fn release() -> String {
    release_from(env!("CARGO_PKG_VERSION"), BUILD_SHA)
}

/// A sync is reported once it has failed this many times in a row: one
/// failure is usually a phone between networks, and the engine retries.
const SYNC_FAILURES_BEFORE_REPORT: u32 = 3;
/// Distinct sync errors reported per run, at most.
const MAX_SYNC_REPORTS: usize = 10;
/// Sync errors are one line on screen; GlitchTip needs no more.
const MAX_SYNC_TEXT: usize = 500;

static UI_REPORTS: AtomicU32 = AtomicU32::new(0);

/// Of the passes that changed nothing, send one in this many: enough for a
/// baseline without one transaction per device every few minutes.
const IDLE_PASS_SAMPLE: u32 = 10;

fn enabled() -> bool {
    DSN.is_some_and(|d| !d.trim().is_empty())
}

/// Starts reporting. Keep the guard for the life of the app: dropping it
/// flushes what's queued and stops.
pub fn init() -> Option<sentry::ClientInitGuard> {
    let dsn = DSN.filter(|d| !d.trim().is_empty())?;
    // Every sync pass starts a transaction; SyncPasses decides which to send.
    let mut options = sentry::ClientOptions::default().traces_sample_rate(1.0);
    options.release = Some(release().into());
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
    clip_to(text, MAX_TEXT)
}

fn clip_to(text: &str, max: usize) -> String {
    match text.char_indices().nth(max) {
        Some((at, _)) => format!("{}…", &text[..at]),
        None => text.to_owned(),
    }
}

/// Replace `http://…` / `https://…` URLs with `<url>` so transport errors
/// (from reqwest) don't send the server URL or split fingerprints per cursor.
fn scrub_urls(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut rest = text;
    while let Some(pos) = rest
        .find("http://")
        .into_iter()
        .chain(rest.find("https://"))
        .min()
    {
        out.push_str(&rest[..pos]);
        out.push_str("<url>");
        let after = &rest[pos..];
        let end = after
            .find(|c: char| c.is_whitespace() || matches!(c, ')' | ']' | '>' | '"' | '\'' | ','))
            .unwrap_or(after.len());
        rest = &after[end..];
    }
    out.push_str(rest);
    out
}

/// The webview reports an error it didn't handle (window.onerror,
/// unhandledrejection). Ignored when reporting is off or the cap is reached.
#[tauri::command]
pub fn report_ui_error(window: tauri::WebviewWindow, message: String, stack: Option<String>) {
    if window.label() != "main" || !enabled() {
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

/// What a sync pass did, for its transaction.
pub struct PassCounts {
    pub pulled: usize,
    pub pushed: usize,
    pub conflicts: usize,
    pub snapshot: bool,
    pub skipped: usize,
}

/// One sync pass, timed as a GlitchTip transaction (`sync`, op `sync.pass`).
/// Started when the engine says it's syncing, ended by [`SyncPasses::synced`]
/// or [`SyncPasses::failed`]. A pass that is dropped instead (one not worth
/// sending, or the app quitting mid-sync) is never sent.
#[derive(Default)]
pub struct SyncPasses {
    current: Option<sentry::Transaction>,
    idle: u32,
}

impl SyncPasses {
    pub fn started(&mut self) {
        if !enabled() {
            return;
        }
        let context = sentry::TransactionContext::new("sync", "sync.pass");
        self.current = Some(sentry::start_transaction(context));
    }

    pub fn synced(&mut self, counts: &PassCounts) {
        let Some(pass) = self.current.take() else {
            return;
        };
        if !self.worth_sending(counts) {
            return;
        }
        pass.set_data("pulled", counts.pulled.into());
        pass.set_data("pushed", counts.pushed.into());
        pass.set_data("conflicts", counts.conflicts.into());
        pass.set_data("snapshot", counts.snapshot.into());
        pass.set_data("skipped", counts.skipped.into());
        pass.set_status(sentry::protocol::SpanStatus::Ok);
        pass.finish();
    }

    pub fn failed(&mut self) {
        if let Some(pass) = self.current.take() {
            pass.set_status(sentry::protocol::SpanStatus::UnknownError);
            pass.finish();
        }
    }

    /// Every pass that moved something; one idle pass in [`IDLE_PASS_SAMPLE`].
    fn worth_sending(&mut self, counts: &PassCounts) -> bool {
        let idle =
            counts.pulled == 0 && counts.pushed == 0 && counts.conflicts == 0 && !counts.snapshot;
        if !idle {
            return true;
        }
        self.idle = self.idle.wrapping_add(1);
        self.idle % IDLE_PASS_SAMPLE == 1
    }
}

/// Decides which failed syncs to report, so an engine stuck retrying the
/// same error every few minutes sends one report, not hundreds: an error is
/// reported after [`SYNC_FAILURES_BEFORE_REPORT`] failures in a row, once
/// per run, and no more than [`MAX_SYNC_REPORTS`] different errors per run.
#[derive(Default)]
pub struct SyncFailures {
    in_a_row: u32,
    reported: HashSet<String>,
}

impl SyncFailures {
    /// A sync failed with `error`. Returns the text to report, if any.
    pub fn failed(&mut self, error: &str) -> Option<String> {
        self.in_a_row = self.in_a_row.saturating_add(1);
        if self.in_a_row < SYNC_FAILURES_BEFORE_REPORT || self.reported.len() >= MAX_SYNC_REPORTS {
            return None;
        }
        let text = clip_to(&scrub_urls(error.trim()), MAX_SYNC_TEXT);
        self.reported.insert(text.clone()).then_some(text)
    }

    /// A sync went through: the next failure starts a new run of them.
    pub fn synced(&mut self) {
        self.in_a_row = 0;
    }
}

/// The embedded engine paused on `error`; report it if `failures` says to.
/// Nothing is tracked or sent when reporting is off.
pub fn sync_failed(failures: &mut SyncFailures, error: &str) {
    if !enabled() {
        return;
    }
    if let Some(text) = failures.failed(error) {
        let in_a_row = failures.in_a_row;
        sentry::with_scope(
            |scope| {
                scope.set_tag("source", "sync");
                scope.set_extra("failures_in_a_row", in_a_row.into());
                // One issue per error text, not one per report.
                scope.set_fingerprint(Some(&["sync-paused", &text]));
            },
            || sentry::capture_message(&format!("Sync paused: {text}"), sentry::Level::Error),
        );
    }
}

#[cfg(test)]
mod tests {
    use super::{
        clip, release_from, PassCounts, SyncFailures, SyncPasses, IDLE_PASS_SAMPLE,
        MAX_SYNC_REPORTS, MAX_SYNC_TEXT,
    };

    fn counts(pulled: usize) -> PassCounts {
        PassCounts {
            pulled,
            pushed: 0,
            conflicts: 0,
            snapshot: false,
            skipped: 0,
        }
    }

    #[test]
    fn a_pass_that_moved_something_is_always_sent() {
        let mut passes = SyncPasses::default();
        assert!((0..50).all(|_| passes.worth_sending(&counts(3))));
    }

    #[test]
    fn idle_passes_are_sampled() {
        let mut passes = SyncPasses::default();
        let sent = (0..100)
            .filter(|_| passes.worth_sending(&counts(0)))
            .count();
        assert_eq!(sent, 100 / IDLE_PASS_SAMPLE as usize);
        // The first idle pass goes, so a quiet device still shows up.
        let mut fresh = SyncPasses::default();
        assert!(fresh.worth_sending(&counts(0)));
    }

    #[test]
    fn a_sync_failure_is_reported_after_three_in_a_row() {
        let mut failures = SyncFailures::default();
        assert_eq!(failures.failed("boom"), None);
        assert_eq!(failures.failed("boom"), None);
        assert_eq!(failures.failed("boom").as_deref(), Some("boom"));
    }

    #[test]
    fn a_stuck_engine_reports_its_error_once() {
        let mut failures = SyncFailures::default();
        let sent = (0..100).filter_map(|_| failures.failed("stuck")).count();
        assert_eq!(sent, 1);
        failures.synced();
        let again = (0..10).filter_map(|_| failures.failed("stuck")).count();
        assert_eq!(again, 0, "the same text is not sent twice in a run");
    }

    #[test]
    fn a_success_starts_the_count_over() {
        let mut failures = SyncFailures::default();
        failures.failed("flaky");
        failures.failed("flaky");
        failures.synced();
        assert_eq!(failures.failed("flaky"), None);
        assert_eq!(failures.failed("flaky"), None);
        assert!(failures.failed("flaky").is_some());
    }

    #[test]
    fn a_new_error_while_stuck_is_reported_too() {
        let mut failures = SyncFailures::default();
        for _ in 0..3 {
            failures.failed("first");
        }
        assert_eq!(failures.failed("second").as_deref(), Some("second"));
    }

    #[test]
    fn distinct_sync_reports_are_capped_per_run() {
        let mut failures = SyncFailures::default();
        let sent = (0..50)
            .filter_map(|n| failures.failed(&format!("error {n}")))
            .count();
        // The first two only count toward "in a row".
        assert_eq!(sent, MAX_SYNC_REPORTS);
    }

    #[test]
    fn sync_errors_are_clipped() {
        let mut failures = SyncFailures::default();
        let long = "x".repeat(5000);
        failures.failed(&long);
        failures.failed(&long);
        let sent = failures.failed(&long).unwrap();
        assert_eq!(sent.chars().count(), MAX_SYNC_TEXT + 1);
    }

    #[test]
    fn sync_errors_strip_server_urls_and_deduplicate_across_cursors() {
        let mut failures = SyncFailures::default();
        let first = "HTTP transport failed: error sending request for url (https://vjournal.example/api/sync/changes?cursor=12): dns error";
        let second = "HTTP transport failed: error sending request for url (https://vjournal.example/api/sync/changes?cursor=13): dns error";
        assert_eq!(failures.failed(first), None);
        assert_eq!(failures.failed(first), None);
        assert_eq!(
            failures.failed(first).as_deref(),
            Some("HTTP transport failed: error sending request for url (<url>): dns error")
        );
        assert_eq!(failures.failed(second), None);
    }

    #[test]
    fn long_text_is_clipped_on_a_char_boundary() {
        let long = "é".repeat(3000);
        let clipped = clip(&long);
        assert_eq!(clipped.chars().count(), 2001);
        assert!(clipped.ends_with('…'));
        assert_eq!(clip("short"), "short");
    }

    #[test]
    fn release_names_include_the_build_commit() {
        assert_eq!(
            release_from("0.1.0", Some("0123456789abcdef")),
            "vjournal-native@0.1.0+0123456789ab"
        );
        assert_eq!(
            release_from("0.1.0", Some("abc")),
            "vjournal-native@0.1.0+abc"
        );
        assert_eq!(release_from("0.1.0", None), "vjournal-native@0.1.0");
        assert_eq!(release_from("0.1.0", Some("  ")), "vjournal-native@0.1.0");
    }
}
