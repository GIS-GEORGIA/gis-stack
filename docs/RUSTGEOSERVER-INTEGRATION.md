# RustGeoServer integration

How the formerly separate RustGeoServer project became part of gis-stack.

## Inventory

| Concern | Already in gis-stack | RustGeoServer brought | Decision |
|---|---|---|---|
| Service management (install, status, start/stop, enable, logs, clean) | per-component providers for native, Compose/Podman, Kubernetes; CLI, web, desktop | a binary | **reused**: new component `rustgeoserver`, no second management system |
| Configuration | one resolved configuration with validation per field, secrets files | its own YAML | **adapted**: the YAML is generated from the new `rustgeoserver` section |
| PostGIS | `postgis` component, generated password | a PostGIS provider | **reused** the stack's database; no second instance |
| Reverse proxy | Caddy, Nginx or external; shared headers (`proxy.inc`) | `/wms`, `/health`, `/ready` | **adapted**: `/rustgeoserver/*` in both |
| Health | probe checks per provider | `/health`, `/ready` | **adapted**; `--healthcheck` flag added so the container needs no curl |
| Logs | journal / engine logs | structured logs on stdout | **reused** |
| Build | Python package, Jinja templates | Cargo workspace | **kept independent** in `rustgeoserver/`; sources are shipped inside the wheel, deb and rpm |
| Tile caching | MapProxy | none | MapProxy **cannot** yet use it through the generated configuration: MapProxy asks for WMS 1.1.1 (see below) |
| GeoServer, QGIS Server | supported programs | — | **unchanged** |
| Backups, existing-program discovery/import | per program | no state, no foreign installations | nothing added (port-conflict detection and the backup tool's unit list know it) |
| License | MIT | declared `MIT OR Apache-2.0`; permissive crates only | crates listed in `rustgeoserver/THIRD-PARTY.md` |

Changes to the Rust code made for the integration: graceful shutdown on SIGTERM, `--healthcheck`, the version in `/health`, minimum Rust version raised to the 1.89 the locked dependencies require (proj4rs 0.3.1 does not declare it; 1.88 fails to build), a Dockerfile.

## The former separate project

The standalone directory (`C:\Users\…\rustgeoserver` on the author's machine) was a local Git repository **without a single commit and without a remote**, so there is no history to preserve and nothing published to archive.

Recommendation:

1. This repository (`rustgeoserver/`) is the only active implementation from the moment the integration is merged.
2. Do not publish the old directory as its own repository. Keep it until the merge is done, then replace its contents with a short pointer file, or delete it. That is the owner's decision; nothing there was changed or removed by the integration.
3. If a standalone repository is wanted later, make it a read-only mirror produced from this one (`git subtree split --prefix=rustgeoserver`), never a second place to develop.

## Existing installations

The component is off by default and `schema_version` is unchanged. With it disabled, the Compose file, Caddyfile, Nginx site and upstreams, `install.sh` and Kubernetes manifests are byte-identical to the previous generator (golden manifests). What does change in a regenerated bundle: `stack.json` (the new keys), the bundle README, an unused `route-rustgeoserver.inc`, the uninstall and backup scripts and the native status script, which now also know the new unit.

One consequence of an additive change: an **older** gis-stack reading a configuration that enables RustGeoServer warns about unknown keys and deploys without it.

## Verification

Run on 2026-12-03 on the integration branch. Podman 5.7.1 in a Fedora 43 WSL machine; native on an Ubuntu 26.04 systemd container; unit tests in a Linux container.

### Passed

| Check | Result |
|---|---|
| Python tests, full suite | 1210 run, 158 skipped (opt-in), 3 failures that also occur on the untouched repository (`DepsTests`, 1187 tests there) |
| ruff, mypy, shellcheck (repository and rendered scripts), yamllint (workflows, k8s, Compose, server config), `node --test` | pass |
| Rust on Windows: `fmt --check`, `clippy -D warnings`, tests | pass (the PostGIS test skips itself there) |
| Rust 1.89: all 32 tests **including PostGIS** against `postgis/postgis:17-3.5`, release build | pass |
| `rustgeoserver/Dockerfile` standalone build | pass |
| Generated configuration accepted by the built binary (`RealBinaryTests`) | pass |
| wheel (build, install, sources found) and deb (build, sources inside) | pass |
| Compose on Podman with Caddy: health, ready, GetCapabilities (public URL), GetMap with the PostGIS line visible, unknown-layer exception | pass |
| Same stack switched to Nginx: `nginx -t`, health, ready, capabilities URL, GetMap identical to the Caddy one | pass |
| Compose: no published port, unprivileged, read-only root, capabilities dropped | pass |
| Stop / start / restart / disable / enable / status with the generated scripts; `up.sh only rustgeoserver` | pass |
| Logs of a probe container: clean exit on SIGTERM, no password with correct or wrong credentials | pass |
| Web map and MapProxy demo / capabilities still answer through both web servers | pass |
| Native `install.sh --only postgis,rustgeoserver,nginx`: unit active, listens on 127.0.0.1 only, Nginx route | pass |
| Native update to a PostGIS layer: env file 0600 root, GetMap, no password in journal, install log or YAML | pass |
| Native update with a missing table: rejected, previous configuration and service kept | pass |
| Native `uninstall.sh --only rustgeoserver`: unit and files removed, PostgreSQL and Nginx unaffected | pass |

### Failed, then fixed

- The declared minimum Rust 1.88 did not build (`proj4rs` 0.3.1); now 1.89.
- Container and journal logs contained terminal colour codes; now plain text unless run in a terminal.

### Known not to work

- MapProxy with RustGeoServer as a source, through the generated configuration (MapProxy asks for WMS 1.1.1). With `version: '1.3.0'` added by hand it returned the map.

### Skipped or blocked

- The 158 opt-in tests of the repository (Docker, kind, VMs, browser).
- Kubernetes: no cluster and no `kubeconform` run here; the manifests were only rendered and linted. The CI workflow has the `kubeconform` step but has not run.
- Docker Engine: not available; only Podman was used.
- The new GitHub workflow has not run (nothing is pushed).
- The test machine's shell had no systemd, so Podman health checks did not run by themselves and `up.sh` waited indefinitely for PostGIS until they were triggered by hand. This affects any service with `depends_on: service_healthy` on such a host; Podman's own logs were also unavailable there.

### Not verified

- Visual check of the new GUI entries in a browser or the desktop GUI (covered by unit tests only).
- QGIS, OpenLayers or ArcGIS as clients.
- Native on any distribution other than Ubuntu 26.04; native with Caddy; `--purge`; the restore-after-failed-health path; password rotation against a running service (unit tested only).

## Pre-pull-request review (2026-12-03, Linux, Docker Engine 29.10.1)

Changed in the review: private by default (`rustgeoserver.public`), a dedicated read-only PostgreSQL role, `wms_version` for MapProxy sources, bounded concurrency, a health check for the private Compose service, a stricter systemd unit and Kubernetes security context, license files inside the container image, a pinned Rust image, CI jobs for Compose and Kubernetes. These replace statements of the sections above (database user, publication through the web server, MapProxy).

| Check | Result |
|---|---|
| Python unit suite | pass (opt-in suites skipped) |
| The three earlier `DepsTests` failures | reproduced on the untouched base commit: they appear only for a non-root user on a system without `sudo`; the suite passes elsewhere |
| Rust 1.100.1: `fmt --check`, `clippy -D warnings`, 32 tests including real PostGIS | pass |
| `rustgeoserver/Dockerfile` standalone build | pass |
| `tests/integration/test_rustgeoserver_compose.py` on Docker Engine: build, health, private by default, read-only role, Caddy, Nginx, GetCapabilities, GetMap (4326 / CRS:84 / 3857), MapProxy 1.3.0 source, stop / restart / remove | 5/5 |
| `tests/integration/test_rustgeoserver_k8s.py` on kind (Kubernetes 1.37): disabled, demo layer, PostGIS layers, read-only role, hardened pod, removal | 4/4 |
| QGIS 3.44.16 and 4.4.0 | 14/14 each |
| `tests/integration/test_rustgeoserver_native.py`, Ubuntu 24.04 systemd container | pass. It found two defects, fixed: `install.sh` did not install the C library development files (link failure on a clean server), and a toolchain given with `RGS_CARGO` could not find `rustc` |
| kubeconform, shellcheck on the rendered scripts | pass |
| Classic web page and dashboard in a browser; desktop GUI load / save round trip under Xvfb | pass |

Not verified: native installation on a real host or on another distribution than Ubuntu 24.04, native rustup-less distribution cargo packages, Podman after the review's changes, a published (`public: true`) route on Kubernetes, a custom Kubernetes image with another user than uid 10001, the new GitHub workflow.

## Remaining integration work

- Publish a versioned container image so that Compose and Kubernetes need no build on the server.
- A release process for RustGeoServer versions (it is 0.1.0 and versioned independently of gis-stack).
- Add the `LICENSE-APACHE` text, or decide to license `rustgeoserver/` as MIT only (owner's decision).
- Form fields for layers in the GUIs.
- Monitoring metrics beyond service state and probes.
