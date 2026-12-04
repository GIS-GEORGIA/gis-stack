# Multi-node

## Implemented

- **Server profiles** (flag `multi_server`, [SERVERS.md](SERVERS.md)): address, key *path*, pinned host key; SSH, no agent.
- **Node registry** (flag `platform`): `~/.gisstack/nodes.json` (0600).

| Field | Meaning |
|---|---|
| `id`, `name` | identity in the registry |
| `connection` | `local` or `ssh` (`agent` is reserved) |
| `server` | ssh only: server profile id |
| `project` | saved project that describes the node's stack |
| `groups`, `roles`, `labels` | organisation; roles: gateway, gis, database, cache, processing, monitoring |
| `usable`, `problem` | computed: profile exists and its host key is pinned |

A node entry never says "online". Ask: `POST /nodes/{id}/probe` or `POST /nodes/{id}/services {"live": true}`.
`PUT` replaces the whole entry. Deleting a node touches neither the machine nor its profile.

```mermaid
flowchart LR
  N1["node: lab (local)"] --> P1[project: gisstack]
  N2["node: east (ssh)"] --> S[server profile + pinned key] --> M[remote machine]
  N2 --> P2[project: east_gis]
```

```bash
export GISSTACK_FEATURES=platform,multi_server
```

```bash
gisstack node add east --connection ssh --server east --project east_gis --role gis --group prod
```

```bash
gisstack node list --group prod
```

## Not implemented

**Multi-node remote execution is not implemented:** no operation spans several nodes, and there is no agent.

Online/offline tracking, node and agent versions, per-node alerts, comparing resource usage across nodes, per-node authorization (any token with
the scope may act on any node), jobs queued per node. `roles` describe a node; they grant nothing.

## Clustering

No cluster is built and Kubernetes is not required. Several independent nodes with one registry is the model; shared state (database replication,
shared GeoServer data) is out of scope until designed.
