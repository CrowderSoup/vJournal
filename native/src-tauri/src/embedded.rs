//! The engine inside the app, for phones (no separate daemon process there).
//!
//! The vault lives in the app's private data directory. The engine runs
//! `vj_daemon::run` on its own thread, exactly as `vj sync --daemon` does, and the
//! webview still reaches it only through vj-ipc over the vault's private socket.
//! Login runs here too: the webview sees the user code to type, never a token.
use serde::Serialize;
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

pub fn vault(app: &AppHandle) -> Result<PathBuf, Failure> {
    let dir = app
        .path()
        .app_local_data_dir()
        .map_err(|_| failure(500, "No app data directory"))?
        .join("vault");
    std::fs::create_dir_all(&dir).map_err(|_| failure(500, "Cannot create the vault"))?;
    Ok(dir)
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
    let mut inner = state.inner.lock().unwrap();
    if inner.running.as_ref().is_some_and(|t| !t.is_finished()) {
        return Ok(());
    }
    let (stop, stopped) = tokio::sync::oneshot::channel::<()>();
    let problem = state.problem.clone();
    *problem.lock().unwrap() = None;
    let thread = std::thread::Builder::new()
        .name("vj-engine".into())
        .spawn(move || {
            let report = |message: String| *problem.lock().unwrap() = Some(message);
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
                        vj_daemon::Notice::Paused(error) => report(format!("Sync paused: {error}")),
                        vj_daemon::Notice::Synced(report_) if !report_.skipped.is_empty() => {
                            report(format!(
                                "Skipped {} file(s) this phone can't name",
                                report_.skipped.len()
                            ))
                        }
                        vj_daemon::Notice::Synced(_) => *problem.lock().unwrap() = None,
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
