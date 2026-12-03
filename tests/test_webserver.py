"""Web server choice (Caddy | Nginx | external): configuration and compatibility, generated files, switching scripts against stub engines, port
conflicts, the CLI and the API.  The real behaviour of both proxies is in tests/integration/test_webserver_*.py."""
from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import yaml

from gisstack import cli, config, deploy, discover, generate, monitoring, ops, projects, webproxy, webserver
from gisstack.core.errors import ConfigError, DeployError
from gisstack.monitoring import alerts

BASE = {"project": "ws_demo", "targets": ["native", "compose", "k8s"], "deploy_target": "compose",
        "components": {"qgis_server": True, "tomcat": True}}


def resolve(**raw):
    return config.resolve({**BASE, **raw}, generate_secrets=True)


class Home(unittest.TestCase):
    def setUp(self):
        self.td = Path(tempfile.mkdtemp())
        p = mock.patch.dict(os.environ, {"GISSTACK_HOME": str(self.td / "home")})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.td, True)

    def bundle(self, name="b", **raw):
        return generate.generate_bundle(resolve(**raw), self.td / name)


class SelectionTests(Home):
    def pick(self, raw):
        cfg = config.resolve(raw, generate_secrets=False)
        return cfg["web_server"], cfg["components"]["caddy"], cfg["components"]["nginx"]

    def test_a_new_configuration_uses_caddy(self):
        self.assertEqual(self.pick({}), ("caddy", True, False))

    def test_configurations_written_before_the_setting_keep_their_meaning(self):
        for version in (1, 2):
            self.assertEqual(self.pick({"schema_version": version, "components": {"caddy": True}}), ("caddy", True, False))
            self.assertEqual(self.pick({"schema_version": version, "components": {"caddy": False}}), ("external", False, False))
        self.assertEqual(config.SCHEMA_VERSION, 3)

    def test_each_mode_sets_the_components(self):
        self.assertEqual(self.pick({"web_server": "caddy"}), ("caddy", True, False))
        self.assertEqual(self.pick({"web_server": "nginx"}), ("nginx", False, True))
        self.assertEqual(self.pick({"web_server": "external"}), ("external", False, False))
        self.assertEqual(self.pick({"components": {"nginx": True}}), ("nginx", False, True))

    def test_two_proxies_at_once_or_an_unknown_name_are_refused(self):
        with self.assertRaises(ConfigError):
            config.resolve({"components": {"caddy": True, "nginx": True}}, generate_secrets=False)
        with self.assertRaises(ConfigError):
            config.resolve({"web_server": "apache"}, generate_secrets=False)

    def test_an_explicit_choice_wins_over_a_stale_tick_and_says_so(self):
        cfg = config.resolve({"web_server": "nginx", "components": {"caddy": True}}, generate_secrets=False)
        self.assertEqual((cfg["components"]["caddy"], cfg["components"]["nginx"]), (False, True))
        self.assertTrue(any("components.caddy" in w for w in cfg["_meta"]["warnings"]))

    def test_resolving_a_resolved_configuration_changes_nothing(self):
        for mode in webserver.MODES:
            once = config.resolve({"web_server": mode}, generate_secrets=False)
            again = config.resolve({k: v for k, v in once.items() if k != "_meta"}, generate_secrets=False)
            self.assertEqual(again["web_server"], mode)
            self.assertFalse(any("components." in w for w in again["_meta"]["warnings"]))

    def test_nginx_rules(self):
        bad = [{"nginx": {"cert_file": "/etc/ssl/a.pem"}}, {"nginx": {"cert_file": "relative.pem", "key_file": "/k"}},
               {"nginx": {"cert_file": "/a; rm -rf /", "key_file": "/k"}}, {"nginx": {"max_body_mb": 0}}, {"nginx": {"proxy_timeout_s": 1}},
               {"tls": "auto", "domain": "gis.example.org"}]                                  # compose: no ACME for nginx without a certificate
        for extra in bad:
            with self.subTest(extra=extra), self.assertRaises(ConfigError):
                resolve(web_server="nginx", **extra)
        with self.assertRaises(ConfigError):
            resolve(web_server="nginx", tls="auto", domain="gis.example.org", deploy_target="native")       # no email
        resolve(web_server="nginx", tls="auto", domain="gis.example.org", email="a@example.org", deploy_target="native")
        resolve(web_server="nginx", tls="auto", domain="gis.example.org", nginx={"cert_file": "/etc/ssl/a.pem", "key_file": "/etc/ssl/a.key"})
        resolve(web_server="nginx", tls="auto", domain="gis.example.org", deploy_target="k8s", nginx={"tls_secret": "gis-tls"})
        resolve(tls="auto", domain="gis.example.org")                                          # Caddy is unchanged

    def test_saving_one_program_keeps_the_choice(self):
        projects.save_component({"project": "ws_demo", "web_server": "nginx", "components": {"nginx": True}}, "nginx")
        self.assertEqual(projects.load("ws_demo")["web_server"], "nginx")


