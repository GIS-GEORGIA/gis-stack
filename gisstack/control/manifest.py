"""Plugin manifest, `apiVersion: gisstack.io/v1` (docs/PLUGIN_MANIFEST.md).

The manifest is what an independently developed service - in any language, shipped as a container image - declares about itself.
This module only parses and validates it; nothing is downloaded, installed or started.  The input is untrusted:

* parsing: size and nesting limits, one document, no YAML anchors / aliases, no duplicate keys, safe loader only, plain JSON values only;
* shape: a closed schema - every unknown field is an error, so `privileged`, `hostNetwork`, host paths or inline secret values cannot
  even be expressed;
* meaning: pinned images, route prefixes that cannot shadow the platform's own, mount paths that cannot cover system directories,
  secrets by reference only, a supported gis-stack version.

These are the plugins that run *outside* the Core process.  The in-process Python entry points of `gisstack.plugins` are a different,
older mechanism for trusted extensions and are not described by manifests."""
from __future__ import annotations

import copy
import math
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional

import yaml

from .. import __version__
from ..api.schema import Schema, validate as validate_schema
from ..core.errors import GisStackError

API_VERSION = "gisstack.io/v1"
KIND = "Plugin"
MAX_BYTES = 65_536
MAX_NESTING = 32                                          # a real manifest needs about 8; PyYAML's scanner is quadratic in the nesting depth
RUNTIME_TYPES = ("container", "python", "executable", "wasm")
SUPPORTED_RUNTIMES = ("container",)                       # the others are reserved names: accepted by the schema, refused by the validator
LANGUAGES = ("python", "go", "nodejs", "java", "rust", "other")
SERVICES = ("postgis", "geoserver", "tomcat", "qgis_server", "rustgeoserver", "mapproxy")      # platform services a plugin may ask to reach
EGRESS = "internet"
# `/api/<segment>/` a plugin may not claim: the platform's own, and every path the management web server uses (a test keeps this complete)
RESERVED_ROUTE_SEGMENTS = ("v1", "v2", "gisstack", "platform", "admin", "auth", "apply", "backup", "bundle", "catalog", "clean", "deploy", "existing",
                           "i18n", "job", "jobs", "logout", "ops", "preflight", "preview", "project", "projects", "save", "session", "settings", "update")
RESERVED_IDS = (*SERVICES, "qgis", "caddy", "nginx", "webmap", "gisstack")                       # names of the platform's own services
FORBIDDEN_MOUNTS = ("/proc", "/sys", "/dev", "/etc", "/run", "/var/run", "/boot", "/root", "/usr", "/bin", "/sbin", "/lib", "/lib64")
DEFAULT_RESOURCES = {"cpu": "0.5", "memory": "256Mi", "pids": 256}
MAX_CPU, MAX_MEMORY_MI = 64.0, 256 * 1024

_ID = r"^[a-z][a-z0-9-]{1,39}$"
_NAME = r"^[a-z][a-z0-9-]{0,62}$"
_SEMVER = r"^(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})\.(0|[1-9][0-9]{0,8})(-[0-9A-Za-z.-]+)?$"
_IMAGE = r"^[a-z0-9][a-z0-9._-]*(:[0-9]+)?(/[a-z0-9][a-z0-9._-]*)*(:[A-Za-z0-9_][A-Za-z0-9._-]{0,127})?(@sha256:[0-9a-f]{64})?$"
_ENV = r"^[A-Z][A-Z0-9_]{0,63}$"
_SECRETISH = re.compile(r"pass|secret|token|api[-_]?key|private[-_]?key|credential", re.I)


def _obj(props: dict[str, Schema], required: tuple[str, ...] = ()) -> Schema:
    return {"type": "object", "additionalProperties": False, "required": list(required), "properties": props}


def _str(max_len: int = 200, pattern: str = "", min_len: int = 1) -> Schema:
    s: Schema = {"type": "string", "minLength": min_len, "maxLength": max_len}
    if pattern:
        s["pattern"] = pattern
    return s


def _arr(items: Schema, max_items: int = 32) -> Schema:
    return {"type": "array", "items": items, "maxItems": max_items}


