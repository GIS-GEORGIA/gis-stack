# Plugin manifest (`apiVersion: gisstack.io/v1`)

Implemented: parsing and validation (`gisstack/control/manifest.py`). **Not implemented: installing or running plugins.**

```bash
GISSTACK_FEATURES=platform gisstack plugin-manifest validate examples/plugins/go/plugin.yaml
```

The machine-readable schema: `gisstack plugin-manifest schema`, or `GET /api/v1/plugins/manifest/schema`.

## Fields

| Field | Required | Meaning and rules |
|---|---|---|
| `apiVersion`, `kind` | yes | `gisstack.io/v1`, `Plugin` |
| `metadata.id` | yes | `[a-z][a-z0-9-]{1,39}`; not the name of a platform service (`postgis`, `geoserver`, `caddy`, `gisstack`, ...) |
| `metadata.name`, `version`, `publisher.name` | yes | version is semantic (`1.2.3`); `publisher.url` must be https; `description`, `license` optional |
| `compatibility.gisstack` | yes | e.g. `">=0.1.7,<1.0.0"`; a manifest that excludes the running version is invalid |
| `runtime.type` | yes | `container`. `python`, `executable`, `wasm` are reserved and refused |
| `runtime.language` | yes | `python`, `go`, `nodejs`, `java`, `rust`, `other` |
| `runtime.image` | container | fixed tag or `@sha256:` digest, never `latest`; a missing digest is a warning |
| `runtime.command`, `args` | no | entry point override |
| `network.internalPort`, `routes` | no | routes are `/api/<name>/`; reserved: the platform's names (`v1`, `v2`, `gisstack`, `platform`, `admin`, `auth`) and every path of the management server (`ops`, `deploy`, `session`, `projects`, ...). A port needs `health` |
| `health.path`, `intervalSeconds`, `timeoutSeconds` | with a port | |
| `resources.cpu`, `memory`, `pids` | no | defaults `0.5`, `256Mi`, `256`; at most 64 CPU / 256Gi |
| `permissions.network` | no | `postgis`, `geoserver`, `tomcat`, `qgis_server`, `rustgeoserver`, `mapproxy`, `internet`. Default: none |
| `permissions.storage[]` | no | `volume` (a name, never a host path), `mountPath` (not a system directory, no overlap), `readOnly` (**default true**) |
| `permissions.database` | no | `access: none` (default) or `read` with `schemas`; `read` needs `postgis` in `network`. There is no write access in v1 |
| `dependencies[]` | no | service ids or `plugin:<id>`; checked across a set (missing, circular) |
| `configuration.schema` | no | schema object with a closed keyword set (`type`, `title`, `description`, `default`, `enum`, `properties`, `required`, `additionalProperties` as true/false, `items`, `minimum`, `maximum`, `minLength`, `maxLength`, `pattern`, `minItems`, `maxItems`); names that look like secrets are refused, also inside `default` / `enum` |
| `secrets[]` | no | `name` (`UPPER_CASE`, not `GISSTACK_*`), `required`, `description`. **References only; a value cannot be written** |
| `upgrade.minimumFrom`, `backupRequired` | no | upgrade requirements |

Every unknown field is an error. That is the main safety property: `privileged`, `hostNetwork`, capabilities, host paths or the container
engine socket cannot be expressed.

## Parsing limits

64 KiB, nesting at most 32 levels, one YAML document, no anchors or aliases, no duplicate or non-string keys, safe loader. Only JSON values (no
dates, sets, binary, NaN, huge numbers). No control or invisible formatting characters (a newline is allowed only in `metadata.description`);
error messages show anything unprintable as an escape.

Volume names are private to the plugin: the future runtime must create volumes under the plugin's id, so a name can never select a volume of
the stack or of another plugin.

## Example

See [`examples/plugins/python/plugin.yaml`](../examples/plugins/python/plugin.yaml).

## What validation does *not* prove

That the image exists, is what the publisher built, or behaves as declared. Integrity fields beyond the image digest (signatures) are not defined yet.
The secret-name heuristic can reject an innocent name such as `bypass`; rename the property.

## Versioning

Adding optional fields keeps `v1`; because unknown fields are errors, an older gis-stack refuses a manifest that uses them (raise
`compatibility.gisstack` accordingly). Changing meaning or removing a field means `gisstack.io/v2`.
