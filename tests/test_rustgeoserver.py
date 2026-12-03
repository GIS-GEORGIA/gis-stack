"""RustGeoServer as an optional, experimental component: off by default, and when on, deployed and managed like every other program."""
import json
import os
import subprocess
import tempfile
import unittest
import unittest.mock
from pathlib import Path

import yaml

from gisstack import config, generate, ops, projects, rotation, rustgeoserver
from gisstack.core.errors import ConfigError
from gisstack.providers import common

PW = "Rgs-Test_pass1"
LAYER = {"name": "public:roads", "title": "Roads", "table": "public.roads", "geometry_column": "geom", "srid": 4326, "stroke": "#d95f02", "stroke_width": 2}
IMAGE = "registry.example.org/rustgeoserver:0.1.0"


PUBLIC = {"public": True}


def cfg(target="compose", layers=(LAYER,), enabled=True, **over):
    base = {"project": "rgs", "domain": "gis.example.ge", "email": "ops@example.ge", "tls": "internal", "targets": [target], "deploy_target": target,
            "postgres": {"password": PW}, "components": {"rustgeoserver": enabled}, "rustgeoserver": {"layers": [dict(x) for x in layers]}}
    if target == "k8s":
        base["k8s"] = {"rustgeoserver_image": IMAGE}
    return config.resolve(config.merge(base, over))


class Bundle(unittest.TestCase):
    def bundle(self, c) -> Path:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        return generate.generate_bundle(c, Path(d.name) / "b")

    def text(self, root: Path, rel: str) -> str:
        return (root / rel).read_text(encoding="utf-8")


class OptionalTests(Bundle):
    def test_off_by_default_and_nothing_of_it_in_a_default_stack(self):
        c = config.resolve({"targets": ["native", "compose"]})
        self.assertFalse(c["components"]["rustgeoserver"])
        out = self.bundle(c)
        self.assertEqual([p for p in out.rglob("*") if "rustgeoserver" in p.relative_to(out).as_posix() and p.name != "route-rustgeoserver.inc"], [])
        for rel in ("compose/docker-compose.yml", "compose/caddy/Caddyfile", "compose/nginx/site.inc", "compose/nginx/upstreams.inc", "native/install.sh"):
            self.assertNotIn("rustgeoserver", self.text(out, rel).lower(), rel)

    def test_a_configuration_written_before_the_component_existed_still_resolves(self):
        old = {"schema_version": config.SCHEMA_VERSION, "components": {"geoserver": True, "mapproxy": True}}
        self.assertFalse(config.resolve(old)["components"]["rustgeoserver"])

    def test_labelled_experimental_and_warned_about(self):
        c = cfg()
        self.assertIn("(", common.NAMES["rustgeoserver"])
        self.assertTrue(any("RustGeoServer" in w for w in c["_meta"]["warnings"]))


class ValidationTests(unittest.TestCase):
    def refused(self, layer=None, needle="rustgeoserver", **over):
        with self.assertRaises(ConfigError) as e:
            cfg(layers=[layer] if layer else [LAYER], **over)
        self.assertIn(needle, str(e.exception))
        return str(e.exception)

    def test_identifiers_and_text_cannot_smuggle_anything(self):
        for key, bad in (("table", 'roads"; DROP TABLE x; --'), ("table", "a.b.c"), ("table", "roads\n"), ("geometry_column", "geom) --"),
                         ("name", "a,b"), ("name", "a b"), ("title", "${DATABASE_URL}"), ("title", "x\ny"), ("fill", "red"), ("srid", 0), ("stroke_width", 1000)):
            with self.subTest(key=key, bad=bad):
                self.refused({**LAYER, key: bad})

    def test_unknown_and_missing_keys(self):
        self.refused({**LAYER, "sql": "select 1"})
        self.refused({"name": "x"}, needle="table")

    def test_duplicates_and_missing_postgis(self):
        with self.assertRaises(ConfigError):
            cfg(layers=[LAYER, LAYER])
        self.refused(needle="postgis", components={"postgis": False})
        cfg(layers=[], components={"postgis": False})             # the demo layer needs no database

    def test_kubernetes_needs_an_image(self):
        with self.assertRaises(ConfigError) as e:
            cfg("k8s", k8s={"rustgeoserver_image": ""})
        self.assertIn("rustgeoserver_image", str(e.exception))


