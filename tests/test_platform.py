"""Platform foundation (Phase 1, feature flag `platform`): plugin manifest, service registry, node registry, their API routes and CLI."""
import copy
import io
import json
import os
import shutil
import stat
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import yaml

from gisstack import cli, config, projects
from gisstack.control import inventory, manifest, nodes
from gisstack.core.errors import Busy, HostKeyUnknown, Timeout, TransportError
from gisstack.servers import store as servers

HAVE_FLASK = __import__("importlib").util.find_spec("flask") is not None
ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = sorted((ROOT / "examples" / "plugins").glob("*/plugin.yaml"))
FINGERPRINT = "SHA256:" + "A" * 43


def good() -> dict:
    return yaml.safe_load((ROOT / "examples/plugins/python/plugin.yaml").read_text(encoding="utf-8"))


def changed(path: str, value) -> dict:
    m = good()
    *parents, last = path.split(".")
    node = m
    for p in parents:
        node = node.setdefault(p, {})
    node[last] = value
    return m


class Home(unittest.TestCase):
    def setUp(self):
        self.td = tempfile.mkdtemp()
        p = mock.patch.dict(os.environ, {"GISSTACK_HOME": self.td, "GISSTACK_FEATURES": "all"})
        p.start()
        self.addCleanup(p.stop)
        self.addCleanup(shutil.rmtree, self.td, True)