SCHEMA: Schema = _obj({
    "apiVersion": {"type": "string", "const": API_VERSION},
    "kind": {"type": "string", "const": KIND},
    "metadata": _obj({"id": _str(40, _ID), "name": _str(80), "version": _str(64, _SEMVER), "description": _str(500, min_len=0), "license": _str(80),
                      "publisher": _obj({"name": _str(120), "url": _str(300, r"^https://")}, ("name",))}, ("id", "name", "version", "publisher")),
    "compatibility": _obj({"gisstack": _str(100)}, ("gisstack",)),
    "runtime": _obj({"type": {"type": "string", "enum": list(RUNTIME_TYPES)}, "language": {"type": "string", "enum": list(LANGUAGES)},
                     "image": _str(300, _IMAGE), "command": _arr(_str(300)), "args": _arr(_str(300, min_len=0), 64)}, ("type", "language")),
    "network": _obj({"internalPort": {"type": "integer", "minimum": 1, "maximum": 65535}, "routes": _arr(_str(80, r"^/api/[a-z0-9][a-z0-9-]{0,39}/$"), 8)},
                    ("internalPort",)),
    "health": _obj({"path": _str(200, r"^/[A-Za-z0-9._~/-]*$"), "intervalSeconds": {"type": "integer", "minimum": 5, "maximum": 3600},
                    "timeoutSeconds": {"type": "integer", "minimum": 1, "maximum": 60}}, ("path",)),
    "resources": _obj({"cpu": _str(8, r"^[0-9]{1,2}(\.[0-9]{1,3})?$"), "memory": _str(10, r"^[1-9][0-9]{0,5}(Mi|Gi)$"), "pids": {"type": "integer", "minimum": 16, "maximum": 4096}}),
    "permissions": _obj({"network": _arr({"type": "string", "enum": [*SERVICES, EGRESS]}),
                         "storage": _arr(_obj({"volume": _str(63, _NAME), "mountPath": _str(200, r"^/[A-Za-z0-9._/-]+$"), "readOnly": {"type": "boolean"}},
                                              ("volume", "mountPath")), 8),
                         "database": _obj({"access": {"type": "string", "enum": ["none", "read"]}, "schemas": _arr(_str(63, r"^[a-z_][a-z0-9_]{0,62}$"))}, ("access",))}),
    "dependencies": _arr(_str(48, r"^(plugin:)?[a-z][a-z0-9_-]{1,39}$")),
    "configuration": _obj({"schema": {"type": "object"}}, ("schema",)),
    "secrets": _arr(_obj({"name": _str(64, _ENV), "required": {"type": "boolean"}, "description": _str(200, min_len=0)}, ("name",))),
    "upgrade": _obj({"minimumFrom": _str(64, _SEMVER), "backupRequired": {"type": "boolean"}}),
}, ("apiVersion", "kind", "metadata", "compatibility", "runtime"))


class ManifestError(GisStackError):
    code = "validation"


@dataclass
class Result:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    manifest: Optional[dict[str, Any]] = None             # normalised (defaults filled in); only when there are no errors

    @property
    def valid(self) -> bool:
        return not self.errors

    def as_dict(self) -> dict[str, Any]:
        return {"valid": self.valid, "errors": self.errors, "warnings": self.warnings, "manifest": self.manifest}


# --------------------------------------------------------------------------- parsing
class _Loader(yaml.SafeLoader):
    """SafeLoader that also refuses duplicate and non-string keys."""


def _mapping(loader: _Loader, node: yaml.MappingNode) -> dict[Any, Any]:
    seen: set[Any] = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=True)
        if not isinstance(key, str):
            raise ManifestError(f"line {key_node.start_mark.line + 1}: keys must be strings")
        if key in seen:
            raise ManifestError(f"line {key_node.start_mark.line + 1}: duplicate key {key!r}")
        seen.add(key)
    return loader.construct_mapping(node, deep=True)


_Loader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping)


