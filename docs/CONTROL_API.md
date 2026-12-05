# Control API

The Control API **is** the existing `/api/v1` ([API.md](API.md), generated; [openapi.json](openapi.json)). Platform features extend it.

## Conventions (in force)

- Envelope `{data, error: {code, message, details?}, meta: {version, request_id}}`; stable error codes.
- `Authorization: Bearer <token>` (`gisstack token create --scope read|operate|admin`) or a browser session with `X-GisStack: 1` on writes.
- Closed request schemas: unknown fields and query parameters are `400`.
- Long operations return a job id (`/jobs/{id}`); one mutating job at a time.
- Compatibility: within `v1`, only additions. A breaking change means `/api/v2` beside it.
- **Pagination** (new list routes): `?limit=1..200&offset=` → `{items, total, limit, offset}`.

## Added in platform Phase 1 (`GISSTACK_FEATURES=platform`)

| Route | Scope | Purpose |
|---|---|---|
| `GET /services[?kind=]`, `GET /services/{id}` | read | service definitions |
| `POST /services/inventory` | read | services a configuration selects; `live: true` asks the machine (locally or over SSH) |
| `GET /nodes`, `GET /nodes/{id}` | read | node registry |
| `PUT /nodes/{id}`, `DELETE /nodes/{id}` | admin | register / replace, remove (audited) |
| `POST /nodes/{id}/services` | read | inventory of the node's saved project |
| `POST /nodes/{id}/probe` | read | reachability of an ssh node (also needs `multi_server`) |
| `GET /plugins/manifest/schema` | read | manifest JSON Schema |
| `POST /plugins/manifest/validate` | read | validate manifest text; installs nothing |

```bash
export GISSTACK_FEATURES=platform
```

```bash
curl -s -H "Authorization: Bearer $TOKEN" 'http://127.0.0.1:8765/api/v1/services?kind=engine'
```

```bash
curl -s -H "Authorization: Bearer $ADMIN" -H 'Content-Type: application/json' -X PUT -d '{"connection":"local","project":"gisstack","roles":["gis"]}' http://127.0.0.1:8765/api/v1/nodes/lab
```

CLI equivalents (same functions): `gisstack service list|inventory`, `gisstack node add|list|show|remove`, `gisstack plugin-manifest validate|schema`.

All routes answer `404 feature_disabled` while the flag is off. The exact schemas and error codes are in [API.md](API.md).

## Planned groups (design; **not implemented**)

| Group | Routes (sketch) | Phase |
|---|---|---|
| Authentication | `/auth/login`, `/auth/refresh`, `/auth/logout`, `/auth/me`, `/auth/mfa/*`, `/auth/sessions` | 2 |
| Agents | `/agents/enrol`, `/agents/{id}/poll`, `/agents/{id}/jobs/{job}`, `/agents/{id}/report` | 2 |
| Services (by node) | `/nodes/{id}/services/{service}/{action}` (start, stop, restart, enable, disable, logs) | 2; today: `/ops/control`, `/ops/logs` |
| Plugins | `/plugins/installed`, install / enable / update / rollback / remove | 3 |
| Gateways | `/gateways/{node}/routes`, validate, reload, TLS status | 4; today: `/webserver/*` |
| Infrastructure, analytics | per-node metrics and history | 5; today: monitoring routes |
| Operations | persistent jobs with node and actor | 2; today: `/jobs`, journal, deployments |

## Not covered yet

General per-route rate limiting (only failed authentication is limited), idempotency keys, pagination of the older list routes.
