# Security architecture

Existing findings and hardening history: [SECURITY-REVIEW-2026-11.md](SECURITY-REVIEW-2026-11.md), [SECURITY.md](../SECURITY.md).

## In force today

API tokens (hash only stored) with `read < operate < admin`; browser sessions with idle and absolute expiry and a CSRF header; Host allow-list;
failed-authentication rate limit; audit log without secrets; listening on 127.0.0.1; pinned SSH host keys; secrets in 0600 files; hardened
containers; signed releases.

**Missing:** user accounts, roles per person, MFA, refresh tokens, OIDC, per-node permissions, general API rate limiting, TLS in the web process
itself (put it behind a proxy). Do not expose the management API to the internet.

## Added by platform Phase 1

Feature off by default · registry changes need `admin` and are audited · a node stores no connection secret · manifests are untrusted input with a
closed schema ([PLUGIN_MANIFEST](PLUGIN_MANIFEST.md)) · nothing downloads or executes plugin code.

Known limits:

- A `read` token can ask for **live status**, which on an ssh node means the managing machine opens an SSH connection with the node's profile
  (the same as `/ops/status` and `/servers/{id}/probe` already allow). The scripts only read; there is no per-node restriction and no
  per-route rate limit yet. Give tokens only to callers you would let do that.
- Node changes made through the API are audited; the CLI, like the other CLI commands, acts as the local operating-system user and writes no audit record.
- No gateway route leads to a plugin: manifests add nothing to Caddy or Nginx. Authentication of requests that would reach a plugin through
  the gateway is **not designed yet** and must be before any route is created.
- The existing in-process Python plugins are trusted extensions with the rights of gis-stack. They are not sandboxed.
- Do not expose the management API directly to the public internet.

## Authentication design (Phase 2, not implemented)

| Topic | Design |
|---|---|
| Accounts | local users, passwords hashed with scrypt; first admin created on the server console only |
| Access token | opaque, 10-15 minutes, server-side lookup (immediate revocation) |
| Refresh token | single use, rotated on every use; reuse of an old one revokes the whole session family |
| MFA | TOTP with recovery codes; required for roles that can change anything |
| OIDC | an external provider as a second login method, authorisation code + PKCE; local accounts keep working (no cloud required) |
| Sessions | listed and revocable per user |
| Existing tokens | keep working as service credentials, mapped to the scope they have |

### Roles → permissions (proposal)

| Permission | Viewer | GIS Operator | Infra Operator | Plugin Admin | Security Admin | Platform Admin |
|---|---|---|---|---|---|---|
| read status, metrics | ✓ | ✓ | ✓ | ✓ | ✓ | ✓ |
| GIS content (layers, caches) | | ✓ | | | | ✓ |
| service lifecycle, deploy, backup | | | ✓ | | | ✓ |
| plugins | | | | ✓ | | ✓ |
| users, tokens, audit | | | | | ✓ | ✓ |
| nodes, platform settings | | | | | | ✓ |

Permissions are checked by the backend per route and per node, and again by the agent against its local policy. Clients enforce nothing.
Destructive operations keep requiring an explicit confirmation field.

## Threats to test as features arrive

Stolen token or refresh token · replayed agent job · agent acting for another node · malicious manifest or image · secret in a log · privilege
escalation from `operate` to `admin` · SSRF through node or plugin addresses · notification endpoints as an exfiltration path.
