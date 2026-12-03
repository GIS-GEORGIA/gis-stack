//! OGC WMS 1.3.0: GetCapabilities and GetMap (image/png only).

use crate::{AppState, Layer};
use axum::{
    extract::{Query, State},
    http::{header, StatusCode},
    response::{IntoResponse, Response},
};
use rgs_core::{BBox, Color, Crs, Error};
use rgs_render::{MapRequest, RenderLayer};
use std::collections::HashMap;
use std::sync::Arc;

struct WmsError {
    status: StatusCode,
    code: &'static str,
    message: String,
}

fn err(status: StatusCode, code: &'static str, message: impl Into<String>) -> WmsError {
    WmsError {
        status,
        code,
        message: message.into(),
    }
}
fn invalid(code: &'static str, message: impl Into<String>) -> WmsError {
    err(StatusCode::BAD_REQUEST, code, message)
}

impl IntoResponse for WmsError {
    fn into_response(self) -> Response {
        let body = format!(
            "<?xml version=\"1.0\" encoding=\"UTF-8\"?>\n<ServiceExceptionReport version=\"1.3.0\" xmlns=\"http://www.opengis.net/ogc\">\n  <ServiceException code=\"{}\">{}</ServiceException>\n</ServiceExceptionReport>\n",
            self.code,
            xml_escape(&self.message)
        );
        (
            self.status,
            [(header::CONTENT_TYPE, "text/xml; charset=utf-8")],
            body,
        )
            .into_response()
    }
}

fn xml_escape(s: &str) -> String {
    s.chars()
        .map(|c| match c {
            '&' => "&amp;".to_string(),
            '<' => "&lt;".to_string(),
            '>' => "&gt;".to_string(),
            '"' => "&quot;".to_string(),
            '\'' => "&apos;".to_string(),
            c if c.is_control() && c != '\n' && c != '\t' => String::new(),
            c => c.to_string(),
        })
        .collect()
}

pub async fn handler(
    State(state): State<Arc<AppState>>,
    Query(raw): Query<HashMap<String, String>>,
) -> Response {
    // WMS parameter names are case-insensitive.
    let p: HashMap<String, String> = raw
        .into_iter()
        .map(|(k, v)| (k.to_ascii_uppercase(), v))
        .collect();
    let _permit = match state.permits.try_acquire() {
        Ok(permit) => permit,
        Err(_) => {
            return err(
                StatusCode::SERVICE_UNAVAILABLE,
                "NoApplicableCode",
                "server busy",
            )
            .into_response()
        }
    };
    match dispatch(&state, &p).await {
        Ok(r) => r,
        Err(e) => e.into_response(),
    }
}

async fn dispatch(
    state: &Arc<AppState>,
    p: &HashMap<String, String>,
) -> Result<Response, WmsError> {
    match p.get("SERVICE").map(|s| s.to_ascii_uppercase()).as_deref() {
        Some("WMS") => {}
        Some(_) => return Err(invalid("InvalidParameterValue", "SERVICE must be WMS")),
        None => {
            return Err(invalid(
                "MissingParameterValue",
                "SERVICE parameter is required",
            ))
        }
    }
    let request = p
        .get("REQUEST")
        .ok_or_else(|| invalid("MissingParameterValue", "REQUEST parameter is required"))?;
    match request.to_ascii_lowercase().as_str() {
        "getcapabilities" => Ok(capabilities(state)),
        "getmap" => get_map(state, p).await,
        _ => Err(invalid(
            "OperationNotSupported",
            format!(
                "REQUEST '{}' is not supported (GetCapabilities, GetMap)",
                request.chars().take(40).collect::<String>()
            ),
        )),
    }
}

/// CRSs advertised for every layer (in addition to the layer's native CRS).
const ADVERTISED_CRS: [&str; 3] = ["EPSG:4326", "CRS:84", "EPSG:3857"];

