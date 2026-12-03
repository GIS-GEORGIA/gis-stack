"""Configuration: defaults, validation and dependency resolution."""
from __future__ import annotations

import copy
import json
import re
import secrets
from pathlib import Path
from typing import Any, Callable

from . import catalog, fsutil, secretsrc, validation, webserver
from .core import paths
from .core.errors import ConfigError

_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{0,30}$")
_SECRET_RE = re.compile(r"^[A-Za-z0-9_.\-]{8,64}$")
_DOMAIN_RE = re.compile(r"^(localhost|[a-z0-9]([a-z0-9.-]*[a-z0-9])?)(:\d{2,5})?$", re.I)


def _secrets_path(project: str) -> Path:
    return paths.secrets_file(project)


SCHEMA_VERSION = 3
# from_version -> function(raw config) -> raw config of the next version.  Add an entry whenever a key is renamed, moved or
# changes meaning; old files keep working and new files are refused by older programs instead of being misread.
MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    0: lambda raw: raw,          # v0 = files written before schema_version existed; same layout
    # v1 -> v2: `network.bind` (the host address of the ports published WITHOUT Caddy) was introduced; before it those ports were published on ALL
    # interfaces.  An existing configuration keeps exactly that, now written down explicitly, so a regenerated bundle never changes silently; a new
    # configuration defaults to loopback (127.0.0.1).
    # Only a file that says `schema_version: 1` was written by gisstack (saved project, GUI): a file without schema_version is a hand-written minimal
    # configuration and gets the new, safe default.
    1: lambda raw: {**raw, "network": {"bind": "0.0.0.0"}} if raw.get("_schema_origin") == 1 and "network" not in raw else raw,  # noqa: S104 - old behaviour, explicit  # nosec B104 - a string compared / written, nothing is bound here
    # v2 -> v3: `web_server` (caddy | nginx | external) and the component `nginx` were added.  The layout of an older file is unchanged: without
    # `web_server` the component ticks decide (`webserver.requested`).  The version is raised so that an older program refuses a newer file instead
    # of silently deploying it without the proxy the file asks for.
    2: lambda raw: raw,
}


