# Research notes

Legend: **[V]** verified from a source during this session · **[A]** assumption / prior knowledge, *not* re-checked · **[R]** recommendation.

Research scope was limited to a handful of web searches. Anything marked [A] must be verified before it drives a decision. Projects I did **not** investigate at all: MapServer, QGIS Server, Tegola, TiTiler, pg_tileserv, pg_featureserv, RustGIS, GeoLibre, terrio (the names in the brief could not be confirmed to be real, active projects; no claims are made about them).

## 1. GeoServer

| Fact | Status | Source |
|---|---|---|
| GeoServer is GPL v2-or-later licensed (with a linking exception for EMF/XSD/OSHI) | [V] | <https://geoserver.org/license>, <https://docs-archive.geoserver.org/2.26.x/en/user/introduction/license.html> |
| Spring routes requests to OGC service modules; admin UI is Wicket | [V] | <https://geoserver.org/geoserver/en/developer/introduction> |
| GeoTools is the underlying GIS library, usable separately; GeoWebCache is the bundled tile cache, also usable separately | [V] | <https://en.wikipedia.org/wiki/GeoServer>, <https://github.com/geoserver/geoserver> |
| Current release series / 2.28 changes | not found | check release notes |

**Components (Q1–Q3).** [A] Dispatcher + service modules (WMS, WFS, WCS, WMTS via GWC), catalog/config (workspaces → stores → layers/styles, stored as XML files in the data directory), GeoTools data stores & renderer (`StreamingRenderer`, SLD/SE), GeoWebCache, REST config API, security (users/roles, data/service/catalog access rules), Wicket admin UI.
**Java-coupled:** GeoTools data-store plugins, the renderer, Spring wiring, extensions/plugins, Wicket UI, JAI-based raster handling.
**Independently replaceable:** tile cache, data access per format, rendering backend, auth, the config store — *if* the protocol contracts are preserved.

**Implication for licensing [R]:** porting GeoServer/GeoTools code would carry GPL/LGPL obligations. This project is a clean-room design from public OGC specs and observed behaviour; do not copy GeoServer source.

## 2. Rust ecosystem

| Crate | Version found | Notes |
|---|---|---|
| axum | 0.8.9 | [V] `cargo search`; used |
| tokio | 1.54.1 | [V]; used |
| tower-http | 0.7.1 | [V]; used (timeout, body limit, trace) |
| tracing / tracing-subscriber | 0.1.44 / 0.3.23 | [V]; used |
| geo-types / geo | 0.7.21 / 0.34.0 | [V]; geo-types used, `geo` algorithms not needed yet |
| geozero | 0.15.1 | [V]; used for WKB and GeoJSON → geo-types |
| proj (PROJ bindings) | 0.31.0 | [V] docs.rs; needs native libproj — **not used** (Windows build burden) |
| proj4rs | 0.3.1 | [V] `cargo search`; **used** (pure Rust, EPSG defs via `crs-definitions`). Limits: no grid shifts, young crate [A] |
| tiny-skia | 0.12.0, BSD-3-Clause | [V] <https://github.com/linebender/tiny-skia>; **used** for CPU rasterisation |
| resvg | 0.4x, Apache-2.0/MIT | [V] docs.rs; not used |
| tokio-postgres / deadpool-postgres | 0.7.18 / 0.15.0 | [V]; **used** |
| sqlx | 0.9.0 exists | [V] <https://github.com/launchbadge/sqlx/discussions/4271>; not used (see decision below) |
| Martin (MapLibre) | version ambiguous in results | [V] license Apache-2.0 OR MIT, serves PostGIS/MBTiles/PMTiles; Rust. <https://github.com/maplibre/martin> |
| gdal bindings, wgpu, image | — | not evaluated |

**Decisions.** `tokio-postgres` + `deadpool` over `sqlx`: we need a dynamic, identifier-validated query with prepared-statement caching, so sqlx compile-time checking gives little. `proj4rs` over `proj` for a zero-native-dependency build; revisit when datum grids or exact EPSG axis metadata matter. `tiny-skia` is sufficient for a CPU MVP (anti-aliased paths, even-odd fill).

## 3. Licensing of chosen dependencies [A unless noted]
All chosen crates are permissive (MIT/Apache-2.0/BSD) as far as known; **run `cargo deny`/`cargo license` in CI before release** (not yet done). Project license: MIT OR Apache-2.0. Martin is a permissive-licensed reference [V] and may be studied or even embedded for tile serving later, whereas GeoServer (GPL) must not be copied.

## 4. Feasibility (Q4–Q12)
- **Essential for a practical alternative [R]:** WMS GetMap/GetCapabilities, WFS read (GeoJSON/GML), PostGIS + GeoPackage + GeoTIFF, SLD subset, tile cache, REST/config UI-less management, authn/z.
- **Defer [R]:** WPS, WCS, full SLD/filter encoding, GeoServer UI, Java extension ecosystem, raster mosaics, time/elevation dimensions.
- **Biggest risks:** (1) SLD/SE + labelling fidelity (months of work to approach GeoServer visuals); (2) CRS correctness without PROJ (axis order, datum shifts); (3) compatibility test cost; (4) raster stack (GDAL dependence vs native decoders); (5) a one-person maintenance load.
- **Differentiators worth pursuing [R]:** single static binary, low memory, predictable latency, declarative config with env-secret handling, first-class vector tiles/PMTiles, secure defaults. *Performance advantages are unproven until benchmarked (docs/benchmarks.md).*
- **Is a full rewrite realistic?** No. Incremental, test-measured compatibility (Strategy C) is.
