"""Service registry: one standard description of every program the stack knows, for every interface (CLI, API, later web and mobile).

It is a read model over what already exists - the catalog (names), the configuration (what is wanted), `providers.common` (order,
public URLs) and `ops.status` (what actually runs).  It starts, stops and changes nothing; lifecycle stays in `ops` / `deploy`.

Honesty rules: `protocols` and `version` are what is declared or configured, not probed; anything not measured is `None` / "unknown"."""
from __future__ import annotations

from typing import Any, Optional

from .. import catalog, ops, projects, rustgeoserver
from ..core.errors import DeployError, GisStackError
from ..providers import common

# static facts only.  `protocols` = what the program offers as gis-stack deploys it (declared; see docs/PLATFORM_ARCHITECTURE.md)
FACTS: dict[str, dict[str, Any]] = {
    "postgis": {"kind": "database", "protocols": ["PostgreSQL"]},
    "tomcat": {"kind": "runtime", "protocols": ["HTTP"]},
    "geoserver": {"kind": "engine", "protocols": ["WMS", "WFS", "WCS", "WMTS"]},
    "qgis_server": {"kind": "engine", "protocols": ["WMS", "WFS", "WCS", "WMTS", "OGC API - Features"]},
    "rustgeoserver": {"kind": "engine", "protocols": ["WMS 1.3.0 (GetCapabilities, GetMap PNG)"], "maturity": "experimental"},
    "mapproxy": {"kind": "cache", "protocols": ["WMS", "WMTS", "TMS"]},
    "caddy": {"kind": "gateway", "protocols": ["HTTP", "HTTPS"]},
    "nginx": {"kind": "gateway", "protocols": ["HTTP", "HTTPS"]},
    "webmap": {"kind": "application", "protocols": ["HTTP"]},
}
KINDS = ("engine", "database", "cache", "gateway", "runtime", "application")
NAMES_EN = {c["id"]: c["en"] for c in catalog.COMPONENTS}


class UnknownService(GisStackError):
    code = "not_found"


def definition(sid: str) -> dict[str, Any]:
    if sid not in FACTS:
        raise UnknownService(f"უცნობი სერვისი: {sid}")
    f = FACTS[sid]
    return {"id": sid, "name": NAMES_EN[sid], "kind": f["kind"], "maturity": f.get("maturity", "supported"), "protocols": list(f["protocols"]),
            "protocols_source": "declared", "config_sections": list(projects.SECTIONS.get(sid, [])),
            "operations": ["status", "logs", *ops.ACTIONS, "apply", "remove"]}


def definitions(kind: Optional[str] = None) -> list[dict[str, Any]]:
    return [d for d in (definition(s) for s in common.ORDER) if kind in (None, d["kind"])]


def configured_version(cfg: dict[str, Any], sid: str) -> Optional[str]:
    """The version the configuration asks for.  None where gis-stack does not decide it (distribution packages, floating images)."""
    if sid == "postgis":
        return f"PostgreSQL {cfg['postgres']['version']}"
    if sid == "geoserver":
        return str(cfg["geoserver"]["version"])
    if sid == "tomcat":
        return str(cfg["tomcat"]["major"])
    if sid == "rustgeoserver":
        try:
            return rustgeoserver.version()
        except DeployError:
            return None                                   # the sources are not part of this installation
    return None


def dependencies(cfg: dict[str, Any], sid: str, selected: list[str]) -> list[str]:
    """Which other selected programs this one needs, as this configuration deploys it."""
    need: list[str] = []
    if sid == "geoserver" and "tomcat" in selected:
        need.append("tomcat")
    if sid == "rustgeoserver" and cfg["rustgeoserver"].get("layers"):
        need.append("postgis")
    if sid == "webmap":
        need += [p for p in ("caddy", "nginx") if p in selected]
    return [d for d in need if d in selected]


def _runtime(row: Optional[dict[str, Any]]) -> dict[str, Any]:
    if row is None:
        return {"queried": False, "state": "unknown", "installed": None, "healthy": None}
    checks = row.get("checks") or []
    return {"queried": True, "state": row["state"], "installed": None if row["state"] == "unknown" else row["state"] != "missing",
            "healthy": all(c.get("ok") for c in checks) if checks else None,
            **{k: row[k] for k in ("detail", "since", "restarts", "listen", "checks") if k in row}}


def instances(cfg: dict[str, Any], target: Optional[str] = None, rows: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """The programs this configuration selects, in start order.  `rows`: the rows of `ops.status` when the machine was asked."""
    t = common.resolve_target(cfg, target)
    selected = common.components(cfg, t, None)
    by_row = {r["id"]: r for r in rows or []}
    return [{**definition(sid), "target": t, "project": cfg["project"], "configured_version": configured_version(cfg, sid),
             "depends_on": dependencies(cfg, sid, selected), "endpoints": common.urls(cfg, sid),
             "resources": {"available": False, "reason": "not part of this inventory; see monitoring"},
             "runtime": _runtime(by_row.get(sid))}
            for sid in selected]


def inventory(cfg: dict[str, Any], mode: str = "local", ssh: Optional[dict[str, Any]] = None, target: Optional[str] = None,
              live: bool = False) -> dict[str, Any]:
    """The instances, optionally with the live state (`live=True` asks the machine and raises DeployError if it cannot)."""
    t = common.resolve_target(cfg, target)
    status = ops.status(cfg, mode, ssh, t) if live else None
    return {"project": cfg["project"], "target": t, "live": live, "services": instances(cfg, t, status["rows"] if status else None)}