fn capabilities(state: &AppState) -> Response {
    let url = xml_escape(&state.public_url);
    let mut x = String::new();
    x.push_str(r#"<?xml version="1.0" encoding="UTF-8"?>
<WMS_Capabilities version="1.3.0" xmlns="http://www.opengis.net/wms" xmlns:xlink="http://www.w3.org/1999/xlink" xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" xsi:schemaLocation="http://www.opengis.net/wms http://schemas.opengis.net/wms/1.3.0/capabilities_1_3_0.xsd">
<Service><Name>WMS</Name><Title>RustGeoServer WMS</Title>
"#);
    x.push_str(&format!(
        "<OnlineResource xlink:type=\"simple\" xlink:href=\"{url}/wms\"/></Service>\n"
    ));
    x.push_str("<Capability><Request>\n");
    for (op, fmt) in [("GetCapabilities", "text/xml"), ("GetMap", "image/png")] {
        x.push_str(&format!(
            "<{op}><Format>{fmt}</Format><DCPType><HTTP><Get><OnlineResource xlink:type=\"simple\" xlink:href=\"{url}/wms?\"/></Get></HTTP></DCPType></{op}>\n"
        ));
    }
    x.push_str("</Request><Exception><Format>XML</Format></Exception>\n<Layer><Title>RustGeoServer layers</Title>\n");
    for c in ADVERTISED_CRS {
        x.push_str(&format!("<CRS>{c}</CRS>"));
    }
    x.push_str("<EX_GeographicBoundingBox><westBoundLongitude>-180</westBoundLongitude><eastBoundLongitude>180</eastBoundLongitude><southBoundLatitude>-90</southBoundLatitude><northBoundLatitude>90</northBoundLatitude></EX_GeographicBoundingBox>\n");
    for l in state.layers.values() {
        x.push_str(&layer_xml(l));
    }
    x.push_str("</Layer></Capability></WMS_Capabilities>\n");
    ([(header::CONTENT_TYPE, "text/xml; charset=utf-8")], x).into_response()
}

fn layer_xml(l: &Layer) -> String {
    let mut x = format!(
        "<Layer queryable=\"0\"><Name>{}</Name><Title>{}</Title>",
        xml_escape(&l.name),
        xml_escape(&l.title)
    );
    if !ADVERTISED_CRS.contains(&l.native_crs.label()) {
        x.push_str(&format!("<CRS>{}</CRS>", l.native_crs.label()));
    }
    if let Some(b) = l.geo_bbox {
        // Clamp: transformed extents of projected data can slightly exceed valid ranges.
        let (w, e) = (b.minx.max(-180.0), b.maxx.min(180.0));
        let (s, n) = (b.miny.max(-90.0), b.maxy.min(90.0));
        x.push_str(&format!(
            "<EX_GeographicBoundingBox><westBoundLongitude>{w}</westBoundLongitude><eastBoundLongitude>{e}</eastBoundLongitude><southBoundLatitude>{s}</southBoundLatitude><northBoundLatitude>{n}</northBoundLatitude></EX_GeographicBoundingBox>"
        ));
    }
    if let Some(e) = l.provider.metadata().extent {
        // Axis order of the CRS attribute follows WMS 1.3.0 rules.
        let (a, b, c, d) = if l.native_crs.wms13_axis_swapped() {
            (e.miny, e.minx, e.maxy, e.maxx)
        } else {
            (e.minx, e.miny, e.maxx, e.maxy)
        };
        x.push_str(&format!(
            "<BoundingBox CRS=\"{}\" minx=\"{a}\" miny=\"{b}\" maxx=\"{c}\" maxy=\"{d}\"/>",
            l.native_crs.label()
        ));
    }
    x.push_str(&format!(
        "<Style><Name>{0}</Name><Title>{0}</Title></Style></Layer>\n",
        xml_escape(&l.style_name)
    ));
    x
}

fn required<'a>(p: &'a HashMap<String, String>, k: &str) -> Result<&'a str, WmsError> {
    p.get(k)
        .map(|s| s.as_str())
        .filter(|s| !s.is_empty())
        .ok_or_else(|| {
            invalid(
                "MissingParameterValue",
                format!("{k} parameter is required"),
            )
        })
}

fn dimension(p: &HashMap<String, String>, k: &str, max: u32) -> Result<u32, WmsError> {
    let v: u32 = required(p, k)?.parse().map_err(|_| {
        invalid(
            "InvalidParameterValue",
            format!("{k} must be a positive integer"),
        )
    })?;
    if v == 0 || v > max {
        return Err(invalid(
            "InvalidParameterValue",
            format!("{k} must be within 1..={max}"),
        ));
    }
    Ok(v)
}

fn parse_bgcolor(s: &str) -> Option<Color> {
    let h = s.strip_prefix("0x").or_else(|| s.strip_prefix("0X"))?;
    if h.len() != 6 {
        return None;
    }
    Color::parse(&format!("#{h}")).ok()
}

