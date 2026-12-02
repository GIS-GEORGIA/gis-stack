"""Caddy and Nginx on REAL Docker Compose: a full stack (PostGIS, GeoServer, QGIS Server, MapProxy, Tomcat, web map) is served by Nginx, switched to Caddy
and back; a replacement that is invalid, or valid but not answering, leaves / brings back the previous web server; the external mode removes both.
The tests are ordered and share one stack.  Opt-in: GISSTACK_TEST_INTEGRATION=1."""
from __future__ import annotations

import os
import re
import shutil
import socket
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from typing import Callable, Optional
from unittest import mock

from gisstack import config, deploy, generate, hardening, ops, webproxy
from gisstack.core.errors import DeployError

from . import images

ENABLED = os.environ.get("GISSTACK_TEST_INTEGRATION") == "1" and shutil.which("docker") is not None and shutil.which("curl") is not None
PG = "postgis/postgis:17-3.5"
COMPONENTS = {"postgis": True, "geoserver": True, "tomcat": True, "qgis_server": True, "mapproxy": True, "webmap": True}
ECHO_JSP = ('<%@ page contentType="text/plain" %>xff=<%= request.getHeader("X-Forwarded-For") %>\n'
            'proto=<%= request.getHeader("X-Forwarded-Proto") %>\nhost=<%= request.getHeader("Host") %>\n')


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_free(port: int) -> bool:
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def sh(*args: str, timeout: int = 300) -> subprocess.CompletedProcess:
    return subprocess.run(list(args), capture_output=True, text=True, timeout=timeout)


