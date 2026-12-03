"""Only one thing beyond pyproject.toml: the wheel carries the RustGeoServer sources (top-level `rustgeoserver/`) as `gisstack/_rustgeoserver`,
because the deployment bundles are built from them."""
import shutil
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

SOURCE = Path(__file__).resolve().parent / "rustgeoserver"


class BuildPy(build_py):
    def run(self):
        super().run()
        if getattr(self, "editable_mode", False):       # a checkout is used in place
            return
        dest = Path(self.build_lib) / "gisstack" / "_rustgeoserver"
        shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True)
        for name in ("Cargo.toml", "Cargo.lock", "LICENSE-MIT", "THIRD-PARTY.md"):
            shutil.copyfile(SOURCE / name, dest / name)
        for name in ("crates", "apps"):
            shutil.copytree(SOURCE / name, dest / name)


setup(cmdclass={"build_py": BuildPy})
