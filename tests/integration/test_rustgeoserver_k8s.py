"""RustGeoServer on a REAL Kubernetes cluster (kind): the image built from the bundle, the demo layer first, then PostGIS layers read with the read-only role
that apply.sh creates; disabled means nothing of it is deployed; removing it leaves PostGIS and its data.  Requests go through `kubectl port-forward`.
Opt-in: GISSTACK_TEST_K8S=1 and GISSTACK_TEST_RGS_IMAGE = an image the cluster can run (built from k8s/rustgeoserver-image and loaded into it).
Creates and deletes a namespace named gsrgs-<random>; NEVER point it at a cluster that matters."""
from __future__ import annotations

import contextlib
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from typing import Iterator
from unittest import mock

from gisstack import config, deploy, generate
from gisstack.core.errors import DeployError

from .test_rustgeoserver_compose import DATA, ZONES, free_port
from .test_stack_backup_k8s import cluster_ready, kubectl

IMAGE = os.environ.get("GISSTACK_TEST_RGS_IMAGE", "")


@unittest.skipUnless(cluster_ready() and IMAGE and shutil.which("curl"), "GISSTACK_TEST_K8S=1, GISSTACK_TEST_RGS_IMAGE, a reachable cluster and curl needed")
class RustGeoServerOnKubernetes(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.home = tempfile.mkdtemp()
        kubeconfig = os.environ.get("KUBECONFIG") or str(Path.home() / ".kube" / "config")
        cls.env = mock.patch.dict(os.environ, {"GISSTACK_HOME": cls.home, "KUBECONFIG": kubeconfig, "GISSTACK_VERIFY_TIMEOUT": "300", "GISSTACK_VERIFY_SETTLE": "3"})
        cls.env.start()
        cls.ns = "gsrgs-" + uuid.uuid4().hex[:6]
        cls.out = Path(tempfile.mkdtemp()) / "bundle"

    @classmethod
    def tearDownClass(cls) -> None:
        kubectl("delete", "namespace", cls.ns, "--wait=false", timeout=120)
        cls.env.stop()
        shutil.rmtree(cls.out.parent, ignore_errors=True)
        shutil.rmtree(cls.home, ignore_errors=True)

    def cfg(self, layers: list, enabled: bool = True) -> dict:
        return config.resolve({"project": "gsrgs", "targets": ["k8s"], "deploy_target": "k8s",
                               "k8s": {"namespace": self.ns, "service_type": "ClusterIP", "rustgeoserver_image": IMAGE},
                               "rustgeoserver": {"layers": layers},
                               "components": {"postgis": True, "geoserver": False, "tomcat": False, "qgis_server": False, "mapproxy": False, "caddy": False,
                                              "webmap": False, "rustgeoserver": enabled}}, generate_secrets=True, persist_secrets=True)

    def deploy_ok(self, cfg: dict) -> None:
        generate.generate_bundle(cfg, self.out)
        lines: list = []
        try:
            for line in deploy.deploy(cfg, self.out, "k8s", "local"):
                lines.append(line)
        except DeployError as e:
            self.fail(f"deployment failed: {e}\n" + "\n".join(lines[-40:]) + self.diagnostics())
        self.assertTrue(any("ყველა პროგრამა მუშაობს" in x for x in lines), "\n".join(lines[-25:]) + self.diagnostics())

    def diagnostics(self) -> str:
        return "\n" + kubectl("-n", self.ns, "get", "pods,svc", "-o", "wide").stdout + kubectl("-n", self.ns, "logs", "deployment/rustgeoserver", "--tail=30").stdout

    def psql(self, sql: str, cfg: dict) -> subprocess.CompletedProcess:
        return subprocess.run(["kubectl", "-n", self.ns, "exec", "-i", "statefulset/postgis", "--", "psql", "-X", "-U", cfg["postgres"]["user"],
                               "-d", cfg["postgres"]["db"], "-v", "ON_ERROR_STOP=1", "-Atq"], input=sql, capture_output=True, text=True, timeout=120)

    @contextlib.contextmanager
    def forward(self) -> Iterator[int]:
        port = free_port()
        proc = subprocess.Popen(["kubectl", "-n", self.ns, "port-forward", "service/rustgeoserver", f"{port}:8080"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        try:
            for _ in range(60):
                with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=1):
                    break
                time.sleep(0.5)
            yield port
        finally:
            proc.terminate()
            proc.wait(timeout=30)

    def get(self, path: str) -> tuple[str, bytes]:
        with self.forward() as port, tempfile.NamedTemporaryFile() as f:
            p = subprocess.run(["curl", "-s", "-m", "60", "-o", f.name, "-w", "%{http_code}", f"http://127.0.0.1:{port}{path}"], capture_output=True, text=True, timeout=90)
            return p.stdout, Path(f.name).read_bytes()

    # ------------------------------------------------------------ tests (ordered)
    def test_1_disabled_means_nothing_of_it_is_deployed(self) -> None:
        self.deploy_ok(self.cfg([], enabled=False))
        self.assertNotIn("rustgeoserver", kubectl("-n", self.ns, "get", "deployment,service,configmap", "-o", "name").stdout)
        type(self).postgis_uid = kubectl("-n", self.ns, "get", "pod", "postgis-0", "-o", "jsonpath={.metadata.uid}").stdout

    def test_2_enabled_with_the_demo_layer(self) -> None:
        self.deploy_ok(self.cfg([]))
        self.assertEqual(self.get("/ready")[0], "200")
        self.assertIn(b"demo:shapes", self.get("/wms?SERVICE=WMS&REQUEST=GetCapabilities")[1])
        self.assertEqual(kubectl("-n", self.ns, "get", "pod", "postgis-0", "-o", "jsonpath={.metadata.uid}").stdout, self.postgis_uid, "PostGIS untouched")

    def test_3_postgis_layers_with_the_read_only_role_in_a_hardened_pod(self) -> None:
        cfg = self.cfg([ZONES])
        r = self.psql(DATA, cfg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.deploy_ok(cfg)
        self.assertEqual(self.get("/ready")[0], "200")
        code, body = self.get("/wms?SERVICE=WMS&VERSION=1.3.0&REQUEST=GetMap&LAYERS=public:zones&CRS=CRS:84&BBOX=42,41,45,43&WIDTH=64&HEIGHT=64&FORMAT=image/png")
        self.assertEqual((code, body[:4]), ("200", b"\x89PNG"), body[:300])
        spec = json.loads(kubectl("-n", self.ns, "get", "pod", "-l", "app=rustgeoserver", "-o", "json").stdout)["items"][0]["spec"]
        self.assertFalse(spec["automountServiceAccountToken"])
        self.assertTrue(spec["containers"][0]["securityContext"]["readOnlyRootFilesystem"])
        status = kubectl("-n", self.ns, "exec", "deployment/rustgeoserver", "--", "grep", "-E", "^(CapEff|NoNewPrivs):", "/proc/1/status").stdout
        self.assertIn("CapEff:\t0000000000000000", status)
        role = self.psql("select rolsuper::int + rolcreatedb::int + rolcreaterole::int from pg_roles where rolname = 'gisstack_rgs'", cfg)
        self.assertEqual(role.stdout.strip(), "0", role.stderr)
        self.assertNotIn(cfg["rustgeoserver"]["db_password"], kubectl("-n", self.ns, "logs", "deployment/rustgeoserver").stdout)
        self.deploy_ok(cfg)                                                                       # again: nothing breaks

    def test_4_removing_it_leaves_postgis_and_its_data(self) -> None:
        cfg = self.cfg([ZONES])
        list(deploy.clean(cfg, self.out, "k8s", "local", components=["rustgeoserver"]))
        self.assertEqual(kubectl("-n", self.ns, "get", "deployment,service", "-o", "name").stdout.count("rustgeoserver"), 0)
        self.assertEqual(self.psql("select count(*) from public.zones", cfg).stdout.strip(), "1")


if __name__ == "__main__":
    unittest.main()
