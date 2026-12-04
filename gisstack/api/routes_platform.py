"""/api/v1 routes of the platform foundation (feature flag `platform`): service registry, node registry, plugin manifest validation.

Thin wrappers over `gisstack.control`.  Reading needs `read`; changing the node registry needs `admin` and is audited.  Nothing here
installs or runs a plugin, and nothing here changes a machine."""
from __future__ import annotations

from typing import Any

from ..control import inventory, manifest, nodes
from ..core.errors import ConfigError, GisStackError, ProjectError
from .. import config, projects
from ..servers import service as servers_service
from .mount import Req
from .registry import ApiError, registry
from .routes import BOOL, INT, STR, STRLIST, body, feature_gate, machine, remote
from .schema import Schema

R = registry.route
ID: Schema = {"type": "string", "pattern": "^[a-z][a-z0-9_-]{0,30}$"}
SERVICES: dict[str, Any] = {"tags": ("services",), "feature": "platform"}
NODES: dict[str, Any] = {"tags": ("nodes",), "feature": "platform"}
PLUGINS: dict[str, Any] = {"tags": ("plugins",), "feature": "platform"}
DEFINITION: Schema = registry.component("ServiceDefinition", {"type": "object", "required": ["id", "name", "kind", "maturity", "protocols", "operations"], "properties": {
    "id": STR, "name": STR, "kind": {"type": "string", "enum": list(inventory.KINDS)}, "maturity": {"type": "string", "enum": ["supported", "experimental"]},
    "protocols": STRLIST, "protocols_source": {"type": "string", "enum": ["declared"]}, "config_sections": STRLIST, "operations": STRLIST}})
INVENTORY: Schema = registry.component("Inventory", {"type": "object", "required": ["project", "target", "live", "services"], "properties": {
    "project": STR, "target": STR, "live": BOOL, "services": {"type": "array", "items": {"type": "object", "required": ["id", "runtime", "depends_on", "endpoints"], "properties": {
        "id": STR, "configured_version": {"type": ["string", "null"]}, "depends_on": STRLIST, "endpoints": STRLIST,
        "runtime": {"type": "object", "required": ["queried", "state"], "properties": {
            "queried": BOOL, "state": STR, "installed": {"type": ["boolean", "null"]}, "healthy": {"type": ["boolean", "null"]}}}}}}}})
NODE: Schema = registry.component("Node", {"type": "object", "required": ["id", "connection", "usable"], "properties": {
    "id": STR, "name": STR, "connection": {"type": "string", "enum": list(nodes.CONNECTIONS)}, "server": STR, "project": STR, "groups": STRLIST, "roles": STRLIST,
    "labels": {"type": "object", "additionalProperties": STR}, "created": INT, "updated": INT, "usable": BOOL, "problem": STR}})


def guarded(fn: Any, *a: Any, **kw: Any) -> Any:
    try:
        return fn(*a, **kw)
    except GisStackError as e:
        raise ApiError.from_exc(e) from e


# --------------------------------------------------------------------------- services
@R("GET", "/services", "Every service the platform knows: kind, declared protocols, supported operations", "read", **SERVICES,
   query={"type": "object", "additionalProperties": False, "properties": {"kind": {"type": "string", "enum": list(inventory.KINDS)}}},
   response={"type": "array", "items": DEFINITION})
def list_services(req: Req) -> list[dict[str, Any]]:
    return inventory.definitions(req.query.get("kind"))


@R("GET", "/services/{id}", "One service definition", "read", **SERVICES, errors=("not_found",), params={"id": "service id"}, response=DEFINITION)
def get_service(req: Req) -> dict[str, Any]:
    return guarded(inventory.definition, req.path["id"])


@R("POST", "/services/inventory", "The services a configuration selects, with dependencies and endpoints; live=true also asks the machine for their state", "read",
   **SERVICES, errors=("config", "hostkey_unknown", "transport", "timeout"), body=body({"live": BOOL}), response=INVENTORY)
def service_inventory(req: Req) -> dict[str, Any]:
    cfg, mode, ssh, target = machine(req)
    return remote(inventory.inventory, cfg, mode, ssh, target, req.body.get("live") is True)


# --------------------------------------------------------------------------- nodes
@R("GET", "/nodes", "Registered nodes, paginated and filtered", "read", **NODES, errors=("config",),
   query={"type": "object", "additionalProperties": False, "properties": {
       "group": ID, "role": {"type": "string", "enum": list(nodes.ROLES)}, "connection": {"type": "string", "enum": list(nodes.CONNECTIONS)},
       "limit": {"type": "integer", "minimum": 1, "maximum": 200}, "offset": {"type": "integer", "minimum": 0}}},
   response={"type": "object", "required": ["items", "total", "limit", "offset"], "properties": {
       "items": {"type": "array", "items": NODE}, "total": INT, "limit": INT, "offset": INT}})
