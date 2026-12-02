"""/api/v1 routes of the Web Server page: what a change would mean, checking the installed configuration, and switching.
Start / stop / restart, status and logs are the ordinary /ops routes on the component `caddy` / `nginx`."""
from __future__ import annotations

from typing import Any, Iterator

from .. import config, projects, services, webproxy, webserver
from ..core.errors import ConfigError, GisStackError, ProjectError
from . import jobs
from .mount import Req
from .registry import ApiError, registry
from .routes import BOOL, STR, STRLIST, body, local_problems, machine, remote, start_job
from .schema import Schema

R = registry.route
KW: dict[str, Any] = {"tags": ("web server",)}
CHOICE: Schema = {"type": "string", "enum": list(webserver.MODES)}


def _prepare(req: Req) -> tuple[str, dict[str, Any], dict[str, Any]]:
    try:
        return webproxy.prepare(dict(req.body.get("config") or {}), req.body["web_server"])
    except (ConfigError, GisStackError) as e:
        raise ApiError(400, "config", str(e)) from e


@R("POST", "/webserver/plan", "Which web server is selected, and what choosing another (or re-applying this one) would mean; changes nothing", "read", **KW,
   body=body({"web_server": CHOICE}, ("web_server",)),
   response={"type": "object", "required": ["current", "selected", "target", "implications"], "properties": {
       "current": STR, "selected": STR, "target": STR, "implications": STRLIST, "warnings": STRLIST}})
def plan(req: Req) -> dict[str, Any]:
    _cfg, _mode, _ssh, target = machine(req)
    try:
        old = webproxy.selected(config.resolve(dict(req.body.get("config") or {}), generate_secrets=False))
        new = config.resolve(webproxy.with_choice(dict(req.body.get("config") or {}), req.body["web_server"]), generate_secrets=False)
    except (ConfigError, GisStackError) as e:
        raise ApiError(400, "config", str(e)) from e
    return {"current": old, "selected": req.body["web_server"], "target": target,
            "implications": webproxy.implications(old, req.body["web_server"], target, new), "warnings": new["_meta"]["warnings"]}


@R("POST", "/webserver/validate", "Check the web server configuration that is installed on the machine (job)", "operate", job=True, errors=("busy",), **KW, body=body())
def validate(req: Req) -> str:
    cfg, mode, ssh, target = machine(req)
    try:
        webproxy.validate_script(cfg, target)                         # refuses the external mode before a job exists
    except GisStackError as e:
        raise ApiError.from_exc(e, 400) from e
    if mode == "local" and target == "native":
        local_problems("native", "local")
    return start_job(req, lambda job, bundle: webproxy.validate(cfg, mode, ssh, target), locked=False)


@R("POST", "/webserver/switch", "Switch to a web server (or re-apply the current one): checked first, rolled back when the new one does not work (job)", "admin",
   job=True, errors=("busy", "preflight", "conflict", "transport"), **KW,
   body=body({"web_server": CHOICE, "confirm": BOOL, "save": BOOL, "skip_preflight": BOOL}, ("web_server", "confirm")))
def switch(req: Req) -> str:
    _cfg, mode, ssh, target = machine(req)
    if req.body.get("confirm") is not True:
        raise ApiError(400, "bad_request", "confirm must be true")
    old, new_raw, new_cfg = _prepare(req)
    local_problems(target, mode)
    remote(services.ensure_ready, new_cfg, mode, ssh, target, skip_preflight=bool(req.body.get("skip_preflight")))
    if req.body["web_server"] in webserver.PROXIES:
        rep = services.find_conflicts(new_cfg, mode, ssh, target)
        if rep:
            raise ApiError(409, "conflict", "required ports are taken by other programs", rep)
    audit = req.app.config["AUDIT"]
    who = {"principal": req.principal.id, "scope": req.principal.scope, "project": new_cfg["project"], "target": target, "mode": mode}
    audit.write(event="webserver.switch", phase="start", **who)
    save = bool(req.body.get("save"))

    def steps(job: jobs.Job, bundle: Any) -> Iterator[str]:
        yield from webproxy.switch(new_cfg, bundle, target, mode, ssh, old)
        if save:                                                      # only a switch that worked is remembered
            try:
                projects.save(new_raw)
                yield f"== პროექტი შენახულია: {new_cfg['project']}"
            except ProjectError as e:
                yield f"!! პროექტი ვერ შეინახა: {e}"
    return start_job(req, steps, cfg=new_cfg, make_bundle=True, cleanup_bundle=(mode == "ssh"))
