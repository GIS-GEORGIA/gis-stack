"""Node registry: the machines the platform manages - `~/.gisstack/nodes.json` (owner-only).

A node is *membership and organisation*: a name, how it is reached, which saved project describes its stack, groups, roles and labels.
It holds no credentials and no connection settings of its own: an `ssh` node refers to a server profile (`gisstack.servers`), which
keeps the address, the key path and the pinned host key.  `agent` nodes are part of the data model but cannot be created yet: the
Node Agent is a later phase (docs/NODE_AGENT.md).  The registry never claims a node is online: that is only known after asking it."""
from __future__ import annotations

import contextlib
import json
import re
import threading
import time
from pathlib import Path
from typing import Any, Iterator, Optional

from .. import fsutil, journal
from ..core import paths
from ..core.errors import GisStackError
from ..servers import store as servers

SCHEMA_VERSION = 1
CONNECTIONS = ("local", "ssh", "agent")
AVAILABLE = ("local", "ssh")
ROLES = ("gateway", "gis", "database", "cache", "processing", "monitoring")
MAX_NODES, MAX_GROUPS, MAX_LABELS = 500, 20, 20
_ID = re.compile(r"[a-z][a-z0-9_-]{0,30}")
_PROJECT = re.compile(r"[a-z][a-z0-9_]{0,30}")
_LABEL_KEY = re.compile(r"[a-z][a-z0-9_.-]{0,40}")
_SECRETISH = re.compile(r"pass|secret|token|api[-_]?key|private[-_]?key|credential", re.I)
_lock = threading.Lock()


class NodeError(GisStackError):
    code = "config"


class NodeNotFound(NodeError):
    code = "not_found"


def file() -> Path:
    return paths.home() / "nodes.json"


def _read() -> list[dict[str, Any]]:
    p = file()
    if not p.is_file():
        return []
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        version, nodes = data["version"], data["nodes"]
        if not isinstance(version, int) or not isinstance(nodes, list):
            raise ValueError("wrong types")
        if any(not isinstance(n, dict) or not isinstance(n.get("id"), str) for n in nodes):
            raise ValueError("an entry without an id")                # never skipped: the next save would drop it
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise NodeError(f"nodes.json დაზიანებულია: {type(e).__name__}") from e
    if version > SCHEMA_VERSION:
        raise NodeError("nodes.json უფრო ახალი gisstack-ითაა ჩაწერილი: განაახლე პროგრამა")
    return list(nodes)


def _write(nodes: list[dict[str, Any]]) -> None:
    fsutil.write_private(file(), json.dumps({"version": SCHEMA_VERSION, "nodes": nodes}, indent=2, ensure_ascii=False, sort_keys=True))


@contextlib.contextmanager
def _changing() -> Iterator[None]:
    """Read-modify-write is exclusive between threads and between processes (web server and CLI); the second process gets `busy`."""
    with _lock, journal.exclusive("nodes"):
        yield


def _text(value: Any, what: str, limit: int) -> str:
    s = str(value or "").strip()
    if len(s) > limit or any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise NodeError(f"{what}: ძალიან გრძელია ან შეიცავს დაუშვებელ სიმბოლოს")
    return s


def _match(pattern: re.Pattern[str], value: Any, what: str) -> str:
    s = str(value)
    if not pattern.fullmatch(s):
        raise NodeError(f"{what}: მხოლოდ პატარა ლათინური ასოები, ციფრები, _ და - (ასოთი იწყება)")
    return s