class ComposeTests(Bundle):
    def doc(self, c):
        out = self.bundle(c)
        return out, yaml.safe_load(self.text(out, "compose/docker-compose.yml"))

    def test_service_is_internal_hardened_and_reuses_postgis(self):
        out, doc = self.doc(cfg(rustgeoserver=PUBLIC))
        svc = doc["services"]["rustgeoserver"]
        self.assertNotIn("ports", svc)                                                   # reachable only through the web server
        self.assertEqual(svc["depends_on"], {"postgis": {"condition": "service_healthy"}})
        self.assertIn("@postgis:5432/", svc["environment"]["DATABASE_URL"])
        self.assertNotIn(PW, self.text(out, "compose/docker-compose.yml"))
        self.assertEqual((svc["read_only"], svc["cap_drop"]), (True, ["ALL"]))
        self.assertIn("--healthcheck", svc["healthcheck"]["test"])
        self.assertEqual(sorted(s for s in doc["services"] if "postgis" in s), ["postgis"])      # no second database
        self.assertTrue(svc["image"].endswith(":" + rustgeoserver.version()))

    def test_server_configuration_holds_no_secret(self):
        out, _ = self.doc(cfg())
        text = self.text(out, "compose/rustgeoserver/config/rustgeoserver.yaml")
        self.assertNotIn(PW, text)
        conf = yaml.safe_load(text)
        self.assertEqual(conf["sources"]["postgis"]["connection_string"], "${DATABASE_URL}")
        self.assertEqual(conf["layers"][0]["table"], "public.roads")
        self.assertEqual(conf["styles"][conf["layers"][0]["style"]], {"stroke": "#d95f02", "stroke_width": 2.0})

    def test_demo_layer_without_configured_layers(self):
        out, doc = self.doc(cfg(layers=[]))
        self.assertNotIn("DATABASE_URL", doc["services"]["rustgeoserver"]["environment"])
        conf = yaml.safe_load(self.text(out, "compose/rustgeoserver/config/rustgeoserver.yaml"))
        self.assertEqual([x["source"] for x in conf["layers"]], ["demo"])
        json.loads(self.text(out, "compose/rustgeoserver/config/data/demo.geojson"))

    def test_published_port_only_without_a_web_server(self):
        _, doc = self.doc(cfg(web_server="external", rustgeoserver=PUBLIC, network={"bind": "0.0.0.0"}))
        self.assertEqual(doc["services"]["rustgeoserver"]["ports"], ["0.0.0.0:8090:8080"])

    def test_not_published_unless_asked(self):
        for web in ("caddy", "nginx", "external"):                                       # no authentication: loopback only by default
            out, doc = self.doc(cfg(web_server=web, network={"bind": "0.0.0.0"}))
            self.assertEqual(doc["services"]["rustgeoserver"]["ports"], ["127.0.0.1:8090:8080"], web)
            for rel in ("compose/caddy/Caddyfile", "compose/nginx/site.inc", "compose/nginx/upstreams.inc"):
                if (out / rel).is_file():
                    self.assertNotIn("rustgeoserver", self.text(out, rel), (web, rel))
        self.assertTrue(any("rustgeoserver.public" in w for w in cfg(rustgeoserver=PUBLIC)["_meta"]["warnings"]))
        self.assertFalse(any("rustgeoserver.public" in w for w in cfg()["_meta"]["warnings"]))

    def test_configuration_change_recreates_the_container(self):
        _, a = self.doc(cfg())
        _, b = self.doc(cfg(layers=[{**LAYER, "title": "Other"}]))
        key = "RGS_CONFIG_HASH"
        self.assertNotEqual(a["services"]["rustgeoserver"]["environment"][key], b["services"]["rustgeoserver"]["environment"][key])

    def test_sources_are_in_the_bundle_without_build_output(self):
        out, _ = self.doc(cfg())
        src = out / "compose/rustgeoserver/src"
        for rel in ("Cargo.toml", "Cargo.lock", "apps/rustgeoserver/src/main.rs", "crates/server/src/wms.rs"):
            self.assertTrue((src / rel).is_file(), rel)
        self.assertFalse((src / "target").exists())
        self.assertEqual(list(src.rglob("*.env")), [])