def parse(text: str) -> dict[str, Any]:
    """YAML (or JSON) text to a mapping.  Raises ManifestError."""
    if len(text.encode("utf-8", errors="replace")) > MAX_BYTES:
        raise ManifestError(f"the manifest is larger than {MAX_BYTES} bytes")
    try:
        depth = 0
        for token in yaml.scan(text, Loader=yaml.SafeLoader):         # lazy: a hostile input is dropped at the first offending token
            if isinstance(token, (yaml.AnchorToken, yaml.AliasToken)):
                raise ManifestError("YAML anchors and aliases are not allowed")
            if isinstance(token, (yaml.FlowSequenceStartToken, yaml.FlowMappingStartToken, yaml.BlockSequenceStartToken, yaml.BlockMappingStartToken)):
                depth += 1
                if depth > MAX_NESTING:
                    raise ManifestError("the manifest is nested too deeply")
            elif isinstance(token, (yaml.FlowSequenceEndToken, yaml.FlowMappingEndToken, yaml.BlockEndToken)):
                depth -= 1
        data = yaml.load(text, Loader=_Loader)  # noqa: S506  # nosec B506
    except ManifestError:
        raise
    except RecursionError as e:
        raise ManifestError("the manifest is nested too deeply") from e
    except (yaml.YAMLError, ValueError) as e:
        raise ManifestError(f"not valid YAML: {str(e).splitlines()[0][:200]}") from e
    if not isinstance(data, dict):
        raise ManifestError("a manifest is one mapping (apiVersion, kind, metadata, ...)")
    return data


# --------------------------------------------------------------------------- validation
def _printable(text: str) -> str:
    """Error messages quote keys and values of an untrusted file and are printed on terminals: anything invisible is shown as an escape."""
    return "".join(c if c.isprintable() else c.encode("unicode_escape").decode("ascii") for c in text)[:500]


def _not_plain(value: Any, path: str = "", depth: int = 0) -> Iterator[str]:
    """Only what JSON can carry (YAML also knows dates, sets, bytes, NaN), and no invisible characters in strings: these values are answered by
    the API and will end up in generated files.  (`$` in a schema pattern also matches before a trailing newline.)"""
    here = path or "$"
    if depth > MAX_NESTING:
        yield f"{here}: nested too deeply"
    elif isinstance(value, str):
        allowed = "\n" if path == "metadata.description" else ""
        if any(unicodedata.category(c) in ("Cc", "Cf", "Cs", "Zl", "Zp") and c not in allowed for c in value):
            yield f"{here}: control characters and invisible formatting characters are not allowed"
    elif isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                yield f"{here}: keys must be strings"
                continue
            yield from _not_plain(k, f"{path}.<key>", depth + 1)
            yield from _not_plain(v, f"{path + '.' if path else ''}{k}", depth + 1)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            yield from _not_plain(v, f"{path}[{i}]", depth + 1)
    elif isinstance(value, float):
        if not math.isfinite(value):
            yield f"{here}: NaN and infinity are not allowed"
    elif isinstance(value, int):
        if abs(value) > 2**53:
            yield f"{here}: the number is too large"
    elif value is not None:
        yield f"{here}: {type(value).__name__} is not a JSON value (quote it to make it text)"


def _version(text: str) -> tuple[int, int, int]:
    m = re.match(r"([0-9]+)\.([0-9]+)\.([0-9]+)", text)
    if not m:
        raise ValueError(text)
    return int(m.group(1)), int(m.group(2)), int(m.group(3))


def satisfies(version: str, constraint: str) -> bool:
    """`>=0.1.7,<2.0.0` - comparisons on major.minor.patch, all of which must hold.  Raises ValueError for a malformed constraint."""
    ops = {">=": lambda a, b: a >= b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, "<": lambda a, b: a < b, "==": lambda a, b: a == b}
    have = _version(version)
    results = []
    for part in constraint.split(","):
        m = re.fullmatch(r"\s*(>=|<=|==|>|<)\s*([0-9]{1,9}\.[0-9]{1,9}\.[0-9]{1,9})\s*", part)
        if not m:
            raise ValueError(part)
        results.append(ops[m.group(1)](have, _version(m.group(2))))
    return all(results)


def _memory_mi(text: str) -> int:
    return int(text[:-2]) * (1024 if text.endswith("Gi") else 1)


def _check_runtime(m: dict[str, Any], r: Result) -> None:
    rt = m["runtime"]
    if rt["type"] not in SUPPORTED_RUNTIMES:
        r.errors.append(f"runtime.type: {rt['type']!r} is reserved and not supported yet; use {', '.join(SUPPORTED_RUNTIMES)}")
        return
    image = rt.get("image")
    if not image:
        r.errors.append("runtime.image: is required for a container plugin")
        return
    if "@sha256:" in image:
        return
    tag = image.rsplit("/", 1)[-1].partition(":")[2]
    if not tag or tag == "latest":
        r.errors.append("runtime.image: needs a fixed tag or an @sha256 digest (not `latest`)")
    else:
        r.warnings.append("runtime.image: not pinned by digest, so the same tag may later name a different image")