# --------------------------------------------------------------------------- manifest
class ManifestTests(unittest.TestCase):
    def assertRejected(self, data, needle):
        r = manifest.check(data)
        self.assertFalse(r.valid, f"accepted; expected an error about {needle}")
        self.assertIsNone(r.manifest)
        self.assertTrue(any(needle in e for e in r.errors), f"no error mentions {needle!r}: {r.errors}")

    def test_the_four_language_examples_are_valid_together(self):
        self.assertEqual([p.parent.name for p in EXAMPLES], ["go", "java", "nodejs", "python"])
        results = [manifest.check_text(p.read_text(encoding="utf-8")) for p in EXAMPLES]
        for path, r in zip(EXAMPLES, results):
            self.assertEqual(r.errors, [], path)
            self.assertEqual(r.manifest["runtime"]["language"], path.parent.name)
        self.assertEqual(manifest.check_set([r.manifest for r in results]), [])

    def test_least_privilege_defaults(self):
        data = good()
        del data["permissions"], data["resources"]
        r = manifest.check(data)
        self.assertEqual(r.errors, [])
        self.assertEqual(r.manifest["permissions"], {"network": [], "storage": [], "database": {"access": "none"}})
        self.assertEqual(r.manifest["resources"], manifest.DEFAULT_RESOURCES)
        self.assertTrue(any("resources" in w for w in r.warnings))
        r = manifest.check(changed("permissions", {"storage": [{"volume": "d", "mountPath": "/data"}]}))
        self.assertIs(r.manifest["permissions"]["storage"][0]["readOnly"], True)

    def test_validation_does_not_modify_the_input(self):
        data = good()
        before = copy.deepcopy(data)
        manifest.check(data)
        self.assertEqual(data, before)

    def test_host_access_cannot_be_expressed(self):
        for path, value in (("runtime.privileged", True), ("runtime.hostNetwork", True), ("runtime.capabilities", ["SYS_ADMIN"]), ("permissions.docker", True),
                            ("permissions.storage", [{"volume": "d", "mountPath": "/data", "hostPath": "/"}]), ("secrets", [{"name": "KEY", "value": "s3cret"}])):
            self.assertRejected(changed(path, value), "unknown field")
        self.assertRejected(changed("permissions.storage", [{"volume": "/var/run/docker.sock", "mountPath": "/data"}]), "volume")
        self.assertRejected(changed("permissions.network", ["docker"]), "permissions.network")

    def test_mount_paths(self):
        for bad in ("/etc", "/etc/gisstack", "/var/run/docker.sock", "/run/secrets", "/proc/1", "/usr/bin", "/data/../etc", "/data//x", "/"):
            self.assertRejected(changed("permissions.storage", [{"volume": "d", "mountPath": bad}]), "mountPath")
        self.assertRejected(changed("permissions.storage", [{"volume": "a", "mountPath": "/data"}, {"volume": "b", "mountPath": "/data/sub"}]), "overlaps")
        self.assertEqual(manifest.check(changed("permissions.storage", [{"volume": "a", "mountPath": "/data"}, {"volume": "b", "mountPath": "/database"}])).errors, [])

    def test_images_must_be_pinned(self):
        for bad in ("repo/app", "repo/app:latest", "registry.example:5000/app", "-rm/x:1", "repo/app:1 --privileged", "Repo/App:1"):
            self.assertRejected(changed("runtime.image", bad), "runtime.image")
        digest = "registry.example:5000/team/app@sha256:" + "a" * 64
        r = manifest.check(changed("runtime.image", digest))
        self.assertEqual((r.errors, [w for w in r.warnings if "digest" in w]), ([], []))
        self.assertTrue(any("digest" in w for w in manifest.check(good()).warnings))

    def test_reserved_runtimes_are_refused_not_ignored(self):
        for t in ("python", "executable", "wasm"):
            self.assertRejected(changed("runtime.type", t), "not supported yet")

    def test_routes(self):
        for bad in ("/api/v1/", "/api/auth/", "/geoserver/", "/", "/api/x", "/api/a/b/", "/api/../", "/API/x/"):
            self.assertRejected(changed("network.routes", [bad]), "network.routes")
        self.assertRejected(changed("network.routes", ["/api/a/", "/api/a/"]), "twice")
        data = good()
        del data["health"]
        self.assertRejected(data, "health")

    def test_database_and_dependencies(self):
        self.assertRejected(changed("permissions", {"database": {"access": "read", "schemas": ["public"]}}), "postgis")
        self.assertRejected(changed("permissions", {"network": ["postgis"], "database": {"access": "read"}}), "schemas")
        self.assertRejected(changed("permissions", {"database": {"access": "write"}}), "access")
        self.assertRejected(changed("dependencies", ["redis"]), "unknown service")
        self.assertRejected(changed("dependencies", ["plugin:raster-stats"]), "itself")

    def test_secrets_never_travel_in_configuration(self):
        for key in ("password", "apiKey", "db_token", "clientSecret"):
            self.assertRejected(changed("configuration.schema", {"type": "object", "properties": {key: {"type": "string", "default": "x"}}}), "secret")
        self.assertRejected(changed("configuration.schema", {"type": "object", "properties": {"a": {"$ref": "http://example.invalid/s"}}}), "$ref")
        self.assertRejected(changed("secrets", [{"name": "GISSTACK_HOME"}]), "reserved")
        self.assertRejected(changed("secrets", [{"name": "lower"}]), "secrets[0].name")

    def test_compatibility(self):
        self.assertRejected(changed("compatibility.gisstack", ">=99.0.0"), "excludes this version")
        self.assertRejected(changed("compatibility.gisstack", "any"), "compatibility.gisstack")
        self.assertTrue(manifest.satisfies("1.2.3", ">=1.2.0, <2.0.0"))
        self.assertFalse(manifest.satisfies("2.0.0", ">=1.2.0,<2.0.0"))

    def test_resources_have_bounds(self):
        for key, value in (("cpu", "0"), ("cpu", "65"), ("cpu", "-1"), ("memory", "8Mi"), ("memory", "999999Gi"), ("memory", "1G"), ("pids", 100000)):
            self.assertRejected(changed(f"resources.{key}", value), f"resources.{key}")

    def test_control_characters_are_refused_everywhere(self):
        for path, value in (("metadata.id", "abc\n"), ("metadata.name", "a\r\nb"), ("runtime.image", "repo/app:1\n"), ("health.path", "/health\n"),
                            ("runtime.command", ["a\x00b"])):
            self.assertRejected(changed(path, value), "control characters")
        self.assertEqual(manifest.check(changed("metadata.description", "line one\nline two")).errors, [])

    def test_hostile_text_is_an_error_not_a_crash(self):
        bomb = "a: &a [x, x]\nb: [*a, *a]\n"
        for text, needle in ((bomb, "anchors"), ("a: 1\na: 2\n", "duplicate key"), ("1: 2\n", "strings"), ("- a\n", "mapping"), ("a: [", "not valid YAML"),
                             ("---\na: 1\n---\nb: 2\n", "not valid YAML"), ("x" * (manifest.MAX_BYTES + 1), "larger"), ("a: " + "[" * 20000, ""),
                             ("a: !!python/object/apply:os.system ['true']\n", "not valid YAML"), ("", "mapping")):
            r = manifest.check_text(text)
            self.assertFalse(r.valid, text[:40])
            self.assertTrue(any(needle in e for e in r.errors), (text[:40], r.errors))

    def test_hostile_input_is_cheap(self):
        # PyYAML's scanner is quadratic in the nesting depth: 64 KiB of "[" used to keep a core busy for 45 s (any `read` token could send it)
        for text in ("a: " + "[" * 65000, "a: " + "{a: " * 16000, "- " * 30000, "a: [" + "x," * 30000 + "x]", "a: " + "x " * 30000, "a: 1\n" * 10000):
            t0 = time.monotonic()
            self.assertFalse(manifest.check_text(text).valid)
            self.assertLess(time.monotonic() - t0, 10, text[:20])

    def test_only_json_values_so_every_answer_can_be_serialised(self):
        base = (ROOT / "examples/plugins/python/plugin.yaml").read_text(encoding="utf-8")
        for default in ("!!binary aGVsbG8=", "!!set {a: null}", ".nan", ".inf", "2020-01-01", "0x" + "f" * 5000, "{1: 2}"):
            text = base.replace("      pageSize:\n        type: integer\n", f"      pageSize:\n        type: integer\n        default: {default}\n")
            self.assertNotEqual(text, base)
            r = manifest.check_text(text)
            self.assertFalse(r.valid, default[:30])
            json.dumps(r.as_dict(), allow_nan=False)

    def test_errors_are_safe_to_print(self):
        base = (ROOT / "examples/plugins/python/plugin.yaml").read_text(encoding="utf-8")
        for line in ('"\\e[2J\\e[31mFAKE": 1', '"\\uD800": 1', '"\\u202Egnp": 1'):
            r = manifest.check_text(base + line + "\n")
            self.assertFalse(r.valid, line)
            for message in r.errors:
                self.assertTrue(message.isprintable(), repr(message))
                message.encode("utf-8")
        for name in ("a\u202eb", "a\u009bb", "a\u2028b"):
            self.assertRejected(changed("metadata.name", name), "invisible")
        self.assertEqual(manifest.check(changed("metadata.name", "რასტრის სტატისტიკა")).errors, [])

    def test_configuration_schema_cannot_hide_a_secret(self):
        hidden = {"type": "object", "properties": {"password": {"type": "string", "default": "hunter2"}}}
        for schema in ({"type": "object", "additionalProperties": hidden}, {"type": "object", "allOf": [hidden]}, {"type": "object", "patternProperties": {".*": hidden}},
                       {"type": "object", "properties": {"a": {"type": "object", "default": {"password": "hunter2"}}}}):
            self.assertFalse(manifest.check(changed("configuration.schema", schema)).valid, schema)
        self.assertEqual(manifest.check(changed("configuration.schema", {"type": "object", "additionalProperties": False, "required": [], "properties": {"n": {"type": "integer", "default": 5}}})).errors, [])

    def test_a_plugin_cannot_take_the_name_or_a_path_of_the_platform(self):
        for pid in ("postgis", "geoserver", "caddy", "qgis", "gisstack"):
            self.assertRejected(changed("metadata.id", pid), "platform service")
        for route in ("/api/ops/", "/api/deploy/", "/api/session/", "/api/projects/"):
            self.assertRejected(changed("network.routes", [route]), "reserved")

    @unittest.skipUnless(HAVE_FLASK, "flask needed")
    def test_every_path_of_the_management_server_is_reserved(self):
        from gisstack.webgui.app import create_app
        with tempfile.TemporaryDirectory() as td, mock.patch.dict(os.environ, {"GISSTACK_HOME": td}):
            used = {r.rule.split("/")[2] for r in create_app("tok").url_map.iter_rules() if r.rule.startswith("/api/")}
        self.assertEqual(sorted(used - set(manifest.RESERVED_ROUTE_SEGMENTS)), [])

    def test_any_wrong_type_is_reported(self):
        for key in good():
            for value in (None, 5, "x", [1], {"zz": 1}):
                r = manifest.check(changed(key, value))                  # never raises
                self.assertFalse(r.valid, (key, value))

    def test_conflicts_between_plugins(self):
        a = manifest.check(good()).manifest
        b = copy.deepcopy(a)
        b["metadata"]["id"] = "other"
        self.assertTrue(any("already belongs" in e for e in manifest.check_set([a, b])))
        self.assertTrue(any("declared twice" in e for e in manifest.check_set([a, a])))
        b["network"]["routes"] = ["/api/other/"]
        b["dependencies"] = ["plugin:raster-stats"]
        self.assertEqual(manifest.check_set([a, b]), [])
        self.assertTrue(any("not part of the set" in e for e in manifest.check_set([b])))
        a["dependencies"] = ["plugin:other"]
        self.assertTrue(any("circular" in e for e in manifest.check_set([a, b])))


