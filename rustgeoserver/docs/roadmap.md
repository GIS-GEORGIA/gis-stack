# Roadmap

Complexity: S ≈ days, M ≈ 1–3 weeks, L ≈ 1–2 months, XL ≈ quarter+ (one engineer, rough).

## MVP — vertical slice (this repository today)
Done: config + env secrets, PostGIS & GeoJSON providers, CRS (proj4rs), WMS 1.3.0 GetCapabilities/GetMap, CPU rendering to PNG, native styles, structured logging, `/health` + `/ready`, limits, unit + end-to-end tests.
**Remaining to call the MVP finished:**
1. Run the PostGIS integration test against a real PostGIS (S) — *not run in the authoring environment*.
2. Manual QGIS + OpenLayers verification (S) — `examples/openlayers.html` provided; QGIS untested.
3. XSD validation of GetCapabilities (S).
4. `docker-compose` with PostGIS + sample data (S).

## Phase 2 — usable alternative for vector data
- Attributes in providers; WFS 2.0 GetFeature/DescribeFeatureType (GeoJSON + GML 3.2) (L)
- OGC API – Features (M)
- Labels (font stack: `ab_glyph`/`cosmic-text`, collision handling) (L)
- Styling by attribute (rules/filters), then SLD subset import (L)
- PostGIS TLS (rustls), authn (API keys/Basic/OIDC), layer ACLs, rate limiting (M)
- WMS 1.1.1, GetFeatureInfo, GetLegendGraphic (M)
- Spatial-index-backed in-memory provider (`rstar`), GeoPackage (via `rusqlite`) (M)
- Compatibility harness vs. reference GeoServer + benchmarks (M)

## Phase 3 — tiles and rasters
- Tile cache (disk/memory/S3), WMTS, XYZ, seeding (L)
- MVT generation from PostGIS (`ST_AsMVT`) and from providers; PMTiles/MBTiles readers (L)
- Raster provider trait; GeoTIFF/COG window reads (GDAL optional feature or native `tiff`) (XL)
- Hot reload of configuration, REST config API (native) (M)

## Long-term
- GeoServer REST/data-directory compatibility shim, full SLD/SE, WPS-like processing, GPU rendering (`wgpu`) if CPU rendering proves limiting. (XL)

## Technical risks (ranked)
1. SLD/label rendering fidelity and effort. 2. CRS correctness without PROJ (axis metadata, grids). 3. Raster pipeline scope. 4. Compatibility-test cost. 5. Unproven performance claims — gated by benchmarks.
