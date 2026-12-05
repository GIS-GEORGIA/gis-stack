"""Saved projects: ~/.gisstack/projects/<name>.json, plus per-component saving.

A project file is a plain gisstack config (usable with `gisstack ... -c FILE`).  Saving one component
only rewrites the sections that belong to it, so the other programs' settings stay as they were."""
from __future__ import annotations

import copy
import json
import re
import urllib.parse
from pathlib import Path
from typing import Any

from . import config, fsutil
from .core import paths
from .core.errors import ProjectError

# component id -> top-level config sections it owns
SECTIONS: dict[str, list[str]] = {
    "postgis": ["postgres"],
    "tomcat": ["tomcat"],
    "geoserver": ["geoserver"],
    "qgis_server": ["qgis"],
    "rustgeoserver": ["rustgeoserver"],
    "mapproxy": ["mapproxy"],
    "caddy": ["web_server", "domain", "email", "tls"],
    "nginx": ["web_server", "domain", "email", "tls", "nginx"],
    "webmap": ["webmap"],
}
_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
# What `without_secrets` hides.  Both rules go by NAME; a credential under an unrelated name, or inside a URL path, is not recognised.
_SECRET_KEY = re.compile(r"password|passwd|passphrase|token|secret|apikey|accesskey|privatekey|credential|authorization")  # a setting's name, without _ - .
_SECRET_KEY_EXACT = frozenset({"pass", "pwd"})
_NOT_SECRET_PATHS = frozenset({("nginx", "tls_secret")})       # the NAME of a Kubernetes Secret, not its content
_SECRET_PARAM = re.compile(r"password|passwd|pwd|passphrase|token|secret|key|auth|sig|credential|sessionid")           # a URL parameter's name
_SECRET_PARAM_EXACT = frozenset({"pass", "pw"})
_CONNECTION_PASSWORD = re.compile(r"""((?:password|passwd|pwd)\s*=\s*)(?:'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*"|"""
                                  r"""(?!(?<=\s)\w+=)[^\s;&#'"]+)""", re.IGNORECASE)      # `password= port=1` is an empty password
_NESTED_URLS = 3


def projects_dir() -> Path:
    d = paths.projects_dir()
    d.mkdir(parents=True, exist_ok=True)
    return d


def _path(name: str) -> Path:
    if not isinstance(name, str) or not _NAME_RE.match(name):
        raise ProjectError("პროექტის სახელი: მხოლოდ a-z, 0-9, _ (პატარა ასოებით დაწყებული)")
    return projects_dir() / f"{name}.json"


def list_projects() -> list[str]:
    return sorted(p.stem for p in projects_dir().glob("*.json") if _NAME_RE.match(p.stem))


def load(name: str) -> dict[str, Any]:
    """The saved settings only (what the user chose to store)."""
    p = _path(name)
    if not p.is_file():
        raise ProjectError(f"პროექტი ვერ მოიძებნა: {name}")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ProjectError(f"პროექტის ფაილი დაზიანებულია: {e}") from e
    if not isinstance(data, dict):
        raise ProjectError("პროექტის ფაილი დაზიანებულია")
    return data


def load_full(name: str) -> dict[str, Any]:
    """Saved settings laid over the defaults - what a GUI form shows."""
    return config.merge(config.default_config(), load(name))


def _plain(name: str) -> str:
    return re.sub(r"[^a-z0-9]", "", name.lower())


def _secret_param(name: str) -> bool:
    n = _plain(urllib.parse.unquote(urllib.parse.unquote(name)))
    return n in _SECRET_PARAM_EXACT or bool(_SECRET_PARAM.search(n))


def _params_without_credentials(text: str, depth: int) -> str:
    """`a=1&token=x` -> `a=1&token=` (query or fragment).  A URL given as a parameter's value is cleaned as well."""
    parts = re.split(r"([&;])", text)
    for i in range(0, len(parts), 2):
        pair = parts[i]
        eq = re.search(r"=|%3[Dd]", pair)
        if not eq:
            continue
        name, value = pair[:eq.start()], pair[eq.end():]
        if _secret_param(name):
            parts[i] = pair[:eq.end()]
            continue
        inner = urllib.parse.unquote(value)
        if "//" in inner:
            clean = _url_without_credentials(inner, depth + 1) if depth < _NESTED_URLS else ""
            if clean != inner:
                parts[i] = pair[:eq.end()] + urllib.parse.quote(clean, safe="")
    return "".join(parts)