# --------------------------------------------------------------------------- service registry
class InventoryTests(Home):
    CFG = {"project": "demo", "deploy_target": "native", "targets": ["native"], "postgres": {"password": "Pg-pass-123456"},
           "components": {"postgis": True, "geoserver": True, "mapproxy": True, "caddy": True, "webmap": True, "qgis_server": False}}

    def cfg(self, **raw):
        return config.resolve({**self.CFG, **raw}, generate_secrets=True, persist_secrets=False)

    def test_every_service_of_the_providers_has_a_definition(self):
        from gisstack.providers import common
        self.assertEqual(sorted(inventory.FACTS), sorted(common.ORDER))
        for d in inventory.definitions():
            self.assertIn(d["kind"], inventory.KINDS)
            self.assertTrue(d["protocols"] and d["name"])
        self.assertEqual([d["id"] for d in inventory.definitions("engine")], ["geoserver", "qgis_server", "rustgeoserver"])
        self.assertEqual(inventory.definition("rustgeoserver")["maturity"], "experimental")
        with self.assertRaises(inventory.UnknownService):
            inventory.definition("redis")

    def test_instances_follow_the_configuration_and_claim_nothing_unmeasured(self):
        res = inventory.inventory(self.cfg())
        self.assertFalse(res["live"])
        by = {s["id"]: s for s in res["services"]}
        self.assertEqual(list(by), ["postgis", "tomcat", "geoserver", "mapproxy", "caddy", "webmap"])
        self.assertEqual(by["geoserver"]["depends_on"], ["tomcat"])
        self.assertEqual(by["webmap"]["depends_on"], ["caddy"])
        self.assertEqual(by["postgis"]["configured_version"], "PostgreSQL 17")
        self.assertIsNone(by["mapproxy"]["configured_version"])
        for s in by.values():
            self.assertEqual(s["runtime"], {"queried": False, "state": "unknown", "installed": None, "healthy": None})
            self.assertFalse(s["resources"]["available"])

    def test_secrets_are_not_part_of_the_inventory(self):
        cfg = self.cfg()
        text = json.dumps(inventory.inventory(cfg))
        for secret in (cfg["postgres"]["password"], cfg["geoserver"]["admin_password"], cfg["tomcat"]["manager_password"]):
            self.assertTrue(secret)
            self.assertNotIn(secret, text)

    def test_live_state_comes_from_ops_status(self):
        rows = [{"id": "postgis", "state": "running", "checks": [{"ok": True}], "listen": ["127.0.0.1:5432"]},
                {"id": "geoserver", "state": "failed", "checks": [{"ok": False}]}, {"id": "mapproxy", "state": "missing", "checks": []},
                {"id": "caddy", "state": "unknown"}]
        with mock.patch("gisstack.ops.status", return_value={"rows": rows}) as status:
            by = {s["id"]: s["runtime"] for s in inventory.inventory(self.cfg(), live=True)["services"]}
        status.assert_called_once()
        self.assertEqual((by["postgis"]["state"], by["postgis"]["installed"], by["postgis"]["healthy"]), ("running", True, True))
        self.assertEqual((by["geoserver"]["healthy"], by["mapproxy"]["installed"], by["mapproxy"]["healthy"]), (False, False, None))
        self.assertIsNone(by["caddy"]["installed"])
        self.assertFalse(by["tomcat"]["queried"])                         # no row: nothing is claimed


