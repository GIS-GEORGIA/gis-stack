"""RustGeoServer (experimental, optional component): where its Rust sources are and what the generated bundles need from them.

The Rust workspace lives in the repository's top-level `rustgeoserver/` directory and stays buildable on its own with cargo.  Installed packages
carry a copy of it inside the Python package (`gisstack/_rustgeoserver`, put there by setup.py and packaging/build.sh).  No container image is
published: every bundle that has the component also carries the sources it is built from."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

from .core.errors import DeployError

_PKG = Path(__file__).resolve().parent
CANDIDATES = (_PKG / "_rustgeoserver", _PKG.parent / "rustgeoserver")      # installed copy first, then a repository checkout
# What a build needs - and nothing else: never `target/`, never a stray .env
SOURCE_FILES = ("Cargo.toml", "Cargo.lock", "LICENSE-MIT", "THIRD-PARTY.md")
SOURCE_DIRS = ("crates", "apps")
MIN_RUST = "1.89"                  # proj4rs 0.3.1 needs it without declaring a `rust-version`; verified by building
CONTAINER_PORT = 8080


def source_dir() -> Path:
    for d in CANDIDATES:
        if (d / "Cargo.toml").is_file() and (d / "Cargo.lock").is_file():
            return d
    raise DeployError("RustGeoServer-ის წყარო კოდი ვერ მოიძებნა: ხელახლა დააყენე gisstack")


def version() -> str:
    m = re.search(r'(?ms)^\[workspace\.package\].*?^version\s*=\s*"([0-9][0-9A-Za-z.+-]*)"', (source_dir() / "Cargo.toml").read_text(encoding="utf-8"))
    if not m:
        raise DeployError("RustGeoServer: ვერსია ვერ წავიკითხე Cargo.toml-იდან")
    return m.group(1)


def source_files() -> list[tuple[Path, str]]:
    """(file, path relative to the workspace root), sorted; symlinks are never followed."""
    root = source_dir()
    out = [(root / n, n) for n in SOURCE_FILES if (root / n).is_file()]
    for d in SOURCE_DIRS:
        out += [(p, p.relative_to(root).as_posix()) for p in (root / d).rglob("*") if p.is_file() and not p.is_symlink()]
    return sorted(out, key=lambda x: x[1])


def copy_source(dest: Path) -> None:
    for src, rel in source_files():
        out = dest / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, out)


def layers(section: dict[str, Any]) -> list[dict[str, Any]]:
    """The configured layers with every default filled in, ready for the template."""
    out = []
    for i, raw in enumerate(section.get("layers") or []):
        style = {k: raw[k] for k in ("fill", "stroke", "stroke_width", "point_radius") if raw.get(k) not in (None, "")}
        schema, _, relation = raw["table"].rpartition(".")
        out.append({"name": raw["name"], "title": raw.get("title") or raw["name"], "table": raw["table"], "schema": schema, "relation": relation,
                    "geometry_column": raw.get("geometry_column") or "geom", "srid": raw.get("srid") or 4326,
                    "max_features": raw.get("max_features") or 100000, "style_name": f"layer{i + 1}" if style else "default", "style": style})
    return out


def config_hash(*parts: Any) -> str:
    """Changes whenever the configuration changes, so that Compose re-creates the container (the server reads its file only at start)."""
    return hashlib.sha256(json.dumps(parts, sort_keys=True, default=str).encode()).hexdigest()[:16]
