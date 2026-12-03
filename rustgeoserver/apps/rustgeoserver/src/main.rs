use anyhow::{Context, Result};
use clap::Parser;
use rgs_core::config::Config;
use std::io::{Read, Write};
use std::net::{TcpStream, ToSocketAddrs};
use std::path::PathBuf;
use std::sync::Arc;
use std::time::Duration;
use tracing_subscriber::EnvFilter;

#[derive(Parser)]
#[command(
    version,
    about = "RustGeoServer: a Rust-native geospatial server (WMS GetMap MVP)"
)]
struct Args {
    /// Path to the YAML configuration file.
    #[arg(short, long, default_value = "rustgeoserver.yaml")]
    config: PathBuf,
    /// Emit logs as JSON lines.
    #[arg(long)]
    log_json: bool,
    /// Probe `GET /health` on a running server (host:port) and exit 0 / 1.
    /// For container health checks: the runtime image needs no curl.
    #[arg(long, value_name = "ADDR")]
    healthcheck: Option<String>,
    /// Validate the configuration, connect to sources, then exit.
    #[arg(long)]
    check: bool,
}

#[tokio::main]
async fn main() -> Result<()> {
    let args = Args::parse();
    if let Some(addr) = &args.healthcheck {
        return healthcheck(addr);
    }
    let filter = EnvFilter::try_from_default_env()
        .unwrap_or_else(|_| EnvFilter::new("info,tower_http=info"));
    if args.log_json {
        tracing_subscriber::fmt()
            .json()
            .with_env_filter(filter)
            .init();
    } else {
        // Colour codes only for a person at a terminal: the journal and container logs keep plain text.
        tracing_subscriber::fmt()
            .with_env_filter(filter)
            .with_ansi(std::io::IsTerminal::is_terminal(&std::io::stdout()))
            .init();
    }

    let text = std::fs::read_to_string(&args.config)
        .with_context(|| format!("cannot read config file {}", args.config.display()))?;
    let cfg =
        Config::from_yaml(&text, &|k| std::env::var(k).ok()).context("configuration error")?;
    let base = args
        .config
        .parent()
        .filter(|p| !p.as_os_str().is_empty())
        .map(|p| p.to_path_buf())
        .unwrap_or_else(|| PathBuf::from("."));
    let state = Arc::new(
        rgs_server::build_state(&cfg, &base)
            .await
            .context("failed to initialise layers")?,
    );
    if args.check {
        println!("configuration OK: {} layer(s)", state.layers.len());
        return Ok(());
    }
    rgs_server::serve(state, async {
        shutdown_signal().await;
        tracing::info!("shutting down");
    })
    .await
    .context("server error")?;
    Ok(())
}

/// Ctrl-C, or SIGTERM as sent by `docker stop` and systemd.
async fn shutdown_signal() {
    #[cfg(unix)]
    {
        use tokio::signal::unix::{signal, SignalKind};
        if let Ok(mut term) = signal(SignalKind::terminate()) {
            tokio::select! {
                _ = tokio::signal::ctrl_c() => {}
                _ = term.recv() => {}
            }
            return;
        }
    }
    let _ = tokio::signal::ctrl_c().await;
}

fn healthcheck(addr: &str) -> Result<()> {
    let timeout = Duration::from_secs(3);
    let sock = addr
        .to_socket_addrs()?
        .next()
        .context("address resolves to nothing")?;
    let mut s = TcpStream::connect_timeout(&sock, timeout)?;
    s.set_read_timeout(Some(timeout))?;
    s.set_write_timeout(Some(timeout))?;
    s.write_all(
        b"GET /health HTTP/1.1
Host: localhost
Connection: close

",
    )?;
    let mut reply = String::new();
    s.take(4096).read_to_string(&mut reply)?;
    anyhow::ensure!(reply.starts_with("HTTP/1.1 200"), "unhealthy");
    Ok(())
}
