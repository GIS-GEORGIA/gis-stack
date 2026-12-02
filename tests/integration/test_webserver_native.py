"""The generated native installer switching between Caddy and Nginx in a real systemd distro container: success, an invalid configuration, a
replacement that does not answer (roll back), a foreign program on port 80, the external mode and the cleanup.
Opt-in: GISSTACK_TEST_INSTALLER=1 (see tests/integration/sysd.py)."""
from __future__ import annotations

import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from gisstack import config, generate, ops, transport, webproxy

from . import sysd

COMPONENTS = {"postgis": False, "tomcat": False, "geoserver": False, "qgis_server": False, "mapproxy": True, "webmap": True}


@unittest.skipUnless(sysd.enabled(), "set GISSTACK_TEST_INSTALLER=1 (needs docker; downloads packages inside containers)")
class WebServersNative(unittest.TestCase):
    def test_install_switch_roll_back_and_remove(self) -> None:
        names = sysd.wanted()
        self.assertTrue(names, "GISSTACK_TEST_DISTROS names no known distribution")
        for distro in names:
            with self.subTest(distro=distro), sysd.Box(distro) as box:
                self.one(distro, box)

    def put(self, box: sysd.Box, web: str) -> dict:
        cfg = config.resolve({"project": "it", "targets": ["native"], "deploy_target": "native", "web_server": web, "components": COMPONENTS}, generate_secrets=True)
        td = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, td, True)
        generate.generate_bundle(cfg, td / "b")
        box.sh("rm -rf /root/b")
        box.put(td / "b" / "native", "/root/b")
        return cfg

    def active(self, box: sysd.Box, unit: str) -> str:
        return box.sh(f"systemctl is-active {unit}", check=False).stdout.strip()

    def enabled_state(self, box: sysd.Box, unit: str) -> str:
        return box.sh(f"systemctl is-enabled {unit}", check=False).stdout.strip()

    def code(self, box: sysd.Box, path: str) -> str:
        return box.sh(f"curl -sk -m 20 -o /dev/null -w '%{{http_code}}' https://localhost{path}", check=False).stdout.strip()

    def install(self, box: sysd.Box, args: str = "", ok: bool = True) -> str:
        p = box.sh(f"cd /root/b && ./install.sh {args} 2>&1", check=False, timeout=1500)
        self.assertEqual(p.returncode == 0, ok, f"install.sh {args} -> {p.returncode}\n{p.stdout[-3000:]}")
        return p.stdout

    def said(self, text: str, output: str) -> None:
        self.assertTrue(text in output, f"{text!r} not in the installer output:\n{output[-3000:]}")

    def one(self, distro: str, box: sysd.Box) -> None:
        # 1. Caddy first (the existing behaviour)
        self.put(box, "caddy")
        self.install(box)
        self.assertEqual(self.active(box, "caddy"), "active", distro)
        self.assertEqual((self.code(box, "/"), self.code(box, "/mapproxy/demo/")), ("200", "200"), distro)

        # 2. switch to Nginx: only the web server steps
        cfg = self.put(box, "nginx")
        self.install(box, "--only nginx,webmap")
        self.assertEqual((self.active(box, "gisstack-nginx"), self.enabled_state(box, "gisstack-nginx")), ("active", "enabled"), distro)
        self.assertEqual((self.active(box, "caddy"), self.enabled_state(box, "caddy")), ("inactive", "disabled"), distro)
        self.assertNotEqual(self.active(box, "nginx"), "active", "the distribution's own service stays off")
        self.assertEqual((self.code(box, "/"), self.code(box, "/mapproxy/demo/")), ("200", "200"), distro)
        box.sh("test -f /etc/caddy/Caddyfile && test -d /var/lib/caddy")                                    # nothing of Caddy removed
        if box.family == "deb":
            changed = [line for line in box.sh("dpkg --verify nginx-common nginx", check=False).stdout.splitlines() if " /etc/" in line]      # (the image drops man pages)
            self.assertEqual(changed, [], "/etc/nginx is as the package shipped it")
        self.assertEqual(box.sh("stat -c %a /etc/gisstack/nginx/tls/privkey.pem").stdout.strip(), "600", distro)
        cert = box.sh("sha256sum /etc/gisstack/nginx/tls/fullchain.pem").stdout
        with mock.patch.object(transport, "argv", lambda mode, ssh, script, *, root: box.argv(script)):
            row = ops.status(cfg, "local", None, "native", ["nginx"])["rows"][0]
            self.assertEqual((row["state"], row["ok"]), ("running", True), row)
            self.assertTrue(any("კონფიგურაცია სწორია" in x for x in webproxy.validate(cfg, "local", None, "native")))
            list(ops.control(cfg, "local", None, "restart", ["nginx"], "native"))
            self.assertTrue(list(ops.logs(cfg, "local", None, "nginx", 20, target="native")))
        self.assertEqual(self.code(box, "/"), "200")

        # 3. the same again is harmless and keeps the certificate
        self.install(box, "--only nginx,webmap")
        self.assertEqual(box.sh("sha256sum /etc/gisstack/nginx/tls/fullchain.pem").stdout, cert)

        # 4. an invalid new configuration changes nothing
        self.put(box, "nginx")
        box.sh("echo 'server { nonsense }' > /root/b/config/nginx/site.inc")
        self.said("nothing was changed", self.install(box, "--only nginx", ok=False))
        self.assertEqual((self.active(box, "gisstack-nginx"), self.code(box, "/")), ("active", "200"), distro)

        # 5. a valid new configuration that does not answer: the previous one comes back
        self.put(box, "nginx")
        box.sh("echo 'server { listen 8999; return 200; }' > /root/b/config/nginx/site.inc")
        self.said("previous Nginx configuration restored", self.install(box, "--only nginx", ok=False))
        self.assertEqual((self.active(box, "gisstack-nginx"), self.code(box, "/")), ("active", "200"), distro)

        # 6. switching to a Caddy that does not answer: Nginx comes back
        self.put(box, "caddy")
        box.sh("printf ':8999 {\\n\\trespond ok\\n}\\n' > /root/b/config/Caddyfile")
        self.said("nothing was switched", self.install(box, "--only caddy", ok=False))
        self.assertEqual((self.active(box, "gisstack-nginx"), self.active(box, "caddy"), self.code(box, "/")), ("active", "inactive", "200"), distro)

        # 7. a program that is not ours holds port 80: refused before anything changes
        box.sh("systemctl stop gisstack-nginx && systemd-run --unit=intruder python3 -m http.server 80 && sleep 2")
        self.put(box, "nginx")
        self.said("port 80 is in use", self.install(box, "--only nginx", ok=False))
        self.assertEqual(self.active(box, "intruder"), "active", "gis-stack never stops other programs")
        box.sh("systemctl stop intruder && systemctl start gisstack-nginx")

        # 8. back to Caddy
        self.put(box, "caddy")
        self.install(box, "--only caddy,webmap")
        self.assertEqual((self.active(box, "caddy"), self.active(box, "gisstack-nginx")), ("active", "inactive"), distro)
        self.assertEqual((self.code(box, "/"), self.code(box, "/mapproxy/demo/")), ("200", "200"), distro)

        # 9. external: both are off, their files stay
        self.put(box, "external")
        self.install(box)
        self.assertEqual((self.active(box, "caddy"), self.active(box, "gisstack-nginx")), ("inactive", "inactive"), distro)
        box.sh("test -f /etc/caddy/Caddyfile && test -f /etc/gisstack/nginx/nginx.conf")

        # 10. removing Nginx removes only what gis-stack made
        box.sh("cd /root/b && ./uninstall.sh --only nginx --purge", timeout=600)
        box.sh("test ! -e /etc/gisstack/nginx && test ! -e /etc/systemd/system/gisstack-nginx.service && test -d /etc/nginx && command -v nginx")


if __name__ == "__main__":
    unittest.main()