def _check_network(m: dict[str, Any], r: Result) -> None:
    net = m.get("network")
    if net and "health" not in m:
        r.errors.append("health: is required for a plugin that listens on a port")
    if "health" in m and not net:
        r.errors.append("network.internalPort: is required for a health check")
    routes = (net or {}).get("routes", [])
    for route in routes:
        if route.split("/")[2] in RESERVED_ROUTE_SEGMENTS:
            r.errors.append(f"network.routes: {route} is reserved for the platform")
    if len(set(routes)) != len(routes):
        r.errors.append("network.routes: the same route twice")


def _check_permissions(m: dict[str, Any], r: Result) -> None:
    perms = m.get("permissions", {})
    network = perms.get("network", [])
    if EGRESS in network:
        r.warnings.append("permissions.network: asks for outbound internet access")
    paths: list[str] = []
    for i, vol in enumerate(perms.get("storage", [])):
        mp = vol["mountPath"]
        parts = mp.split("/")[1:]
        if any(p in ("", ".", "..") for p in parts):
            r.errors.append(f"permissions.storage[{i}].mountPath: must be a normalised absolute path")
        elif any(mp == f or mp.startswith(f + "/") for f in FORBIDDEN_MOUNTS):
            r.errors.append(f"permissions.storage[{i}].mountPath: {mp} covers a system directory")
        elif any(mp == p or mp.startswith(p + "/") or p.startswith(mp + "/") for p in paths):
            r.errors.append(f"permissions.storage[{i}].mountPath: overlaps another volume")
        paths.append(mp)
    db = perms.get("database", {})
    if db.get("access") == "read":
        if "postgis" not in network:
            r.errors.append("permissions.database: access needs `postgis` in permissions.network")
        if not db.get("schemas"):
            r.errors.append("permissions.database.schemas: name the schemas the plugin may read")
    elif db.get("schemas"):
        r.errors.append("permissions.database.schemas: only with access `read`")


def _check_declarations(m: dict[str, Any], r: Result) -> None:
    deps = m.get("dependencies", [])
    if len(set(deps)) != len(deps):
        r.errors.append("dependencies: the same dependency twice")
    for d in deps:
        if d == f"plugin:{m['metadata']['id']}":
            r.errors.append("dependencies: a plugin cannot depend on itself")
        elif not d.startswith("plugin:") and d not in SERVICES:
            r.errors.append(f"dependencies: unknown service {d!r} (services: {', '.join(SERVICES)}; plugins as plugin:<id>)")
    names = [s["name"] for s in m.get("secrets", [])]
    if len(set(names)) != len(names):
        r.errors.append("secrets: the same name twice")
    for n in names:
        if n.startswith("GISSTACK_"):
            r.errors.append(f"secrets: the prefix GISSTACK_ is reserved ({n})")
    conf = m.get("configuration", {}).get("schema")
    if conf is not None:
        _check_configuration(conf, r, "configuration.schema")


CONFIGURATION_KEYWORDS = ("type", "title", "description", "default", "enum", "properties", "required", "additionalProperties", "items",
                          "minimum", "maximum", "minLength", "maxLength", "pattern", "minItems", "maxItems")


def _keys(value: Any) -> Iterator[str]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield str(k)
            yield from _keys(v)
    elif isinstance(value, list):
        for v in value:
            yield from _keys(v)


def _check_configuration(schema: Any, r: Result, path: str, depth: int = 0) -> None:
    if depth > 10 or not isinstance(schema, dict):
        r.errors.append(f"{path}: must be a schema object, at most 10 levels deep")
        return
    for key in schema:                                    # a closed set: no keyword can hide properties from the secret check below
        if key not in CONFIGURATION_KEYWORDS:
            r.errors.append(f"{path}.{key}: keyword is not supported")
    if "additionalProperties" in schema and not isinstance(schema["additionalProperties"], bool):
        r.errors.append(f"{path}.additionalProperties: true or false")
    for key in ("default", "enum"):
        for name in _keys(schema.get(key)):
            if _SECRETISH.search(name):
                r.errors.append(f"{path}.{key}: contains `{name}`, which looks like a secret")
    if schema.get("type") not in ("object", "array", "string", "integer", "number", "boolean"):
        r.errors.append(f"{path}.type: object, array, string, integer, number or boolean")
    props = schema.get("properties", {})
    if not isinstance(props, dict):
        r.errors.append(f"{path}.properties: must be a mapping")
        return
    for name, sub in props.items():
        if _SECRETISH.search(str(name)):
            r.errors.append(f"{path}.properties.{name}: looks like a secret; declare it under `secrets` (configuration is stored and shown in clear text)")
        _check_configuration(sub, r, f"{path}.properties.{name}", depth + 1)
    if "items" in schema:
        _check_configuration(schema["items"], r, f"{path}.items", depth + 1)


