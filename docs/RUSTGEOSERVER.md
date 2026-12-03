# RustGeoServer (experimental)

An optional, Rust-native map server that is part of this repository ([`rustgeoserver/`](../rustgeoserver/)) and is managed like every other program of the stack. It is **off by default**.

## What it is, and what it is not

It serves **WMS 1.3.0 `GetCapabilities` and `GetMap` (`image/png`)** from PostGIS tables of this stack (or a small built-in demo layer).

| | RustGeoServer | GeoServer | QGIS Server |
|---|---|---|---|
| Status here | experimental | supported | supported |
| Services | WMS 1.3.0 (two operations) | WMS, WFS, WMTS, WCS, REST, ... | WMS, WFS, OGC API |
| Styling | one simple symbolizer per layer (fill, stroke, width, point radius) | SLD / SE, labels, ... | QGIS project styling |
| Data | PostGIS vector tables | many stores, raster | whatever the QGIS project uses |
| Admin | gis-stack configuration file | web UI, REST | QGIS desktop |
| Authentication | **none** | users and roles | via proxy / plugins |

It does **not** replace GeoServer or QGIS Server, and it is not "GeoServer compatible". The supported behaviour is listed in [`rustgeoserver/docs/compatibility.md`](../rustgeoserver/docs/compatibility.md).

## Enable it

In the configuration (`stack.json`), or tick it in the web / desktop GUI:

```json
{
  "components": {"postgis": true, "rustgeoserver": true},
  "rustgeoserver": {
    "layers": [
      {"name": "public:roads", "title": "Roads", "table": "public.roads", "geometry_column": "geom", "srid": 4326,
       "stroke": "#d95f02", "stroke_width": 2}
    ]
  }
}
```

```bash
gisstack apply rustgeoserver -c stack.json
```

Without `layers`, one demo layer `demo:shapes` is published, so the service can be checked before any data exists.

| Setting | Default | Meaning |
|---|---|---|
| `rustgeoserver.port` | 8090 | native listen port; for containers, the published port when there is no web server (`web_server: external`) |
| `rustgeoserver.max_image_dimension` | 4096 | largest `WIDTH` / `HEIGHT` |
| `rustgeoserver.request_timeout_s` | 30 | server-side request timeout |
| `rustgeoserver.layers[]` | `[]` | `name`, `table` (required); `title`, `geometry_column` (`geom`), `srid` (4326), `fill`, `stroke` (`#rgb`, `#rrggbb`, `#rrggbbaa`), `stroke_width`, `point_radius`, `max_features` (100000) |
| `k8s.rustgeoserver_image` | — | required on Kubernetes |
| `limits.rustgeoserver.memory_mb` / `cpus` | 0 | optional container limits |

Layers are edited in the configuration file; the GUIs switch the component on and off, set the port and keep the layer list unchanged when they save.

## Manage it

The ordinary per-program commands (and the same buttons in the web dashboard and desktop GUI):

```bash
gisstack status  -c stack.json
gisstack start   rustgeoserver -c stack.json
gisstack stop    rustgeoserver -c stack.json
gisstack restart rustgeoserver -c stack.json
gisstack enable  rustgeoserver -c stack.json
gisstack disable rustgeoserver -c stack.json
gisstack logs    rustgeoserver -c stack.json
gisstack clean   --only rustgeoserver -c stack.json
```

Version: `GET /rustgeoserver/health` returns it; the container image is tagged with it; on a native host `/opt/gisstack/rustgeoserver/bin/rustgeoserver --version`.

## Access

Behind the stack's web server (Caddy or Nginx, identical paths):

