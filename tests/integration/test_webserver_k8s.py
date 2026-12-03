"""Caddy and Nginx on a REAL Kubernetes cluster (kind): a stack (GeoServer, MapProxy, web map) is served by Nginx and switched to Caddy and back through
`webproxy.switch` and the generated apply.sh; a replacement that is invalid, or valid but not answering, is removed and the previous web server is never touched;
the external mode removes both and keeps their volumes.  Requests go through `kubectl port-forward` to the web server's own Service.
The tests are ordered and share one namespace.  Opt-in: GISSTACK_TEST_K8S=1.  Creates and deletes a namespace named gsws-<random>; NEVER point it at a cluster
that matters."""
from __future__ import annotations

import contextlib
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from typing import Callable, Iterator, Optional
from unittest import mock

from gisstack import config, generate, ops, webproxy
from gisstack.core.errors import DeployError

from .test_stack_backup_k8s import cluster_ready, kubectl

COMPONENTS = {"postgis": False, "geoserver": True, "tomcat": False, "qgis_server": False, "mapproxy": True, "webmap": True}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@unittest.skipUnless(cluster_ready() and shutil.which("curl"), "GISSTACK_TEST_K8S=1, a reachable cluster and curl needed")
class WebServersOnKubernetes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.home = tempfile.mkdtemp()
        kubeconfig = os.environ.get("KUBECONFIG") or str(Path.home() / ".kube" / "config")
        cls.env = mock.patch.dict(os.environ, {"GISSTACK_HOME": cls.home, "KUBECONFIG": kubeconfig, "GISSTACK_VERIFY_TIMEOUT": "300", "GISSTACK_VERIFY_SETTLE": "3"})
        cls.env.start()
        cls.ns = "gsws-" + uuid.uuid4().hex[:6]
        cls.out = Path(tempfile.mkdtemp()) / "bundle"
        cls.nginx_fingerprint = ""

    @classmethod
    def tearDownClass(cls) -> None:
        kubectl("delete", "namespace", cls.ns, "--wait=false", timeout=120)
        cls.env.stop()
        shutil.rmtree(cls.out.parent, ignore_errors=True)
        shutil.rmtree(cls.home, ignore_errors=True)

    # ------------------------------------------------------------ helpers
    def cfg(self, web: str) -> dict:
        return config.resolve({"project": "gsws", "targets": ["k8s"], "deploy_target": "k8s", "tls": "internal", "domain": "localhost", "web_server": web,
                               "k8s": {"namespace": self.ns, "service_type": "ClusterIP"}, "components": COMPONENTS}, generate_secrets=True, persist_secrets=True)

    def switch(self, web: str, old: str, tamper: Optional[Callable[[Path], None]] = None) -> tuple[dict, list]:
        cfg = self.cfg(web)
        generate.generate_bundle(cfg, self.out)
        if tamper:
            tamper(self.out / "k8s")
        lines: list = []
        try:
            for line in webproxy.switch(cfg, self.out, "k8s", "local", None, old):
                lines.append(line)
        except DeployError as e:
            e.lines = lines                                           # type: ignore[attr-defined]
            raise
        return cfg, lines

    def switch_ok(self, web: str, old: str) -> dict:
        try:
            cfg, lines = self.switch(web, old)
        except DeployError as e:
            self.fail(f"switch failed: {e}\n" + "\n".join(e.lines[-40:]) + self.diagnostics())      # type: ignore[attr-defined]
        self.assertTrue(any("ყველა პროგრამა მუშაობს" in x for x in lines), "\n".join(lines[-25:]) + self.diagnostics())
        return cfg

    def diagnostics(self) -> str:
        return "\n" + kubectl("-n", self.ns, "get", "pods,svc,pvc", "-o", "wide").stdout

    def objects(self, name: str) -> list:
        return kubectl("-n", self.ns, "get", "deployment,service", "-o", "name", "--field-selector", f"metadata.name={name}").stdout.split()

    def pod(self, app: str) -> str:
        r = kubectl("-n", self.ns, "get", "pods", "-l", f"app={app}", "-o", "jsonpath={.items[*].metadata.uid}")
        return r.stdout.strip()

    @contextlib.contextmanager
    def forward(self, service: str, remote: int) -> Iterator[int]:
        port = free_port()
        proc = subprocess.Popen(["kubectl", "-n", self.ns, "port-forward", f"service/{service}", f"{port}:{remote}"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(60):
                with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
                time.sleep(0.5)
            yield port
        finally:
            proc.terminate()
            proc.wait(timeout=30)

    def get(self, service: str, path: str, *extra: str, host: str = "localhost", scheme: str = "https") -> tuple[int, str]:
        with self.forward(service, 443 if scheme == "https" else 80) as port:
            p = subprocess.run(["curl", "-sk", "-m", "60", "-w", "\n%{http_code}", "--resolve", f"{host}:{port}:127.0.0.1", *extra, f"{scheme}://{host}:{port}{path}"],
                               capture_output=True, text=True, timeout=90)
        body, _, code = p.stdout.rpartition("\n")
        return int(code or 0), body

    def assert_routes(self, service: str) -> None:
        self.assertEqual(self.get(service, "/")[0], 200)
        code, body = self.get(service, "/geoserver/ows?service=wms&request=GetCapabilities")
        self.assertEqual(code, 200, body[:500])
        self.assertIn("WMS_Capabilities", body)
        self.assertEqual(self.get(service, "/mapproxy/demo/")[0], 200)
        code, body = self.get(service, "/mapproxy/service?SERVICE=WMTS&REQUEST=GetCapabilities")
        self.assertEqual(code, 200, body[:500])
        self.assertIn("/mapproxy/", body)                                    # X-Script-Name arrived

    def fingerprint(self) -> str:
        r = kubectl("-n", self.ns, "exec", "deployment/nginx", "--", "openssl", "x509", "-in", "/var/lib/gisstack-nginx/tls/fullchain.pem", "-noout", "-fingerprint", "-sha256")
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.strip()

    def assert_still_serving(self, service: str, uid: str) -> None:
        self.assertEqual(self.pod(service), uid, "the previous web server's pod was never replaced" + self.diagnostics())
        self.assertEqual(self.get(service, "/")[0], 200)
        self.assertEqual(self.get(service, "/mapproxy/demo/")[0], 200)

    # ------------------------------------------------------------ tests (ordered)
    def test_1_a_fresh_stack_behind_nginx_is_ready_and_routes_everything(self) -> None:
        cfg = self.switch_ok("nginx", "external")
        self.assertEqual(len(self.objects("nginx")), 2)
        self.assertEqual(self.objects("caddy"), [])
        self.assert_routes("nginx")
        self.assertEqual(self.get("nginx", "/x?y=1", "-o", "/dev/null", "-D", "-", scheme="http")[0], 308)
        type(self).nginx_fingerprint = self.fingerprint()
        status = kubectl("-n", self.ns, "exec", "deployment/nginx", "--", "grep", "-E", "^(CapEff|NoNewPrivs):", "/proc/1/status").stdout
        self.assertIn("CapEff:\t00000000000004c1", status)                   # CHOWN, SETGID, SETUID, NET_BIND_SERVICE
        self.assertIn("NoNewPrivs:\t1", status)
        # (a read-only root file system is Compose / Podman only: see hardening.py)
        self.assertTrue(any("კონფიგურაცია სწორია" in x for x in webproxy.validate(cfg, "local", None, "k8s")))
        row = ops.status(cfg, "local", None, "k8s", ["nginx"])["rows"][0]
        self.assertEqual((row["state"], row["ok"]), ("running", True), row)
        self.assertTrue(list(ops.logs(cfg, "local", None, "nginx", 20, target="k8s")))
        list(ops.control(cfg, "local", None, "restart", ["nginx"], "k8s"))
        self.assertEqual(kubectl("-n", self.ns, "rollout", "status", "deployment/nginx", "--timeout=180s").returncode, 0)

    def test_2_switching_to_caddy_replaces_nginx_and_keeps_its_volume(self) -> None:
        self.switch_ok("caddy", "nginx")
        self.assertEqual(len(self.objects("caddy")), 2)
        self.assertEqual(self.objects("nginx"), [])
        self.assertEqual(kubectl("-n", self.ns, "get", "pvc", "nginx-state").returncode, 0)
        self.assert_routes("caddy")

    def test_3_an_invalid_replacement_is_removed_and_the_running_server_is_not_touched(self) -> None:
        uid = self.pod("caddy")
        with self.assertRaises(DeployError) as ctx:
            self.switch("nginx", "caddy", tamper=lambda d: (d / "files" / "nginx" / "site.inc").write_text("server { this is not nginx }\n"))
        self.assertIn("never touched", "\n".join(ctx.exception.lines))       # type: ignore[attr-defined]
        self.assertEqual(self.objects("nginx"), [])
        self.assert_still_serving("caddy", uid)

    def test_4_a_replacement_that_does_not_answer_is_removed(self) -> None:
        uid = self.pod("caddy")

        def deaf(d: Path) -> None:                                           # valid for nginx -t, but nothing listens where the Service points
            (d / "files" / "nginx" / "site.inc").write_text("server { listen 8999; return 200; }\n")
        with self.assertRaises(DeployError):
            self.switch("nginx", "caddy", tamper=deaf)
        self.assertEqual(self.objects("nginx"), [])
        self.assert_still_serving("caddy", uid)

    def test_5_switching_back_to_nginx_reuses_its_certificate(self) -> None:
        self.switch_ok("nginx", "caddy")
        self.assertEqual(self.objects("caddy"), [])
        self.assertEqual(kubectl("-n", self.ns, "get", "pvc", "caddy-data").returncode, 0)
        self.assertEqual(self.fingerprint(), self.nginx_fingerprint)
        self.assert_routes("nginx")

    def test_6_a_caddy_that_does_not_answer_is_removed_and_nginx_stays(self) -> None:
        uid = self.pod("nginx")

        def deaf(d: Path) -> None:
            (d / "files" / "Caddyfile").write_text(":8999 {\n\trespond ok\n}\n")
        with self.assertRaises(DeployError):
            self.switch("caddy", "nginx", tamper=deaf)
        self.assertEqual(self.objects("caddy"), [])
        self.assert_still_serving("nginx", uid)

    def test_7_external_mode_removes_the_web_server_and_keeps_the_volumes(self) -> None:
        self.switch_ok("external", "nginx")
        self.assertEqual(self.objects("nginx") + self.objects("caddy"), [])
        for pvc in ("nginx-state", "caddy-data"):
            self.assertEqual(kubectl("-n", self.ns, "get", "pvc", pvc).returncode, 0, pvc)
        self.assertEqual(kubectl("-n", self.ns, "rollout", "status", "deployment/mapproxy", "--timeout=120s").returncode, 0)


if __name__ == "__main__":
    unittest.main()