# --------------------------------------------------------------------------- node registry
class NodeTests(Home):
    def profile(self, pinned=True):
        servers.save({"id": "srv", "host": "gis.example.test", "user": "ops"})
        if pinned:
            servers.set_pin("srv", ["gis.example.test ssh-ed25519 AAAA"], [FINGERPRINT])

    def test_create_update_filter_and_delete(self):
        nodes.save({"id": "lab", "project": "demo", "groups": ["east", "east"], "roles": ["gis", "database"], "labels": {"site": "tbilisi"}})
        nodes.save({"id": "box", "roles": ["gateway"]})
        self.assertEqual([n["id"] for n in nodes.list_nodes()], ["box", "lab"])
        self.assertEqual([n["id"] for n in nodes.list_nodes(group="east")], ["lab"])
        self.assertEqual([n["id"] for n in nodes.list_nodes(role="gateway")], ["box"])
        n = nodes.get("lab")
        self.assertEqual((n["groups"], n["roles"], n["usable"]), (["east"], ["database", "gis"], True))
        self.assertNotIn("online", n)
        created = n["created"]
        self.assertEqual(nodes.save({"id": "lab", "name": "Lab 2"})["created"], created)
        nodes.delete("lab")
        with self.assertRaises(nodes.NodeNotFound):
            nodes.get("lab")
        with self.assertRaises(nodes.NodeNotFound):
            nodes.delete("lab")

    def test_the_file_is_private(self):
        nodes.save({"id": "lab"})
        self.assertEqual(stat.S_IMODE(nodes.file().stat().st_mode), 0o600)

    def test_bad_input(self):
        for bad in ({"id": "Lab"}, {"id": "lab\n"}, {"id": "../x"}, {"id": "a", "connection": "telnet"}, {"id": "a", "connection": "agent"},
                    {"id": "a", "connection": "ssh"}, {"id": "a", "server": "srv"}, {"id": "a", "roles": ["root"]}, {"id": "a", "groups": ["A B"]},
                    {"id": "a", "labels": {"password": "x"}}, {"id": "a", "labels": {"k": "v\nx"}}, {"id": "a", "project": "../etc"}, {"id": "a", "name": "x" * 100}):
            with self.assertRaises(nodes.NodeError, msg=repr(bad)):
                nodes.save(bad)
        self.assertEqual(nodes.list_nodes(), [])

    def test_ssh_nodes_use_the_server_profile_and_nothing_else(self):
        with self.assertRaises(servers.ServerNotFound):
            nodes.save({"id": "n", "connection": "ssh", "server": "srv"})
        self.profile(pinned=False)
        n = nodes.save({"id": "n", "connection": "ssh", "server": "srv"})
        self.assertFalse(n["usable"])
        with self.assertRaises(servers.ServerError):
            nodes.connection_of("n")                                     # unpinned: refused
        self.profile()
        mode, ssh, _ = nodes.connection_of("n")
        self.assertEqual((mode, ssh["host"]), ("ssh", "gis.example.test"))
        self.assertTrue(ssh["known_hosts"])
        stored = nodes.file().read_text(encoding="utf-8")
        for never in ("gis.example.test", "ssh-ed25519", "key"):
            self.assertNotIn(never, stored)
        servers.delete("srv")
        self.assertFalse(nodes.get("n")["usable"])

    def test_damaged_or_newer_files_are_refused_and_left_alone(self):
        for text in ("{", '{"nodes": []}', '{"version": 99, "nodes": []}', '{"version": 1, "nodes": [{"id": "a"}, {"bogus": 1}]}', '{"version": 1, "nodes": [5]}'):
            nodes.file().write_text(text, encoding="utf-8")
            with self.assertRaises(nodes.NodeError):
                nodes.list_nodes()
            with self.assertRaises(nodes.NodeError):
                nodes.save({"id": "lab"})
            self.assertEqual(nodes.file().read_text(encoding="utf-8"), text)

    def test_a_second_writer_is_told_busy(self):
        from gisstack import journal
        with journal.exclusive("nodes"), self.assertRaises(Busy):
            nodes.save({"id": "lab"})