- `…/rustgeoserver/wms?SERVICE=WMS&REQUEST=GetCapabilities`
- `…/rustgeoserver/health` (process is up), `…/rustgeoserver/ready` (every layer's database answers)

In QGIS or OpenLayers use `…/rustgeoserver/wms` as the WMS 1.3.0 address. **Neither client has been tested yet.**

The route has **no authentication**: whoever can reach the web server can read every published layer. Do not publish data that is not public.

## PostGIS connection

RustGeoServer uses the stack's own PostGIS and database user; no second database is created. Credentials are never written into `rustgeoserver.yaml` (it only says `${DATABASE_URL}`):

| Target | Where `DATABASE_URL` comes from |
|---|---|
| Compose / Podman | the service environment, built from `.env` (0600); host `postgis` on the internal network |
| native | `/etc/gisstack/rustgeoserver/rustgeoserver.env` (root, 0600; written only when layers are configured), host `127.0.0.1`; `gisstack rotate-credentials postgres` rewrites it and restarts the service |
| Kubernetes | from the `gisstack-secrets` Secret |

Limitations: the connection is not TLS-encrypted (fine inside one host or container network); it uses the stack's main database user, not a read-only role; layers must be tables of the stack's database.

## Deployment per target

**Compose / Podman.** The bundle contains the sources (`compose/rustgeoserver/src`) and a Dockerfile; no image is downloaded from anywhere. The first build compiles the server (several minutes; needs Docker Hub and crates.io). The container runs unprivileged, with all capabilities dropped and a read-only root filesystem, and publishes no port when a web server is in front.

**Native.** `install.sh` step `rustgeoserver` compiles the sources as the unprivileged user `rustgeoserver` and installs `/opt/gisstack/rustgeoserver/bin`, configuration in `/etc/gisstack/rustgeoserver`, unit `gisstack-rustgeoserver.service` (logs: journal). It needs **cargo 1.89 or newer** that this user can run. Older distribution packages are not enough; install a system-wide toolchain and set `RGS_CARGO`, or use Compose. The installer never pipes a download into a shell.

**Kubernetes.** Build `k8s/rustgeoserver-image/`, push it, set `k8s.rustgeoserver_image`. Configuration travels in a ConfigMap, readiness is `/ready`, liveness `/health`.

## Update and rollback

Updating gis-stack brings new RustGeoServer sources; `gisstack apply rustgeoserver` rebuilds.

- native: the new binary is built and must accept the new configuration (including finding every table) before anything is replaced; if the restarted service does not answer, the previous binary and configuration are restored. The previous files stay as `*.previous`.
- Compose: images are tagged with the server version, so an earlier version's image remains on the host. Rolling back a deployment (`docs/DEPLOYMENTS.md`) restores the earlier **configuration**; it does not by itself restore an earlier gis-stack and therefore not earlier sources.

There is nothing to back up: the service keeps no data, and its configuration is generated from the stack configuration.

## Troubleshooting

| Symptom | Cause / action |
|---|---|
| container restarts, log says `extent query failed` / `does not exist` | a table or geometry column in `rustgeoserver.layers` is wrong; the server refuses to start with a broken layer |
| `/rustgeoserver/ready` is 503 | the database is unreachable; check PostGIS |
| `LayerNotDefined` | use the `<Name>` from GetCapabilities |
| map is empty for EPSG:4326 | WMS 1.3.0 reads that BBOX as latitude, longitude; use `CRS:84` for longitude, latitude |
| `InvalidParameterValue … only WMS VERSION=1.3.0` | the client asks for 1.1.1, which is not implemented |
| a MapProxy layer with RustGeoServer as source answers `Could not get any sources` | MapProxy asks for WMS 1.1.1 and the stack has no setting for the source version yet; this combination is not supported |
| `more than N features in this view` | zoom in, or raise `max_features` of the layer |
| 502 right after `up` | the first start waits for PostGIS; check `gisstack logs rustgeoserver` |
| native: `needs cargo 1.89 or newer` | see "Native" above |
| Compose build fails | the host needs outbound access to Docker Hub and crates.io, and about 3 GB of disk |

## Current limitations

No WFS, WMTS, tiles, raster data, labels, SLD, GetFeatureInfo, GetLegendGraphic, WMS 1.1.1, attribute filters, authentication or TLS to PostgreSQL. No grid-based datum shifts. No client (QGIS, OpenLayers, ArcGIS) has been verified, nothing has been compared with GeoServer output, and no benchmark has been run.

## Verification record

See [RUSTGEOSERVER-INTEGRATION.md](RUSTGEOSERVER-INTEGRATION.md#verification).