class ProxyTests(Bundle):
    def test_caddy_route(self):
        text = self.text(self.bundle(cfg(rustgeoserver=PUBLIC)), "compose/caddy/Caddyfile")
        self.assertIn("handle_path /rustgeoserver/*", text)
        self.assertIn("reverse_proxy rustgeoserver:8080", text)

    def test_nginx_route(self):
        out = self.bundle(cfg(web_server="nginx", rustgeoserver=PUBLIC))
        self.assertIn("include route-rustgeoserver.inc;", self.text(out, "compose/nginx/site.inc"))
        self.assertIn("server rustgeoserver:8080 resolve;", self.text(out, "compose/nginx/upstreams.inc"))
        route = self.text(out, "compose/nginx/route-rustgeoserver.inc")
        self.assertIn("include proxy.inc;", route)
        self.assertIn("proxy_pass http://gs_rustgeoserver/;", route)

    def test_existing_routes_stay(self):
        text = self.text(self.bundle(cfg(rustgeoserver=PUBLIC)), "compose/caddy/Caddyfile")
        for route in ("handle /geoserver*", "handle_path /mapproxy/*"):
            self.assertIn(route, text)


class NativeTests(Bundle):
    def test_install_unit_and_loopback(self):
        out = self.bundle(cfg("native", rustgeoserver=PUBLIC))
        script = self.text(out, "native/install.sh")
        self.assertIn(" rustgeoserver mapproxy", script.split('ALL_STEPS="')[1].split('"')[0])
        for needle in ("step_rustgeoserver()", "--locked", "--check", "rustgeoserver.previous", "config/rustgeoserver/role.sql"):
            self.assertIn(needle, script)
        self.assertNotIn(PW, script)
        conf = yaml.safe_load(self.text(out, "native/config/rustgeoserver/rustgeoserver.yaml"))
        self.assertEqual((conf["server"]["host"], conf["server"]["port"]), ("127.0.0.1", 8090))
        self.assertEqual(conf["server"]["public_url"], "https://gis.example.ge/rustgeoserver")
        self.assertEqual(conf["server"]["max_concurrent_requests"], 16)
        unit = self.text(out, "native/systemd/gisstack-rustgeoserver.service")
        for needle in ("User=rustgeoserver", "CapabilityBoundingSet=", "ProtectSystem=strict"):
            self.assertIn(needle, unit)
        self.assertIn("rm_unit gisstack-rustgeoserver", self.text(out, "native/uninstall.sh"))
        self.assertIn("handle_path /rustgeoserver/*", self.text(out, "native/config/Caddyfile"))

    def test_without_a_web_server_it_listens_on_every_interface_only_when_published(self):
        for public, host in ((False, "127.0.0.1"), (True, "0.0.0.0")):
            out = self.bundle(cfg("native", web_server="external", network={"bind": "0.0.0.0"}, rustgeoserver={"public": public}))
            self.assertEqual(yaml.safe_load(self.text(out, "native/config/rustgeoserver/rustgeoserver.yaml"))["server"]["host"], host)