def check(data: Any, version: str = __version__) -> Result:
    """Validate a parsed manifest.  Never raises for bad data."""
    r = Result()
    r.errors += [_printable(e) for e in _not_plain(data)]
    if not r.errors:
        r.errors += [_printable(e) for e in validate_schema(data, SCHEMA)]
    if r.errors:
        return r                                          # the semantic checks rely on the shape
    try:
        if not satisfies(version, data["compatibility"]["gisstack"]):
            r.errors.append(f"compatibility.gisstack: {data['compatibility']['gisstack']} excludes this version ({version})")
    except ValueError:
        r.errors.append("compatibility.gisstack: comparisons such as `>=0.1.7,<2.0.0`")
    if data["metadata"]["id"] in RESERVED_IDS:
        r.errors.append(f"metadata.id: {data['metadata']['id']!r} is the name of a platform service")
    _check_runtime(data, r)
    _check_network(data, r)
    _check_permissions(data, r)
    _check_declarations(data, r)
    res = data.get("resources", {})
    full = {**DEFAULT_RESOURCES, **res}
    if not 0 < float(full["cpu"]) <= MAX_CPU:
        r.errors.append(f"resources.cpu: more than 0 and at most {MAX_CPU:g}")
    if not 16 <= _memory_mi(full["memory"]) <= MAX_MEMORY_MI:
        r.errors.append(f"resources.memory: between 16Mi and {MAX_MEMORY_MI // 1024}Gi")
    if "resources" not in data:
        r.warnings.append(f"resources: not declared; the defaults apply ({DEFAULT_RESOURCES['cpu']} CPU, {DEFAULT_RESOURCES['memory']})")
    r.errors, r.warnings = [_printable(e) for e in r.errors], [_printable(w) for w in r.warnings]
    if r.valid:
        out = copy.deepcopy(data)
        out["resources"] = full
        out["permissions"] = {"network": [], "storage": [], "database": {"access": "none"}, **out.get("permissions", {})}
        for vol in out["permissions"]["storage"]:
            vol.setdefault("readOnly", True)              # least privilege: writing is asked for explicitly
        r.manifest = out
    return r


def check_text(text: str) -> Result:
    try:
        return check(parse(text))
    except ManifestError as e:
        return Result(errors=[_printable(str(e))])


def check_set(manifests: list[dict[str, Any]]) -> list[str]:
    """Conflicts between manifests that are each valid on their own: ids, routes, missing or circular plugin dependencies."""
    errors: list[str] = []
    by_id: dict[str, dict[str, Any]] = {}
    owner: dict[str, str] = {}
    for m in manifests:
        pid = m["metadata"]["id"]
        if pid in by_id:
            errors.append(f"{pid}: declared twice")
        by_id[pid] = m
        for route in m.get("network", {}).get("routes", []):
            if route in owner:
                errors.append(f"{pid}: route {route} already belongs to {owner[route]}")
            else:
                owner[route] = pid
    graph = {pid: [d[len("plugin:"):] for d in m.get("dependencies", []) if d.startswith("plugin:")] for pid, m in by_id.items()}
    for pid, deps in graph.items():
        errors += [f"{pid}: depends on the plugin {d}, which is not part of the set" for d in deps if d not in graph]
    state: dict[str, int] = {}

    def visit(n: str, stack: list[str]) -> None:
        if state.get(n) == 1:
            errors.append("circular dependency: " + " -> ".join(stack[stack.index(n):] + [n]))
        if state.get(n):
            return
        state[n] = 1
        for d in graph.get(n, []):
            visit(d, [*stack, n])
        state[n] = 2

    for n in sorted(graph):
        visit(n, [])
    return errors
