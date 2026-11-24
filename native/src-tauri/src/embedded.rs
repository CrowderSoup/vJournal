//! The engine inside the app: phones always (no separate daemon process
//! there), computers when signed in here, so syncing continues from the tray.
//!
//! Phones keep the vault in the app's private data directory; computers sync a
//! folder the person picks, so other editors see the files. The engine runs
//! `vj_daemon::run` on its own thread, exactly as `vj sync --daemon` does, and the
//! webview still reaches it only through vj-ipc over the vault's private socket.
//! Login runs here too: the webview sees the user code to type, never a token.
use serde::{Deserialize, Serialize};
use std::{
    path::PathBuf,
    sync::{Arc, Mutex},
};
use tauri::{ipc::Channel, AppHandle, Manager, State};
use tauri_plugin_opener::OpenerExt;

use crate::{failure, Failure};

/// Seconds between timer syncs; edits and server nudges wake it sooner.
const INTERVAL: u64 = 300;

#[derive(Default)]
pub struct Embedded {
    inner: Mutex<Inner>,
    problem: Arc<Mutex<Option<String>>>,
    paused: Arc<Mutex<Option<String>>>,
}
#[derive(Default)]
struct Inner {
    stop: Option<tokio::sync::oneshot::Sender<()>>,
    running: Option<std::thread::JoinHandle<()>>,
    login: Option<std::thread::JoinHandle<()>>,
}

#[derive(Serialize)]
pub struct Info {
    vault: String,
    signed_in: bool,
    server: Option<String>,
    running: bool,
    /// The last reason the engine stopped or paused, for the UI to show.
    problem: Option<String>,
    /// Why the last sync failed, while the engine waits to retry it; cleared
    /// by the next sync that goes through. The engine's own error text.
    paused: Option<String>,
    mobile: bool,
}

#[derive(Clone, Serialize)]
#[serde(tag = "step", rename_all = "snake_case")]
pub enum LoginStep {
    Code {
        user_code: String,
        verification_uri: String,
    },
    Done,
    Failed {
        message: String,
    },
}

/// Computer-only: the folder picked at sign-in.
#[derive(Default, Serialize, Deserialize)]
struct Settings {
    vault: Option<PathBuf>,
}

fn settings_path(app: &AppHandle) -> Result<PathBuf, Failure> {
    Ok(app
        .path()
        .app_config_dir()
        .map_err(|_| failure(500, "No app config directory"))?
        .join("settings.json"))
}

/// Where the engine syncs. Not created until sign-in or start.
pub fn vault(app: &AppHandle) -> Result<PathBuf, Failure> {
    if cfg!(mobile) {
        return Ok(app
            .path()
            .app_local_data_dir()
            .map_err(|_| failure(500, "No app data directory"))?
            .join("vault"));
    }
    let chosen = std::fs::read(settings_path(app)?)
        .ok()
        .and_then(|data| serde_json::from_slice::<Settings>(&data).ok())
        .and_then(|settings| settings.vault);
    match chosen {
        Some(dir) => Ok(dir),
        None => Ok(app
            .path()
            .home_dir()
            .map_err(|_| failure(500, "No home directory"))?
            .join("vJournal")),
    }
}

fn create(dir: &std::path::Path) -> Result<(), Failure> {
    std::fs::create_dir_all(dir).map_err(|_| failure(500, "Cannot create the vault folder"))
}

fn config(vault: &std::path::Path) -> Option<vj_daemon::auth::Config> {
    vj_daemon::auth::read_config(&vault.join(".vj"))
        .ok()
        .flatten()
}

#[tauri::command]
pub fn embedded_info(app: AppHandle, state: State<'_, Embedded>) -> Result<Info, Failure> {
    let vault = vault(&app)?;
    let config = config(&vault);
    let inner = state.inner.lock().unwrap();
    Ok(Info {
        vault: vault.to_string_lossy().into_owned(),
        signed_in: config.is_some(),
        server: config.map(|c| c.server),
        running: inner.running.as_ref().is_some_and(|t| !t.is_finished()),
        problem: state.problem.lock().unwrap().clone(),
        paused: state.paused.lock().unwrap().clone(),
        mobile: cfg!(mobile),
    })
}

