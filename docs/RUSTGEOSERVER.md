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
| `rustgeoserver.public` | `false` | the service has no authentication: `false` = reachable only from the machine itself and the stack's own network; `true` = published (see "Access") |
| `rustgeoserver.db_user` / `db_password` | `gisstack_rgs` / generated | the read-only PostgreSQL role it connects as (see "PostGIS connection") |
| `rustgeoserver.max_image_dimension` | 4096 | largest `WIDTH` / `HEIGHT` |
| `rustgeoserver.max_concurrent_requests` | 16 | requests served at once; each large map takes up to `WIDTH x HEIGHT x 4` bytes per request, further requests get `server busy` |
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

RustGeoServer has **no authentication and no TLS of its own**: whoever can reach it reads every published layer. That decides the deployment boundary.

| `rustgeoserver.public` | Behind Caddy / Nginx | `web_server: external` | Kubernetes |
|---|---|---|---|
| `false` (default) | not routed; Compose publishes `127.0.0.1:<port>`, native listens on `127.0.0.1` | `127.0.0.1` only, whatever `network.bind` says | ClusterIP `rustgeoserver:8080`, no route |
| `true` | `…/rustgeoserver/wms`, `/rustgeoserver/health`, `/rustgeoserver/ready` | on `network.bind` | routed by the stack's web server |

Publish only data that is public. For anything else keep the default and reach it through SSH forwarding or a VPN, or put an authenticating proxy in front (`web_server: external`). On Kubernetes any pod of the cluster can reach the ClusterIP service; no NetworkPolicy is generated.

`/rustgeoserver/ready` names the layers whose database does not answer.

In QGIS use `…/wms` as the address of a WMS connection (see [compatibility](../rustgeoserver/docs/compatibility.md) for what was tested).

## PostGIS connection

RustGeoServer uses the stack's PostGIS, but **not** its database user. When layers are configured, every deployment creates or updates a dedicated role (`gisstack_rgs`):

* `LOGIN` only: no superuser, no create database / role, no row security bypass; at most 20 connections; `default_transaction_read_only`; `statement_timeout` = `request_timeout_s`;
* `SELECT` on the configured layer tables only; a table removed from `layers` loses the grant;
* its own generated password, kept like the other secrets (`~/.gisstack/secrets/<project>.json`), passed to `psql` on standard input.

The stack's own user and every other role are not changed. If a role of that name already exists and gis-stack did not create it, the deployment stops and says so (choose another `rustgeoserver.db_user`). Every layer table must exist before the deployment: deploy once without layers (or only PostGIS), load the data, then add the layers.

| Target | Who creates the role | Where `DATABASE_URL` comes from |
|---|---|---|
| Compose / Podman | `up.sh` (`compose/rustgeoserver/role.sql`), before the service starts. A plain `docker compose up` does not run it | the service environment, from `.env` (0600) |
| native | `install.sh` step `rustgeoserver` | `/etc/gisstack/rustgeoserver/rustgeoserver.env` (root, 0600) |
| Kubernetes | `apply.sh` (`k8s/rustgeoserver-db/`), inside the PostGIS pod. `kubectl apply -k .` alone does not run it | the `gisstack-secrets` Secret |

Rotating the stack's PostgreSQL password does not affect it. To change the role's own password, change `rustgeoserver.db_password` (or its entry in the secrets file) and apply again. Restoring a database backup onto a server that never had RustGeoServer: deploy the stack with it first, so that the role the dump grants to exists.

The connection is not TLS-encrypted (it stays inside one host or container network).

## Use it behind MapProxy

MapProxy asks a WMS source for version 1.1.1 unless told otherwise; RustGeoServer speaks 1.3.0 only. Set `wms_version` on the layer:

```json
{"mapproxy": {"layers": [
  {"name": "roads", "title": "Roads", "source": "wms", "wms_layers": "public:roads",
   "url": "http://rustgeoserver:8080/wms", "wms_version": "1.3.0"}
]}}
```

The address is `http://rustgeoserver:8080/wms` on Compose and Kubernetes and `http://127.0.0.1:8090/wms` on a native host (`rustgeoserver.public` is not needed for this). `wms_version` (`1.1.1` or `1.3.0`) exists for every WMS-type MapProxy source; without it the generated file is unchanged. The desktop GUI takes it as an optional 7th field of a layer line; the web page keeps a loaded value.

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
| a MapProxy layer with RustGeoServer as source answers `Could not get any sources` | set `"wms_version": "1.3.0"` on that MapProxy layer |
| deployment stops at `could not prepare RustGeoServer's read-only database role` | a table in `rustgeoserver.layers` does not exist yet, or `db_user` names a role gis-stack did not create |
| `more than N features in this view` | zoom in, or raise `max_features` of the layer |
| 502 right after `up` | the first start waits for PostGIS; check `gisstack logs rustgeoserver` |
| native: `needs cargo 1.89 or newer` | see "Native" above |
| Compose build fails | the host needs outbound access to Docker Hub and crates.io, and about 3 GB of disk |

## Current limitations

No WFS, WMTS, tiles, raster data, labels, SLD, GetFeatureInfo, GetLegendGraphic, WMS 1.1.1, attribute filters, authentication or TLS to PostgreSQL. No grid-based datum shifts. Of the clients only QGIS (headless) and MapProxy have been verified; OpenLayers and ArcGIS have not, nothing has been compared with GeoServer output, no OGC compliance suite and no benchmark has been run.

## Verification record

See [RUSTGEOSERVER-INTEGRATION.md](RUSTGEOSERVER-INTEGRATION.md#verification).
