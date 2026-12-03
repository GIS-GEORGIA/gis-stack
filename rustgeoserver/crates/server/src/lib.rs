//! HTTP layer: application state, router, health endpoints and WMS.

mod wms;

use axum::{extract::State, http::StatusCode, routing::get, Json, Router};
use rgs_core::config::{Config, ServerConfig, SourceConfig};
use rgs_core::{BBox, Crs, Error, Result, Style, VectorProvider};
use rgs_data::{GeoJsonProvider, PostgisProvider};
use std::collections::{BTreeMap, HashMap};
use std::path::Path;
use std::sync::Arc;
use std::time::Duration;
use tokio::sync::Semaphore;
use tower_http::{limit::RequestBodyLimitLayer, timeout::TimeoutLayer, trace::TraceLayer};

pub struct Layer {
    pub name: String,
    pub title: String,
    pub style_name: String,
    pub style: Style,
    pub max_features: usize,
    pub provider: Arc<dyn VectorProvider>,
    pub native_crs: Crs,
    /// Extent in lon/lat (for capabilities), when computable.
    pub geo_bbox: Option<BBox>,
}

impl Layer {
    pub fn new(
        name: &str,
        title: Option<&str>,
        style_name: &str,
        style: Style,
        max_features: usize,
        provider: Arc<dyn VectorProvider>,
    ) -> Result<Layer> {
        let native_crs = provider.native_crs()?;
        let geo_bbox = match provider.metadata().extent {
            Some(e) => native_crs.transform_bbox(&Crs::from_epsg(4326)?, &e).ok(),
            None => None,
        };
        Ok(Layer {
            name: name.into(),
            title: title.unwrap_or(name).into(),
            style_name: style_name.into(),
            style,
            max_features,
            provider,
            native_crs,
            geo_bbox,
        })
    }
}

pub struct AppState {
    pub server: ServerConfig,
    pub layers: BTreeMap<String, Layer>,
    pub public_url: String,
    permits: Semaphore,
}

impl AppState {
    pub fn new(server: ServerConfig, layers: Vec<Layer>) -> AppState {
        let public_url = server
            .public_url
            .clone()
            .unwrap_or_else(|| format!("http://{}:{}", server.host, server.port));
        let permits = Semaphore::new(server.max_concurrent_requests.max(1));
        AppState {
            server,
            layers: layers.into_iter().map(|l| (l.name.clone(), l)).collect(),
            public_url,
            permits,
        }
    }
}

/// Connect all configured sources/layers. File paths are resolved relative
/// to `base_dir` (the config file's directory) and must stay inside it.
pub async fn build_state(cfg: &Config, base_dir: &Path) -> Result<AppState> {
    let mut pools: HashMap<&str, rgs_data::Pool> = HashMap::new();
    let mut layers = Vec::new();
    for lc in &cfg.layers {
        let style = cfg.styles[&lc.style].clone();
        let provider: Arc<dyn VectorProvider> = match &cfg.sources[&lc.source] {
            SourceConfig::Postgis {
                connection_string,
                pool_size,
            } => {
                if !pools.contains_key(lc.source.as_str()) {
                    pools.insert(
                        &lc.source,
                        PostgisProvider::make_pool(connection_string.expose(), *pool_size)?,
                    );
                }
                let pool = pools[lc.source.as_str()].clone();
                Arc::new(
                    PostgisProvider::with_pool(
                        pool,
                        lc.table.as_deref().unwrap_or_default(),
                        lc.geometry_column.as_deref().unwrap_or_default(),
                        lc.srid,
                    )
                    .await?,
                )
            }
            SourceConfig::Geojson { path } => {
                let full = resolve_inside(base_dir, path)?;
                Arc::new(GeoJsonProvider::from_path(&full, lc.srid)?)
            }
        };
        layers.push(Layer::new(
            &lc.name,
            lc.title.as_deref(),
            &lc.style,
            style,
            lc.max_features,
            provider,
        )?);
        tracing::info!(layer = %lc.name, source = %lc.source, "layer registered");
    }
    Ok(AppState::new(cfg.server.clone(), layers))
}

/// Resolve `rel` under `base` and refuse anything that escapes it (path
/// traversal, absolute paths, symlinks pointing outside).
fn resolve_inside(base: &Path, rel: &str) -> Result<std::path::PathBuf> {
    let p = Path::new(rel);
    if p.is_absolute() {
        return Err(Error::Config(
            "data file paths must be relative to the config directory".into(),
        ));
    }
    let base_c = base
        .canonicalize()
        .map_err(|_| Error::Config("config directory not accessible".into()))?;
    let full = base_c
        .join(p)
        .canonicalize()
        .map_err(|_| Error::Config(format!("data file '{rel}' not found")))?;
    if !full.starts_with(&base_c) {
        return Err(Error::Config(format!(
            "data file '{rel}' is outside the config directory"
        )));
    }
    Ok(full)
}

pub fn build_app(state: Arc<AppState>) -> Router {
    let timeout = Duration::from_secs(state.server.request_timeout_secs.max(1));
    Router::new()
        .route("/health", get(health))
        .route("/ready", get(ready))
        .route("/wms", get(wms::handler))
        .layer(TimeoutLayer::with_status_code(
            StatusCode::REQUEST_TIMEOUT,
            timeout,
        ))
        .layer(RequestBodyLimitLayer::new(16 * 1024))
        .layer(TraceLayer::new_for_http())
        .with_state(state)
}

/// Liveness: the process is up and serving.
async fn health() -> Json<serde_json::Value> {
    Json(serde_json::json!({ "status": "ok", "version": env!("CARGO_PKG_VERSION") }))
}

/// Readiness: every data provider answers a ping.
async fn ready(State(s): State<Arc<AppState>>) -> (StatusCode, Json<serde_json::Value>) {
    let mut failing = Vec::new();
    for l in s.layers.values() {
        if l.provider.ping().await.is_err() {
            failing.push(l.name.clone());
        }
    }
    if failing.is_empty() {
        (
            StatusCode::OK,
            Json(serde_json::json!({ "status": "ready", "layers": s.layers.len() })),
        )
    } else {
        (
            StatusCode::SERVICE_UNAVAILABLE,
            Json(serde_json::json!({ "status": "unavailable", "failing_layers": failing })),
        )
    }
}

pub async fn serve(
    state: Arc<AppState>,
    shutdown: impl std::future::Future<Output = ()> + Send + 'static,
) -> std::io::Result<()> {
    let addr = format!("{}:{}", state.server.host, state.server.port);
    let listener = tokio::net::TcpListener::bind(&addr).await?;
    tracing::info!(%addr, "listening");
    axum::serve(listener, build_app(state))
        .with_graceful_shutdown(shutdown)
        .await
}