class DatabaseRoleTests(Bundle):
    """RustGeoServer never connects as the stack's database user."""

    def test_its_own_password_and_role_in_every_target(self):
        c = cfg("compose", targets=["native", "compose", "k8s"], k8s={"rustgeoserver_image": IMAGE})
        pw = c["rustgeoserver"]["db_password"]
        self.assertTrue(pw)
        self.assertNotEqual(pw, c["postgres"]["password"])
        out = self.bundle(c)
        for rel in ("compose/rustgeoserver/role.sql", "native/config/rustgeoserver/role.sql", "k8s/rustgeoserver-db/role.sql"):
            sql = self.text(out, rel)
            self.assertIn('GRANT SELECT ON TABLE "public"."roads" TO "gisstack_rgs";', sql)
            self.assertIn("NOSUPERUSER NOCREATEDB NOCREATEROLE", sql)
            self.assertIn("was not created by gis-stack", sql)
            self.assertNotIn(pw, sql)
            for clause in ('ROLE "%s"', 'TO "%s"', 'FROM "%s"'):                          # the existing user's permissions are not touched
                self.assertNotIn(clause % c["postgres"]["user"], sql)
        compose = self.text(out, "compose/docker-compose.yml")
        self.assertIn("postgres://gisstack_rgs:${RGS_DB_PASSWORD}@postgis", compose)
        self.assertIn(f"RGS_DB_PASSWORD={pw}", self.text(out, "compose/.env"))
        for rel in ("compose/docker-compose.yml", "compose/up.sh", "k8s/apply.sh", "k8s/rustgeoserver.yaml", "native/install.sh"):
            self.assertNotIn(pw, self.text(out, rel), rel)
        self.assertIn("rgs_db_role", self.text(out, "compose/up.sh"))
        self.assertIn("rgs_db_role", self.text(out, "k8s/apply.sh"))

    def test_no_role_without_layers(self):
        out = self.bundle(cfg(layers=[]))
        self.assertFalse((out / "compose/rustgeoserver/role.sql").exists())
        self.assertNotIn("rgs_db_role", self.text(out, "compose/up.sh"))
        self.assertNotIn("RGS_DB_PASSWORD", self.text(out, "compose/.env"))

    def test_the_role_cannot_be_the_stack_or_admin_user(self):
        for bad in ("postgres", cfg()["postgres"]["user"], 'x"; DROP ROLE y', "Upper"):
            with self.subTest(bad=bad), self.assertRaises(ConfigError):
                cfg(rustgeoserver={"db_user": bad})

    def test_rotating_the_postgres_password_leaves_the_service_alone(self):
        self.assertNotIn("rustgeoserver", rotation.script("postgres").lower())


class MapProxyWmsVersionTests(Bundle):
    def sources(self, **layer):
        c = config.resolve({"targets": ["compose"], "components": {"mapproxy": True},
                            "mapproxy": {"layers": [{"name": "r", "title": "R", "source": "wms", "wms_layers": "public:roads",
                                                     "url": "http://rustgeoserver:8080/wms", **layer}]}})
        return yaml.safe_load(self.text(self.bundle(c), "compose/mapproxy/mapproxy.yaml"))["sources"]["r_src"]

    def test_existing_configurations_keep_mapproxy_s_default(self):
        self.assertNotIn("wms_opts", self.sources())
        self.assertNotIn("wms_opts", self.sources(wms_version=""))

    def test_a_version_is_written_for_wms_sources(self):
        for source in ("wms", "geoserver", "qgis"):
            self.assertEqual(self.sources(source=source, wms_version="1.3.0")["wms_opts"], {"version": "1.3.0"}, source)
        self.assertEqual(self.sources(wms_version="1.1.1")["wms_opts"], {"version": "1.1.1"})

    def test_other_versions_and_tile_sources_are_refused(self):
        for over in ({"wms_version": "1.4.0"}, {"wms_version": "1.3.0'\nx: y"}, {"source": "tiles", "url": "https://t/{z}/{x}/{y}.png", "wms_version": "1.3.0"}):
            with self.subTest(over=over), self.assertRaises(ConfigError):
                self.sources(**over)

    def test_the_desktop_text_form_keeps_it(self):
        from gisstack import desktop
        layers = desktop.parse_layers("r | R |  | wms | public:roads | http://x/wms | 1.3.0\nold | O |  | geoserver | a:b | ")
        self.assertEqual([x.get("wms_version") for x in layers], ["1.3.0", None])
        self.assertEqual(desktop.parse_layers(desktop.layers_to_text(layers)), layers)