def migrate(raw: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Bring a user config up to SCHEMA_VERSION.  Returns (config, notes).  A file from a newer gisstack is refused."""
    ver = raw.get("schema_version", 0)
    if isinstance(ver, bool) or not isinstance(ver, int) or ver < 0:
        raise ConfigError("schema_version: მთელი რიცხვი უნდა იყოს")
    if ver > SCHEMA_VERSION:
        raise ConfigError(f"schema_version {ver} > {SCHEMA_VERSION}: კონფიგურაცია უფრო ახალი gisstack-ისთვისაა, განაახლე პროგრამა")
    notes: list[str] = []
    cur, start = dict(raw), ver
    cur["_schema_origin"] = start                      # lets a migration tell "written by gisstack as v1" from "migrated through v1 from v0"
    while ver < SCHEMA_VERSION:
        cur = dict(MIGRATIONS[ver](cur))
        ver += 1
        cur["schema_version"] = ver
    cur.pop("_schema_origin", None)
    if start and start < SCHEMA_VERSION:
        notes.append(f"schema_version {start} -> {SCHEMA_VERSION}: კონფიგურაცია განახლდა")
    cur["schema_version"] = SCHEMA_VERSION
    return cur, notes


def store_secret(project: str, name: str, value: str) -> None:
    """Remember a (rotated) secret for `project` so later generations reuse it instead of the old one."""
    path = _secrets_path(project)
    try:
        saved = {k: v for k, v in json.loads(path.read_text()).items() if isinstance(v, str)}
    except (OSError, ValueError):
        saved = {}
    saved[name] = value
    fsutil.private_dir(path.parent)
    fsutil.write_private(path, json.dumps(saved))


def default_config() -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "project": "gisstack",
        "domain": "localhost",
        "email": "",
        "targets": ["native", "compose"],
        "deploy_target": "compose",
        "runtime": "docker",  # docker | podman
        "components": {c["id"]: c["default"] for c in catalog.COMPONENTS},
        "tls": "internal",
        "web_server": "",   # caddy | nginx | external; empty = decided by the component ticks (Caddy unless switched off)
        # Nginx only. cert_file / key_file: your own certificate on the server (used instead of the internal / Let's Encrypt one);
        # tls_secret: the name of an existing kubernetes.io/tls Secret (Kubernetes)
        "nginx": {"cert_file": "", "key_file": "", "tls_secret": "", "proxy_timeout_s": 300, "max_body_mb": 1024},
        "security": {"harden_containers": True},   # drop all capabilities / no privilege gain for the generated containers (gisstack/hardening.py); false = off
        # Optional CPU / memory limits per container (0 = no limit; they depend on the machine, so nothing is limited by default). Compose / Podman: mem_limit + cpus; Kubernetes: resources.limits
        "limits": {svc: {"memory_mb": 0, "cpus": 0} for svc in ("postgis", "geoserver", "tomcat", "qgis", "rustgeoserver", "mapproxy", "caddy", "nginx")},
        "network": {"bind": "127.0.0.1"},   # host address of the ports published when Caddy is off (GeoServer, MapProxy, QGIS, Tomcat); 0.0.0.0 = every interface
        "postgres": {
            "version": "17",
            "db": "gis",
            "user": "gis",
            "password": "",
            "extensions": [e["id"] for e in catalog.EXTENSIONS if e["default"]],
            "ram_gb": 8,
            "max_connections": 100,
            "remote_access": False,
            "allowed_cidr": "10.0.0.0/8",
            "port": 5432,
        },
        "tomcat": {"major": "11", "heap_mb": 1024, "port": 8080, "manager_password": ""},
        "geoserver": {
            "channel": "3",
            "heap_mb": 2048,
            "admin_user": "admin",
            "admin_password": "",
            "version": "",   # empty = catalog default
            "image": "",
            "extensions": [],   # e.g. ["vectortiles", "css", "wps"]
        },
        "qgis": {"projects_dir": "/srv/qgis/projects", "processes": 4},
        # Experimental WMS server. port: the native listen port, and the published port of the container when no web server is in front.
        # layers: PostGIS tables of this stack ({name, title, table, geometry_column, srid, fill, stroke, stroke_width, point_radius, max_features});
        # without any, a small built-in demo layer is served.
        # public: the service has NO authentication, so by default it is reachable only from the machine itself (and the stack's own network);
        # true = published through the web server (/rustgeoserver/), or on network.bind when there is none.
        # db_user / db_password: its own read-only PostgreSQL role, with SELECT on the configured layer tables only (generated password).
        "rustgeoserver": {"port": 8090, "public": False, "db_user": "gisstack_rgs", "db_password": "", "max_image_dimension": 4096,
                          "max_concurrent_requests": 16, "request_timeout_s": 30, "layers": []},
        "mapproxy": {
            "grids": ["GLOBAL_WEBMERCATOR"],
            "cache_type": "file",
            "format": "image/png",
            "meta_size": [4, 4],
            "meta_buffer": 80,
            "concurrent_tile_creators": 2,
            "workers": 4,
            "demo": True,          # /mapproxy/demo/ page; switch off in production
            "upstream_basemap": "none",
            "layers": [
                {"name": "example", "title": "Example layer",
                 "source": "geoserver", "wms_layers": "workspace:layer"},
            ],
            "seed": {"enabled": False, "levels": [0, 10],
                     "bbox": [39.9, 41.0, 46.8, 43.7]},
        },
        "webmap": {
            "title_ka": "ჩემი რუკა",
            "title_en": "My map",
            "default_lang": "ka",
            "center": [42.0, 43.5],     # lat, lon  (Georgia)
            "zoom": 7,
            "basemap": "osm",
            "basemap_url": "",
            "bounds": [[40.9, 39.9], [43.7, 46.8]],
        },
        "k8s": {"namespace": "gisstack", "storage_class": "", "pg_storage": "20Gi",
                "gs_storage": "5Gi", "mp_storage": "20Gi",
                "service_type": "LoadBalancer",
                "postgis_image": "", "mapproxy_image": "", "rustgeoserver_image": ""},
        "ssh": {"host": "", "port": 22, "user": "root", "key": ""},
    }


def merge(base: dict, over: dict) -> dict:
    """Deep-merge `over` onto a copy of `base`."""
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v)
        else:
            out[k] = copy.deepcopy(v)
    return out


_merge = merge          # compatibility alias


def _nginx_errors(cfg: dict[str, Any]) -> list[str]:
    """Rules that only matter when Nginx is the selected web server."""
    if cfg["web_server"] != "nginx":
        return []
    ng, out = cfg["nginx"], []
    cert, key = ng["cert_file"], ng["key_file"]
    if bool(cert) != bool(key):
        out.append("nginx.cert_file და nginx.key_file ერთად უნდა იყოს მითითებული")
    if cfg["tls"] == "auto":
        if cfg.get("deploy_target") == "compose" and not cert:
            out.append("nginx + tls=auto: Let's Encrypt მხოლოდ native სამიზნეზეა; Compose-ზე მიუთითე nginx.cert_file / key_file, ან აირჩიე Caddy")
        if cfg.get("deploy_target") == "k8s" and not ng["tls_secret"]:
            out.append("nginx + tls=auto: Kubernetes-ზე მიუთითე nginx.tls_secret (მაგ. cert-manager-ის Secret), ან აირჩიე Caddy")
        if cfg.get("deploy_target") == "native" and not cert and not cfg["email"]:
            out.append("nginx + tls=auto: Let's Encrypt-ს email სჭირდება")
    return out


def resolve(user_cfg: dict[str, Any] | None, *, generate_secrets: bool = True,
            persist_secrets: bool = False) -> dict[str, Any]:
    """Merge user input over defaults, validate, apply dependencies, fill secrets.

    persist_secrets: remember generated passwords per project (~/.gisstack/secrets/<project>.json, mode 600)
    and reuse them, so re-deploying or cleaning the same project does not rotate them on every run."""
    template = default_config()
    if user_cfg is not None and not isinstance(user_cfg, dict):
        raise ConfigError("config: must be an object")
    user_cfg, migration_notes = migrate(user_cfg or {})
    ws_mode, ws_errors, ws_warnings = webserver.requested(user_cfg)
    cfg = merge(template, user_cfg)
    shape = validation.check_shape(cfg, template)
    if shape:                                 # a malformed file must produce a clear error, never a traceback
        raise ConfigError("\n".join(shape))
    for name in secretsrc.NAMES:          # secrets supplied through the environment / a secret file, not through the config
        sec, key = name.split(".")
        if not cfg[sec].get(key):
            try:
                provided = secretsrc.lookup(name)
            except secretsrc.SecretError as e:
                raise ConfigError(str(e)) from e
            if provided:
                cfg[sec][key] = provided
    errors: list[str] = list(ws_errors)
    v_errors, v_warnings = validation.validate(cfg, template, [b["id"] for b in catalog.BASEMAPS])
    errors.extend(dict.fromkeys(v_errors))

    if not _NAME_RE.match(cfg["project"]):
        errors.append("project: მხოლოდ a-z, 0-9, _ (პატარა ასოებით დაწყებული)")
    if not _DOMAIN_RE.match(str(cfg["domain"])):
        errors.append("domain: არასწორი დომენი")
    if cfg["tls"] == "auto" and cfg["domain"] in ("localhost", "127.0.0.1"):
        errors.append("tls=auto საჭიროებს რეალურ დომენს; localhost-ისთვის აირჩიე internal")
    for t in cfg["targets"]:
        if t not in {x["id"] for x in catalog.TARGETS}:
            errors.append(f"targets: უცნობი სამიზნე {t}")
    if cfg["deploy_target"] not in cfg["targets"]:
        cfg["targets"] = list(dict.fromkeys(cfg["targets"] + [cfg["deploy_target"]]))
    if cfg["runtime"] not in catalog.RUNTIMES:
        errors.append("runtime: docker ან podman")

    pg = cfg["postgres"]
    for key in ("db", "user"):
        if not _NAME_RE.match(str(pg[key])):
            errors.append(f"postgres.{key}: მხოლოდ a-z, 0-9, _")
    if str(pg["version"]) not in catalog.POSTGRES_VERSIONS:
        errors.append("postgres.version: მხარდაუჭერელი ვერსია")
    pg["version"] = str(pg["version"])
    known_ext = {e["id"] for e in catalog.EXTENSIONS}
    bad = [e for e in pg["extensions"] if e not in known_ext]
    if bad:
        errors.append(f"postgres.extensions: უცნობი {bad}")
    if "postgis" not in pg["extensions"]:
        pg["extensions"].insert(0, "postgis")
    # raster/topology/tiger depend on postgis; keep order stable (postgis first)
    pg["extensions"] = sorted(dict.fromkeys(pg["extensions"]),
                              key=lambda e: (e != "postgis", e))

    comps = cfg["components"]
    for cid in catalog.component_ids():
        comps[cid] = bool(comps.get(cid, False))
    cfg["web_server"] = ws_mode
    webserver.apply(comps, ws_mode)
    errors.extend(_nginx_errors(cfg))

    gs_channel = str(cfg["geoserver"]["channel"])
    if gs_channel not in catalog.GEOSERVER_CHANNELS:
        errors.append("geoserver.channel: 3 ან 2")
        gs_channel = "3"
    ch = catalog.GEOSERVER_CHANNELS[gs_channel]
    gs = cfg["geoserver"]
    gs["channel"] = gs_channel
    gs["version"] = gs["version"] or ch["version"]
    gs["image"] = gs["image"] or ch["image"]
    gs["java"] = ch["java"]

    # GeoServer runs inside Tomcat in native mode, so the Tomcat major is
    # dictated by the GeoServer channel (3 -> Tomcat 11, 2 -> Tomcat 9). The
    # native generator adds Tomcat automatically; Compose/K8s use GeoServer's
    # own image and only add a separate Tomcat if it was ticked explicitly.
    if comps["geoserver"]:
        cfg["tomcat"]["major"] = ch["tomcat_major"]
    if str(cfg["tomcat"]["major"]) not in catalog.TOMCAT_MAJORS:
        errors.append("tomcat.major: 11, 10.1 ან 9")
    cfg["tomcat"]["major"] = str(cfg["tomcat"]["major"])
    gs["admin_user"] = "admin"   # GeoServer's built-in superuser; password is what we set
    bad_ext = [e for e in gs["extensions"] if e not in catalog.GEOSERVER_EXTENSIONS]
    if bad_ext:
        errors.append(f"geoserver.extensions: უცნობი {bad_ext}")

    # Passwords end up in shell, YAML, SQL and XML; keep the alphabet safe everywhere.
    for label, val in (("postgres.password", pg["password"]),
                       ("geoserver.admin_password", gs["admin_password"]),
                       ("tomcat.manager_password", cfg["tomcat"]["manager_password"]),
                       ("rustgeoserver.db_password", cfg["rustgeoserver"]["db_password"])):
        if val and not _SECRET_RE.match(str(val)):
            errors.append(f"{label}: 8-64 სიმბოლო, მხოლოდ A-Z a-z 0-9 _ . -")

    meta_warnings: list[str] = list(v_warnings) + migration_notes + ws_warnings
    if ws_mode == "external" and any(comps[c] for c in ("geoserver", "mapproxy", "webmap", "qgis_server", "rustgeoserver")):
        meta_warnings.append("web სერვერი გამორთულია (external): სერვისები პირდაპირ პორტებზე იქნება ხელმისაწვდომი")
        if cfg["network"]["bind"] in ("0.0.0.0", "::"):  # noqa: S104 - a warning about it  # nosec B104 - a string compared / written, nothing is bound here
            meta_warnings.append("network.bind = 0.0.0.0: სერვისები ყველა ქსელის ინტერფეისზეა გამოქვეყნებული (Docker გვერდს უვლის firewall-ს). "
                                 "ადგილობრივი წვდომისთვის დააყენე network.bind = 127.0.0.1")
    if comps["geoserver"] and comps["tomcat"] and "native" not in cfg["targets"]:
        meta_warnings.append(
            "Compose/K8s-ში GeoServer თავის image-შია (Tomcat-ით); "
            "ცალკე Tomcat მხოლოდ თქვენი WAR-ებისთვის დაემატება.")
    if "k8s" in cfg["targets"] and set(pg["extensions"]) & {"pgrouting", "pointcloud", "ogr_fdw", "h3"}:
        meta_warnings.append(
            "K8s: pgRouting/pointcloud/ogr_fdw/H3 საჭიროებს საკუთარ PostGIS image-ს "
            "(compose/postgis/Dockerfile) და k8s.postgis_image-ის მითითებას.")

    if comps["rustgeoserver"]:
        rgs_names = [str(x.get("name", "")) for x in cfg["rustgeoserver"]["layers"] if isinstance(x, dict)]
        if len(set(rgs_names)) != len(rgs_names):
            errors.append("rustgeoserver.layers: ფენის სახელები არ უნდა მეორდებოდეს")
        if cfg["rustgeoserver"]["layers"] and not comps["postgis"]:
            errors.append("rustgeoserver.layers: PostGIS ფენებს postgis კომპონენტი სჭირდება")
        if "k8s" in cfg["targets"] and not cfg["k8s"]["rustgeoserver_image"]:
            errors.append("k8s.rustgeoserver_image: Kubernetes-ზე RustGeoServer-ს მზა image სჭირდება (ააგე ბანდლის k8s/rustgeoserver-image-დან)")
        if cfg["rustgeoserver"]["db_user"] in (pg["user"], "postgres"):
            errors.append("rustgeoserver.db_user: ცალკე read-only როლი უნდა იყოს, არა სტეკის ან postgres მომხმარებელი")
        meta_warnings.append("RustGeoServer ექსპერიმენტულია: მხოლოდ WMS 1.3.0, ავტორიზაციის გარეშე; GeoServer-ს და QGIS Server-ს არ ცვლის")
        if cfg["rustgeoserver"]["public"]:
            meta_warnings.append("rustgeoserver.public = true: RustGeoServer-ს ავტორიზაცია არ აქვს, გამოქვეყნებულ ფენებს ნებისმიერი წაიკითხავს, ვინც სერვერს უკავშირდება")

    mp = cfg["mapproxy"]
    if comps["mapproxy"]:
        if "GLOBAL_GEODETIC" in mp["grids"]:
            meta_warnings.append("MapProxy: GLOBAL_GEODETIC (EPSG:4326) WMTS-ით ვერ მოემსახურება (MapProxy-ის შეზღუდვა: მხოლოდ TMS/WMS); ვებ რუკა WMTS REST-ს იყენებს")
        if any(isinstance(l, dict) and l.get("source") == "tiles" for l in mp["layers"]) and set(mp["grids"]) - {"GLOBAL_WEBMERCATOR"}:
            meta_warnings.append("MapProxy: „tiles“ წყაროს ფენა მხოლოდ GLOBAL_WEBMERCATOR-ში მოემსახურება (მზა ფილების გადაპროექცია შეუძლებელია); სხვა ბადეებისთვის გამოიყენე WMS წყარო")
    known_grids = {g["id"] for g in catalog.GRIDS}
    if any(g not in known_grids for g in mp["grids"]):
        errors.append("mapproxy.grids: უცნობი grid")
    if not mp["grids"] or ((comps["webmap"] or comps["mobile_templates"]) and "GLOBAL_WEBMERCATOR" not in mp["grids"]):
        mp["grids"] = ["GLOBAL_WEBMERCATOR"] + [g for g in mp["grids"] if g != "GLOBAL_WEBMERCATOR"]
    if mp["cache_type"] not in catalog.CACHE_TYPES:
        errors.append("mapproxy.cache_type")
    if mp["format"] not in catalog.TILE_FORMATS:
        errors.append("mapproxy.format")
    for lyr in mp["layers"]:
        if not re.match(r"^[A-Za-z][A-Za-z0-9_]*$", str(lyr.get("name", ""))):
            errors.append(f"mapproxy layer name არასწორია: {lyr.get('name')!r}")

    if errors:
        raise ConfigError("\n".join(errors))

    if generate_secrets:
        store = _secrets_path(cfg["project"]) if persist_secrets else None
        saved: dict[str, str] = {}
        if store is not None and store.is_file():
            try:
                saved = {k: v for k, v in json.loads(store.read_text()).items() if isinstance(v, str)}
            except (OSError, ValueError):
                saved = {}
        before = dict(saved)

        def fill(d: dict, k: str, name: str, n: int = 18) -> None:
            if d.get(k):
                return
            if not saved.get(name):
                saved[name] = secrets.token_urlsafe(n)
            d[k] = saved[name]
        fill(pg, "password", "postgres.password")
        fill(cfg["geoserver"], "admin_password", "geoserver.admin_password")
        fill(cfg["tomcat"], "manager_password", "tomcat.manager_password")
        if cfg["components"]["rustgeoserver"] and cfg["rustgeoserver"]["layers"]:
            fill(cfg["rustgeoserver"], "db_password", "rustgeoserver.db_password")
        if store is not None and saved != before:
            fsutil.private_dir(store.parent)
            fsutil.write_private(store, json.dumps(saved))

    cfg["_meta"] = {"warnings": meta_warnings}
    return cfg


def selected(cfg: dict[str, Any]) -> list[str]:
    return [k for k, v in cfg["components"].items() if v]
