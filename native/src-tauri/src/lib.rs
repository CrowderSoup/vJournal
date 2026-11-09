mod embedded;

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
use vj_ipc::{Call, Client, Event};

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
fn client(window: &WebviewWindow, vault: &str) -> Result<Client, Failure> {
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
            state: "disconnected".into(),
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
#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    tauri::Builder::default()
        .plugin(tauri_plugin_opener::init())
        .manage(Subscriptions::default())
        .manage(embedded::Embedded::default())
        .setup(|app| {
            // Signed in on this device: start syncing straight away.
            let handle = app.handle().clone();
            let _ = embedded::start(&handle, &handle.state::<embedded::Embedded>());
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            rpc,
            subscribe,
            unsubscribe,
            embedded::embedded_info,
            embedded::embedded_start,
            embedded::embedded_login
        ])
        .on_window_event(|window, event| {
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