def validate(node: dict[str, Any]) -> dict[str, Any]:
    nid = _match(_ID, node.get("id", ""), "id")
    connection = str(node.get("connection") or "local")
    if connection not in CONNECTIONS:
        raise NodeError(f"connection: {', '.join(AVAILABLE)}")
    if connection not in AVAILABLE:
        raise NodeError("connection agent: Node Agent ჯერ არ არის რეალიზებული")
    server = str(node.get("server") or "")
    if connection == "ssh":
        if not server:
            raise NodeError("ssh ნოდს სერვერის პროფილი სჭირდება (server)")
        servers.get(server)                               # must exist; raises ServerNotFound
    elif server:
        raise NodeError("server პროფილი მხოლოდ ssh ნოდს აქვს")
    project = str(node.get("project") or "")
    if project:
        _match(_PROJECT, project, "project")
    groups = sorted({_match(_ID, g, "group") for g in node.get("groups") or []})
    if len(groups) > MAX_GROUPS:
        raise NodeError(f"groups: მაქსიმუმ {MAX_GROUPS}")
    roles = sorted({str(r) for r in node.get("roles") or []})
    if any(r not in ROLES for r in roles):
        raise NodeError(f"roles: {', '.join(ROLES)}")
    raw = node.get("labels") or {}
    if not isinstance(raw, dict) or len(raw) > MAX_LABELS:
        raise NodeError(f"labels: მაქსიმუმ {MAX_LABELS}")
    labels = {}
    for k, v in raw.items():
        key = _match(_LABEL_KEY, k, "label")
        if _SECRETISH.search(key):
            raise NodeError("labels: საიდუმლო აქ არ ინახება")
        labels[key] = _text(v, f"label {key}", 100)
    return {"id": nid, "name": _text(node.get("name"), "name", 80) or nid, "connection": connection, "server": server, "project": project,
            "groups": groups, "roles": roles, "labels": labels}


def _view(n: dict[str, Any]) -> dict[str, Any]:
    out = {k: n.get(k, d) for k, d in (("id", ""), ("name", ""), ("connection", "local"), ("server", ""), ("project", ""), ("groups", []),
                                        ("roles", []), ("labels", {}), ("created", 0), ("updated", 0))}
    problem = ""
    if out["connection"] == "ssh":
        try:
            if not servers.get(out["server"])["pinned"]:
                problem = "host key არ არის დაფიქსირებული"
        except GisStackError:
            problem = "სერვერის პროფილი ვერ მოიძებნა"
    out["usable"], out["problem"] = not problem, problem
    return out


def list_nodes(group: str = "", role: str = "", connection: str = "") -> list[dict[str, Any]]:
    out = [_view(n) for n in sorted(_read(), key=lambda n: n["id"])]
    return [n for n in out if (not group or group in n["groups"]) and (not role or role in n["roles"]) and (not connection or connection == n["connection"])]


def _find(nodes: list[dict[str, Any]], nid: str) -> Optional[dict[str, Any]]:
    return next((n for n in nodes if n["id"] == nid), None)


def get(nid: str) -> dict[str, Any]:
    n = _find(_read(), nid)
    if n is None:
        raise NodeNotFound(f"ნოდი ვერ მოიძებნა: {nid}")
    return _view(n)


def save(node: dict[str, Any]) -> dict[str, Any]:
    """Register the node, or replace its whole entry (omitted fields go back to empty; `created` is kept)."""
    new = validate(node)
    with _changing():
        nodes = _read()
        old = _find(nodes, new["id"])
        now = int(time.time())
        if old is None:
            if len(nodes) >= MAX_NODES:
                raise NodeError(f"ნოდების ლიმიტი ამოიწურა ({MAX_NODES})")
            nodes.append({**new, "created": now, "updated": now})
        else:
            old.update(new, updated=now)
        _write(nodes)
        return _view(_find(nodes, new["id"]) or new)


def delete(nid: str) -> None:
    """Forget the node.  The machine, its stack and its server profile are not touched."""
    with _changing():
        nodes = _read()
        if _find(nodes, nid) is None:
            raise NodeNotFound(f"ნოდი ვერ მოიძებნა: {nid}")
        _write([n for n in nodes if n["id"] != nid])


def connection_of(nid: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """(mode, ssh settings, node) for talking to the node.  An ssh node uses its profile's key and pinned host key, and nothing else."""
    n = get(nid)
    if n["connection"] == "ssh":
        return "ssh", servers.ssh_for(n["server"]), n
    return "local", {}, n
