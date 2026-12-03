# Compatibility matrix

"Tested" means a script or test in this repo exercises it. No comparison against a reference GeoServer and no OGC compliance suite has been run. Claims here are limited to that.

## Clients

| Client | Checked | Result |
|---|---|---|
| QGIS 3.44.16 and 4.4.0, headless PyQGIS WMS provider (`tests/integration/qgis_wms_check.py`, 2026-12-03) | capabilities parsing, layer extent, layer discovery, rendering in EPSG:4326, CRS:84 and EPSG:3857 including axis order (pixel checks), unknown layer, unreachable server | 14/14 on both. Not checked: the QGIS desktop dialogs by hand, identify (GetFeatureInfo is not implemented), legends (GetLegendGraphic is not implemented), printing, QGIS on Windows / macOS |
| MapProxy of this stack as a WMS 1.3.0 source (`tests/integration/test_rustgeoserver_compose.py`) | GetMap through MapProxy | a PNG is returned; the pixels were not compared |
| OpenLayers, ArcGIS, others | — | not tested |

| Feature | Phase | Status | Evidence / notes |
|---|---|---|---|
| WMS 1.3.0 GetCapabilities | MVP | implemented | `crates/server/tests/wms.rs::capabilities_*`. Schema validation against the OGC XSD **not done** |
| WMS 1.3.0 GetMap (PNG) | MVP | implemented | axis order (4326 vs CRS:84), 3857 reprojection, transparency, error codes tested |
| WMS 1.3.0 exception reports | MVP | implemented | HTTP 400 + `ServiceExceptionReport` (GeoServer returns 200 for service exceptions by default [A]; difference to be documented once measured) |
| WMS 1.1.1 | Phase 2 | not implemented | rejected with `InvalidParameterValue`; differs in `SRS`, lon/lat order, capabilities DTD |
| WMS GetFeatureInfo, GetLegendGraphic | Phase 2 | not implemented | `OperationNotSupported` |
| WMS STYLES=named SLD / SLD_BODY | Phase 3 | not implemented | only the configured style name or empty is accepted |
| PostGIS vector source | MVP | implemented, **unverified against a live DB here** | SQL/identifier tests run; integration test `crates/data/tests/postgis.rs` is skipped unless `TEST_DATABASE_URL` is set |
| GeoJSON file source | MVP | implemented, tested | |
| Labels | Phase 2 | not implemented | no font stack chosen |
| Attribute filtering / CQL / OGC Filter | Phase 2 | not implemented | providers return geometry only |
| WFS 1.0.0 / 1.1.0 / 2.0.0 | Phase 2 (2.0 first) | not implemented | needs attribute support first |
| OGC API Features | Phase 2 | not implemented | JSON-first, cheap once attributes exist |
| WMTS, XYZ/TMS, tile cache | Phase 2/3 | not implemented | |
| Vector tiles (MVT), PMTiles, MBTiles | Phase 3 | not implemented | Martin is the reference to study [V: Apache/MIT] |
| GeoPackage, FlatGeobuf, GeoTIFF | Phase 3 | not implemented | |
| GeoServer REST API / data directory | Long-term | not implemented | only after native config model stabilises |
| SLD / SE | Phase 3 → Long-term | not implemented | native YAML styles only |
| Authentication / authorization | Phase 2 | not implemented | secure default is loopback binding only |
| WPS, WCS | Not planned | — | |
| GWC integration (as a cache) | Long-term | not implemented | native cache planned instead |

## Known behavioural limits
- Only EPSG codes known to `crs-definitions` are accepted; **no grid-based datum shifts**.
- EPSG axis order is derived only from "geographic ⇒ lat/lon". Projected CRSs defined northing-first (e.g. some national grids) will be read x/y — wrong for WMS 1.3.0.
- Geometries that cannot be projected into the request CRS are skipped (logged).

## Compatibility test plan
1. Same dataset loaded in GeoServer and RustGeoServer (PostGIS, docker-compose).
2. Replay a request corpus (GetCapabilities, GetMap over CRSs/bboxes/sizes, error cases).
3. Compare HTTP status, XML structure (normalised), image dimensions, per-pixel difference with a documented tolerance (anti-aliasing and line-join differences are expected).
4. Record acceptable differences here. Then QGIS and OpenLayers manual+scripted smoke tests.