def _url_without_credentials(url: str, depth: int = 0) -> str:
    """`user:password@` is removed and the value of a credential-like parameter is emptied; the rest stays as written (so it is not
    re-encoded).  A URL whose credentials cannot be told apart from the rest is dropped."""
    start = url.find("//")
    if start < 0:
        return url
    head, rest = url[:start + 2], url[start + 2:]
    end = re.search(r"[/?#]", rest)
    authority, tail = (rest[:end.start()], rest[end.start():]) if end else (rest, "")
    if authority.count("[") != authority.count("]"):
        return ""
    host = authority.rpartition("@")[2]
    _, colon, port = ("", "", "") if host.endswith("]") else host.rpartition(":")
    if "@" in tail and colon and not re.fullmatch(r"\d*", port):
        return ""                                             # `user:pa/ss@host`: an unencoded / ? # inside the password
    tail, hash_, fragment = tail.partition("#")
    path, mark, query = tail.partition("?")
    return head + host + path + mark + _params_without_credentials(query, depth) + hash_ + _params_without_credentials(fragment, depth)


def _text_without_credentials(text: str) -> str:
    """A setting's text: every URL in it, and `password=...` of a connection string."""
    if "//" in text:
        words = re.split(r"(\s+)", text)
        for i in range(0, len(words), 2):
            if "://" in words[i] or words[i].startswith("//"):
                words[i] = _url_without_credentials(words[i])
        text = "".join(words)
    return _CONNECTION_PASSWORD.sub(r"\1", text) if "=" in text else text


def without_secrets(cfg: Any, path: tuple[str, ...] = ()) -> Any:
    """A copy of a configuration for someone who may read it but not its credentials: every password / token / secret / key setting
    becomes empty (which `config.resolve` reads as "not given") and URLs and connection strings lose their credentials.  What is
    stored does not change."""
    name = _plain(path[-1]) if path else ""
    if path not in _NOT_SECRET_PATHS and (name in _SECRET_KEY_EXACT or _SECRET_KEY.search(name)):
        return cfg if cfg is None or isinstance(cfg, bool) else ""      # whatever the type: a hand-edited file is not validated on load
    if isinstance(cfg, dict):
        return {k: without_secrets(v, (*path, str(k))) for k, v in cfg.items()}
    if isinstance(cfg, list):
        return [without_secrets(v, path) for v in cfg]
    if isinstance(cfg, str):
        return _text_without_credentials(cfg)
    return cfg


def _write(name: str, data: dict[str, Any]) -> Path:
    # may contain passwords the user typed: owner-only from the first byte, replaced atomically
    return fsutil.write_private(_path(name), json.dumps(data, indent=2, ensure_ascii=False))


def _validate(data: dict[str, Any]) -> None:
    try:
        config.resolve(data, generate_secrets=False)
    except config.ConfigError as e:
        raise ProjectError(str(e)) from e


def save(cfg: dict[str, Any]) -> Path:
    """Save a whole project (cfg is the GUI form's config; cfg['project'] names the file)."""
    data = {k: v for k, v in cfg.items() if not k.startswith("_")}
    _validate(data)
    return _write(data["project"], data)


def save_component(cfg: dict[str, Any], component: str) -> Path:
    """Store just one program's settings (and its on/off tick) into the project file."""
    if component not in SECTIONS:
        raise ProjectError(f"უცნობი კომპონენტი: {component}")
    name = cfg.get("project")
    if not isinstance(name, str):
        raise ProjectError("project: required")
    try:
        data = load(name)
    except ProjectError as e:
        if "ვერ მოიძებნა" not in str(e):
            raise
        data = {}
    data["project"] = name
    for sec in SECTIONS[component]:
        if sec in cfg:
            data[sec] = copy.deepcopy(cfg[sec])
    if component in (cfg.get("components") or {}):
        data.setdefault("components", {})[component] = bool(cfg["components"][component])
    _validate(data)
    return _write(name, data)
