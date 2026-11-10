//! The sync daemon and device login, shared by the `vj` CLI and apps that embed
//! the engine (the Android app has no separate daemon process). Credentials
//! stay in this process; IPC clients never see them.
pub mod auth;
mod daemon;

use anyhow::{bail, Result};
use std::{path::Path, time::Duration};
use vj_api::{ApiError, Client};
use vj_model::DeviceCode;
use vj_sync::Engine;
use vj_vault::Vault;

pub use daemon::{run, status, Notice};

/// Where a vault syncs to: the saved server unless `server` overrides it, and
/// the loopback mock when neither exists.
pub fn server_for(vault: &Path, server: Option<String>) -> Result<String> {
    let state = Vault::open(vault)?.state_dir();
    Ok(server
        .or_else(|| auth::read_config(&state).ok().flatten().map(|c| c.server))
        .unwrap_or_else(|| "http://127.0.0.1:8788".into()))
}

/// A client carrying the saved session, refreshed tokens persisting as they
/// rotate. Credentials are only attached to the exact server they belong to.
pub fn session_client(server: &str, state: &Path, config: Option<&auth::Config>) -> Result<Client> {
    let api = Client::new(server, None)?;
    let Some(config) = config
        .filter(|config| config.server == api.server())
        .cloned()
    else {
        return Ok(api);
    };
    let token = auth::token(state, &config)?;
    let state = state.to_path_buf();
    Ok(api.with_session(
        token,
        std::sync::Arc::new(move |token| {
            auth::update_token(&state, &config, token)
                .map_err(|_| "credential persistence failed".into())
        }),
    ))
}

/// The engine for a vault, signed in as its registered device when it has one.
pub fn open_engine(vault: &Path, server: Option<String>) -> Result<Engine> {
    let state = Vault::open(vault)?.state_dir();
    let config = auth::read_config(&state)?;
    let server = server_for(vault, server)?;
    let api = session_client(&server, &state, config.as_ref())?;
    let name = config
        .as_ref()
        .map(|c| c.device.name.as_str())
        .unwrap_or("device");
    let mut engine = Engine::open(vault, api, name)?;
    if let Some(config) = config.as_ref().filter(|c| c.server == engine.api.server()) {
        engine.set_device(config.device.id);
    }
    Ok(engine)
}

/// Device-code login. `show` gets the code to display (URL + user code); the
/// returned future finishes once the person approves it, or fails when it
/// expires. Dropping the future abandons the login.
pub async fn login(
    vault: &Path,
    server: &str,
    name: &str,
    allow_file_storage: bool,
    show: impl FnOnce(&DeviceCode),
) -> Result<auth::Config> {
    let state = Vault::open(vault)?.state_dir();
    let unauthenticated = Client::new(server, None)?;
    let code = unauthenticated.device_code().await?;
    show(&code);
    let deadline = tokio::time::Instant::now() + Duration::from_secs(code.expires_in.min(1800));
    let mut interval = code.interval.clamp(1, 300);
    let token = loop {
        if tokio::time::Instant::now() >= deadline {
            bail!("device login expired");
        }
        tokio::time::sleep(Duration::from_secs(interval)).await;
        match unauthenticated.poll_token(&code.device_code).await {
            Ok(t) => break t,
            Err(ApiError::AuthorizationPending) => continue,
            // A poll can race the server closing an idle pooled
            // connection; the grant is still pending, so poll again.
            Err(ApiError::Transport(_)) => continue,
            Err(ApiError::SlowDown) => {
                interval = interval.saturating_add(5).min(300);
                continue;
            }
            Err(e) => return Err(e.into()),
        }
    };
    let authenticated = Client::new(server, Some(token.access_token.clone()))?;
    let device = authenticated.register_device(name).await?;
    auth::save(
        &state,
        auth::Config {
            server: authenticated.server(),
            device,
            storage: String::new(),
        },
        &token,
        allow_file_storage,
    )
}