async fn get_map(state: &Arc<AppState>, p: &HashMap<String, String>) -> Result<Response, WmsError> {
    if p.get("VERSION").map(|v| v.as_str()) != Some("1.3.0") {
        return Err(invalid(
            "InvalidParameterValue",
            "only WMS VERSION=1.3.0 is supported",
        ));
    }
    let names: Vec<&str> = required(p, "LAYERS")?.split(',').collect();
    if names.len() > state.server.max_layers_per_request {
        return Err(invalid(
            "InvalidParameterValue",
            format!(
                "at most {} layers per request",
                state.server.max_layers_per_request
            ),
        ));
    }
    let mut layers = Vec::new();
    for n in &names {
        layers.push(state.layers.get(*n).ok_or_else(|| {
            invalid(
                "LayerNotDefined",
                format!(
                    "layer '{}' is not defined",
                    n.chars().take(80).collect::<String>()
                ),
            )
        })?);
    }
    // STYLES is mandatory in the spec but commonly sent empty or omitted.
    if let Some(s) = p.get("STYLES").filter(|s| !s.is_empty()) {
        let styles: Vec<&str> = s.split(',').collect();
        if styles.len() != layers.len() {
            return Err(invalid(
                "StyleNotDefined",
                "STYLES must have one entry per layer",
            ));
        }
        for (st, l) in styles.iter().zip(&layers) {
            if !st.is_empty() && *st != l.style_name {
                return Err(invalid(
                    "StyleNotDefined",
                    format!(
                        "style '{}' is not defined for layer '{}'",
                        st.chars().take(80).collect::<String>(),
                        l.name
                    ),
                ));
            }
        }
    }
    let crs = Crs::parse(required(p, "CRS")?)
        .map_err(|_| invalid("InvalidCRS", "unsupported or malformed CRS"))?;
    let v = BBox::parse_four(required(p, "BBOX")?)
        .map_err(|e| invalid("InvalidParameterValue", e.to_string()))?;
    let bbox = if crs.wms13_axis_swapped() {
        BBox::new(v[1], v[0], v[3], v[2])
    } else {
        BBox::new(v[0], v[1], v[2], v[3])
    }
    .map_err(|e| invalid("InvalidParameterValue", e.to_string()))?;
    let width = dimension(p, "WIDTH", state.server.max_image_dimension)?;
    let height = dimension(p, "HEIGHT", state.server.max_image_dimension)?;
    let format = required(p, "FORMAT")?;
    if !format.eq_ignore_ascii_case("image/png") {
        return Err(invalid("InvalidFormat", "only image/png is supported"));
    }
    let transparent = p
        .get("TRANSPARENT")
        .is_some_and(|t| t.eq_ignore_ascii_case("true"));
    let background = if transparent {
        None
    } else {
        match p.get("BGCOLOR") {
            Some(c) => Some(
                parse_bgcolor(c)
                    .ok_or_else(|| invalid("InvalidParameterValue", "BGCOLOR must be 0xRRGGBB"))?,
            ),
            None => Some(Color {
                r: 255,
                g: 255,
                b: 255,
                a: 255,
            }),
        }
    };

    // Fetch data per layer.
    let mut fetched: Vec<Vec<geo_types::Geometry<f64>>> = Vec::new();
    for l in &layers {
        let native_bbox = crs.transform_bbox(&l.native_crs, &bbox).map_err(|_| {
            invalid(
                "InvalidParameterValue",
                "BBOX cannot be transformed to the layer CRS",
            )
        })?;
        let geoms = l
            .provider
            .query(&native_bbox, l.max_features)
            .await
            .map_err(|e| match e {
                Error::TooManyFeatures(n) => invalid(
                    "InvalidParameterValue",
                    format!(
                        "layer '{}' has more than {n} features in this view; zoom in",
                        l.name
                    ),
                ),
                other => {
                    tracing::error!(layer = %l.name, error = %other, "data source failure");
                    err(
                        StatusCode::INTERNAL_SERVER_ERROR,
                        "NoApplicableCode",
                        "data source error",
                    )
                }
            })?;
        fetched.push(geoms);
    }

    // Reprojection and rasterisation are CPU-bound: keep them off the async workers.
    let jobs: Vec<(Crs, rgs_core::Style, Vec<geo_types::Geometry<f64>>)> = layers
        .iter()
        .zip(fetched)
        .map(|(l, g)| (l.native_crs.clone(), l.style.clone(), g))
        .collect();
    let map_crs = crs.clone();
    let png = tokio::task::spawn_blocking(move || {
        let mut projected = Vec::new();
        for (native, style, geoms) in jobs {
            let mut out = Vec::with_capacity(geoms.len());
            let mut dropped = 0usize;
            for g in &geoms {
                match native.transform_geometry(&map_crs, g) {
                    Ok(t) => out.push(t),
                    Err(_) => dropped += 1, // e.g. a vertex that cannot be projected
                }
            }
            if dropped > 0 {
                tracing::warn!(
                    dropped,
                    "geometries skipped: not representable in the requested CRS"
                );
            }
            projected.push((out, style));
        }
        let req = MapRequest {
            width,
            height,
            bbox,
            background,
            layers: projected
                .iter()
                .map(|(g, s)| RenderLayer {
                    geometries: g,
                    style: s,
                })
                .collect(),
        };
        rgs_render::render_png(&req)
    })
    .await
    .map_err(|_| {
        err(
            StatusCode::INTERNAL_SERVER_ERROR,
            "NoApplicableCode",
            "render task failed",
        )
    })?
    .map_err(|e| {
        tracing::error!(error = %e, "render failure");
        err(
            StatusCode::INTERNAL_SERVER_ERROR,
            "NoApplicableCode",
            "render error",
        )
    })?;
    Ok(([(header::CONTENT_TYPE, "image/png")], png).into_response())
}
