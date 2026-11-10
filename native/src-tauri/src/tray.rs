//! The computer's tray icon: whether notes are syncing, with Open, Sync now,
//! Start at login and Quit. Closing the window leaves the app, and syncing,
//! running here.
//!
//! The tray follows whichever engine serves the vault, through vj-ipc like the
//! window does: the app's own engine, or a `vj sync --daemon` already running.
use std::{
    path::PathBuf,
    sync::Mutex,
    time::{Duration, Instant},
};
use tauri::{
    menu::{CheckMenuItem, Menu, MenuItem, PredefinedMenuItem},
    tray::{MouseButton, MouseButtonState, TrayIconBuilder, TrayIconEvent},
    AppHandle, Emitter, Manager, State, Wry,
};
use tauri_plugin_autostart::ManagerExt;
use vj_ipc::{Call, Client, Event, SyncState};

use crate::embedded;

/// How often "synced N min ago" is refreshed.
const TICK: Duration = Duration::from_secs(30);
/// Wait before looking for an engine again.
const RETRY: Duration = Duration::from_secs(5);

#[derive(Default)]
pub struct Tray {
    inner: Mutex<Inner>,
}
#[derive(Default)]
struct Inner {
    vault: Option<PathBuf>,
    follower: Option<tauri::async_runtime::JoinHandle<()>>,
    status: Option<MenuItem<Wry>>,
    /// Unsaved notes in the window; quitting asks the window first.
    unsaved: usize,
}

pub fn init(app: &AppHandle) -> tauri::Result<()> {
    let status = MenuItem::with_id(app, "status", "Not syncing", false, None::<&str>)?;
    let open = MenuItem::with_id(app, "open", "Open vJournal", true, None::<&str>)?;
    let sync = MenuItem::with_id(app, "sync", "Sync now", true, None::<&str>)?;
    let autostart = CheckMenuItem::with_id(
        app,
        "autostart",
        "Start at login",
        true,
        app.autolaunch().is_enabled().unwrap_or(false),
        None::<&str>,
    )?;
    let leave = MenuItem::with_id(app, "quit", "Quit vJournal", true, None::<&str>)?;
    let menu = Menu::with_items(
        app,
        &[
            &status,
            &PredefinedMenuItem::separator(app)?,
            &open,
            &sync,
            &autostart,
            &PredefinedMenuItem::separator(app)?,
            &leave,
        ],
    )?;
    let mut tray = TrayIconBuilder::with_id("main")
        .tooltip("vJournal")
        .menu(&menu)
        .show_menu_on_left_click(false)
        .on_menu_event(move |app, event| match event.id().as_ref() {
            "open" => show(app),
            "sync" => sync_now(app),
            "autostart" => {
                let launcher = app.autolaunch();
                let _ = if launcher.is_enabled().unwrap_or(false) {
                    launcher.disable()
                } else {
                    launcher.enable()
                };
                let _ = autostart.set_checked(launcher.is_enabled().unwrap_or(false));
            }
            "quit" => quit(app),
            _ => {}
        })
        .on_tray_icon_event(|tray, event| {
            if let TrayIconEvent::Click {
                button: MouseButton::Left,
                button_state: MouseButtonState::Up,
                ..
            } = event
            {
                show(tray.app_handle());
            }
        });
    if let Some(icon) = app.default_window_icon() {
        tray = tray.icon(icon.clone());
    }
    tray.build(app)?;
    app.state::<Tray>().inner.lock().unwrap().status = Some(status);
    Ok(())
}

pub fn show(app: &AppHandle) {
    if let Some(window) = app.get_webview_window("main") {
        let _ = window.show();
        let _ = window.unminimize();
        let _ = window.set_focus();
    }
}

/// Quit, unless the window holds unsaved notes: then it asks first.
pub fn quit(app: &AppHandle) {
    let unsaved = app.state::<Tray>().inner.lock().unwrap().unsaved;
    if unsaved > 0 {
        show(app);
        let _ = app.emit_to("main", "quit-requested", unsaved);
    } else {
        exit(app);
    }
}

fn exit(app: &AppHandle) {
    embedded::stop_and_wait(&app.state::<embedded::Embedded>());
    app.exit(0);
}

/// The window confirmed quitting over its unsaved notes.
#[tauri::command]
pub fn quit_app(app: AppHandle) {
    exit(&app);
}

#[tauri::command]
pub fn set_unsaved(count: usize, state: State<'_, Tray>) {
    state.inner.lock().unwrap().unsaved = count;
}

