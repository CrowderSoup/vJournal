mod auth;
mod daemon;
use anyhow::{bail, Result};
use clap::{Parser, Subcommand};
use std::{path::PathBuf, time::Duration};
use vj_api::{ApiError, Client};
use vj_index::Index;
use vj_sync::Engine;
use vj_vault::Vault;
#[derive(Parser)]
#[command(
    version,
    about = "Offline-first vJournal sync client (development preview)"
)]
struct Args {
    #[arg(long, env = "VJ_VAULT", default_value = "./vJournal", global = true)]
    vault: PathBuf,
    #[arg(long, env = "VJ_SERVER", global = true)]
    server: Option<String>,
    #[command(subcommand)]
    command: Command,
}
#[derive(Subcommand)]
enum Command {
    /// Device-code login. Credentials go to the OS keyring unless file fallback is explicitly allowed.
    Login {
        #[arg(long, default_value = "vj-cli")]
        name: String,
        #[arg(long)]
        allow_file_storage: bool,
    },
    /// Synchronize once, or stay running with watcher/SSE/timer wakes.
    Sync {
        #[arg(long)]
        daemon: bool,
        #[arg(long,default_value_t=30,value_parser=clap::value_parser!(u64).range(1..=3600))]
        interval: u64,
    },
    /// Show persisted queue state; --scan refreshes it (requires no other engine running).
    Status {
        #[arg(long)]
        scan: bool,
    },
    /// Show the local conflict-copy inbox.
    Conflicts,
    /// Search the local FTS5 index.
    Search { query: String },
}
#[tokio::main]
async fn main() {
    if let Err(error) = run().await {
        eprintln!("vj: {error}");
        std::process::exit(1);
    }
}
async fn run() -> Result<()> {
    let args = Args::parse();
    let vault = Vault::open(&args.vault)?;
    let state = vault.state_dir();
    let config = auth::read_config(&state)?;
    let server = args
        .server
        .clone()
        .or_else(|| config.as_ref().map(|c| c.server.clone()))
        .unwrap_or_else(|| "http://127.0.0.1:8788".into());
    // Validate URL before loading credentials and never attach one to a different server.
    let unauthenticated = Client::new(&server, None)?;
    let same_server = config
        .as_ref()
        .is_some_and(|c| c.server == unauthenticated.server());
    match args.command {
        Command::Login {
            name,
            allow_file_storage,
        } => {
            let code = unauthenticated.device_code().await?;
            println!(
                "Open {} and enter {}",
                code.verification_uri, code.user_code
            );
            let deadline =
                tokio::time::Instant::now() + Duration::from_secs(code.expires_in.min(1800));
            let mut interval = code.interval.clamp(1, 300);
            let token = loop {
                if tokio::time::Instant::now() >= deadline {
                    bail!("device login expired");
                }
                tokio::time::sleep(Duration::from_secs(interval)).await;
                match unauthenticated.poll_token(&code.device_code).await {
                    Ok(t) => break t,
                    Err(ApiError::AuthorizationPending) => continue,
                    Err(ApiError::SlowDown) => {
                        interval = interval.saturating_add(5).min(300);
                        continue;
                    }
                    Err(e) => return Err(e.into()),
                }
            };
            let authenticated = Client::new(&server, Some(token.access_token.clone()))?;
            let device = authenticated.register_device(&name).await?;
            let config = auth::save(
                &state,
                auth::Config {
                    server: authenticated.server(),
                    device,
                    storage: String::new(),
                },
                &token,
                allow_file_storage,
            )?;
            println!(
                "Logged in; registered device {}. Credential storage: {}",
                config.device.name, config.storage
            );
        }
        Command::Sync { daemon, interval } => {
            let mut api = Client::new(&server, None)?;
            if same_server {
                let config = config.as_ref().unwrap().clone();
                let token = auth::token(&state, &config)?;
                let state = state.clone();
                api = api.with_session(
                    token,
                    std::sync::Arc::new(move |token| {
                        auth::update_token(&state, &config, token)
                            .map_err(|_| "credential persistence failed".into())
                    }),
                );
            }
            let name = config
                .as_ref()
                .map(|c| c.device.name.as_str())
                .unwrap_or("device");
            let mut engine = Engine::open(&args.vault, api, name)?;
            if !daemon {
                print_report(engine.sync_once().await?);
                return Ok(());
            }
            daemon::run(&mut engine, interval).await?;
        }
        Command::Status { scan: true } => {
            let mut e = Engine::open(&args.vault, unauthenticated, "status")?;
            e.scan()?;
            print_status(&e.index)?;
        }
        command => {
            let db = Index::open(state.join("index.sqlite"))?;
            match command {
                Command::Status { scan: false } => print_status(&db)?,
                Command::Conflicts => {
                    for (path, id) in db.conflicts()? {
                        println!("{path}\tconflict_of={id}");
                    }
                }
                Command::Search { query } => {
                    for (id, title) in db.search(&query)? {
                        println!(
                            "{id}\t{title}\t{}",
                            db.get(&id)?.map(|f| f.meta.path).unwrap_or_default()
                        );
                    }
                }
                _ => unreachable!(),
            }
        }
    }
    Ok(())
}
fn print_status(index: &Index) -> Result<()> {
    let files = index.all()?;
    println!(
        "cursor={} files={} queued={} conflicts={}",
        index.cursor()?,
        files.len(),
        files.iter().filter(|f| f.state.is_queued()).count(),
        index.conflicts()?.len()
    );
    for file in files {
        println!(
            "{}\trev={}\t{}",
            file.state.as_str(),
            file.meta.revision,
            file.meta.path
        );
    }
    Ok(())
}
fn print_report(r: vj_sync::SyncReport) {
    println!(
        "cursor={} pulled={} pushed={} conflicts={} snapshot={}",
        r.cursor, r.pulled, r.pushed, r.conflicts, r.snapshot
    );
}
