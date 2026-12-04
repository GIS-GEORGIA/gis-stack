# Platform architecture

How gis-stack grows from "generator + operator of one stack" into a multi-node GIS platform **without a rewrite**. Status of each part is stated;
anything marked *design* or *planned* does not exist in the code.

Companion documents: [CONTROL_API](CONTROL_API.md) · [PLUGIN_ARCHITECTURE](PLUGIN_ARCHITECTURE.md) · [PLUGIN_MANIFEST](PLUGIN_MANIFEST.md) ·
[NODE_AGENT](NODE_AGENT.md) · [MULTI_NODE](MULTI_NODE.md) · [SECURITY_ARCHITECTURE](SECURITY_ARCHITECTURE.md) · [OBSERVABILITY](OBSERVABILITY.md) ·
[MOBILE_APP](MOBILE_APP.md). How the installer works internally: [ARCHITECTURE](ARCHITECTURE.md).

## Implementation status (Phase 1)

| | |
|---|---|
| **Implemented** | service registry, node registry, plugin manifest **validation**, their `/api/v1` routes and CLI commands (all behind the flag `platform`, off by default) |
| **User accounts, roles per person, MFA** | **not implemented** (design only) |
| **Node Agent** | **design only** |
| **Flutter management application** | **not implemented** |
| **Multi-node remote execution** (one operation across nodes, per-node queues) | **not implemented**; as before, one operation acts on one machine, locally or over SSH |
| **Isolated plugin runtime** | **not implemented**: no plugin is installed, started or routed |
| **Existing in-process Python plugins** ([PLUGINS](PLUGINS.md)) | **trusted extensions**: they run inside gis-stack with its rights and are **not sandboxed** |
| **Exposure** | do **not** expose the management API directly to the public internet |

## 1. Current architecture (inventory)

One Python package (`gisstack`, Python 3.9+, Flask, Jinja2, PyYAML, waitress), one Rust workspace (`rustgeoserver/`).

```mermaid
flowchart TD
  CLI[cli.py] --> S
  TK[desktop.py] --> S
  WEB["webgui/app.py<br/>classic page + dashboard"] --> API["api/ : /api/v1 route table, tokens, jobs, OpenAPI"]
  API --> S[services.py: shared rules]
  S --> OPS["ops / deploy / preflight / existing / rotation / webproxy"]
  OPS --> PROV["providers/: native, compose, kubernetes"]
  PROV --> TR["transport -> runner (local or SSH, no agent)"]
  OPS --> GEN["generate + templates -> bundle"]
  GEN --> CFG["config + validation + catalog"]
  API --> MGR["geoserver/ postgis/ mapproxy/ backups/ monitoring/ servers/"]
```

| Area | What exists today |
|---|---|
| Configuration | `config.resolve()` with schema version and migrations; every field validated (`validation.py`); secrets generated per project (0600) |
| Interfaces | CLI, classic web page, dashboard (ES modules, strict CSP), Tk desktop; versioned API with OpenAPI |
| Deployment | native (apt/dnf + systemd), Compose (Docker or Podman), Kubernetes; native / compose / k8s differ only in `providers/` and templates |
| Services | PostGIS, Tomcat, GeoServer, QGIS Server, RustGeoServer (experimental), MapProxy, Caddy **or** Nginx **or** an external proxy, web map; mobile *map templates* (React Native, Flutter). **No Redis, no MapServer** |
| Lifecycle | `ops.status/control/logs`, `deploy.deploy/clean`, deployment records and rollback, journal and operation lock |
| Multi-server | server profiles with pinned host keys over SSH (flag `multi_server`); agentless |
| Monitoring | collectors, SQLite history, alert state machine, webhook / e-mail, Prometheus text (flags `monitoring`, `prometheus`) |
| Security | scoped API tokens (`read < operate < admin`), browser sessions with CSRF header, Host allow-list, auth rate limit, audit log; listens on 127.0.0.1 |
| Extensions | in-process Python entry points (`gisstack.plugins`, contract 1, flag `plugins`) |
| Quality | unit suite, opt-in real-system suites, GitHub workflows (tests, integration, podman, rustgeoserver, codeql, release with cosign) |

## 2. What is reused (and therefore not built twice)

| Platform need | Reused |
|---|---|
| Management API, contracts, OpenAPI | `api/registry.py`, `schema.py`, `mount.py` |
| Authentication of API clients | `api/auth.py` tokens and scopes |
| Service lifecycle and status | `ops`, `deploy`, `providers` |
| Node connection settings | `servers/store.py` profiles (a node refers to one; it has no settings of its own) |
| Jobs and operation history | `api/jobs.py`, `journal.py`, `deployments.py` |
| Metrics and alerts | `monitoring/` |
| Gateway selection and safe switching | `webserver.py`, `webproxy.py`, generated entry scripts |
| Hardening defaults | `hardening.py` |

## 3. Gaps

| Gap | Consequence | Phase |
|---|---|---|
| No users, roles, MFA, sessions with refresh; the only identities are tokens | no per-person accountability; a mobile client cannot log in properly | 1 (design), 2-5 |
| No agent: every remote operation needs inbound SSH from the managing machine | nodes behind NAT cannot be managed | 2 |
| Job state lives in the web process memory; one mutating job at a time | jobs are lost on restart; no per-node queues | 2 |
| In-process plugins only (trusted code) | third-party or non-Python extensions are not possible safely | 1 (manifest), 3 (runtime) |
| Gateways are templates, not an adapter with route registration | a plugin cannot add a route | 4 |
| No MapServer, no OpenResty | | 4 |
| No central registry of services / nodes | each interface derived its own view | **1 (done)** |
| No mobile management application | | 6 |

## 4. Target architecture

