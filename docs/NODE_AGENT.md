# Node Agent — design (nothing is implemented)

Today remote nodes are managed agentlessly over SSH with pinned host keys ([SERVERS.md](SERVERS.md)); that stays supported.

## Shape

A small service in the same Python package that runs on the node and calls `ops` / `deploy` with `mode=local`, so status, lifecycle and safety
rules are the existing ones. It **opens no inbound port**.

```mermaid
sequenceDiagram
  participant O as Operator
  participant C as Control server
  participant A as Agent
  O->>C: create enrolment code (single use, short lived)
  O->>A: gisstack agent enrol --server URL --code ...
  A->>A: generate key pair (never leaves the node)
  A->>C: signing request + code (server certificate verified)
  C-->>A: client certificate, node id
  loop
    A->>C: long poll for jobs (mTLS)
    C-->>A: signed job {id, op, args, expires, nonce}
    A->>A: verify, check allow-list, journal
    A->>C: progress lines, result, health report
  end
```

## Security boundary

- Allow-listed operations only, each with a closed argument schema: `status`, `start|stop|restart|enable|disable`, `logs`, `apply <component>`,
  `backup create|verify`, metrics collection. **No shell, no arbitrary command, no file transfer.** `clean --purge`, restore and
  credential rotation stay local until separately designed.
- Jobs expire, carry a nonce the agent remembers until expiry (replay), and name the node they are for.
- Root work goes through a narrow privileged helper that accepts the same allow-list; the networked process is unprivileged.
- The container engine socket is never exposed on the network.
- Certificates are short-lived and renewed over the authenticated channel; revocation = the server stops accepting the node.
- Both sides audit. The agent can refuse operations the control server is allowed to request (local policy).

## Behaviour

Reconnect with exponential back-off and jitter; a job interrupted by a restart is reported as interrupted, never silently repeated.
Control server down → services and GIS traffic are unaffected.

## To decide before implementation

1. mTLS termination (Caddy / Nginx in front of the control server) and who runs the small CA; Python's standard library cannot issue certificates, so `openssl` or the `cryptography` dependency.
2. Long-polling now, WebSocket when the server stack allows it (decision A6).
3. Packaging: part of `gisstack-installer` or a separate package with fewer dependencies.
