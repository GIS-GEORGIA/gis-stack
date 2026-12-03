"""RustGeoServer installed natively in a systemd distro container: compiled by the generated install.sh with a toolchain given in RGS_CARGO, its read-only
database role, the hardened unit, loopback only, a missing table refused, a removed layer losing its grant, uninstall keeping PostgreSQL.
Opt-in: GISSTACK_TEST_INSTALLER=1 (see tests/integration/sysd.py)."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gisstack import config, generate

from . import sysd
from .test_rustgeoserver_compose import DATA, OTHER, ZONES

RUST_IMAGE = "rust:1.100-slim-bookworm"       # its toolchain is copied into the distro container (older distribution packages are not enough)


def cfg(layers: list) -> dict:
    return config.resolve({"project": "it", "targets": ["native"], "deploy_target": "native", "web_server": "external", "rustgeoserver": {"layers": layers},
                           "components": {"postgis": True, "geoserver": False, "tomcat": False, "qgis_server": False, "mapproxy": False, "webmap": False,
                                          "rustgeoserver": True}}, generate_secrets=True, persist_secrets=True)


@unittest.skipUnless(sysd.enabled(), "set GISSTACK_TEST_INSTALLER=1 (needs docker; downloads packages inside containers)")
class RustGeoServerNative(unittest.TestCase):
    def setUp(self) -> None:
        home = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, home, True)
        env = mock.patch.dict(os.environ, {"GISSTACK_HOME": home})
        env.start()
        self.addCleanup(env.stop)

    def put(self, box: sysd.Box, c: dict) -> None:
        td = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, td, True)
        generate.generate_bundle(c, td / "b")
        box.sh("rm -rf /root/b")
        box.put(td / "b" / "native", "/root/b")

    def run_in(self, box: sysd.Box, command: str, ok: bool = True, timeout: int = 1500) -> str:
        p = box.sh(command + " 2>&1", check=False, timeout=timeout)
        self.assertEqual(p.returncode == 0, ok, f"{command} -> {p.returncode}\n{p.stdout[-3000:]}")
        return p.stdout

    def check(self, what: str, condition: bool, detail: str = "") -> None:
        self.assertTrue(condition, f"{what}: {detail[-1500:]}")

    def test_install_use_change_and_remove(self) -> None:
        with sysd.Box("ubuntu-24.04") as box:
            # a toolchain the unprivileged build user can run, copied from the pinned Rust image
            copy = f"docker run --rm {RUST_IMAGE} tar -C /usr/local -cf - cargo rustup | docker exec -i {box.id} tar -C /usr/local -xf -"
            subprocess.run(["bash", "-o", "pipefail", "-c", copy], check=True, timeout=900)
            box.sh("chmod -R a+rX /usr/local/cargo /usr/local/rustup")
            build = "export RUSTUP_HOME=/usr/local/rustup RGS_CARGO=/usr/local/cargo/bin/cargo; cd /root/b && ./install.sh --only rustgeoserver"
            c = cfg([ZONES, OTHER])
            self.put(box, c)
            db = c["postgres"]["db"]
            self.run_in(box, "cd /root/b && ./install.sh --only base,postgis")

            out = self.run_in(box, build, ok=False)
            self.check("a missing layer table stops the step with a clear message", "read-only database role" in out, out)
            box.sh(f"cat > /tmp/data.sql <<'SQL'\n{DATA}\nSQL")
            self.run_in(box, f"cd /tmp && runuser -u postgres -- psql -X -q -v ON_ERROR_STOP=1 -d {db} -f /tmp/data.sql")

            out = self.run_in(box, build)
            self.check("the unit is active under its hardening", box.sh("systemctl is-active gisstack-rustgeoserver").stdout.strip() == "active", out)
            ready = box.sh("curl -s -m 10 http://127.0.0.1:8090/ready", check=False).stdout
            self.check("ready with PostGIS layers", '"ready"' in ready, ready)
            url = "http://127.0.0.1:8090/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS=public:zones&CRS=CRS:84&BBOX=42,41,45,43&WIDTH=64&HEIGHT=64&FORMAT=image/png"
            png = box.sh(f"curl -s -m 30 -o /tmp/m.png -w '%{{http_code}} %{{content_type}}' '{url}'", check=False).stdout
            self.check("GetMap", png == "200 image/png", png)
            box.sh("DEBIAN_FRONTEND=noninteractive apt-get install -y -qq iproute2 >/dev/null")
            listen = box.sh("ss -Hltn | grep 8090").stdout
            self.check("listens on loopback only", "127.0.0.1:8090" in listen and "0.0.0.0:8090" not in listen, listen)
            envf = box.sh("stat -c '%a %U' /etc/gisstack/rustgeoserver/rustgeoserver.env; grep -c gisstack_rgs /etc/gisstack/rustgeoserver/rustgeoserver.env").stdout.split()
            self.check("environment file 0600 root, with the role", envf == ["600", "root", "1"], str(envf))

            pw = c["rustgeoserver"]["db_password"]

            def as_role(sql: str) -> subprocess.CompletedProcess:
                return box.sh(f"PGPASSWORD={pw} psql -X -h 127.0.0.1 -U gisstack_rgs -d {db} -Atc \"{sql}\"", check=False)
            self.check("the role reads its layers", as_role("select count(*) from public.zones").stdout.strip() == "1", as_role("select 1").stderr)
            self.check("and cannot write", as_role("delete from public.zones").returncode != 0)
            logs = box.sh("journalctl --no-pager -u gisstack-rustgeoserver; journalctl --no-pager -u 'postgresql*'; cat /var/log/postgresql/*.log", check=False).stdout
            self.check("the role's password is in no log and not in the installer output", pw not in logs and pw not in out)

            self.put(box, cfg([ZONES]))
            self.run_in(box, build)
            self.check("a removed layer loses its grant", as_role("select * from public.other").returncode != 0
                       and as_role("select count(*) from public.zones").stdout.strip() == "1")

            self.run_in(box, "cd /root/b && ./uninstall.sh --only rustgeoserver --purge", timeout=600)
            gone = box.sh("test ! -e /etc/gisstack/rustgeoserver && test ! -e /etc/systemd/system/gisstack-rustgeoserver.service", check=False)
            count = box.sh(f"cd /tmp && runuser -u postgres -- psql -X -d {db} -Atc 'select count(*) from public.zones'").stdout.strip()
            self.check("removed; PostgreSQL and its data stay", gone.returncode == 0 and count == "1")


if __name__ == "__main__":
    unittest.main()
