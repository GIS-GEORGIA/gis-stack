"""RustGeoServer on REAL Docker Compose: built from the bundle's sources, private by default, then published through Caddy and through Nginx, reading PostGIS
with its own read-only role, used by MapProxy as a WMS 1.3.0 source, stopped, restarted and removed without touching the other services.
The tests are ordered and share one stack; the first one compiles the server (several minutes).  Opt-in: GISSTACK_TEST_INTEGRATION=1."""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

from gisstack import config, deploy, generate, ops
from gisstack.core.errors import DeployError

from . import images

ENABLED = os.environ.get("GISSTACK_TEST_INTEGRATION") == "1" and shutil.which("docker") is not None and shutil.which("curl") is not None
PG = "postgis/postgis:17-3.5"
# a polygon around lon 43..44 / lat 41.6..42.2, and a second table that is never published
DATA = """
CREATE TABLE IF NOT EXISTS public.zones(id serial primary key, geom geometry(Polygon, 4326));
TRUNCATE public.zones;
INSERT INTO public.zones(geom) VALUES (ST_GeomFromText('POLYGON((43 41.6, 44 41.6, 44 42.2, 43 42.2, 43 41.6))', 4326));
CREATE TABLE IF NOT EXISTS public.other(id serial primary key, geom geometry(Point, 4326));
INSERT INTO public.other(geom) VALUES (ST_SetSRID(ST_MakePoint(45, 41), 4326));
CREATE TABLE IF NOT EXISTS public.private_notes(note text);
"""
ZONES = {"name": "public:zones", "title": "Zones", "table": "public.zones", "fill": "#d95f02", "stroke": "#000000"}
OTHER = {"name": "public:other", "title": "Other", "table": "public.other"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def sh(*args: str, timeout: int = 300, stdin: str = "") -> subprocess.CompletedProcess:
    return subprocess.run(list(args), capture_output=True, text=True, timeout=timeout, input=stdin or None)


@unittest.skipUnless(ENABLED, "GISSTACK_TEST_INTEGRATION=1, docker and curl needed")
class RustGeoServerOnCompose(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        images.require("docker", PG, "caddy:2", "nginx:stable")
        cls.home = tempfile.mkdtemp()
        cls.env = mock.patch.dict(os.environ, {"GISSTACK_HOME": cls.home, "GISSTACK_VERIFY_TIMEOUT": "240", "GISSTACK_VERIFY_SETTLE": "3"})
        cls.env.start()
        cls.project = "gsrgs" + uuid.uuid4().hex[:6]
        cls.out = Path(tempfile.mkdtemp()) / "bundle"
        cls.pg_port, cls.http, cls.https, cls.rgs_port = free_port(), free_port(), free_port(), free_port()
        cls.last: dict = {}

    @classmethod
    def tearDownClass(cls) -> None:
        d = cls.out / "compose"
        if (d / "docker-compose.yml").is_file():
            sh("docker", "compose", "-p", cls.project, "-f", str(d / "docker-compose.yml"), "--env-file", str(d / ".env"), "down", "-v", "--rmi", "local", "--remove-orphans")
        for v in ("caddy_data", "caddy_config", "nginx_state"):
            sh("docker", "volume", "rm", "-f", f"{cls.project}_{v}")
        shutil.rmtree(cls.out.parent, ignore_errors=True)
        cls.env.stop()
        shutil.rmtree(cls.home, ignore_errors=True)

    # ------------------------------------------------------------ helpers
    def cfg(self, layers: list, public: bool, web: str = "caddy") -> dict:
        mp = [{"name": "rgs", "title": "RGS", "source": "wms", "url": "http://rustgeoserver:8080/wms", "wms_version": "1.3.0",
               "wms_layers": layers[0]["name"] if layers else "demo:shapes"}]
        return config.resolve({"project": self.project, "postgres": {"port": self.pg_port}, "targets": ["compose"], "deploy_target": "compose", "tls": "internal",
                               "domain": "localhost", "web_server": web, "mapproxy": {"layers": mp},
                               "rustgeoserver": {"port": self.rgs_port, "public": public, "layers": layers},
                               "components": {"postgis": True, "geoserver": False, "tomcat": False, "qgis_server": False, "mapproxy": True, "webmap": False,
                                              "rustgeoserver": True}}, generate_secrets=True, persist_secrets=True)

    def deploy_ok(self, cfg: dict) -> None:
        generate.generate_bundle(cfg, self.out)
        envf = self.out / "compose" / ".env"
        txt = re.sub(r"^HTTP_PORT=.*$", f"HTTP_PORT={self.http}", envf.read_text(), flags=re.M)
        envf.write_text(re.sub(r"^HTTPS_PORT=.*$", f"HTTPS_PORT={self.https}", txt, flags=re.M))
        lines: list = []
        try:
            for line in deploy.deploy(cfg, self.out, "compose", "local"):
                lines.append(line)
        except DeployError as e:
            self.fail(f"deployment failed: {e}\n" + "\n".join(lines[-60:]) + self.logs("rustgeoserver"))
        self.assertTrue(any("ყველა პროგრამა მუშაობს" in x for x in lines), "\n".join(lines[-25:]) + self.logs("rustgeoserver"))
        type(self).last = cfg

    def ids(self, service: str, everything: bool = False) -> list:
        return sh("docker", "ps", *(["-a"] if everything else []), "-q", "--filter", f"label=com.docker.compose.project={self.project}",
                  "--filter", f"label=com.docker.compose.service={service}").stdout.split()

    def logs(self, service: str) -> str:
        ids = self.ids(service, True)
        if not ids:
            return f"\n(no {service} container)"
        p = sh("docker", "logs", "--tail", "40", ids[0])
        return f"\n--- {service}\n{p.stdout}{p.stderr}"

    def curl(self, url: str) -> tuple[int, bytes, str]:
        with tempfile.NamedTemporaryFile() as f:
            p = sh("curl", "-sk", "-m", "60", "-o", f.name, "-w", "%{http_code} %{content_type}", url)
            code, _, ctype = p.stdout.partition(" ")
            return int(code or 0), Path(f.name).read_bytes(), ctype

    def public(self, path: str) -> tuple[int, bytes, str]:
        return self.curl(f"https://localhost:{self.https}{path}")

    def local(self, path: str) -> tuple[int, bytes, str]:
        return self.curl(f"http://127.0.0.1:{self.rgs_port}{path}")

    def getmap(self, fetch, prefix: str, crs: str, bbox: str, layer: str = "public:zones") -> bytes:
        code, body, ctype = fetch(f"{prefix}/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS={layer}&STYLES=&CRS={crs}&BBOX={bbox}&WIDTH=128&HEIGHT=128&FORMAT=image/png")
        self.assertEqual((code, ctype), (200, "image/png"), body[:500])
        self.assertTrue(body.startswith(b"\x89PNG"))
        return body

    def psql(self, sql: str, user: str = "", password: str = "") -> subprocess.CompletedProcess:
        c = self.last
        args = ["docker", "exec", "-i"]
        if user:
            args += ["-e", f"PGPASSWORD={password}", self.ids("postgis")[0], "psql", "-X", "-h", "postgis", "-U", user]
        else:
            args += [self.ids("postgis")[0], "psql", "-X", "-U", c["postgres"]["user"]]
        return sh(*args, "-d", c["postgres"]["db"], "-v", "ON_ERROR_STOP=1", "-Atq", stdin=sql)

    def check_published(self) -> None:
        code, body, _ = self.public("/rustgeoserver/ready")
        self.assertEqual(code, 200, body)
        self.assertIn(b'"ready"', body)
        code, body, ctype = self.public("/rustgeoserver/wms?SERVICE=WMS&REQUEST=GetCapabilities")
        self.assertEqual(code, 200, body[:300])
        self.assertIn("text/xml", ctype)
        self.assertIn(f'xlink:href="https://localhost:{self.https}/rustgeoserver/wms'.encode(), body)
        data = self.getmap(self.public, "/rustgeoserver", "CRS:84", "42,41,45,43")
        self.assertEqual(data, self.getmap(self.public, "/rustgeoserver", "EPSG:4326", "41,42,43,45"))          # WMS 1.3.0 axis order: latitude first
        self.assertNotEqual(data, self.getmap(self.public, "/rustgeoserver", "CRS:84", "0,0,3,2"))              # the polygon is really drawn
        self.assertNotEqual(self.getmap(self.public, "/rustgeoserver", "EPSG:3857", "4675000,5012000,5010000,5312000"),
                            self.getmap(self.public, "/rustgeoserver", "EPSG:3857", "0,0,335000,300000"))
        code, body, _ = self.public("/rustgeoserver/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS=nope&CRS=CRS:84&BBOX=0,0,1,1&WIDTH=8&HEIGHT=8&FORMAT=image/png")
        self.assertEqual(code, 400)
        self.assertIn(b"LayerNotDefined", body)
        # MapProxy as a client: a WMS 1.3.0 source in front of it
        code, body, ctype = self.public("/mapproxy/service?SERVICE=WMS&VERSION=1.1.1&REQUEST=GetMap&LAYERS=rgs&STYLES=&SRS=EPSG:3857"
                                        "&BBOX=4675000,5012000,5010000,5312000&WIDTH=256&HEIGHT=256&FORMAT=image/png")
        self.assertEqual((code, ctype), (200, "image/png"), body[:600])

    # ------------------------------------------------------------ tests (ordered)
    def test_1_a_new_stack_builds_it_and_keeps_it_private(self) -> None:
        self.deploy_ok(self.cfg([], public=False))
        self.assertEqual(self.local("/health")[0], 200)
        self.getmap(self.local, "", "CRS:84", "41,41,47,43", layer="demo:shapes")
        for path in ("/rustgeoserver/health", "/rustgeoserver/wms?SERVICE=WMS&REQUEST=GetCapabilities"):
            self.assertNotRegex(self.public(path)[1], rb'"status"|WMS_Capabilities')                             # not routed
        bound = sh("docker", "port", self.ids("rustgeoserver")[0]).stdout
        self.assertEqual(bound.strip(), f"8080/tcp -> 127.0.0.1:{self.rgs_port}")
        ctr = self.ids("rustgeoserver")[0]
        self.assertEqual(sh("docker", "inspect", "-f", "{{.HostConfig.ReadonlyRootfs}} {{.Config.User}} {{.State.Health.Status}}", ctr).stdout.split()[:2],
                         ["true", "rustgeoserver"])
        restrictions = sh("docker", "inspect", "-f", "{{json .HostConfig.CapDrop}} {{json .HostConfig.SecurityOpt}}", ctr).stdout
        self.assertIn('["ALL"]', restrictions)
        self.assertIn("no-new-privileges", restrictions)
        status = sh("docker", "exec", ctr, "grep", "-E", "^(CapEff|NoNewPrivs):", "/proc/self/status").stdout
        self.assertIn("CapEff:\t0000000000000000", status)
        self.assertIn("NoNewPrivs:\t1", status)
        write = sh("docker", "exec", ctr, "sh", "-c", "touch /etc/gisstack-write-test")                          # the kernel refuses the write
        self.assertNotEqual(write.returncode, 0)
        self.assertIn("Read-only file system", write.stderr)                                                      # not merely "permission denied"
        self.assertNotIn("Read-only file system", self.logs("rustgeoserver"), "something tried to write to the read-only root")

    def test_2_postgis_layers_are_read_with_a_read_only_role_and_published_through_caddy(self) -> None:
        r = self.psql(DATA)
        self.assertEqual(r.returncode, 0, r.stderr)
        cfg = self.cfg([ZONES, OTHER], public=True)
        self.deploy_ok(cfg)
        self.check_published()
        pw, role = cfg["rustgeoserver"]["db_password"], "gisstack_rgs"
        self.assertEqual(self.psql("select count(*) from public.zones", role, pw).stdout.strip(), "1")
        for sql in ("insert into public.zones(geom) values (null)", "delete from public.zones", "select * from public.private_notes",
                    "create table public.x(i int)", "set default_transaction_read_only = off; update public.zones set id = id"):
            self.assertNotEqual(self.psql(sql, role, pw).returncode, 0, sql)
        flags = self.psql(f"select rolsuper::int + rolcreatedb::int + rolcreaterole::int + rolbypassrls::int from pg_roles where rolname = '{role}'").stdout.strip()
        self.assertEqual(flags, "0")
        environment = sh("docker", "inspect", "-f", "{{json .Config.Env}}", self.ids("rustgeoserver")[0]).stdout
        self.assertNotIn(cfg["postgres"]["password"], environment)                                               # the stack's password is not given to it
        for service in ("rustgeoserver", "postgis"):
            self.assertNotIn(pw, self.logs(service), service)

    def test_3_through_nginx_and_a_removed_layer_loses_its_grant(self) -> None:
        cfg = self.cfg([ZONES], public=True, web="nginx")
        self.deploy_ok(cfg)
        self.assertFalse(self.ids("caddy", True))
        self.check_published()
        pw = cfg["rustgeoserver"]["db_password"]
        self.assertNotEqual(self.psql("select * from public.other", "gisstack_rgs", pw).returncode, 0)
        self.assertEqual(self.psql("select count(*) from public.zones", "gisstack_rgs", pw).returncode, 0)

    def test_4_a_role_gis_stack_did_not_make_is_not_touched(self) -> None:
        self.assertEqual(self.psql("create role somebody login password 'their-own-pw-1'").returncode, 0)
        cfg = self.cfg([ZONES], public=True, web="nginx")
        cfg["rustgeoserver"]["db_user"] = "somebody"
        generate.generate_bundle(cfg, Path(self.home) / "other")
        sql = (Path(self.home) / "other" / "compose" / "rustgeoserver" / "role.sql").read_text()
        r = self.psql("\\set pw 'replaced-pw-123'\n" + sql)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("was not created by gis-stack", r.stderr)
        self.assertEqual(self.psql("select 1", "somebody", "their-own-pw-1").stdout.strip(), "1")

    def test_5_stop_restart_and_remove_leave_the_rest_alone(self) -> None:
        cfg = self.last
        before = {s: self.ids(s) for s in ("postgis", "mapproxy", "nginx")}
        list(ops.control(cfg, "local", None, "stop", ["rustgeoserver"], "compose"))
        self.assertFalse(self.ids("rustgeoserver"))
        list(ops.control(cfg, "local", None, "start", ["rustgeoserver"], "compose"))
        list(ops.control(cfg, "local", None, "restart", ["rustgeoserver"], "compose"))
        for _ in range(40):                                                   # the container counts as running after its first health check (15 s)
            row = ops.status(cfg, "local", None, "compose", ["rustgeoserver"])["rows"][0]
            if row["state"] == "running" and self.public("/rustgeoserver/ready")[0] == 200:
                break
            time.sleep(2)
        self.assertEqual(row["state"], "running", row)
        self.assertTrue(list(ops.logs(cfg, "local", None, "rustgeoserver", 20, target="compose")))
        list(deploy.clean(cfg, self.out, "compose", "local", components=["rustgeoserver"]))
        self.assertFalse(self.ids("rustgeoserver", True))
        self.assertEqual({s: self.ids(s) for s in before}, before)                                               # the same containers, never re-created
        self.assertEqual(self.public("/mapproxy/demo/")[0], 200)
        self.assertEqual(self.psql("select count(*) from public.zones").stdout.strip(), "1")


if __name__ == "__main__":
    unittest.main()