class GenerationTests(Home):
    def test_only_the_selected_proxy_is_deployed(self):
        for mode in webserver.MODES:
            out = self.bundle(mode, web_server=mode)
            services = yaml.safe_load((out / "compose/docker-compose.yml").read_text())["services"]
            self.assertEqual([p for p in webserver.PROXIES if p in services], [mode] if mode in webserver.PROXIES else [])
            kust = yaml.safe_load((out / "k8s/kustomization.yaml").read_text())["resources"]
            self.assertEqual([p for p in webserver.PROXIES if f"{p}.yaml" in kust], [mode] if mode in webserver.PROXIES else [])
            steps = (out / "native/install.sh").read_text().split('ALL_STEPS="', 1)[1].split('"', 1)[0].split()
            self.assertEqual([s for s in steps if s in ("caddy", "nginx", "webexternal")], [mode if mode in webserver.PROXIES else "webexternal"])

    def test_a_kubernetes_web_server_is_ready_only_when_it_listens(self):
        # without a probe a Caddy that answers nothing counted as ready, and apply.sh removed the working Nginx (found on a real kind cluster)
        for mode in webserver.PROXIES:
            out = self.bundle(mode, web_server=mode)
            docs = yaml.safe_load_all((out / "k8s" / f"{mode}.yaml").read_text())
            dep = next(d for d in docs if d["kind"] == "Deployment")
            probe = dep["spec"]["template"]["spec"]["containers"][0].get("readinessProbe")
            self.assertEqual((probe or {}).get("tcpSocket"), {"port": 80}, mode)

    def test_the_published_ports_of_the_backends_follow_the_mode(self):
        for mode in webserver.MODES:
            out = self.bundle(mode, web_server=mode)
            services = yaml.safe_load((out / "compose/docker-compose.yml").read_text())["services"]
            self.assertEqual("ports" in services["mapproxy"], mode == "external", mode)

    def test_no_two_services_publish_the_same_host_port_without_a_proxy(self):
        out = self.bundle(web_server="external")
        services = yaml.safe_load((out / "compose/docker-compose.yml").read_text())["services"]
        published = [p.rsplit(":", 2)[-2] for s in services.values() for p in s.get("ports", [])]
        self.assertEqual(len(published), len(set(published)), published)

    def test_nginx_configuration_is_modular_and_complete(self):
        out = self.bundle(web_server="nginx")
        for d in ("compose/nginx", "native/config/nginx", "k8s/files/nginx"):
            for name in generate.NGINX_FILES:
                self.assertTrue((out / d / name).is_file(), f"{d}/{name}")
        site = (out / "compose/nginx/site.inc").read_text()
        for route in ("geoserver", "mapproxy", "qgis", "tomcat", "web"):
            self.assertIn(f"include route-{route}.inc;", site)
        self.assertIn("return 308 https://localhost:@HTTPS_PORT@$request_uri;", site)
        proxy = (out / "compose/nginx/proxy.inc").read_text()
        self.assertIn("proxy_set_header X-Forwarded-For $remote_addr;", proxy)        # never appended to what the client sent
        self.assertIn("proxy_cache off;", proxy.replace("\n", " ") + (out / "compose/nginx/nginx.conf").read_text())
        self.assertIn("fastcgi_pass gs_qgis;", (out / "native/config/nginx/route-qgis.inc").read_text())
        self.assertIn("server geoserver:8080 resolve;", (out / "compose/nginx/upstreams.inc").read_text())
        self.assertIn("server 127.0.0.1:8081;", (out / "native/config/nginx/upstreams.inc").read_text())
        for doc in yaml.safe_load_all((out / "k8s/nginx.yaml").read_text()):
            self.assertIn(doc["kind"], ("PersistentVolumeClaim", "Service", "Deployment"))

    def test_without_tls_there_is_no_certificate_and_no_redirect(self):
        out = self.bundle(web_server="nginx", tls="none")
        site = (out / "compose/nginx/site.inc").read_text()
        self.assertNotIn("ssl", site)
        self.assertNotIn("return 308", site)
        self.assertNotIn("selfsigned", (out / "compose/nginx/start.sh").read_text())

    def test_a_custom_certificate_is_mounted_read_only_and_never_copied(self):
        out = self.bundle(web_server="nginx", nginx={"cert_file": "/etc/ssl/gis.pem", "key_file": "/etc/ssl/gis.key"})
        vols = yaml.safe_load((out / "compose/docker-compose.yml").read_text())["services"]["nginx"]["volumes"]
        self.assertIn("/etc/ssl/gis.pem:/etc/nginx/certs/fullchain.pem:ro", vols)
        self.assertIn("ssl_certificate /etc/ssl/gis.pem;", (out / "native/config/nginx/tls.inc").read_text())
        self.assertNotIn('selfsigned.sh" /etc/gisstack', (out / "native/install.sh").read_text())

    def test_native_acme_uses_certbot(self):
        out = self.bundle(web_server="nginx", tls="auto", domain="gis.example.org", email="a@example.org", deploy_target="native", targets=["native"])
        script = (out / "native/install.sh").read_text()
        self.assertIn("certbot certonly", script)
        self.assertIn("WEB_AFTER=nginx_certificate", script)

    def test_the_native_installer_never_writes_into_the_distribution_configuration(self):
        script = (self.bundle(web_server="nginx") / "native/install.sh").read_text()
        self.assertNotRegex(script, r"(>|install [^\n]*|cp [^\n]*)\s/etc/nginx/")

    @unittest.skipUnless(shutil.which("bash"), "bash needed")
    def test_generated_scripts_parse(self):
        for mode in webserver.MODES:
            out = self.bundle(mode, web_server=mode)
            scripts = ["native/install.sh", "native/uninstall.sh", "compose/up.sh", "k8s/apply.sh"]
            if mode == "nginx":
                scripts += ["compose/nginx/start.sh", "compose/nginx/selfsigned.sh"]
            for s in scripts:
                p = subprocess.run(["bash", "-n", str(out / s)], capture_output=True, text=True)
                self.assertEqual(p.returncode, 0, f"{mode}/{s}: {p.stderr}")

    def test_regenerating_keeps_directories_and_files_that_containers_mount(self):
        out = self.bundle(web_server="caddy")
        keep = [out / "compose/mapproxy", out / "compose/mapproxy/mapproxy.yaml", out / "compose/caddy/Caddyfile"]
        before = [p.stat().st_ino for p in keep]
        (out / "compose/stale.txt").write_text("x")
        outside = self.td / "outside"
        outside.write_text("untouched")
        (out / "compose/link").symlink_to(outside)
        generate.generate_bundle(resolve(web_server="nginx"), out)
        self.assertEqual([p.stat().st_ino for p in keep], before)
        self.assertFalse((out / "compose/stale.txt").exists())
        self.assertFalse((out / "compose/link").is_symlink())
        self.assertEqual(outside.read_text(), "untouched")
        self.assertEqual((out / "compose/.env").stat().st_mode & 0o777, 0o600)
        self.assertIn("nginx:", (out / "compose/docker-compose.yml").read_text())