# --------------------------------------------------------------------------- API
@unittest.skipUnless(HAVE_FLASK, "flask needed")
class PlatformApiTests(Home):
    def setUp(self):
        super().setUp()
        from gisstack.api.auth import TokenStore
        from gisstack.webgui.app import create_app
        store = TokenStore()
        self.tokens = {s: store.create(s, s)[0] for s in ("read", "operate", "admin")}
        self.client = create_app("tok").test_client()

    def call(self, method, path, scope="read", body=None):
        kw = {"headers": {"Authorization": f"Bearer {self.tokens[scope]}", "Host": "localhost"}}
        if body is not None:
            kw["json"] = body
        return self.client.open("/api/v1" + path, method=method, **kw)

    def data(self, resp, route=None, method="GET"):
        from gisstack.api.registry import registry
        from gisstack.api.schema import validate
        self.assertEqual(resp.status_code, 200, resp.get_json())
        data = resp.get_json()["data"]
        if route:
            self.assertEqual(validate(data, registry.find(method, route).response, registry.components), [])
        return data

    def test_services_and_inventory(self):
        self.assertEqual(len(self.data(self.call("GET", "/services"), "/services")), 9)
        self.assertEqual(self.data(self.call("GET", "/services/geoserver"), "/services/{id}")["kind"], "engine")
        self.assertEqual(self.call("GET", "/services/nope").status_code, 404)
        self.assertEqual(self.call("GET", "/services?kind=nope").status_code, 400)
        body = {"mode": "local", "config": {"project": "demo"}}
        inv = self.data(self.call("POST", "/services/inventory", body=body), "/services/inventory", "POST")
        self.assertFalse(inv["live"])
        with mock.patch("gisstack.ops.status", side_effect=TransportError("command failed")):
            r = self.call("POST", "/services/inventory", body={**body, "live": True})
        self.assertEqual(r.status_code, 502, r.get_json())

    def test_nodes_need_admin_to_change_and_are_audited(self):
        node = {"connection": "local", "roles": ["gis"], "project": "demo"}
        for scope in ("read", "operate"):
            self.assertEqual(self.call("PUT", "/nodes/lab", scope, node).status_code, 403)
        self.data(self.call("PUT", "/nodes/lab", "admin", node), "/nodes/{id}", "PUT")
        self.data(self.call("PUT", "/nodes/box", "admin", {"connection": "local"}))
        page = self.data(self.call("GET", "/nodes?limit=1&offset=1"), "/nodes")
        self.assertEqual((page["total"], [n["id"] for n in page["items"]]), (2, ["lab"]))
        self.assertEqual(self.data(self.call("GET", "/nodes?role=gis"))["total"], 1)
        self.assertEqual(self.call("PUT", "/nodes/lab", "admin", {"connection": "agent"}).status_code, 400)
        self.assertEqual(self.call("PUT", "/nodes/lab", "admin", {**node, "password": "x"}).status_code, 400)
        self.assertEqual(self.call("DELETE", "/nodes/box", "operate").status_code, 403)
        self.data(self.call("DELETE", "/nodes/box", "admin"))
        self.assertEqual(self.call("GET", "/nodes/box").status_code, 404)
        audit = (Path(self.td) / "audit.log").read_text(encoding="utf-8")
        for event in ("nodes.save", "nodes.delete"):
            self.assertIn(event, audit)
        self.assertNotIn(self.tokens["admin"], audit)

    def test_node_services(self):
        self.data(self.call("PUT", "/nodes/lab", "admin", {"connection": "local"}))
        self.assertEqual(self.call("POST", "/nodes/lab/services", body={}).status_code, 409)                  # no project
        self.data(self.call("PUT", "/nodes/lab", "admin", {"connection": "local", "project": "demo"}))
        self.assertEqual(self.call("POST", "/nodes/lab/services", body={}).status_code, 409)                  # project not saved
        projects.save({"project": "demo", "deploy_target": "compose"})
        inv = self.data(self.call("POST", "/nodes/lab/services", body={}), "/nodes/{id}/services", "POST")
        self.assertEqual(inv["project"], "demo")
        self.assertEqual(self.call("POST", "/nodes/lab/probe", body={}).status_code, 400)                     # local

    def test_ssh_nodes_respect_the_multi_server_flag_and_pinned_profiles(self):
        servers.save({"id": "srv", "host": "gis.example.test"})
        projects.save({"project": "demo"})
        self.data(self.call("PUT", "/nodes/far", "admin", {"connection": "ssh", "server": "srv", "project": "demo"}))
        with mock.patch("gisstack.ops.status") as status:
            self.assertEqual(self.call("POST", "/nodes/far/services", body={"live": True}).status_code, 400)   # unpinned
            with mock.patch.dict(os.environ, {"GISSTACK_FEATURES": "platform"}):
                for path, body in (("/nodes/far/services", {"live": True}), ("/nodes/far/probe", {})):
                    r = self.call("POST", path, body=body)
                    self.assertEqual(r.get_json()["error"]["code"], "feature_disabled", path)
        status.assert_not_called()
        servers.set_pin("srv", ["gis.example.test ssh-ed25519 AAAA"], [FINGERPRINT])
        with mock.patch("gisstack.ops.status", return_value={"rows": []}) as status:
            self.data(self.call("POST", "/nodes/far/services", body={"live": True}))
        _cfg, mode, ssh, _target = status.call_args.args
        self.assertEqual((mode, bool(ssh["known_hosts"])), ("ssh", True))

    def test_manifest_validation(self):
        text = (ROOT / "examples/plugins/go/plugin.yaml").read_text(encoding="utf-8")
        res = self.data(self.call("POST", "/plugins/manifest/validate", body={"text": text}), "/plugins/manifest/validate", "POST")
        self.assertTrue(res["valid"])
        res = self.data(self.call("POST", "/plugins/manifest/validate", body={"text": "a: &a 1\n"}))
        self.assertFalse(res["valid"])
        self.assertEqual(self.call("POST", "/plugins/manifest/validate", body={"text": "x" * (manifest.MAX_BYTES + 1)}).status_code, 400)
        self.assertEqual(self.call("GET", "/plugins/manifest/schema").get_json()["properties"]["kind"]["const"], "Plugin")

    def test_everything_is_off_without_the_feature_flag(self):
        with mock.patch.dict(os.environ, {"GISSTACK_FEATURES": ""}):
            for path in ("/services", "/nodes", "/plugins/manifest/schema"):
                self.assertEqual(self.call("GET", path).get_json()["error"]["code"], "feature_disabled", path)

    def test_every_route_answers_as_documented(self):
        from gisstack import __version__
        from gisstack.api.registry import registry
        paths = registry.openapi(__version__)["paths"]
        mine = [r for r in registry.routes if r.feature == "platform"]
        self.assertEqual(sorted(f"{r.method} {r.path} {r.scope}" for r in mine), sorted([
            "GET /services read", "GET /services/{id} read", "POST /services/inventory read", "GET /nodes read", "GET /nodes/{id} read", "PUT /nodes/{id} admin",
            "DELETE /nodes/{id} admin", "POST /nodes/{id}/services read", "POST /nodes/{id}/probe read", "GET /plugins/manifest/schema read",
            "POST /plugins/manifest/validate read"]))
        projects.save({"project": "demo"})
        nodes.save({"id": "lab", "project": "demo"})
        local = {"mode": "local", "config": {}}
        calls = [("GET", "/services", "/services", None, 200), ("GET", "/services?x=1", "/services", None, 400), ("GET", "/services/zz", "/services/{id}", None, 404),
                 ("POST", "/services/inventory", "/services/inventory", {}, 400), ("POST", "/services/inventory", "/services/inventory", {**local, "config": {"project": "X Y"}}, 400),
                 ("GET", "/nodes?limit=0", "/nodes", None, 400), ("GET", "/nodes/zz", "/nodes/{id}", None, 404),
                 ("PUT", "/nodes/BAD", "/nodes/{id}", {"connection": "local"}, 400), ("PUT", "/nodes/n", "/nodes/{id}", {"connection": "ssh", "server": "zz"}, 404),
                 ("DELETE", "/nodes/zz", "/nodes/{id}", None, 404), ("POST", "/nodes/zz/services", "/nodes/{id}/services", {}, 404),
                 ("POST", "/nodes/lab/probe", "/nodes/{id}/probe", {}, 400), ("POST", "/plugins/manifest/validate", "/plugins/manifest/validate", {}, 400)]
        for method, url, route, body, status in calls:
            r = self.call(method, url, "admin", body)
            self.assertEqual(r.status_code, status, (method, url, r.get_json()))
            self.assertIn(str(status), paths[route][method.lower()]["responses"], (method, route))
        for exc, status in ((TransportError("x"), 502), (Timeout("x"), 504), (HostKeyUnknown("x"), 409)):
            with mock.patch("gisstack.ops.status", side_effect=exc):
                r = self.call("POST", "/services/inventory", body={**local, "live": True})
            self.assertEqual(r.status_code, status)
            self.assertIn(str(status), paths["/services/inventory"]["post"]["responses"])

    def test_requests_leave_no_content_in_the_audit_log(self):
        self.call("POST", "/plugins/manifest/validate", body={"text": "x: CANARY-MANIFEST"})
        self.call("PUT", "/nodes/lab", "admin", {"connection": "local", "labels": {"site": "CANARY-LABEL"}})
        self.call("PUT", "/nodes/lab", "read", {"connection": "local"})
        audit = (Path(self.td) / "audit.log").read_text(encoding="utf-8")
        self.assertNotIn("CANARY", audit)
        self.assertIn('"why": "scope"', audit)

    def test_a_node_inventory_never_carries_the_projects_passwords(self):
        projects.save({"project": "demo", "postgres": {"password": "Canary-Pw-123456"}})
        self.call("PUT", "/nodes/lab", "admin", {"connection": "local", "project": "demo"})
        r = self.call("POST", "/nodes/lab/services", body={})
        self.assertEqual(r.status_code, 200)
        self.assertNotIn("Canary-Pw", r.get_data(as_text=True))

    def test_no_token_no_access(self):
        self.assertEqual(self.client.get("/api/v1/nodes", headers={"Host": "localhost"}).status_code, 401)