/// Start the engine if signed in and not already running.
#[tauri::command]
pub fn embedded_start(app: AppHandle, state: State<'_, Embedded>) -> Result<(), Failure> {
    start(&app, &state)
}

pub fn start(app: &AppHandle, state: &Embedded) -> Result<(), Failure> {
    let vault = vault(app)?;
    if config(&vault).is_none() {
        return Err(failure(401, "Sign in first"));
    }
    create(&vault)?;
    // The tray shows this vault even when a `vj sync --daemon` owns it instead.
    #[cfg(desktop)]
    crate::tray::watch(app, vault.clone());
    let mut inner = state.inner.lock().unwrap();
    if inner.running.as_ref().is_some_and(|t| !t.is_finished()) {
        return Ok(());
    }
    let (stop, stopped) = tokio::sync::oneshot::channel::<()>();
    let problem = state.problem.clone();
    *problem.lock().unwrap() = None;
    let paused = state.paused.clone();
    *paused.lock().unwrap() = None;
    let thread = std::thread::Builder::new()
        .name("vj-engine".into())
        .spawn(move || {
            let report = |message: String| *problem.lock().unwrap() = Some(message);
            let failures = std::cell::RefCell::new(crate::telemetry::SyncFailures::default());
            let passes = std::cell::RefCell::new(crate::telemetry::SyncPasses::default());
            let runtime = match tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
            {
                Ok(runtime) => runtime,
                Err(_) => return report("Could not start the sync engine".into()),
            };
            let result = runtime.block_on(async {
                let mut engine = vj_daemon::open_engine(&vault, None)?;
                vj_daemon::run(
                    &mut engine,
                    INTERVAL,
                    async {
                        let _ = stopped.await;
                    },
                    |notice| match notice {
                        vj_daemon::Notice::Syncing => passes.borrow_mut().started(),
                        vj_daemon::Notice::Paused(error) => {
                            passes.borrow_mut().failed();
                            *paused.lock().unwrap() = Some(error.clone());
                            report(format!("Sync paused: {error}"));
                            crate::telemetry::sync_failed(&mut failures.borrow_mut(), &error);
                        }
                        vj_daemon::Notice::Synced(report_) => {
                            passes.borrow_mut().synced(&crate::telemetry::PassCounts {
                                pulled: report_.pulled,
                                pushed: report_.pushed,
                                conflicts: report_.conflicts,
                                snapshot: report_.snapshot,
                                skipped: report_.skipped.len(),
                            });
                            failures.borrow_mut().synced();
                            *paused.lock().unwrap() = None;
                            if report_.skipped.is_empty() {
                                *problem.lock().unwrap() = None;
                            } else {
                                report(format!(
                                    "Skipped {} file(s) this phone can't name",
                                    report_.skipped.len()
                                ));
                            }
                        }
                        vj_daemon::Notice::WatcherUnavailable => {}
                    },
                )
                .await
            });
            if let Err(error) = result {
                report(format!("{error:#}"));
            }
        })
        .map_err(|_| failure(500, "Could not start the sync engine"))?;
    inner.stop = Some(stop);
    inner.running = Some(thread);
    Ok(())
}

pub fn stop(state: &Embedded) {
    let mut inner = state.inner.lock().unwrap();
    if let Some(stop) = inner.stop.take() {
        let _ = stop.send(());
    }
}

pub fn running(state: &Embedded) -> bool {
    let inner = state.inner.lock().unwrap();
    inner.running.as_ref().is_some_and(|t| !t.is_finished())
}

pub fn problem(state: &Embedded) -> Option<String> {
    state.problem.lock().unwrap().clone()
}

/// Stop the engine and wait for it to let go of the vault.
pub fn stop_and_wait(state: &Embedded) {
    stop(state);
    let running = state.inner.lock().unwrap().running.take();
    if let Some(thread) = running {
        let _ = thread.join();
    }
}

