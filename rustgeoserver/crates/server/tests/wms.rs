//! End-to-end WMS tests driving the real router (no network sockets).

use axum::{
    body::Body,
    http::{Request, StatusCode},
    Router,
};
use http_body_util::BodyExt;
use rgs_core::config::ServerConfig;
use rgs_core::{Color, Style};
use rgs_data::GeoJsonProvider;
use rgs_server::{build_app, AppState, Layer};
use std::sync::Arc;
use tower::ServiceExt;

// One big square covering lon 10..20, lat 40..50.
const SQUARE: &str =
    r#"{"type":"Polygon","coordinates":[[[10,40],[20,40],[20,50],[10,50],[10,40]]]}"#;

fn app(max_dim: u32) -> Router {
    let provider = GeoJsonProvider::from_str(SQUARE, 4326).unwrap();
    let style = Style {
        fill: Color::parse("#ff0000").unwrap(),
        stroke_width: 0.0,
        ..Style::default()
    };
    let layer = Layer::new(
        "demo:square",
        Some("Square & <co>"),
        "default",
        style,
        1000,
        Arc::new(provider),
    )
    .unwrap();
    let cfg = ServerConfig {
        max_image_dimension: max_dim,
        ..ServerConfig::default()
    };
    build_app(Arc::new(AppState::new(cfg, vec![layer])))
}

async fn get(app: &Router, uri: &str) -> (StatusCode, String, Vec<u8>) {
    let r = app
        .clone()
        .oneshot(Request::builder().uri(uri).body(Body::empty()).unwrap())
        .await
        .unwrap();
    let status = r.status();
    let ct = r
        .headers()
        .get("content-type")
        .map(|v| v.to_str().unwrap().to_string())
        .unwrap_or_default();
    let body = r.into_body().collect().await.unwrap().to_bytes().to_vec();
    (status, ct, body)
}

fn pixel(png: &[u8], x: u32, y: u32) -> [u8; 4] {
    let pm = tiny_skia::Pixmap::decode_png(png).expect("valid PNG");
    let p = pm.pixel(x, y).unwrap();
    [p.red(), p.green(), p.blue(), p.alpha()]
}

const BASE: &str = "/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS=demo:square&STYLES=&FORMAT=image/png&WIDTH=100&HEIGHT=100";

