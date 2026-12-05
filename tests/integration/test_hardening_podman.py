"""S-4 on a REAL Podman engine (rootful or rootless): the hardened stack (capabilities dropped, no privilege gain, read-only root file system) starts, passes
gis-stack's own health verification and serves through its web server - once behind Caddy, once behind Nginx.  PostGIS, MapProxy, Caddy and Nginx are the services
whose root file system is read-only (hardening.READ_ONLY_TMPFS); for each the engine's own record AND the kernel's view are checked: `ReadonlyRootfs`, `CapDrop`, a refused write to `/`, no
"Read-only file system" message in the container log, CapEff / NoNewPrivs of PID 1 (read with `podman exec ... /proc/self/status`: on rootless Podman
`/proc/1/status` does not show the container process).  GeoServer, QGIS Server and Tomcat are left out (heavy images, writable root).
tests/integration/test_hardening.py is the Docker Compose twin.  RustGeoServer is not part of these stacks (NOT_IN_THESE_STACKS).
Opt-in: GISSTACK_TEST_PODMAN=1 (see docs/TESTING.md); the CoveredServices checks need no engine and always run."""
from __future__ import annotations

import re
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

import yaml

from gisstack import config, generate, hardening

from . import images
from .test_stack_backup_podman import PodmanStackBase, free_port, pulled

PG_IMAGE = "docker.io/postgis/postgis:17-3.5"
CADDY_IMAGE = "docker.io/library/caddy:2"
NGINX_IMAGE = "docker.io/library/nginx:stable"
BEHIND = ("postgis", "mapproxy")              # the services behind either web server
PROXIES = ("caddy", "nginx")                  # one stack per web server: they cannot share the ports
STACKS = {proxy: {"postgis": True, "mapproxy": True, proxy: True} for proxy in PROXIES}
# services with a read-only root that have no container in these stacks, each with the reason; every other one is checked against the engine and the kernel here
NOT_IN_THESE_STACKS = {"rustgeoserver": "off by default and compiled from source: checked on Docker only (test_rustgeoserver_compose.py), not on Podman"}
CAP_NAMES = {0: "CHOWN", 1: "DAC_OVERRIDE", 3: "FOWNER", 6: "SETGID", 7: "SETUID", 10: "NET_BIND_SERVICE", 21: "SYS_ADMIN"}


def sh(*args, timeout=120):
    return subprocess.run(list(args), capture_output=True, text=True, timeout=timeout)


