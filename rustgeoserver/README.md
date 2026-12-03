# RustGeoServer

Part of [gis-stack](../README.md), where it is an optional, experimental service: installing and managing it there is described in [docs/RUSTGEOSERVER.md](../docs/RUSTGEOSERVER.md). This directory is also a self-contained Cargo workspace.

An experimental Rust-native geospatial server. **Status: MVP vertical slice** — WMS 1.3.0 `GetCapabilities` and `GetMap` (PNG) over PostGIS or GeoJSON data. It is **not** a GeoServer replacement, and no client or GeoServer-compatibility claim is made beyond what `docs/compatibility.md` lists as tested.

```powershell
cargo run -p rustgeoserver -- --config examples/rustgeoserver.yaml
# http://127.0.0.1:8080/health
# http://127.0.0.1:8080/wms?SERVICE=WMS&REQUEST=GetCapabilities
# open examples/openlayers.html
```

PostGIS: uncomment the `postgres` source in the example config and set `DATABASE_URL` in the environment (credentials are never read from the file or logged).

```powershell
cargo fmt --all --check; cargo clippy --workspace --all-targets -- -D warnings; cargo test --workspace
$env:TEST_DATABASE_URL = "postgres://user:pass@localhost/db"; cargo test -p rgs-data --test postgis   # needs PostGIS
```

Docs: [architecture](docs/architecture.md) · [research](docs/research.md) · [roadmap](docs/roadmap.md) · [compatibility](docs/compatibility.md) · [benchmarks](docs/benchmarks.md)

Container image: `docker build -t rustgeoserver .` (or `podman build`). Run the commands above from this directory.

License: MIT OR Apache-2.0 (MIT text: [LICENSE-MIT](LICENSE-MIT)). Third-party crates: [THIRD-PARTY.md](THIRD-PARTY.md).
