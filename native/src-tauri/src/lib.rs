mod attach;
mod embedded;
mod images;
mod telemetry;
#[cfg(desktop)]
mod tray;

use serde::Serialize;
use std::{
    collections::BTreeMap,
    path::PathBuf,
    sync::{
        atomic::{AtomicU64, Ordering},
        Arc,
    },
};
use tauri::{ipc::Channel, Manager, State, WebviewWindow};
use tokio::sync::Mutex;
use vj_ipc::{Call, Client, Event, SyncState};

#[derive(Default)]
struct Subscriptions {
    next: AtomicU64,
    tasks: Arc<Mutex<BTreeMap<String, tauri::async_runtime::JoinHandle<()>>>>,
}
#[derive(Serialize)]
pub(crate) struct Failure {
    code: i32,
    message: String,
}
pub(crate) fn failure(code: i32, message: &str) -> Failure {
    Failure {
        code,
        message: message.into(),
    }
}
fn public_error(error: anyhow::Error) -> Failure {
    if let Some(error) = error.downcast_ref::<vj_ipc::RpcError>() {
        return failure(error.code, &error.message);
    }
    // Never stringify private endpoint structs, capabilities or arbitrary I/O buffers.
    failure(503, "Sync engine unavailable or request failed. Reconnect (on a computer, start vj sync --daemon); keep unsaved buffers.")
}
pub(crate) fn client(window: &WebviewWindow, vault: &str) -> Result<Client, Failure> {
    if window.label() != "main" {
        return Err(failure(403, "Unsupported window"));
    }
    let path = PathBuf::from(vault);
    if !path.is_absolute() {
        return Err(failure(422, "Choose an absolute vault directory"));
    }
    Client::open(path.join(".vj")).map_err(public_error)
}
#[tauri::command]
async fn rpc(
    window: WebviewWindow,
    vault: String,
    call: Call,
) -> Result<serde_json::Value, Failure> {
    if matches!(call, Call::Subscribe) {
        return Err(failure(422, "Use the subscription command"));
    }
    // File paths stay out of the webview: images load through vjfile:.
    if matches!(
        call,
        Call::AttachmentPath { .. } | Call::NewAttachment { .. }
    ) {
        return Err(failure(403, "Not available to the app window"));
    }
    client(&window, &vault)?
        .request(call)
        .await
        .map_err(public_error)
}
#[tauri::command]
async fn subscribe(
    window: WebviewWindow,
    vault: String,
    channel: Channel<Event>,
    state: State<'_, Subscriptions>,
) -> Result<String, Failure> {
    let client = client(&window, &vault)?;
    #[cfg(desktop)]
    tray::watch(window.app_handle(), PathBuf::from(&vault));
    let mut tasks = state.tasks.lock().await;
    if tasks.len() >= 4 {
        return Err(failure(429, "Too many app subscriptions"));
    }
    let mut events = client.events().await.map_err(public_error)?;
    let id = format!("sub-{}", state.next.fetch_add(1, Ordering::Relaxed));
    let completed_id = id.clone();
    let shared = state.tasks.clone();
    let task = tauri::async_runtime::spawn(async move {
        while let Ok(Some(event)) = events.next().await {
            if channel.send(event).is_err() {
                break;
            }
        }
        let _ = channel.send(Event::SyncStatus {
            state: SyncState::Disconnected,
        });
        shared.lock().await.remove(&completed_id);
    });
    tasks.insert(id.clone(), task);
    Ok(id)
}
#[tauri::command]
async fn unsubscribe(id: String, state: State<'_, Subscriptions>) -> Result<(), Failure> {
    // Tauri requires async commands that borrow State to return a Result.
    if let Some(task) = state.tasks.lock().await.remove(&id) {
        task.abort();
    }
    Ok(())
}
/// A web link from a note, in the browser. Only web and mail links: the
/// webview can't ask the computer to open anything else.
#[tauri::command]
fn open_link(window: WebviewWindow, url: String) -> Result<(), Failure> {
    use tauri_plugin_opener::OpenerExt;
    if window.label() != "main" {
        return Err(failure(403, "Unsupported window"));
    }
    let lower = url.to_ascii_lowercase();
    if !(lower.starts_with("https://")
        || lower.starts_with("http://")
        || lower.starts_with("mailto:"))
    {
        return Err(failure(422, "Only web and mail links open from a note"));
    }
    window
        .opener()
        .open_url(url, None::<&str>)
        .map_err(|_| failure(503, "Couldn't open the link"))
}
/// Passed when launched at login: start in the tray, without the window.
#[cfg(desktop)]
const HIDDEN: &str = "--hidden";

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    // Off unless built with VJ_SENTRY_DSN; held until the app exits.
    let _telemetry = telemetry::init();
    let builder = tauri::Builder::default();
    // Computers: one app per person, living in the tray. Launching it again
    // brings back the window instead of starting a second engine.
    #[cfg(desktop)]
    let builder = builder
        .plugin(tauri_plugin_single_instance::init(|app, _, _| {
            tray::show(app)
        }))
        .plugin(tauri_plugin_autostart::init(
            tauri_plugin_autostart::MacosLauncher::LaunchAgent,
            Some(vec![HIDDEN]),
        ))
        .manage(tray::Tray::default());
    builder
        .plugin(tauri_plugin_opener::init())
        .register_asynchronous_uri_scheme_protocol(images::SCHEME, images::handle)
        .manage(Subscriptions::default())
        .manage(embedded::Embedded::default())
        .setup(|app| {
            let handle = app.handle().clone();
            #[cfg(desktop)]
            {
                tray::init(&handle)?;
                if std::env::args().any(|arg| arg == HIDDEN) {
                    if let Some(window) = handle.get_webview_window("main") {
                        window.hide()?;
                    }
                }
            }
            // Signed in on this device: start syncing straight away.
            let _ = embedded::start(&handle, &handle.state::<embedded::Embedded>());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            rpc,
            open_link,
            attach::add_attachment,
            subscribe,
            unsubscribe,
            embedded::embedded_info,
            embedded::embedded_start,
            embedded::embedded_login,
            embedded::embedded_set_folder,
            telemetry::report_ui_error,
            #[cfg(desktop)]
            tray::set_unsaved,
            #[cfg(desktop)]
            tray::quit_app
        ])
        .on_window_event(|window, event| {
            // Closing the window keeps syncing in the tray; Quit is there.
            #[cfg(desktop)]
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                api.prevent_close();
                let _ = window.hide();
            }
            if matches!(event, tauri::WindowEvent::Destroyed) {
                embedded::stop(&window.state::<embedded::Embedded>());
                let tasks = window.state::<Subscriptions>().tasks.clone();
                tauri::async_runtime::spawn(async move {
                    for (_, task) in std::mem::take(&mut *tasks.lock().await) {
                        task.abort();
                    }
                });
            }
        })
        .run(tauri::generate_context!())
        .expect("unable to start vJournal");
}