#[tokio::test]
async fn health_and_ready() {
    let a = app(4096);
    let (s, _, b) = get(&a, "/health").await;
    assert_eq!(s, StatusCode::OK);
    let health = String::from_utf8(b).unwrap();
    assert!(health.contains(r#""status":"ok""#), "{health}");
    assert!(health.contains(env!("CARGO_PKG_VERSION")), "{health}");
    assert_eq!(get(&a, "/ready").await.0, StatusCode::OK);
}

#[tokio::test]
async fn capabilities_lists_layer_with_escaping() {
    let (s, ct, b) = get(&app(4096), "/wms?service=wms&request=GetCapabilities").await;
    let xml = String::from_utf8(b).unwrap();
    assert_eq!(s, StatusCode::OK);
    assert!(ct.starts_with("text/xml"));
    assert!(xml.contains("<WMS_Capabilities version=\"1.3.0\""));
    assert!(xml.contains("<Name>demo:square</Name>"));
    assert!(xml.contains("Square &amp; &lt;co&gt;"));
    assert!(xml.contains("<westBoundLongitude>10</westBoundLongitude>"));
    // EPSG:4326 BoundingBox must be lat/lon ordered in 1.3.0.
    assert!(
        xml.contains("CRS=\"EPSG:4326\" minx=\"40\" miny=\"10\" maxx=\"50\" maxy=\"20\""),
        "{xml}"
    );
}

#[tokio::test]
async fn getmap_epsg4326_uses_latlon_axis_order() {
    // Map covers lat 30..60, lon 0..30 -> square occupies x in [1/3,2/3], y in [1/3,2/3].
    let (s, ct, png) = get(&app(4096), &format!("{BASE}&CRS=EPSG:4326&BBOX=30,0,60,30")).await;
    assert_eq!((s, ct.as_str()), (StatusCode::OK, "image/png"));
    assert_eq!(pixel(&png, 50, 50), [255, 0, 0, 255]);
    assert_eq!(pixel(&png, 10, 10), [255, 255, 255, 255]);
    // Wrong (lon/lat) reading of the same numbers would be a different region entirely.
    let (_, _, png2) = get(&app(4096), &format!("{BASE}&CRS=EPSG:4326&BBOX=0,30,30,60")).await;
    assert_eq!(pixel(&png2, 50, 50), [255, 255, 255, 255]);
}

#[tokio::test]
async fn getmap_crs84_uses_lonlat_axis_order() {
    let (s, _, png) = get(&app(4096), &format!("{BASE}&CRS=CRS:84&BBOX=0,30,30,60")).await;
    assert_eq!(s, StatusCode::OK);
    assert_eq!(pixel(&png, 50, 50), [255, 0, 0, 255]);
    assert_eq!(pixel(&png, 10, 10), [255, 255, 255, 255]);
}

#[tokio::test]
async fn getmap_reprojects_to_web_mercator() {
    // lon/lat 0..30 x 30..60 in EPSG:3857 metres.
    let bbox = "0,3503549.84,3339584.72,8399737.89";
    let (s, _, png) = get(&app(4096), &format!("{BASE}&CRS=EPSG:3857&BBOX={bbox}")).await;
    assert_eq!(s, StatusCode::OK);
    assert_eq!(pixel(&png, 50, 55), [255, 0, 0, 255]);
    assert_eq!(pixel(&png, 5, 5), [255, 255, 255, 255]);
}

#[tokio::test]
async fn transparent_background() {
    let (_, _, png) = get(
        &app(4096),
        &format!("{BASE}&CRS=CRS:84&BBOX=0,30,30,60&TRANSPARENT=TRUE"),
    )
    .await;
    assert_eq!(pixel(&png, 5, 5)[3], 0);
    assert_eq!(pixel(&png, 50, 50), [255, 0, 0, 255]);
}

async fn expect_exception(app: &Router, uri: &str, status: StatusCode, code: &str) {
    let (s, ct, b) = get(app, uri).await;
    let body = String::from_utf8_lossy(&b).to_string();
    assert_eq!(s, status, "{uri}: {body}");
    assert!(ct.starts_with("text/xml"), "{uri}");
    assert!(body.contains(&format!("code=\"{code}\"")), "{uri}: {body}");
}

#[tokio::test]
async fn errors_are_explicit_not_silent() {
    let a = app(512);
    let ok = format!("{BASE}&CRS=CRS:84&BBOX=0,30,30,60");
    let b = StatusCode::BAD_REQUEST;
    expect_exception(&a, "/wms?REQUEST=GetMap", b, "MissingParameterValue").await;
    expect_exception(
        &a,
        "/wms?SERVICE=WFS&REQUEST=GetCapabilities",
        b,
        "InvalidParameterValue",
    )
    .await;
    expect_exception(
        &a,
        "/wms?SERVICE=WMS&REQUEST=GetFeatureInfo",
        b,
        "OperationNotSupported",
    )
    .await;
    expect_exception(
        &a,
        &ok.replace("VERSION=1.3.0", "VERSION=1.1.1"),
        b,
        "InvalidParameterValue",
    )
    .await;
    expect_exception(&a, &ok.replace("demo:square", "nope"), b, "LayerNotDefined").await;
    expect_exception(
        &a,
        &ok.replace("STYLES=", "STYLES=fancy"),
        b,
        "StyleNotDefined",
    )
    .await;
    expect_exception(&a, &ok.replace("CRS:84", "EPSG:99999"), b, "InvalidCRS").await;
    expect_exception(
        &a,
        &ok.replace("image/png", "image/jpeg"),
        b,
        "InvalidFormat",
    )
    .await;
    expect_exception(
        &a,
        &ok.replace("BBOX=0,30,30,60", "BBOX=30,0,0,30"),
        b,
        "InvalidParameterValue",
    )
    .await;
    expect_exception(
        &a,
        &ok.replace("BBOX=0,30,30,60", "BBOX=a,b,c,d"),
        b,
        "InvalidParameterValue",
    )
    .await;
    expect_exception(
        &a,
        &ok.replace("WIDTH=100", "WIDTH=100000"),
        b,
        "InvalidParameterValue",
    )
    .await;
    expect_exception(
        &a,
        &ok.replace("WIDTH=100", "WIDTH=0"),
        b,
        "InvalidParameterValue",
    )
    .await;
    expect_exception(&a, &format!("{ok}&BGCOLOR=red"), b, "InvalidParameterValue").await;
}

#[tokio::test]
async fn exception_message_is_xml_escaped() {
    let (_, _, b) = get(&app(4096), "/wms?SERVICE=WMS&REQUEST=%3Cscript%3E").await;
    let body = String::from_utf8(b).unwrap();
    assert!(!body.contains("<script>") && body.contains("&lt;script&gt;"));
}
