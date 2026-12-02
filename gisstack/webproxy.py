"""Managing the web server of a stack: what a change means, checking the configuration on the machine, and switching.

One module for both proxies and the external mode; what differs between Caddy and Nginx is in the templates, what differs between the targets in
`providers` and in the generated entry scripts (`install.sh`, `up.sh`, `apply.sh`), which do the actual hand-over of the ports and the roll-back.
Start / stop / restart / enable / disable, status and logs are the ordinary per-component operations (`ops`) on the component `caddy` / `nginx`."""
from __future__ import annotations

import copy
import shlex
from pathlib import Path
from typing import Any, Iterator, Optional

from . import catalog, config, deploy, journal, services, targets, transport, webserver
from .core.errors import DeployError

LABELS = {m["id"]: m["ka"] for m in catalog.WEB_SERVERS}


def selected(cfg: dict[str, Any]) -> str:
    return str(cfg.get("web_server") or webserver.active(cfg.get("components") or {}) or "external")


def with_choice(raw: dict[str, Any], mode: str) -> dict[str, Any]:
    """A copy of a (user) configuration with another web server selected.  Everything else is left as it was."""
    if mode not in webserver.MODES:
        raise DeployError(f"უცნობი web სერვერი: {mode}")
    new = copy.deepcopy(raw)
    new["web_server"] = mode
    comps = dict(new.get("components") or {})
    webserver.apply(comps, mode)
    new["components"] = comps
    return new


def implications(old: str, new: str, target: str, cfg: dict[str, Any]) -> list[str]:
    """What the operator has to know before the change is applied (shown by every interface before it asks for confirmation)."""
    out: list[str] = []
    if old == new:
        out.append("იგივე web სერვერი: კონფიგურაცია თავიდან ჩაიწერება და სერვერი გადაიტვირთება (ხანმოკლე შეფერხება)")
    else:
        out.append("გადართვისას GIS სერვისები ხანმოკლე დროით მიუწვდომელი იქნება")
    if old != new and new in webserver.PROXIES and old in webserver.PROXIES:
        out.append("ახალი სერვერის კონფიგურაცია ჯერ მოწმდება; თუ ის ვერ ამუშავდა, წინა სერვერი ისევ გაეშვება")
        out.append("წინა სერვერის ფაილები და სერტიფიკატები არ იშლება")
        if cfg.get("tls") != "none":
            out.append("ახალი სერვერი საკუთარ სერტიფიკატს იყენებს: ბრაუზერმა ან კლიენტმა შეიძლება ახალი ნდობა მოითხოვოს")
    if new == "external":
        out.append("გარე რეჟიმი: gisstack-ის web სერვერი გაითიშება და HTTPS / მარშრუტიზაცია შენს proxy-ს ევალება")
        if target in ("native", "compose"):
            out.append("სერვისები საკუთარ პორტებზე იქნება ხელმისაწვდომი; შეამოწმე network.bind და firewall")
    if old == "external" and new in webserver.PROXIES:
        out.append("80 და 443 პორტები თავისუფალი უნდა იყოს: სხვა პროგრამებს gisstack არ აჩერებს")
    if target == "k8s" and old != new and new in webserver.PROXIES:
        out.append("Kubernetes: ახალ web სერვერს საკუთარი Service აქვს, გარე IP მისამართი შეიძლება შეიცვალოს")
    return out


def prepare(raw: dict[str, Any], mode: str) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """(current mode, new user configuration, new resolved configuration).  Raises ConfigError when the choice is not possible."""
    old = selected(config.resolve(raw, generate_secrets=False))
    new_raw = with_choice(raw, mode)
    return old, new_raw, config.resolve(new_raw, persist_secrets=True)


def switch_args(cfg: dict[str, Any], target: str, old: str) -> list[str]:
    """Arguments of the bundle's entry script.  Native, proxy to proxy: only the web server (and the web map) steps - the database and the Java
    services are not touched.  Everything else re-applies the stack, because the backends' published ports change with the mode."""
    new = selected(cfg)
    if target == "native" and old in webserver.PROXIES and new in webserver.PROXIES:
        return ["--only", ",".join([new] + (["webmap"] if cfg["components"].get("webmap") else []))]
    return []


def switch(cfg: dict[str, Any], bundle: Path, target: str, mode: str, ssh: Optional[dict[str, Any]], old: str) -> Iterator[str]:
    """Apply the (already generated) bundle of the new choice.  A port held by somebody else's program refuses the change before anything runs."""
    new = selected(cfg)
    yield f"== web სერვერი: {old} -> {new}"
    if new in webserver.PROXIES:
        report = services.find_conflicts(cfg, mode, ssh, target)
        if report:
            raise services.Conflict("საჭირო პორტები დაკავებულია — აირჩიე რა ვუყოთ არსებულ პროგრამებს", report)
    yield from deploy.deploy(cfg, bundle, target, mode, ssh, switch_args(cfg, target, old))


# --------------------------------------------------------------------------- configuration check on the machine
def validate_script(cfg: dict[str, Any], target: str) -> str:
    proxy = selected(cfg)
    if proxy not in webserver.PROXIES:
        raise DeployError("გარე რეჟიმში gisstack web სერვერის კონფიგურაციას არ მართავს")
    if proxy == "nginx":
        native = "nginx -t -c /etc/gisstack/nginx/nginx.conf"
        inner = "sh /etc/nginx/gisstack/start.sh test"
    else:
        native = "/usr/local/bin/caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile"
        inner = "caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile"
    if target == "native":
        return native + " 2>&1\n"
    place = targets.Place(kind=target, component=proxy, project=cfg["project"], namespace=cfg["k8s"]["namespace"], runtime=cfg["runtime"])
    return place.prelude() + f"gs_in '' sh -c {shlex.quote(inner)} 2>&1\n"


def validate(cfg: dict[str, Any], mode: str, ssh: Optional[dict[str, Any]], target: str) -> Iterator[str]:
    """Check the configuration that is installed / running on the machine.  Raises DeployError when it is not valid."""
    script = validate_script(cfg, target)
    yield f"== კონფიგურაციის შემოწმება: {selected(cfg)}"
    with journal.Operation("webserver:validate", target=target, mode=mode, host=transport.host_label(mode, ssh), project=cfg.get("project", "")):
        yield from transport.stream(mode, ssh, script, root=target == "native", deadline=120)
    yield "== კონფიგურაცია სწორია"
