# Plugin architecture

## Two mechanisms, two trust levels

| | Trusted extensions (exists) | Plugins (manifest exists, runtime does not) |
|---|---|---|
| Form | Python entry point, [PLUGINS.md](PLUGINS.md) | container image + [manifest](PLUGIN_MANIFEST.md) |
| Runs | **inside the gis-stack process**, with its rights | separate container, least privilege |
| Language | Python | any |
| Install only if | you trust the code like gis-stack itself | still review it; the engine limits it |
| Flag | `plugins` | `platform` (validation only) |

Third-party code must use the second one. The first is kept so existing extensions keep working.

## Target runtime (Phase 3, design)

```mermaid
sequenceDiagram
  participant A as Admin
  participant C as Control API
  participant N as Node (agent or local)
  participant G as Gateway
  A->>C: manifest
  C->>C: validate (schema, rules, set conflicts)
  C-->>A: requested permissions
  A->>C: approve
  C->>N: install (pull by digest)
  N->>N: create container: no capabilities, no privilege gain, limits, own network
  N->>N: health check
  N->>G: add route (validate, back up, reload, roll back on failure)
```

Lifecycle states: `discovered → validated → installed → enabled → running`; `disabled`, `failed`. Update = new version beside the old, switch after
health passes, keep the previous for rollback. Uninstall keeps volumes unless purge is asked for explicitly.

Rules the runtime must keep:

- approval shows every permission; an update that asks for more needs approval again;
- one network per plugin, attached only to the services in `permissions.network`; no outbound internet without `internet`;
- database access = a dedicated read-only role limited to the declared schemas (the pattern RustGeoServer already uses);
- secrets mounted as files at run time, never in the manifest, image environment listing or logs;
- no host paths, no engine socket, no published host ports: traffic only through the gateway;
- the Core talks to a plugin over HTTP and treats every answer as untrusted data.

## Common interface a plugin service implements (design)

`GET <health.path>` → 200 when ready · `GET /info` → `{id, version}` · its own API below its route prefix · structured logs on stdout ·
terminates on SIGTERM. Authentication of requests arriving through the gateway is **not designed yet** and must be settled before Phase 3.

## Examples

`examples/plugins/{python,go,nodejs,java}/plugin.yaml` show the same manifest interface in four languages and are validated by the tests.
They are **manifests only**: no service source, no published image. Runnable examples come with the runtime that can execute them.

## Open questions for Phase 3

Image signature verification (cosign is already used for releases) · where approved manifests are stored · Compose vs Quadlet vs Kubernetes
mapping of limits and networks · rootless Podman networking.