fn sync_now(app: &AppHandle) {
    let Some(vault) = app.state::<Tray>().inner.lock().unwrap().vault.clone() else {
        return show(app);
    };
    tauri::async_runtime::spawn(async move {
        if let Ok(client) = Client::open(vault.join(".vj")) {
            let _ = client.request(Call::SyncNow).await;
        }
    });
}

/// Show the sync state of `vault` from now on.
pub fn watch(app: &AppHandle, vault: PathBuf) {
    let tray = app.state::<Tray>();
    let mut inner = tray.inner.lock().unwrap();
    if inner.vault.as_ref() == Some(&vault) {
        return;
    }
    if let Some(follower) = inner.follower.take() {
        follower.abort();
    }
    inner.vault = Some(vault.clone());
    inner.follower = Some(tauri::async_runtime::spawn(follow(app.clone(), vault)));
}

async fn follow(app: AppHandle, vault: PathBuf) {
    let mut synced: Option<Instant> = None;
    loop {
        if let Ok(client) = Client::open(vault.join(".vj")) {
            if let Ok(mut subscription) = client.events().await {
                // Read on its own task: dropping a half-read frame would
                // desynchronise the stream, and the tick below interrupts.
                let (send, mut events) = tokio::sync::mpsc::channel(16);
                let reader = tauri::async_runtime::spawn(async move {
                    while let Ok(Some(event)) = subscription.next().await {
                        if send.send(event).await.is_err() {
                            break;
                        }
                    }
                });
                // Until the engine reports, go by what is waiting to upload.
                let mut state = match client.status().await {
                    Ok(status) if status.queued > 0 => Some(SyncState::Queued),
                    Ok(_) => Some(SyncState::Idle),
                    Err(_) => None,
                };
                loop {
                    set(&app, &label(&app, state, synced));
                    tokio::select! {
                        event = events.recv() => match event {
                            Some(Event::SyncStatus { state: new }) => {
                                if new == SyncState::Idle {
                                    synced = Some(Instant::now());
                                }
                                state = Some(new);
                            }
                            Some(_) => {}
                            None => break,
                        },
                        _ = tokio::time::sleep(TICK) => {}
                    }
                }
                reader.abort();
            }
        }
        set(&app, &stopped(&app));
        tokio::time::sleep(RETRY).await;
    }
}

/// `None` until the engine has said anything.
fn label(app: &AppHandle, state: Option<SyncState>, synced: Option<Instant>) -> String {
    match state {
        Some(SyncState::Syncing) => "Syncing…".into(),
        Some(SyncState::Queued) => "Changes waiting to sync".into(),
        // The problem is only this app's engine's; a daemon reports its own.
        Some(SyncState::Paused) => match problem(app).filter(|_| embedded::running(&app.state())) {
            Some(problem) => problem,
            None => "Sync paused, retrying soon".into(),
        },
        Some(SyncState::Idle) => match synced.map(|at| at.elapsed().as_secs() / 60) {
            None => "Up to date".into(),
            Some(0) => "Up to date, synced just now".into(),
            Some(1) => "Up to date, synced 1 min ago".into(),
            Some(minutes) if minutes < 120 => format!("Up to date, synced {minutes} min ago"),
            Some(minutes) => format!("Up to date, synced {} h ago", minutes / 60),
        },
        Some(SyncState::Disconnected | SyncState::Unknown) | None => "Sync is on".into(),
    }
}

fn stopped(app: &AppHandle) -> String {
    if embedded::running(&app.state()) {
        return "Starting sync…".into();
    }
    match problem(app) {
        Some(problem) => problem,
        None => "Not syncing: sign in from the window".into(),
    }
}

fn problem(app: &AppHandle) -> Option<String> {
    let problem = embedded::problem(&app.state::<embedded::Embedded>())?;
    // Menu items are one line; keep the first part of long errors.
    let mut short: String = problem.lines().next()?.chars().take(80).collect();
    if short.len() < problem.len() {
        short.push('…');
    }
    Some(short)
}

fn set(app: &AppHandle, text: &str) {
    let tray = app.state::<Tray>();
    if let Some(status) = tray.inner.lock().unwrap().status.as_ref() {
        let _ = status.set_text(text);
    }
    if let Some(icon) = app.tray_by_id("main") {
        let _ = icon.set_tooltip(Some(format!("vJournal: {text}")));
    }
}