/// Computers: sync `folder` from now on. A folder already signed in (by an
/// earlier sign-in or `vj login`) starts syncing straight away.
#[tauri::command]
pub fn embedded_set_folder(
    app: AppHandle,
    state: State<'_, Embedded>,
    folder: String,
) -> Result<Info, Failure> {
    if cfg!(mobile) {
        return Err(failure(422, "This device keeps its notes in the app"));
    }
    let folder = folder.trim();
    let dir = match folder.strip_prefix("~/") {
        Some(rest) => app
            .path()
            .home_dir()
            .map_err(|_| failure(500, "No home directory"))?
            .join(rest),
        None => PathBuf::from(folder),
    };
    if !dir.is_absolute() {
        return Err(failure(422, "Choose a full folder path, like ~/vJournal"));
    }
    if dir != vault(&app)? {
        if state
            .inner
            .lock()
            .unwrap()
            .login
            .as_ref()
            .is_some_and(|t| !t.is_finished())
        {
            return Err(failure(409, "A sign-in is already waiting for approval"));
        }
        stop_and_wait(&state);
        let path = settings_path(&app)?;
        if let Some(parent) = path.parent() {
            create(parent)?;
        }
        let settings = serde_json::to_vec_pretty(&Settings {
            vault: Some(dir.clone()),
        })
        .map_err(|_| failure(500, "Cannot save settings"))?;
        std::fs::write(&path, settings).map_err(|_| failure(500, "Cannot save settings"))?;
    }
    create(&dir)?;
    if config(&dir).is_some() {
        let _ = start(&app, &state);
    }
    embedded_info(app, state)
}

/// Device-code login against `server`. Streams the code to show, opens the
/// approval page in the browser, then reports done (and starts syncing) or why
/// it failed.
#[tauri::command]
pub fn embedded_login(
    app: AppHandle,
    state: State<'_, Embedded>,
    server: String,
    name: String,
    channel: Channel<LoginStep>,
) -> Result<(), Failure> {
    let server = server.trim().trim_end_matches('/').to_string();
    let url = url_ok(&server).ok_or_else(|| failure(422, "Use an https:// server address"))?;
    let name = name.trim().to_string();
    if name.is_empty() || name.len() > 100 {
        return Err(failure(422, "Name this device (1-100 characters)"));
    }
    let vault = vault(&app)?;
    create(&vault)?;
    let mut inner = state.inner.lock().unwrap();
    if inner.login.as_ref().is_some_and(|t| !t.is_finished()) {
        return Err(failure(409, "A sign-in is already waiting for approval"));
    }
    let handle = app.clone();
    let thread = std::thread::Builder::new()
        .name("vj-login".into())
        .spawn(move || {
            let step = match tokio::runtime::Builder::new_current_thread()
                .enable_all()
                .build()
            {
                Err(_) => LoginStep::Failed {
                    message: "Could not start sign-in".into(),
                },
                Ok(runtime) => runtime.block_on(async {
                    let opener = handle.clone();
                    let result = vj_daemon::login(&vault, &url, &name, true, |code| {
                        let _ = channel.send(LoginStep::Code {
                            user_code: code.user_code.clone(),
                            verification_uri: code.verification_uri.clone(),
                        });
                        let _ = opener
                            .opener()
                            .open_url(&code.verification_uri, None::<&str>);
                    })
                    .await;
                    match result {
                        Ok(_) => LoginStep::Done,
                        Err(error) => LoginStep::Failed {
                            message: format!("{error:#}"),
                        },
                    }
                }),
            };
            if matches!(step, LoginStep::Done) {
                let state = handle.state::<Embedded>();
                if let Err(error) = start(&handle, &state) {
                    *state.problem.lock().unwrap() = Some(error.message);
                }
            }
            let _ = channel.send(step);
        })
        .map_err(|_| failure(500, "Could not start sign-in"))?;
    inner.login = Some(thread);
    Ok(())
}

/// https only, except plain http to this machine for local testing.
fn url_ok(server: &str) -> Option<String> {
    let loopback = ["http://127.0.0.1", "http://localhost", "http://[::1]"]
        .iter()
        .any(|p| server.starts_with(p));
    (server.starts_with("https://") || loopback).then(|| server.to_string())
}