class HardenedCases:
    proxy = ""
    https = 0

    @classmethod
    def prepare_bundle(cls):
        cls.https = free_port()
        envf = cls.out / "compose" / ".env"
        txt = re.sub(r"^HTTP_PORT=.*$", f"HTTP_PORT={free_port()}", envf.read_text(), flags=re.M)
        envf.write_text(re.sub(r"^HTTPS_PORT=.*$", f"HTTPS_PORT={cls.https}", txt, flags=re.M))      # rootless Podman cannot bind 80 / 443

    def test_the_hardened_stack_is_read_only_where_configured_and_the_kernel_agrees(self):
        for service in (*BEHIND, self.proxy):
            cid = self.ctr(service)
            host = sh("podman", "inspect", "--format", "{{.HostConfig.ReadonlyRootfs}}|{{json .HostConfig.CapDrop}}|{{json .HostConfig.SecurityOpt}}", cid).stdout.strip()
            ro, drop, secopt = host.split("|", 2)
            self.assertEqual(ro, "true", f"{service}: ReadonlyRootfs")
            # Docker records `["ALL"]`; Podman expands it to the explicit list of capabilities it drops FROM ITS DEFAULT SET and leaves out the ones added back
            # (measured: postgis -> ["CAP_FSETID","CAP_KILL","CAP_NET_BIND_SERVICE","CAP_SETFCAP","CAP_SETPCAP","CAP_SYS_CHROOT"]).  So the engine's record must say ALL
            # or must not list a capability the service is meant to keep; what the process really holds is checked below from the kernel.
            if "ALL" not in drop:
                self.assertTrue(drop.startswith("[") and "CAP_" in drop, f"{service}: no capability is recorded as dropped: {drop}")
                for cap in hardening.CAPS[service]:
                    self.assertNotIn(f"CAP_{cap}", drop, f"{service}: {cap} is both kept and dropped")
            if service not in hardening.NO_PRIVILEGE_LOCK:
                self.assertIn("no-new-privileges", secopt, service)
            w = sh("podman", "exec", cid, "sh", "-c", "touch /etc/gisstack-write-test")
            self.assertNotEqual(w.returncode, 0, f"{service}: wrote to the root file system")
            logs = sh("podman", "logs", cid)
            self.assertNotIn("Read-only file system", logs.stdout + logs.stderr, f"{service}: something tried to write to the read-only root")
            status = sh("podman", "exec", cid, "sh", "-c", "grep -E '^(CapEff|NoNewPrivs):' /proc/self/status").stdout
            st = dict(line.split(":\t") for line in status.strip().splitlines())
            mask = int(st["CapEff"], 16)
            got = {name for bit, name in CAP_NAMES.items() if mask & (1 << bit)}
            allowed = set(hardening.CAPS[service])
            self.assertTrue(got <= allowed, f"{service} runs with {got}, allowed {allowed}")
            self.assertEqual(mask & (1 << 21), 0, f"{service} has CAP_SYS_ADMIN")
            if service not in hardening.NO_PRIVILEGE_LOCK:
                self.assertEqual(st.get("NoNewPrivs"), "1", f"{service}: the kernel flag")

    def test_mapproxy_serves_through_the_web_server_on_a_read_only_root(self):
        code = ""
        for _ in range(40):
            code = sh("curl", "-sk", "-m", "8", "-o", "/dev/null", "-w", "%{http_code}", "--resolve", f"localhost:{self.https}:127.0.0.1",
                      f"https://localhost:{self.https}/mapproxy/demo/").stdout.strip()
            if code == "200":
                break
            time.sleep(2)
        self.assertEqual(code, "200")
        cache = sh("podman", "exec", self.ctr("mapproxy"), "sh", "-c", "touch /var/lib/mapproxy/cache_data/gisstack-write-test && echo writable")
        self.assertIn("writable", cache.stdout + cache.stderr, "the cache volume must stay writable")


class CoveredServices(unittest.TestCase):
    """Runs without Podman, on every push: this suite otherwise runs weekly, so a new service with a read-only root must be noticed earlier."""

    def test_every_service_with_a_read_only_root_is_checked_here_or_listed_with_a_reason(self):
        self.assertEqual(sorted(set(hardening.READ_ONLY_TMPFS) - set(NOT_IN_THESE_STACKS)), sorted(BEHIND + PROXIES),
                         "add the service to these stacks, or to NOT_IN_THESE_STACKS with the reason")

    def test_each_stack_has_a_read_only_container_for_every_service_it_checks(self):
        for proxy, components in STACKS.items():
            cfg = config.resolve({"project": "gshd", "runtime": "podman", "targets": ["compose"], "deploy_target": "compose",
                                  "components": {"geoserver": False, "tomcat": False, "qgis_server": False, "caddy": False, "webmap": False, **components}},
                                 generate_secrets=False, persist_secrets=False)
            with tempfile.TemporaryDirectory() as d:
                generate.generate_bundle(cfg, Path(d))
                services = yaml.safe_load((Path(d) / "compose" / "docker-compose.yml").read_text())["services"]
            self.assertEqual(sorted(n for n, s in services.items() if s.get("read_only")), sorted((*BEHIND, proxy)), proxy)


@unittest.skipUnless(pulled(PG_IMAGE) and pulled(CADDY_IMAGE), "GISSTACK_TEST_PODMAN=1, podman with a compose provider and the PostGIS and Caddy images needed")
class HardenedStackOnPodman(HardenedCases, PodmanStackBase):
    proxy = "caddy"
    components = STACKS["caddy"]


@unittest.skipUnless(pulled(PG_IMAGE), "GISSTACK_TEST_PODMAN=1, podman with a compose provider and the PostGIS image needed")
class HardenedNginxStackOnPodman(HardenedCases, PodmanStackBase):
    proxy = "nginx"
    components = STACKS["nginx"]

    @classmethod
    def setUpClass(cls):
        images.require("podman", NGINX_IMAGE)                 # outage = failure in CI (GISSTACK_REQUIRE_IMAGES=1), skip on a developer machine
        super().setUpClass()


if __name__ == "__main__":
    unittest.main()
