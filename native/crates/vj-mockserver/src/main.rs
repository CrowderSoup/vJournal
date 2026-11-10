use anyhow::{bail, Result};
use vj_mockserver::MockServer;
use vj_model::Kind;
#[tokio::main]
async fn main() -> Result<()> {
    let address: std::net::SocketAddr = std::env::var("VJ_MOCK_ADDR")
        .unwrap_or_else(|_| "127.0.0.1:8788".into())
        .parse()?;
    if !address.ip().is_loopback() {
        bail!("mock server may only bind a loopback interface");
    }
    let server = MockServer::new();
    server.seed("Welcome.md",Kind::Note,b"---\ntitle: Welcome to vJournal\n---\nEdit this file locally and run vj sync again. [[Shopping]] #getting-started\n");
    server.seed(
        "Shopping.list",
        Kind::List,
        b"---\ntype: list\ntitle: Shopping\n---\n\n## Groceries\n- [ ] Milk ^milk01\n- [ ] Eggs ^eggs01\n",
    );
    let listener = tokio::net::TcpListener::bind(address).await?;
    println!("Development mock server: http://{address} (in-memory; no real authentication)");
    axum::serve(listener, server.router())
        .with_graceful_shutdown(async {
            let _ = tokio::signal::ctrl_c().await;
        })
        .await?;
    Ok(())
}
