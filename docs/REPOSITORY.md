# Repository map: where each part belongs

gis-stack is the central repository of the platform: the installer / operator, the deployment templates, the interfaces, and the services we develop ourselves. How the installer works internally is described in [ARCHITECTURE.md](ARCHITECTURE.md); where the platform is heading, in [PLATFORM_ARCHITECTURE.md](PLATFORM_ARCHITECTURE.md).

```
gis-stack/
├── gisstack/                 Python package: the platform's generator and operator
│   ├── config.py  validation.py  catalog.py      configuration model and the list of programs
│   ├── generate.py  templates/                   everything that is written into a deployment bundle
│   │     common/    files shared by targets (Caddyfile, rustgeoserver.yaml, MapProxy, web map data)
│   │     native/    install.sh, uninstall.sh, systemd units, backup tool
│   │     compose/   docker-compose.yml, up.sh, Dockerfiles
│   │     k8s/       manifests, apply.sh
│   │     nginx/     the Nginx equivalent of common/Caddyfile
│   │     webmap/  mobile/                        client applications
│   ├── providers/  ops.py  deploy.py             status, control, logs, apply, clean per target
│   ├── geoserver/  postgis/  mapproxy/  backups/ monitoring/ servers/    managers and operations
│   ├── control/                                  platform: service registry, node registry, plugin manifest
│   ├── cli.py  api/  webgui/  desktop.py         the interfaces
│   └── rustgeoserver.py                          glue between the installer and the Rust sources
├── rustgeoserver/            Rust workspace: a service developed here (experimental, optional)
│   ├── crates/{core,data,render,server}  apps/rustgeoserver
│   ├── examples/  docs/                          its own documentation
│   └── Dockerfile                                standalone image build
├── examples/plugins/         plugin manifests in four languages (validated by the tests)
├── tests/                    Python tests (tests/integration: opt-in, real systems)
├── packaging/  setup.py  MANIFEST.in  install.sh      deb / rpm / wheel
├── docs/                     platform documentation
└── .github/workflows/        CI (rustgeoserver.yml runs only for rustgeoserver/ changes)
```

## Rules

| What | Where | Not |
|---|---|---|
| Behaviour of a server program we write | `rustgeoserver/` (Rust, buildable with `cargo` alone) | inside `gisstack/` |
| How a program is installed, configured and routed | `gisstack/templates/`, `config.py`, `providers/` | in the program's own directory |
| Shared platform settings (domain, TLS, web server, PostGIS) | the top level of the configuration | duplicated in a service section |
| Settings of one service | its own configuration section (`geoserver`, `mapproxy`, `rustgeoserver`, ...) | |
| A new proxied route | `templates/common/Caddyfile.j2` **and** `templates/nginx/route-*.inc.j2` | only one of the two |
| Secrets | generated into 0600 files of a bundle | in the repository |

## Adding another optional service

`rustgeoserver` is a worked example: a catalog entry (default off), a configuration section with a validation rule for every field, templates per target, both web servers, `providers/common.ORDER` and the per-target unit / service names, discovery ports, preflight needs, hardening entry, GUI entries, translations, golden files and tests.
