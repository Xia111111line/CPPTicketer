from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from utils.proxy.generic_proxy import (
    CycleProxyManager,
    ProxyImportError,
    extract_proxy_values,
    fetch_proxy_api,
    import_proxy_input,
    is_api_url,
    mask_proxy_url,
    normalize_proxy_servers,
    parse_proxy_api_response_text,
    parse_proxy_url,
)
from utils.proxy.proxy_pool import ProxyPool, get_proxy_pool, stop_proxy_pool


class ProxyParsingTests(unittest.TestCase):
    def test_proxy_url_forms(self):
        self.assertEqual(parse_proxy_url("http://user:p%40ss@1.2.3.4:8080"),
                         "http://user:p%40ss@1.2.3.4:8080")
        self.assertEqual(parse_proxy_url("socks5://host.example:1080"), "socks5://host.example:1080")
        self.assertEqual(parse_proxy_url("1.2.3.4:8080"), "http://1.2.3.4:8080")
        self.assertEqual(parse_proxy_url("1.2.3.4:8080:user:pass"), "http://user:pass@1.2.3.4:8080")
        self.assertEqual(parse_proxy_url("user:pass@host:1080", "socks5h"), "socks5h://user:pass@host:1080")
        self.assertIsNone(parse_proxy_url("http://host"))
        self.assertIsNone(parse_proxy_url("http://host:8080/path"))
        self.assertIsNone(parse_proxy_url("ftp://host:21"))

    def test_mask_hides_credentials(self):
        masked = mask_proxy_url("http://user:secret@1.2.3.4:8080")
        self.assertNotIn("secret", masked)
        self.assertIn("1.2.3.4:8080", masked)
        self.assertIn("***", masked)

    def test_normalize_and_api_detection(self):
        valid, invalid = normalize_proxy_servers(
            "http://a.example:8080\nsocks5://b.example:1080\nbad-entry\n"
        )
        self.assertEqual(valid, ["http://a.example:8080", "socks5://b.example:1080"])
        self.assertEqual(invalid, ["bad-entry"])
        self.assertFalse(is_api_url("http://user:pass@1.2.3.4:8080"))
        self.assertFalse(is_api_url("http://1.2.3.4:8080"))
        self.assertTrue(is_api_url("https://api.example.com/get?count=2"))
        self.assertTrue(is_api_url("http://api.example.com/v1/proxies"))

    def test_json_response_shapes(self):
        self.assertEqual(
            parse_proxy_api_response_text('["1.2.3.4:8080", "socks5://u:p@5.6.7.8:1080"]'),
            ["http://1.2.3.4:8080", "socks5://u:p@5.6.7.8:1080"],
        )
        jl = {
            "code": 200,
            "data": {"proxy_list": [
                {"ip": "1.2.3.4", "port": "8080", "http_user": "u", "http_pass": "p"}
            ]},
        }
        self.assertEqual(extract_proxy_values(jl), ["http://u:p@1.2.3.4:8080"])
        sc = {"status": "0", "list": [{"sever": "5.6.7.8", "port": "1080"}]}
        self.assertEqual(extract_proxy_values(sc, "socks5h"), ["socks5h://5.6.7.8:1080"])
        self.assertEqual(
            parse_proxy_api_response_text("1.2.3.4:8080\n5.6.7.8:1080"),
            ["http://1.2.3.4:8080", "http://5.6.7.8:1080"],
        )

    def test_api_error_message_is_surfaced(self):
        with self.assertRaises(ProxyImportError) as ctx:
            parse_proxy_api_response_text('{"code": 500, "msg": "余额不足"}')
        self.assertIn("余额不足", str(ctx.exception))
        with self.assertRaises(ProxyImportError):
            parse_proxy_api_response_text("")

    def test_fetch_api_with_session_mock(self):
        class FakeResponse:
            text = '{"data":[{"ip":"1.2.3.4","port":8080,"protocol":"socks5"}]}'
            status_code = 200

            def raise_for_status(self):
                return None

        class FakeSession:
            def __init__(self):
                self.trust_env = True
                self.calls = []

            def get(self, url, **kwargs):
                self.calls.append((url, kwargs))
                return FakeResponse()

            def close(self):
                return None

        fake = FakeSession()
        with mock.patch("utils.proxy.generic_proxy.requests.Session", return_value=fake):
            result = fetch_proxy_api("https://api.example.com/get?num=2", "auto")
        self.assertEqual(result, ["socks5://1.2.3.4:8080"])
        self.assertEqual(fake.calls[0][0], "https://api.example.com/get?num=2")
        self.assertFalse(fake.trust_env)

    def test_import_auto_detects_proxy_and_api(self):
        with mock.patch("utils.proxy.generic_proxy.fetch_proxy_api",
                        return_value=["socks5://9.9.9.9:1080"]):
            result = import_proxy_input(
                "http://user:pass@1.2.3.4:8080\nhttps://api.example.com/get?token=x\ninvalid\n",
                api_protocol="auto",
            )
        self.assertEqual(result["direct_count"], 1)
        self.assertEqual(result["api_count"], 1)
        self.assertEqual(result["servers"], ["http://user:pass@1.2.3.4:8080", "socks5://9.9.9.9:1080"])
        self.assertEqual(result["api_url"], "https://api.example.com/get?token=x")
        self.assertEqual(len(result["errors"]), 1)


class ConfigAndRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.patches = []
        from utils.config import global_config

        self.gc = global_config
        self.patches.append(mock.patch.object(
            global_config, "GLOBAL_CONFIG_FILE", str(self.root / "global_config.json")
        ))
        self.patches[0].start()

    def tearDown(self):
        for patch in reversed(self.patches):
            patch.stop()
        self.tmp.cleanup()

    def test_legacy_provider_config_is_migrated_to_generic_shape(self):
        (self.root / "global_config.json").write_text(json.dumps({
            "proxy": {
                "type": "juliang",
                "juliang": {"api_url": "https://old.example.com/get?count=5"},
                "shanchen": {"api_key": "legacy-secret", "count": 3},
            },
            "yhchat": {"token": "", "user_id": "", "enabled": False},
        }), encoding="utf-8")
        config = self.gc.get_proxy_config()
        self.assertEqual(config["servers"], [])
        self.assertEqual(config["api_url"], "https://old.example.com/get?count=5")
        self.assertEqual(config["api_protocol"], "auto")
        self.assertNotIn("shanchen", config)
        self.assertEqual(self.gc.get_current_proxy_config()["type"], "none")

        self.assertTrue(self.gc.set_proxy_config(
            ["http://user:pass@1.2.3.4:8080"], "https://api.example.com/get", "socks5"
        ))
        saved = json.loads((self.root / "global_config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["proxy"]["servers"], ["http://user:pass@1.2.3.4:8080"])
        self.assertNotIn("type", saved["proxy"])
        current = self.gc.get_current_proxy_config()
        self.assertEqual(current["type"], "generic")
        self.assertEqual(current["config"]["servers"], ["http://user:pass@1.2.3.4:8080"])

    def test_cycle_manager_and_proxy_pool_round_robin(self):
        manager = CycleProxyManager(["http://a.example:1", "socks5://b.example:2"])
        self.assertEqual(manager.get_current_proxy()["http"], "http://a.example:1")
        self.assertEqual(manager.rotate_proxy()["http"], "socks5://b.example:2")
        self.assertEqual(manager.fetch_proxy()["http"], "http://a.example:1")

        pool = ProxyPool("generic", {"servers": ["http://a.example:1", "socks5://b.example:2"]})
        self.assertTrue(pool.is_configured())
        self.assertEqual(pool.get_status()["valid_count"], 2)
        first = pool.get_proxy()["http"]
        second = pool.get_proxy()["http"]
        self.assertNotEqual(first, second)
        self.assertEqual(pool.get_proxy()["http"], first)

        shared = get_proxy_pool("unit-test-pool", "generic", {"servers": ["http://a.example:1"]})
        self.assertIs(shared, get_proxy_pool("unit-test-pool", "generic", {"servers": ["http://a.example:1"]}))
        stop_proxy_pool("unit-test-pool")

    def test_app_proxy_rotates_and_can_rotate_session(self):
        import utils.app_proxy as app_proxy
        current = {"type": "generic", "config": {"servers": ["http://a.example:1", "socks5://b.example:2"]}}
        with mock.patch.object(app_proxy, "get_current_proxy_config", return_value=current):
            app_proxy._manager = None
            app_proxy._manager_signature = None
            got = [app_proxy.fetch_program_proxy()["http"] for _ in range(3)]
            self.assertEqual(got, ["http://a.example:1", "socks5://b.example:2", "http://a.example:1"])
            session = type("S", (), {"proxies": {}})()
            self.assertTrue(app_proxy.rotate_session_proxy(session))
            self.assertIn("http", session.proxies)
            app_proxy._manager = None
            app_proxy._manager_signature = None


class ProxyApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        from utils.config import global_config

        self.gc = global_config
        self.patch = mock.patch.object(global_config, "GLOBAL_CONFIG_FILE", str(self.root / "global_config.json"))
        self.patch.start()
        from webui.app import create_app

        self.client = create_app(data_root=self.root, testing=True).test_client()

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_proxy_config_save_get_and_clear(self):
        got = self.client.get("/api/process/proxy_config").get_json()
        self.assertTrue(got["success"])
        self.assertEqual(got["data"]["servers"], [])

        bad = self.client.post("/api/process/proxy_config", json={"servers_text": "not-a-proxy"})
        self.assertEqual(bad.status_code, 400)

        saved = self.client.post("/api/process/proxy_config", json={
            "servers_text": "http://user:pass@1.2.3.4:8080\nsocks5://5.6.7.8:1080\n",
            "api_url": "https://api.example.com/get?count=2",
            "api_protocol": "socks5",
        })
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertEqual(len(saved.get_json()["data"]["servers"]), 2)
        got = self.client.get("/api/process/proxy_config").get_json()["data"]
        self.assertNotIn("user:pass", str(got))
        self.assertNotIn("count=2", str(saved.get_json()))
        self.assertNotIn("user:pass", str(self.client.get("/api/process/global_config").get_json()))
        self.assertTrue(got["servers"][0].startswith("[已保存-"))
        self.assertEqual(got["servers"][1], "socks5://5.6.7.8:1080")
        again = self.client.post("/api/process/proxy_config", json={"servers_text": "\n".join(got["servers"])})
        self.assertEqual(again.status_code, 200)
        saved_config = json.loads((self.root / "config/global_config.json").read_text(encoding="utf-8"))
        self.assertEqual(saved_config["proxy"]["servers"][0], "http://user:pass@1.2.3.4:8080")
        self.assertIn("count=2", saved_config["proxy"]["api_url"])
        self.assertEqual(got["api_protocol"], "socks5")
        self.assertTrue(got["enabled"])

        cleared = self.client.post("/api/process/proxy_config", json={"servers_text": ""}).get_json()
        self.assertTrue(cleared["success"])
        self.assertEqual(cleared["data"]["servers"], [])
        self.assertFalse(cleared["data"]["enabled"])

    def test_proxy_import_direct_and_test_endpoint(self):
        response = self.client.post("/api/process/proxy_import", json={
            "input": "http://user:pass@1.2.3.4:8080\n1.2.3.4:8080:u2:p2",
            "api_protocol": "auto",
        })
        self.assertEqual(response.status_code, 200, response.get_json())
        data = response.get_json()["data"]
        self.assertEqual(data["direct_count"], 2)
        self.assertEqual(len(set(data["servers"])), 2)
        self.assertNotIn("user:pass", str(data))
        self.assertNotIn("u2:p2", str(data))

        fake_results = [
            {"proxy": "http://us***@1.2.3.4:8080", "success": True, "latency_ms": 123,
             "status_code": 200, "error": ""},
            {"proxy": "http://u2:***@1.2.3.4:8080", "success": False, "latency_ms": 0,
             "status_code": None, "error": "timeout"},
        ]
        with mock.patch("utils.proxy.generic_proxy.test_proxy_servers", return_value=fake_results):
            tested = self.client.post("/api/process/test_proxy", json={"servers": data["servers"]})
        self.assertEqual(tested.status_code, 200, tested.get_json())
        summary = tested.get_json()["data"]
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["reachable"], 1)
        self.assertNotIn("pass", json.dumps(summary))

    def test_proxy_import_invalid_input_rejected(self):
        response = self.client.post("/api/process/proxy_import", json={"input": "invalid line"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.get_json()["success"])


if __name__ == "__main__":
    unittest.main()