STUB = r"""#!/bin/sh
echo "$(basename "$0") $*" >> "$LOG"
case "$*" in
  *"config --services"*) printf 'mapproxy\nnginx\n' ;;
  *"run --rm --no-deps -T nginx test"*) exit "${VALIDATE_RC:-0}" ;;
  "ps -q"*service=caddy*) [ -f "$STATE/caddy" ] && echo caddy1 ;;
  "ps -a -q"*service=caddy*) [ -f "$STATE/caddy" ] && echo caddy1 ;;
  "ps -q"*service=nginx*) [ -f "$STATE/nginx" ] && echo nginx1 ;;
  "ps -a -q"*service=nginx*) [ -f "$STATE/nginx" ] && echo nginx1 ;;
  *"up -d --no-deps --force-recreate nginx"*) [ "${START_RC:-0}" = 0 ] || exit 1; touch "$STATE/nginx" ;;
  "stop caddy1") rm "$STATE/caddy" ;;
  "start caddy1") touch "$STATE/caddy" ;;
  "rm -f caddy1") rm -f "$STATE/caddy" ;;
  *"rm -sf nginx"*) rm -f "$STATE/nginx" ;;
  "port nginx1 443/tcp") echo 0.0.0.0:443 ;;
esac
exit 0
"""


@unittest.skipUnless(shutil.which("bash"), "bash needed")
class ComposeSwitchScriptTests(Home):
    """up.sh against a stub engine: the order of the steps, and what happens when one of them fails."""

    def run_up(self, **env):
        out = self.bundle(web_server="nginx", components={})
        bin_ = self.td / "bin"
        bin_.mkdir(exist_ok=True)
        for name in ("docker", "curl", "sleep"):
            (bin_ / name).write_text(STUB if name == "docker" else ('#!/bin/sh\necho "${CURL_CODE:-200}"\n' if name == "curl" else "#!/bin/sh\nexit 0\n"))
            (bin_ / name).chmod(0o755)
        state, log = self.td / "state", self.td / "log"
        state.mkdir(exist_ok=True)
        (state / "caddy").touch()                                        # a running Caddy to switch away from
        log.write_text("")
        p = subprocess.run(["bash", "up.sh", "up"], cwd=out / "compose", capture_output=True, text=True, timeout=60,
                           env={"PATH": f"{bin_}:{os.environ['PATH']}", "LOG": str(log), "STATE": str(state), "HOME": str(self.td), **env})
        return p, log.read_text().splitlines(), sorted(f.name for f in state.iterdir())

    def index(self, log, text):
        return next(i for i, line in enumerate(log) if text in line)

    def test_success_checks_first_then_stops_the_old_one(self):
        p, log, running = self.run_up()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertLess(self.index(log, "run --rm --no-deps -T nginx test"), self.index(log, "stop caddy1"))
        self.assertLess(self.index(log, "stop caddy1"), self.index(log, "up -d --no-deps --force-recreate nginx"))
        self.assertEqual(running, ["nginx"])
        self.assertFalse(any("volume rm" in x for x in log))

    def test_an_invalid_configuration_touches_nothing(self):
        p, log, running = self.run_up(VALIDATE_RC="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertFalse(any(x.startswith("docker stop") or " up -d" in x for x in log), log)
        self.assertEqual(running, ["caddy"])

    def test_a_replacement_that_does_not_start_is_rolled_back(self):
        p, log, running = self.run_up(START_RC="1")
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("docker start caddy1", log)
        self.assertEqual(running, ["caddy"])

    def test_a_replacement_that_answers_with_502_is_rolled_back(self):
        p, log, running = self.run_up(CURL_CODE="502")
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(running, ["caddy"])


KUBECTL = r"""#!/bin/sh
echo "kubectl $*" >> "$LOG"
case "$*" in
  *"get deployment/caddy"*readyReplicas*) echo 1 ;;
  *"get deployment/caddy"*) exit 0 ;;
  *"get deployment/nginx"*readyReplicas*) echo "${READY:-1}" ;;
  *"rollout status deployment/nginx"*) exit "${ROLLOUT_RC:-0}" ;;
esac
exit 0
"""


@unittest.skipUnless(shutil.which("bash"), "bash needed")
class KubernetesSwitchScriptTests(Home):
    """apply.sh against a stub kubectl (no cluster): which web server is deleted, and when."""

    def run_apply(self, web="nginx", **env):
        out = self.bundle(web_server=web, components={})
        bin_ = self.td / "bin"
        bin_.mkdir(exist_ok=True)
        for name, text in (("kubectl", KUBECTL), ("sleep", "#!/bin/sh\nexit 0\n")):
            (bin_ / name).write_text(text)
            (bin_ / name).chmod(0o755)
        log = self.td / "log"
        log.write_text("")
        p = subprocess.run(["bash", "apply.sh", "apply"], cwd=out / "k8s", capture_output=True, text=True, timeout=60,
                           env={"PATH": f"{bin_}:{os.environ['PATH']}", "LOG": str(log), "HOME": str(self.td), **env})
        return p, [x for x in log.read_text().splitlines() if " delete " in x]

    def test_the_old_web_server_is_removed_only_after_the_new_one_is_ready(self):
        p, deleted = self.run_apply()
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(len(deleted), 1)
        self.assertIn("deployment/caddy service/caddy", deleted[0])
        self.assertNotIn("pvc", deleted[0])

    def test_a_new_web_server_that_does_not_become_ready_is_removed_and_the_old_one_stays(self):
        for env in ({"ROLLOUT_RC": "1"}, {"READY": "0"}):
            p, deleted = self.run_apply(**env)
            self.assertNotEqual(p.returncode, 0)
            self.assertEqual(len(deleted), 1)
            self.assertIn("deployment/nginx service/nginx", deleted[0])

    def test_external_mode_removes_the_proxy(self):
        p, deleted = self.run_apply(web="external")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertTrue(any("deployment/caddy" in x for x in deleted))


class PortConflictTests(Home):
    def report(self, proc, ours_caddy=False, own_nginx=False):
        comp = {"ours": ours_caddy, "foreign": False}
        return {"components": {"caddy": comp}, "own_nginx": own_nginx, "listeners": [{"port": 80, "addr": "0.0.0.0", "proc": proc, "pid": 7}]}

    def test_a_foreign_program_on_port_80_is_a_conflict_for_either_proxy(self):
        for mode in webserver.PROXIES:
            cfg = resolve(web_server=mode, components={"postgis": False, "geoserver": False, "mapproxy": False})
            for proc in ("apache2", "nginx", "haproxy"):
                self.assertTrue(discover.conflicts(self.report(proc), cfg), f"{mode} / {proc}")

    def test_the_other_gisstack_web_server_is_not_a_conflict(self):
        cfg = resolve(web_server="nginx", components={"postgis": False, "geoserver": False, "mapproxy": False})
        self.assertEqual(discover.conflicts(self.report("caddy", ours_caddy=True), cfg), [])
        self.assertEqual(discover.conflicts(self.report("nginx", own_nginx=True), cfg), [])

    def test_external_mode_needs_no_web_ports(self):
        cfg = resolve(web_server="external", components={"postgis": False, "geoserver": False, "mapproxy": False})
        self.assertEqual(discover.conflicts(self.report("apache2"), cfg), [])


class ManagerTests(Home):
    def test_switch_arguments(self):
        n = resolve(web_server="nginx", deploy_target="native")
        self.assertEqual(webproxy.switch_args(n, "native", "caddy"), ["--only", "nginx,webmap"])
        self.assertEqual(webproxy.switch_args(n, "native", "external"), [])
        self.assertEqual(webproxy.switch_args(n, "compose", "caddy"), [])

    def test_switch_passes_those_arguments_to_the_bundle(self):
        seen = {}

        def fake(cfg, bundle, target, mode, ssh, extra_args=None, **kw):
            seen["args"] = list(extra_args or [])
            yield "ok"
        with mock.patch.object(deploy, "deploy", fake), mock.patch.object(discover, "scan", return_value={"conflicts": []}):
            list(webproxy.switch(resolve(web_server="nginx", deploy_target="native"), self.td, "native", "local", {}, "caddy"))
        self.assertEqual(seen["args"], ["--only", "nginx,webmap"])

    def test_validate_scripts(self):
        self.assertIn("nginx -t -c /etc/gisstack/nginx/nginx.conf", webproxy.validate_script(resolve(web_server="nginx"), "native"))
        self.assertIn("caddy validate", webproxy.validate_script(resolve(web_server="caddy"), "compose"))
        self.assertIn("deployment/nginx", webproxy.validate_script(resolve(web_server="nginx"), "k8s"))
        with self.assertRaises(DeployError):
            webproxy.validate_script(resolve(web_server="external"), "compose")

    def test_lifecycle_scripts_name_the_right_unit(self):
        cfg = resolve(web_server="nginx")
        self.assertIn("systemctl restart gisstack-nginx.service", ops.control_script(cfg, "native", "restart", ["nginx"]))
        self.assertIn("compose -p ws_demo stop nginx", ops.control_script(cfg, "compose", "stop", ["nginx"]))
        self.assertIn("deployment/nginx", ops.control_script(cfg, "k8s", "restart", ["nginx"]))
        self.assertIn("-u gisstack-nginx", ops.logs_script(cfg, "native", "nginx"))
        self.assertIn("-u gisstack-nginx", ops.logs_script(cfg, "native", "webmap"))
        self.assertIn(" nginx\n", ops.logs_script(cfg, "compose", "webmap"))

    def test_in_external_mode_containers_have_no_web_map_program(self):
        from gisstack.providers import common
        cfg = resolve(web_server="external")
        self.assertNotIn("webmap", common.components(cfg, "compose", None))
        self.assertNotIn("webmap", common.components(cfg, "k8s", None))
        self.assertIn("webmap", common.components(cfg, "native", None))
        self.assertIn("webmap", common.components(resolve(web_server="nginx"), "compose", None))

    def test_monitoring_explains_public_checks_with_the_selected_proxy(self):
        self.assertEqual(alerts.cause_of("probe_failing", "geoserver:public", "nginx"), ("service_down", "nginx"))
        self.assertEqual(alerts.cause_of("probe_failing", "geoserver:public"), ("service_down", "caddy"))
        self.assertTrue(monitoring)


class CliTests(Home):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(["web-server", *argv])
        return code, out.getvalue() + err.getvalue()

    def conf(self, **raw):
        path = self.td / "stack.json"
        path.write_text(json.dumps({"project": "ws_demo", **raw}))
        return path

    def test_list(self):
        code, text = self.run_cli("list")
        self.assertEqual(code, 0)
        for mode in webserver.MODES:
            self.assertIn(mode, text)

    def test_select_saves_the_choice_and_keeps_the_previous_file(self):
        path = self.conf(domain="gis.example.org", components={"caddy": True})
        code, text = self.run_cli("select", "nginx", "-c", str(path), "-y")
        self.assertEqual(code, 0, text)
        saved = json.loads(path.read_text())
        self.assertEqual((saved["web_server"], saved["components"], saved["domain"]), ("nginx", {"caddy": False, "nginx": True}, "gis.example.org"))
        self.assertNotIn("password", path.read_text())                     # generated secrets are not written into the user's file
        self.assertEqual(json.loads((self.td / "stack.json.previous").read_text())["components"], {"caddy": True})

    def test_select_without_confirmation_changes_nothing(self):
        path = self.conf()
        before = path.read_text()
        with mock.patch("builtins.input", return_value=""):
            code, _ = self.run_cli("select", "external", "-c", str(path))
        self.assertEqual((code, path.read_text()), (1, before))

    def test_a_failed_switch_leaves_the_file_alone(self):
        path = self.conf()
        before = path.read_text()
        with mock.patch.object(webproxy, "switch", side_effect=DeployError("boom")):
            code, text = self.run_cli("select", "nginx", "-c", str(path), "--apply", "-y", "--skip-preflight", "-o", str(self.td / "o"))
        self.assertEqual((code, path.read_text()), (1, before), text)

    def test_an_impossible_choice_is_explained(self):
        path = self.conf(tls="auto", domain="gis.example.org", deploy_target="compose")
        code, text = self.run_cli("select", "nginx", "-c", str(path), "-y")
        self.assertEqual(code, 2)
        self.assertIn("nginx", text)

    def test_lifecycle_in_external_mode_is_refused(self):
        code, _ = self.run_cli("restart", "-c", str(self.conf(web_server="external")))
        self.assertEqual(code, 1)

    def test_lifecycle_runs_on_the_selected_proxy(self):
        with mock.patch.object(ops, "control", return_value=iter(["ok"])) as control:
            code, _ = self.run_cli("restart", "-c", str(self.conf(web_server="nginx")))
        self.assertEqual(code, 0)
        self.assertEqual(control.call_args.args[3:5], ("restart", ["nginx"]))


try:
    import flask  # noqa: F401
    HAVE_FLASK = True
except ImportError:
    HAVE_FLASK = False


@unittest.skipUnless(HAVE_FLASK, "flask needed")
class ApiTests(Home):
    def setUp(self):
        super().setUp()
        from gisstack.webgui.app import create_app
        app = create_app(token="t" * 32)
        self.client = app.test_client()
        self.headers = {"Authorization": "Bearer " + "t" * 32, "X-GisStack": "1"}

    def post(self, path, body):
        return self.client.post("/api/v1" + path, json=body, headers=self.headers, base_url="http://127.0.0.1:8765")

    def test_plan_changes_nothing_and_explains(self):
        r = self.post("/webserver/plan", {"mode": "local", "config": {"project": "ws_demo"}, "web_server": "nginx"})
        self.assertEqual(r.status_code, 200, r.get_data(as_text=True))
        data = r.get_json()["data"]
        self.assertEqual((data["current"], data["selected"]), ("caddy", "nginx"))
        self.assertTrue(data["implications"])
        self.assertEqual(projects.list_projects(), [])

    def test_switch_needs_confirmation(self):
        r = self.post("/webserver/switch", {"mode": "local", "config": {"project": "ws_demo"}, "web_server": "nginx", "confirm": False})
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))

    def test_validate_in_external_mode_is_refused(self):
        r = self.post("/webserver/validate", {"mode": "local", "config": {"web_server": "external"}})
        self.assertEqual(r.status_code, 400, r.get_data(as_text=True))


if __name__ == "__main__":
    unittest.main()