class KubernetesTests(Bundle):
    def test_manifest(self):
        out = self.bundle(cfg("k8s"))
        docs = list(yaml.safe_load_all(self.text(out, "k8s/rustgeoserver.yaml")))
        dep = next(d for d in docs if d["kind"] == "Deployment")
        ctr = dep["spec"]["template"]["spec"]["containers"][0]
        self.assertEqual(ctr["image"], IMAGE)
        self.assertEqual(ctr["readinessProbe"]["httpGet"]["path"], "/ready")
        sc = ctr["securityContext"]
        self.assertEqual((sc["runAsNonRoot"], sc["readOnlyRootFilesystem"], sc["capabilities"]), (True, True, {"drop": ["ALL"]}))
        self.assertFalse(dep["spec"]["template"]["spec"]["automountServiceAccountToken"])
        self.assertNotIn(PW, self.text(out, "k8s/rustgeoserver.yaml"))
        kust = yaml.safe_load(self.text(out, "k8s/kustomization.yaml"))
        self.assertIn("rustgeoserver.yaml", kust["resources"])
        self.assertTrue((out / "k8s/rustgeoserver-image/src/Cargo.lock").is_file())


class ManagementTests(unittest.TestCase):
    def test_every_operation_knows_the_component(self):
        for target in ("native", "compose", "k8s"):
            c = cfg(target)
            self.assertIn("rustgeoserver", common.components(c, target, None))
            for action in ops.ACTIONS:
                self.assertIn("rustgeoserver", ops.control_script(c, target, action, ["rustgeoserver"]))
            self.assertIn("rustgeoserver", ops.logs_script(c, target, "rustgeoserver", 20, False))

    def test_health_checks_and_url(self):
        for public, labels in ((False, ["ready :8090"]), (True, ["public"])):             # a private service is still health-checked
            self.assertEqual([x["label"] for x in common.checks(cfg(rustgeoserver={"public": public}), "compose", ["rustgeoserver"])], labels)
        local = cfg("native")
        self.assertEqual({x["label"] for x in common.checks(local, "native", ["rustgeoserver"])}, {"ready :8090"})     # not probed through the web server
        self.assertEqual(common.urls(local, "rustgeoserver"), ["http://127.0.0.1:8090/wms?SERVICE=WMS&REQUEST=GetCapabilities"])
        c = cfg("native", rustgeoserver=PUBLIC)
        labels = {(x["comp"], x["label"]) for x in common.checks(c, "native", ["rustgeoserver"])}
        self.assertEqual(labels, {("rustgeoserver", "ready :8090"), ("rustgeoserver", "public")})
        self.assertEqual(common.urls(c, "rustgeoserver"), ["https://gis.example.ge/rustgeoserver/wms?SERVICE=WMS&REQUEST=GetCapabilities"])

    def test_saving_one_program_keeps_its_section(self):
        with tempfile.TemporaryDirectory() as td, unittest.mock.patch.dict(os.environ, {"GISSTACK_HOME": td}):
            projects.save_component({"project": "rgsproj", "components": {"rustgeoserver": True}, "rustgeoserver": {"layers": [LAYER]}}, "rustgeoserver")
            saved = projects.load("rgsproj")
            self.assertEqual(saved["rustgeoserver"]["layers"][0]["table"], "public.roads")
            self.assertTrue(saved["components"]["rustgeoserver"])


@unittest.skipUnless(os.environ.get("GISSTACK_TEST_RGS_BIN"), "set GISSTACK_TEST_RGS_BIN to a built rustgeoserver binary")
class RealBinaryTests(Bundle):
    def test_the_server_accepts_the_generated_configuration(self):
        out = self.bundle(cfg(layers=[]))
        conf = out / "compose/rustgeoserver/config/rustgeoserver.yaml"
        r = subprocess.run([os.environ["GISSTACK_TEST_RGS_BIN"], "--config", str(conf), "--check"], capture_output=True, text=True,
                           env={**os.environ, "RGS_PUBLIC_URL": "https://gis.example.ge/rustgeoserver"}, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("configuration OK: 1 layer(s)", r.stdout)


if __name__ == "__main__":
    unittest.main()
