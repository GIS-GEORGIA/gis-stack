# Architecture

## Strategy decision
Three strategies were considered:

| | A: GeoServer-compatible rewrite | B: Rust-native modern server | **C: hybrid (chosen)** |
|---|---|---|---|
| Scope | enormous | small | small core, compat layers added over time |
| Migration value | high | low | grows with each tested layer |
| Architecture risk | legacy behaviour leaks into core | none | contained in protocol crates |

**Chosen: C.** A Rust-native core with clean provider/render/CRS abstractions; OGC protocol front-ends (WMS now, WFS/WMTS later) and a GeoServer-REST/config shim are separate, test-measured layers. Nothing is called "compatible" until `docs/compatibility.md` has passing tests for it.

## Workspace (modular monolith)
The proposed 17-crate layout was reduced to what exists; crates are split only when a boundary is real.

```
crates/core    rgs-core    config, CRS (proj4rs), BBox, Style, VectorProvider trait, errors
crates/data    rgs-data    PostGIS provider (tokio-postgres + deadpool), GeoJSON file provider
crates/render  rgs-render  CPU renderer on tiny-skia → PNG
crates/server  rgs-server  axum router, health/ready, WMS 1.3.0, limits
apps/rustgeoserver         CLI binary (clap), logging, graceful shutdown
```
Planned splits: `wms`/`wfs`/`wmts` protocol crates once a second protocol exists; `raster` when the first raster provider lands; `cache` for tile caching.

```
            ┌────────────── apps/rustgeoserver ──────────────┐
 HTTP ───►  │ axum Router (rgs-server)                       │
            │  /health /ready /wms                           │
            │   ├─ WMS parse+validate (explicit errors)      │
            │   ├─ CRS: request bbox → layer CRS (rgs-core)  │
            │   ├─ VectorProvider::query(bbox) ──► rgs-data  │──► PostGIS / GeoJSON
            │   └─ spawn_blocking: reproject + rasterise     │
            │        (rgs-render / tiny-skia) → PNG          │
            └────────────────────────────────────────────────┘
```

## Request lifecycle (WMS GetMap)
1. Query keys upper-cased (WMS is case-insensitive). A semaphore bounds concurrency (503 when exhausted).
2. Validate SERVICE, REQUEST, VERSION=1.3.0, LAYERS (count cap), STYLES, CRS, BBOX, WIDTH/HEIGHT (cap), FORMAT=image/png, TRANSPARENT/BGCOLOR. Every failure is a `ServiceExceptionReport` with a spec exception code; nothing unsupported is silently ignored.
3. **Axis order:** for WMS 1.3.0, geographic EPSG CRSs (e.g. EPSG:4326) read BBOX as `miny,minx,maxy,maxx`; `CRS:84` and projected CRSs are x/y.
4. BBOX is transformed (edge-densified) into the layer's native CRS and passed to the provider. PostGIS uses `geom && ST_MakeEnvelope($1..$5) LIMIT $6`; the provider fetches `max_features+1` rows and fails with a clear error instead of truncating.
5. Geometries are reprojected to the map CRS and rasterised in `spawn_blocking`; PNG returned.

## Key interfaces
- `VectorProvider` (async trait): `metadata()`, `query(bbox, max_features)`, `ping()`. Raster will get its **own** trait (`RasterProvider`: window read at a target resolution) because access patterns differ; a single universal trait would be a leaky lowest common denominator.
- `Crs`: parse `EPSG:n`/`CRS:84`, point/bbox/geometry transforms, `wms13_axis_swapped()`.
- `Style`: simple native style (fill, stroke, width, point radius). SLD is deferred.

## Security posture (implemented)
- SQL: values always parameterised; table/column identifiers come only from operator config and pass a strict `[A-Za-z_][A-Za-z0-9_]*` validator (rejected, not escaped). Unit-tested.
- Secrets: `${ENV}` expansion only in YAML string values; connection strings wrapped in a `Secret` whose `Debug` is `***`; DB errors surfaced to clients as generic text, details only in server logs; YAML parse errors reduced to line/column.
- Files: GeoJSON paths must be relative and canonicalise inside the config directory (no traversal, absolute paths or escaping symlinks); clients can never name a file.
- DoS: image-size cap, layer-count cap, feature cap, request timeout, 16 KiB body limit, concurrency cap. Default bind is `127.0.0.1`.
- XML: responses escape all interpolated text; the server does not parse request XML yet (relevant for WFS-T/POST later: disable DTD/external entities).
- **Not yet:** TLS to PostGIS (NoTls), authentication/authorization, rate limiting per client, SSRF controls (no remote sources exist yet).

## Dependencies
See `docs/research.md`. Pure-Rust stack (no GDAL/PROJ) so the binary builds anywhere; GDAL (optional feature) is the plan for raster/format breadth.
