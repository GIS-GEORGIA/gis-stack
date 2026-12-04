# Observability

## Exists ([MONITORING.md](MONITORING.md), flags `monitoring`, `prometheus`)

Read-only collection of host, container, service and PostgreSQL facts; SQLite history; alert rules with deduplication by cause; webhook and e-mail
with an outbox and back-off; Prometheus text output. A missing source gives no metric and an error entry, never an invented number.

## Design (not implemented)

```mermaid
flowchart LR
  N[node: collectors] -->|report| C[control server history]
  C --> D[dashboard / app]
  C --> A[alerts] --> CH["webhook, e-mail, web, push"]
  N -. optional .-> P[(Prometheus / Loki / OTel collector)]
```

- Prometheus, Grafana, Loki and OpenTelemetry stay **optional** integrations; none is installed by default.
- Every metric is labelled `measured`, `estimated` or `unavailable`.
- WMS / WFS / WMTS request counts and latency need gateway access logs or an engine extension (GeoServer's `monitor`); layer usage is available only
  where the engine reports it. Nothing of this is collected today.
- Mobile push needs Firebase Cloud Messaging / APNs, which are cloud services: strictly opt-in, and payloads must carry no host names or secrets.
  Web, e-mail and webhook notifications work without any cloud.
- New alert classes to add with their sources: node offline (agent), failed deployment / update (journal), security events (audit log).