@unittest.skipUnless(ENABLED, "GISSTACK_TEST_INTEGRATION=1, docker and curl needed")
class WebServersOnCompose(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        images.require("docker", PG, images.geoserver_image(), "camptocamp/qgis-server:latest", "caddy:2", "nginx:stable", "tomcat:11.0-jre17")
        cls.home = tempfile.mkdtemp()
        cls.env = mock.patch.dict(os.environ, {"GISSTACK_HOME": cls.home, "GISSTACK_VERIFY_TIMEOUT": "240", "GISSTACK_VERIFY_SETTLE": "3"})
        cls.env.start()
        cls.project = "gsws" + uuid.uuid4().hex[:6]
        cls.out = Path(tempfile.mkdtemp()) / "bundle"
        cls.pg_port, cls.http, cls.https = free_port(), free_port(), free_port()
        cls.nginx_fingerprint = ""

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
    def cfg(self, web: str) -> dict:
        return config.resolve({"project": self.project, "postgres": {"port": self.pg_port}, "targets": ["compose"], "deploy_target": "compose", "tls": "internal",
                               "domain": "localhost", "web_server": web, "components": COMPONENTS}, generate_secrets=True, persist_secrets=True)

    def deploy(self, web: str, tamper: Optional[Callable[[Path], None]] = None) -> tuple[dict, list]:
        cfg = self.cfg(web)
        generate.generate_bundle(cfg, self.out)
        d = self.out / "compose"
        envf = d / ".env"
        txt = re.sub(r"^HTTP_PORT=.*$", f"HTTP_PORT={self.http}", envf.read_text(), flags=re.M)
        envf.write_text(re.sub(r"^HTTPS_PORT=.*$", f"HTTPS_PORT={self.https}", txt, flags=re.M))
        app = d / "tomcat" / "webapps" / "hello"
        app.mkdir(parents=True, exist_ok=True)        # directories of an earlier bundle stay
        (app / "h.jsp").write_text(ECHO_JSP)
        if tamper:
            tamper(d)
        lines: list = []
        try:
            for line in deploy.deploy(cfg, self.out, "compose", "local"):
                lines.append(line)
        except DeployError as e:
            e.lines = lines                                           # type: ignore[attr-defined]
            raise
        return cfg, lines

    def deploy_ok(self, web: str) -> dict:
        try:
            cfg, lines = self.deploy(web)
        except DeployError as e:
            self.fail(f"deployment failed: {e}\n" + "\n".join(e.lines[-40:]))      # type: ignore[attr-defined]
        self.assertTrue(any("ყველა პროგრამა მუშაობს" in x for x in lines), "\n".join(lines[-25:]))
        return cfg

    def ids(self, service: str, everything: bool = False) -> list:
        return sh("docker", "ps", *(["-a"] if everything else []), "-q", "--filter", f"label=com.docker.compose.project={self.project}",
                  "--filter", f"label=com.docker.compose.service={service}").stdout.split()

    def get(self, path: str, *extra: str, host: str = "localhost") -> tuple[int, str]:
        p = sh("curl", "-sk", "--path-as-is", "-m", "60", "-w", "\n%{http_code}", "--resolve", f"{host}:{self.https}:127.0.0.1", *extra,
               f"https://{host}:{self.https}{path}")
        body, _, code = p.stdout.rpartition("\n")
        return int(code or 0), body

    def fingerprint(self) -> str:
        p = sh("docker", "exec", self.ids("nginx")[0], "openssl", "x509", "-in", "/var/lib/gisstack-nginx/tls/fullchain.pem", "-noout", "-fingerprint", "-sha256")
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def assert_routes(self) -> None:
        self.assertEqual(self.get("/")[0], 200)
        code, body = self.get("/geoserver/ows?service=wms&request=GetCapabilities")
        self.assertEqual(code, 200)
        self.assertIn("WMS_Capabilities", body)
        self.assertIn(f"localhost:{self.https}/geoserver", body)             # GeoServer builds its URLs with the published port
        self.assertEqual(self.get("/mapproxy/demo/")[0], 200)
        code, body = self.get("/mapproxy/service?SERVICE=WMTS&REQUEST=GetCapabilities")
        self.assertEqual(code, 200)
        self.assertIn(f"localhost:{self.https}/mapproxy/", body)             # X-Script-Name and Host arrived
        self.assertIn("Exception", self.get("/qgis/?SERVICE=WMS&REQUEST=GetCapabilities")[1])
        code, body = self.get("/apps/hello/h.jsp", "-H", "X-Forwarded-For: 6.6.6.6")
        self.assertEqual(code, 200, body)
        self.assertNotIn("6.6.6.6", body)                                    # a client's own X-Forwarded-For is not passed on
        self.assertIn("proto=https", body)
        self.assertIn(f"host=localhost:{self.https}", body)
        for trick in ("/apps/manager/html", "/apps/host-manager/html", "/apps/hello/..;/manager/html", "/apps/;/manager/html", "/apps/hello/..%3B/manager/html"):
            self.assertEqual(self.get(trick)[0], 403, trick)

    # ------------------------------------------------------------ tests (ordered)
    def test_1_a_fresh_stack_behind_nginx_is_healthy_and_routes_everything(self) -> None:
        cfg = self.deploy_ok("nginx")
        self.assertTrue(self.ids("nginx"))
        self.assertFalse(self.ids("caddy", True))
        self.assert_routes()
        p = sh("curl", "-s", "-o", "/dev/null", "-w", "%{http_code} %{redirect_url}", "--resolve", f"localhost:{self.http}:127.0.0.1", f"http://localhost:{self.http}/x?y=1")
        self.assertEqual(p.stdout, f"308 https://localhost:{self.https}/x?y=1")
        headers = self.get("/", "-D", "-", "-o", "/dev/null")[1].lower()
        self.assertIn("x-content-type-options: nosniff", headers)
        self.assertNotRegex(headers, r"server: nginx/\d")
        p = sh("curl", "-sk", "-o", "/dev/null", "-m", "10", "-w", "%{http_code}", "--resolve", f"other.test:{self.https}:127.0.0.1", f"https://other.test:{self.https}/")
        self.assertEqual(p.stdout, "000")                                    # an unknown host name gets nothing
        type(self).nginx_fingerprint = self.fingerprint()
        # the kernel's view of the hardening
        ctr = self.ids("nginx")[0]
        self.assertEqual(sh("docker", "inspect", "-f", "{{.HostConfig.ReadonlyRootfs}}", ctr).stdout.strip(), "true", hardening.compose_snippet("nginx", True))
        status = sh("docker", "exec", ctr, "grep", "-E", "^(CapEff|NoNewPrivs):", "/proc/self/status").stdout
        self.assertIn("CapEff:\t00000000000004c1", status)                   # CHOWN, SETGID, SETUID, NET_BIND_SERVICE
        self.assertIn("NoNewPrivs:\t1", status)
        # gis-stack's own operations on it
        self.assertTrue(any("კონფიგურაცია სწორია" in x for x in webproxy.validate(cfg, "local", None, "compose")))
        row = ops.status(cfg, "local", None, "compose", ["nginx"])["rows"][0]
        self.assertEqual((row["state"], row["ok"]), ("running", True), row)
        self.assertTrue(list(ops.logs(cfg, "local", None, "nginx", 20, target="compose")))
        list(ops.control(cfg, "local", None, "restart", ["nginx"], "compose"))
        self.assertTrue(self.ids("nginx"))

    def test_2_switching_to_caddy_replaces_nginx_and_keeps_its_volume(self) -> None:
        self.deploy_ok("caddy")
        self.assertTrue(self.ids("caddy"))
        self.assertFalse(self.ids("nginx", True))
        self.assertEqual(sh("docker", "volume", "inspect", f"{self.project}_nginx_state").returncode, 0)
        self.assertEqual(self.get("/")[0], 200)
        self.assertEqual(self.get("/mapproxy/demo/")[0], 200)

    def test_3_an_invalid_replacement_is_refused_and_the_running_server_is_not_touched(self) -> None:
        before = self.ids("caddy")
        with self.assertRaises(DeployError) as ctx:
            self.deploy("nginx", tamper=lambda d: (d / "nginx" / "site.inc").write_text("server { this is not nginx }\n"))
        self.assertIn("not valid", "\n".join(ctx.exception.lines))           # type: ignore[attr-defined]
        self.assertEqual(self.ids("caddy"), before)                          # same container, never stopped
        self.assertFalse(self.ids("nginx", True))
        self.assertEqual(self.get("/")[0], 200)

    def test_4_a_replacement_that_does_not_answer_is_rolled_back(self) -> None:
        before = self.ids("caddy")

        def deaf(d: Path) -> None:                                           # valid for nginx -t, but nothing listens where the ports are published
            (d / "nginx" / "site.inc").write_text("server { listen 8999; return 200; }\n")
        with self.assertRaises(DeployError) as ctx:
            self.deploy("nginx", tamper=deaf)
        self.assertIn("nothing was switched", "\n".join(ctx.exception.lines))      # type: ignore[attr-defined]
        self.assertEqual(self.ids("caddy"), before)
        self.assertFalse(self.ids("nginx", True))
        self.assertEqual(self.get("/")[0], 200)

    def test_5_switching_back_to_nginx_reuses_its_certificate(self) -> None:
        self.deploy_ok("nginx")
        self.assertFalse(self.ids("caddy", True))
        self.assertEqual(self.fingerprint(), self.nginx_fingerprint)
        self.assertEqual(self.get("/mapproxy/demo/")[0], 200)

    def test_6_a_caddy_that_does_not_answer_is_rolled_back_to_nginx(self) -> None:
        before = self.ids("nginx")

        def deaf(d: Path) -> None:
            (d / "caddy" / "Caddyfile").write_text(":8999 {\n\trespond ok\n}\n")
        with self.assertRaises(DeployError):
            self.deploy("caddy", tamper=deaf)
        self.assertEqual(self.ids("nginx"), before)
        self.assertFalse(self.ids("caddy", True))
        self.assertEqual(self.get("/")[0], 200)

    def test_7_external_mode_removes_the_web_server_and_publishes_the_services(self) -> None:
        if not all(port_free(p) for p in (8080, 8081, 8082, 8380)):
            self.skipTest("host ports 8080 / 8081 / 8082 / 8380 are in use")
        self.deploy_ok("external")
        self.assertFalse(self.ids("nginx", True))
        self.assertFalse(self.ids("caddy", True))
        p = sh("curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "http://127.0.0.1:8081/demo/")
        self.assertEqual(p.stdout, "200")
        p = sh("curl", "-s", "-o", "/dev/null", "-w", "%{http_code}", "http://127.0.0.1:8082/hello/h.jsp")
        self.assertEqual(p.stdout, "200")                                    # Tomcat next to MapProxy has its own host port


if __name__ == "__main__":
    unittest.main()