def list_nodes(req: Req) -> dict[str, Any]:
    q = req.query
    found = guarded(nodes.list_nodes, q.get("group", ""), q.get("role", ""), q.get("connection", ""))
    limit, offset = q.get("limit", 50), q.get("offset", 0)
    return {"items": found[offset:offset + limit], "total": len(found), "limit": limit, "offset": offset}


@R("GET", "/nodes/{id}", "One registered node", "read", **NODES, errors=("not_found", "config"), params={"id": "node id"}, response=NODE)
def get_node(req: Req) -> dict[str, Any]:
    return guarded(nodes.get, req.path["id"])


@R("PUT", "/nodes/{id}", "Register a node, or replace its whole entry (connection: local, or ssh through an existing server profile)", "admin", **NODES,
   errors=("not_found", "config", "busy"), params={"id": "node id"},
   body={"type": "object", "additionalProperties": False, "required": ["connection"], "properties": {
       "name": STR, "connection": {"type": "string", "enum": list(nodes.AVAILABLE)}, "server": STR, "project": STR, "groups": STRLIST,
       "roles": {"type": "array", "items": {"type": "string", "enum": list(nodes.ROLES)}}, "labels": {"type": "object", "additionalProperties": STR}}},
   response=NODE)
def put_node(req: Req) -> dict[str, Any]:
    res = guarded(nodes.save, {**req.body, "id": req.path["id"]})
    req.app.config["AUDIT"].write(event="nodes.save", principal=req.principal.id, scope=req.principal.scope, node=res["id"], connection=res["connection"])
    return res


@R("DELETE", "/nodes/{id}", "Remove a node from the registry (the machine and its server profile are not touched)", "admin", **NODES,
   errors=("not_found", "config", "busy"), params={"id": "node id"}, response={"type": "object", "required": ["deleted"], "properties": {"deleted": STR}})
def delete_node(req: Req) -> dict[str, Any]:
    guarded(nodes.delete, req.path["id"])
    req.app.config["AUDIT"].write(event="nodes.delete", principal=req.principal.id, scope=req.principal.scope, node=req.path["id"])
    return {"deleted": req.path["id"]}


@R("POST", "/nodes/{id}/services", "The services of a node's saved project; live=true asks the node (ssh nodes also need the multi_server feature)", "read", **NODES,
   errors=("not_found", "not_ready", "config", "transport", "timeout"), params={"id": "node id"},
   body={"type": "object", "additionalProperties": False, "properties": {"live": BOOL}}, response=INVENTORY)
def node_services(req: Req) -> dict[str, Any]:
    node = guarded(nodes.get, req.path["id"])
    if not node["project"]:
        raise ApiError(409, "not_ready", "this node has no project: set `project` to a saved project")
    try:
        cfg = config.resolve(projects.load_full(node["project"]), persist_secrets=False, generate_secrets=False)
    except (ProjectError, ConfigError) as e:
        raise ApiError(409, "not_ready", str(e)) from e
    live = req.body.get("live") is True
    mode, ssh = "local", {}
    if live:
        if node["connection"] == "ssh":
            feature_gate("multi_server")
        mode, ssh, _ = guarded(nodes.connection_of, node["id"])
    return remote(inventory.inventory, cfg, mode, ssh, None, live)


@R("POST", "/nodes/{id}/probe", "Is the ssh node reachable with its profile's key and pinned host key? (needs the multi_server feature)", "read", **NODES,
   errors=("not_found", "config"), params={"id": "node id"}, body={"type": "object", "additionalProperties": False, "properties": {}},
   response={"type": "object", "required": ["id", "reachable"], "properties": {"id": STR, "reachable": BOOL, "error": STR, "seconds": {"type": "number"}, "facts": {"type": "object"}}})
def probe_node(req: Req) -> dict[str, Any]:
    node = guarded(nodes.get, req.path["id"])
    if node["connection"] != "ssh":
        raise ApiError(400, "bad_request", "only ssh nodes are probed; a local node is this machine")
    feature_gate("multi_server")
    return {**guarded(servers_service.probe, node["server"]), "id": node["id"]}


# --------------------------------------------------------------------------- plugin manifests
@R("GET", "/plugins/manifest/schema", "The JSON Schema of a plugin manifest (apiVersion gisstack.io/v1)", "read", **PLUGINS, raw="json")
def manifest_schema(req: Req) -> Any:
    from flask import jsonify
    return jsonify(manifest.SCHEMA)


@R("POST", "/plugins/manifest/validate", "Validate a plugin manifest (YAML or JSON text). Nothing is downloaded, installed or started", "read", **PLUGINS,
   body={"type": "object", "additionalProperties": False, "required": ["text"], "properties": {"text": {"type": "string", "maxLength": manifest.MAX_BYTES}}},
   response={"type": "object", "required": ["valid", "errors", "warnings", "manifest"], "properties": {
       "valid": BOOL, "errors": STRLIST, "warnings": STRLIST, "manifest": {"type": ["object", "null"]}}})
def validate_manifest(req: Req) -> dict[str, Any]:
    return manifest.check_text(req.body["text"]).as_dict()
