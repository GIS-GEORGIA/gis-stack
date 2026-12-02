"""Which web server (reverse proxy) the stack uses: Caddy, Nginx or an externally managed one.

`web_server` is the one setting; the components `caddy` / `nginx` follow it, so everything that already works per component (status, start / stop,
logs, cleanup, backups) works for either proxy without a second service-management system.  Pure functions, no I/O."""
from __future__ import annotations

from typing import Any, Mapping, Optional

MODES = ("caddy", "nginx", "external")
PROXIES = ("caddy", "nginx")          # the modes in which gisstack runs the proxy itself


def requested(user_cfg: Mapping[str, Any]) -> tuple[str, list[str], list[str]]:
    """(mode, errors, warnings) for a configuration as the user wrote it (before the defaults are merged in).

    An explicit `web_server` wins.  Without it the component ticks decide, which is what every configuration written before this setting existed
    means: Caddy unless it was switched off (then nothing of ours is in front: `external`)."""
    ws = user_cfg.get("web_server", "")
    comps = user_cfg.get("components")
    comps = comps if isinstance(comps, Mapping) else {}
    errors: list[str] = []
    warnings: list[str] = []
    if ws:
        if ws not in MODES:
            return "caddy", ["web_server: caddy, nginx or external"], []
        ticked = [p for p in PROXIES if comps.get(p) is True and p != ws]
        if ticked:
            warnings.append(f"web_server = {ws}: components.{ticked[0]} იგნორირებულია (web_server-ს აქვს უპირატესობა)")
        return str(ws), errors, warnings
    caddy, nginx = comps.get("caddy"), comps.get("nginx")
    if nginx:
        if caddy:
            errors.append("components: ერთდროულად მხოლოდ ერთი web სერვერი შეიძლება (caddy ან nginx)")
        return "nginx", errors, warnings
    if "caddy" in comps and not caddy:
        return "external", errors, warnings
    return "caddy", errors, warnings


def apply(components: dict[str, Any], mode: str) -> None:
    """Make the component ticks follow the mode."""
    for p in PROXIES:
        components[p] = p == mode


def active(components: Mapping[str, Any]) -> Optional[str]:
    """The proxy gisstack runs for these components, or None (external)."""
    return next((p for p in PROXIES if components.get(p)), None)