# --------------------------------------------------------------------------- CLI
class PlatformCliTests(Home):
    def run_cli(self, *argv):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_off_without_the_flag(self):
        with mock.patch.dict(os.environ, {"GISSTACK_FEATURES": ""}):
            for argv in (("node", "list"), ("service", "list"), ("service", "inventory"), ("plugin-manifest", "schema")):
                code, _out, err = self.run_cli(*argv)
                self.assertEqual(code, 2, argv)
                self.assertIn("GISSTACK_FEATURES=platform", err)

    def test_nodes(self):
        self.assertEqual(self.run_cli("node", "add", "lab", "--project", "demo", "--role", "gis", "--group", "east", "--label", "site=tbilisi")[0], 0)
        code, out, _ = self.run_cli("node", "list", "--json")
        self.assertEqual(json.loads(out)[0]["labels"], {"site": "tbilisi"})
        self.assertIn("lab", self.run_cli("node", "show", "lab")[1])
        code, _out, err = self.run_cli("node", "add", "BAD")
        self.assertEqual(code, 1)
        self.assertIn("ERROR", err)
        self.assertEqual(self.run_cli("node", "remove", "lab")[0], 0)
        self.assertEqual(self.run_cli("node", "remove", "lab")[0], 1)

    def test_services(self):
        self.assertIn("geoserver", self.run_cli("service", "list")[1])
        code, out, _ = self.run_cli("service", "inventory")
        self.assertEqual((code, json.loads(out)["live"]), (0, False))

    def test_platform_commands_never_create_secrets(self):
        for flags in ("", "platform"):
            with mock.patch.dict(os.environ, {"GISSTACK_FEATURES": flags}):
                self.run_cli("service", "inventory")
                self.run_cli("service", "list")
        self.assertFalse((Path(self.td) / "secrets").exists())
        bad = Path(self.td) / "stack.json"
        bad.write_text("{", encoding="utf-8")
        code, _out, err = self.run_cli("service", "inventory", "-c", str(bad))
        self.assertEqual(code, 2)
        self.assertIn("configuration error", err)

    def test_manifest_files(self):
        code, out, _ = self.run_cli("plugin-manifest", "validate", *map(str, EXAMPLES))
        self.assertEqual(code, 0, out)
        bad = Path(self.td) / "bad.yaml"
        bad.write_text("kind: Plugin\n", encoding="utf-8")
        code, out, _ = self.run_cli("plugin-manifest", "validate", str(bad), str(Path(self.td) / "missing.yaml"))
        self.assertEqual(code, 1)
        self.assertIn("INVALID", out)
        twin = Path(self.td) / "twin.yaml"
        shutil.copyfile(EXAMPLES[0], twin)
        code, out, _ = self.run_cli("plugin-manifest", "validate", str(EXAMPLES[0]), str(twin), "--json")
        self.assertEqual(code, 1)
        self.assertTrue(any("declared twice" in e for e in json.loads(out)["set_errors"]))


if __name__ == "__main__":
    unittest.main()