```mermaid
flowchart LR
  subgraph Clients
    W[Web dashboard]; C[CLI]; M[Flutter app]
  end
  subgraph Control["Control Plane (this package, optional on a central server)"]
    API["/api/v1"] --> REG["service / node / plugin registries"]
    API --> JOBS[jobs, audit, deployments]
    API --> MON[monitoring and alerts]
  end
  W & C & M -->|HTTPS| API
  subgraph Node["Managed node"]
    AG[Node Agent] --> CORE["ops / deploy / providers (mode=local)"]
    GW["gateway: Caddy | Nginx | external"] --> ENG["GeoServer, QGIS Server, MapProxy, RustGeoServer, plugins"]
    ENG --> DB[(PostGIS)]
  end
  AG -->|outbound HTTPS| API
  GIS[GIS clients] -->|WMS / WFS / WMTS| GW
```

**Data plane rule:** GIS requests go client → node gateway → engine. The Control Plane is never on that path; if it is down, maps keep being served.

**Standalone rule:** a single server needs none of: central server, agent, mobile app, monitoring, plugin registry.

## 5. Component responsibilities and dependency boundaries

```
core < runner < transport < providers < ops/deploy/... < services < control < api < cli / webgui / desktop
```

| Boundary | Interface |
|---|---|
| Core ↔ runtime environment | `providers.base.Provider` |
| Core ↔ GIS engine | service definition (`control/inventory.py`) for common operations; engine managers (`geoserver/`, `mapproxy/`, `postgis/`) for engine-specific ones |
| Core ↔ gateway | `webserver` / `webproxy` today; a route-registration adapter is Phase 4 |
| Core ↔ plugin | the manifest (`control/manifest.py`) and HTTP; never an import |
| Core ↔ node | `control/nodes.py` + `transport` today; the agent protocol in Phase 2 |
| Clients ↔ platform | `/api/v1` only; internal Python functions are not contracts |

`control/` reads and describes. It never changes a machine; changes stay in `ops` / `deploy`, so safety rules exist once.

One exception to the diagram: `control/manifest.py` imports the dependency-free validator `api/schema.py`.

## 6. Architectural decisions

| # | Decision | Why | Cost accepted |
|---|---|---|---|
| A1 | Extend the Python package; no new Core language | validation, providers, safety rules and tests are there | Python must be present on managed nodes |
| A2 | The existing `/api/v1` is the Control API | one contract, scope matrix and OpenAPI drift tests already exist | Flask / waitress: no WebSocket (see A6) |
| A3 | Registries are read models over config, catalog and `ops` | no second lifecycle system | state is only as fresh as the last question |
| A4 | A node references a server profile | one place for keys paths and host pins | an ssh node needs the `multi_server` flag to be asked live |
| A5 | Out-of-process plugins described by a closed manifest schema; containers first | isolation by the engine, any language, host access not expressible | native / WASM / package runtimes are refused until designed |
| A6 | Agent: outbound HTTPS long-polling first, WebSocket later | works with the current server stack and through proxies | seconds of latency for job pick-up |
| A7 | Storage: owner-only JSON files for registries now; SQLite when users and agents arrive | same as existing stores, no migration burden yet | not for high write rates |
| A8 | New features behind the flag `platform`, off by default | existing installations are unchanged | |
| A9 | The in-process entry-point plugins stay, documented as **trusted extensions** | removing them breaks users | they are not sandboxed; see PLUGIN_ARCHITECTURE |

## 7. Gateways and engines (Phase 4 notes, not verified)

- **Nginx and Caddy** are equal choices today (same routes, same switching safety). A common adapter should add: route registration from manifests,
  collision detection (`manifest.check_set` already covers plugin routes), backup and rollback of generated configuration.
- **OpenResty**: Nginx-compatible, so the Nginx templates are a likely starting point; adds Lua at the edge. Optional only. Not investigated with a running server.
- **MapServer**: a CGI / FastCGI engine configured by mapfiles; container images exist upstream. Needed: image choice and pinning, mapfile management,
  health probe, route. **Feasibility has not been tested**; it is not in the service registry until it can be deployed.

## 8. Deployment models

| Model | State |
|---|---|
| Single node, standalone | supported today |
| One management machine operating one remote server at a time over SSH | supported today (flag `multi_server`); node registry added (flag `platform`) |
| Central management + agents | Phase 2 |
| Kubernetes-managed | the k8s target deploys one stack; a managing operator is a later idea |

## 9. Migration strategy

1. Everything new is additive: no configuration field changed, no schema version bump, no generated file differs.
2. `nodes.json` has its own `version`; a newer file is refused, never rewritten.
3. Server profiles stay as they are; registering a node is optional.
4. When users arrive (SQLite), existing tokens keep working and map to roles (SECURITY_ARCHITECTURE).
5. The classic page and legacy `/api/*` are retired as already planned in [LEGACY-API](LEGACY-API.md).

## 10. Phases

| Phase | Content | State |
|---|---|---|
| 1 | audit, architecture, service registry, node registry, API contracts, authentication design, manifest specification | **implemented** (authentication: design only) |
| 2 | users / roles / refresh tokens, Node Agent, persistent jobs | next |
| 3 | plugin runtime (container lifecycle), example plugin services | planned |
| 4 | gateway adapter, route registration, MapServer, OpenResty study | planned |
| 5 | dashboard on the registries | planned |
| 6 | Flutter application | planned |
| 7 | multi-node production readiness | planned |

### Next milestone (Phase 2a: identity)

Users stored with scrypt password hashes, the six roles mapped to permissions, access + rotating refresh tokens, TOTP MFA, session list and
revocation, `/api/v1/auth/*`, audit of every authentication event, and the route table declaring a permission per route. Agent enrolment
(Phase 2b) builds on it.
