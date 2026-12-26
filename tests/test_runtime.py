"""Offline regressions for local access, private data, and recovery."""
import json
import os
import sqlite3
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch
from zipfile import ZipFile

from core.orders import OrderResult
from infrastructure import logs, preflight
from infrastructure.storage import atomic_json
from scripts import backup
from utils.notification.yhchat import create_notifier_from_config
from webui.app import create_app
from webui.task_store import TaskStore
from webui.workers.orders import _notify


class IsolatedRuntime(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = self.root / "config" / "global_config.json"
        self.enterContext(patch("utils.config.global_config.GLOBAL_CONFIG_FILE", str(self.config)))
        self.account = self.root / "environment_mock.json"
        atomic_json(self.account, {
            "cookie": {"token": "private-cookie"},
            "proxy": "http://user:hidden-proxy@proxy.invalid:8888",
            "header": {"Authorization": "hidden-header", "equipmentType": "phone"},
        })


class WebRuntimeTests(IsolatedRuntime):
    def setUp(self):
        super().setUp()
        self.app = create_app(data_root=self.root, testing=True)
        self.app.config["SESSION_GUARD"] = True
        self.client = self.app.test_client()
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        with self.client.session_transaction() as session:
            self.headers = {"X-CSRF-Token": session["csrf"], "Origin": "http://localhost"}
        self.assertIn(self.headers["X-CSRF-Token"], page.text)

    def test_session_origin_host_and_csrf_checks_precede_mutation(self):
        path = "/api/process/yhchat_config"
        self.assertEqual(self.app.test_client().get(path).status_code, 401)
        for overrides in (
            {"headers": {}},
            {"headers": {"X-CSRF-Token": "unrelated"}},
            {"headers": {**self.headers, "Origin": "http://localhost:9876"}},
            {"headers": {**self.headers, "Sec-Fetch-Site": "cross-site"}},
            {"headers": {"Host": "example.invalid"}},
            {"headers": self.headers, "environ_overrides": {"REMOTE_ADDR": "192.0.2.1"}},
        ):
            with self.subTest(overrides=overrides):
                response = self.client.post(path, json={"token": "unexpected"}, **overrides)
                self.assertEqual(response.status_code, 403)
                self.assertFalse(response.json["success"])
        self.assertFalse(self.config.exists())
        self.assertEqual(self.client.post(path, json={}, headers=self.headers).status_code, 200)

    def test_account_and_purchasers_omit_credentials(self):
        for path in ("/api/env/list", "/api/env/detail?file=" + self.account.name):
            response = self.client.get(path)
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.headers["Cache-Control"], "no-store")
            self.assertIn("cookie_count", response.text)
            for secret in ("private-cookie", "hidden-proxy", "hidden-header"):
                self.assertNotIn(secret, response.text)
        buyer = {"id": "p1", "realname": "测试", "mobile": "10000000000", "idcard": "123456789012"}
        with patch("services.queries.env2sess.env_to_request_session") as connect:
            client = connect.return_value
            client.get.return_value.status_code = 200
            client.get.return_value.json.return_value = {"result": [buyer]}
            for endpoint in ("process", "ticket"):
                reply = self.client.get(f"/api/{endpoint}/purchasers",
                                        query_string={"env_file": self.account.name})
                data = reply.json["data"]
                rows = data["purchasers"] if endpoint == "process" else data
                self.assertEqual(rows[0]["idcard"], "****9012")
                self.assertNotIn(buyer["idcard"], reply.text)
                self.assertNotIn(buyer["mobile"], reply.text)
            self.assertEqual(client.close.call_count, 2)

    def test_worker_only_uses_saved_notification_credentials(self):
        path = "/api/process/yhchat_config"
        secret = "server-only-token"
        for token in (secret, ""):
            response = self.client.post(path, headers=self.headers, json={
                "enabled": True, "token": token, "user_id": "receiver",
            })
            self.assertTrue(response.json["data"]["has_token"])
            self.assertNotIn(secret, response.text)
        for url in (path, "/api/process/global_config"):
            self.assertNotIn(secret, self.client.get(url).text)
        # The actual child runs without a Flask context and reads the local configuration.
        untrusted = {"yhchat_token": "task-token", "yhchat_user_id": "wrong", "yhchat_enabled": True}
        notifier = create_notifier_from_config(untrusted)
        with patch("utils.notification.yhchat.requests.post") as post, \
                self.assertLogs("utils.notification.yhchat", level="INFO") as captured:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"code": 1}
            self.assertTrue(notifier.notify_purchase_success("任务", "票种", "private-url", "private-order"))
            self.assertIn(secret, post.call_args.args[0])
            self.assertEqual(post.call_args.kwargs["json"]["recvId"], "receiver")
            self.assertFalse(post.call_args.kwargs["allow_redirects"])
            post.side_effect = TimeoutError(secret)
            self.assertFalse(notifier.notify_error("token=secret-in-error"))
        public = str(captured.output) + str([call.kwargs["json"] for call in post.call_args_list])
        for hidden in (secret, "task-token", "private-url", "private-order", "secret-in-error"):
            self.assertNotIn(hidden, public)
        self.assertIn("已发送", str(captured.output))
        self.assertIn("未送达", str(captured.output))
        self.client.post(path, json={"enabled": False}, headers=self.headers)
        self.assertFalse(create_notifier_from_config(untrusted).enabled)
        deleted = self.client.post(path, json={"clear_token": True}, headers=self.headers)
        self.assertFalse(deleted.json["data"]["has_token"])

    def test_runtime_notifications_follow_settings_changed_after_task_creation(self):
        store = self.app.extensions["task_store"]
        task, errors, _ = store.create_task({
            "mode": "resale", "env_file": self.account.name, "event_id": "activity",
            "ticket_id": "ticket", "purchaser_ids": ["buyer"], "count": 1,
            "yhchat_token": "unsafe-task-value",
        })
        self.assertFalse(errors)
        config = self.app.extensions["task_scheduler"].build_worker_config(task)
        serialized = store.task_file_path(task["task_id"]).read_text(encoding="utf-8")
        self.assertNotIn("unsafe-task-value", serialized + repr(config))
        result = OrderResult("success", "已提交", 1, 1)
        messages = []
        with patch("utils.notification.yhchat.requests.post") as post:
            post.return_value.status_code = 200
            post.return_value.json.return_value = {"code": 1}
            _notify("resale", config, result, messages.append)
            post.assert_not_called()
            saved = self.client.post("/api/process/yhchat_config", headers=self.headers, json={
                "enabled": True, "user_id": "test", "token": "server-runtime-token",
            })
            self.assertEqual(saved.status_code, 200)
            _notify("resale", config, result, messages.append)
            post.assert_called_once()
            self.assertIn("server-runtime-token", post.call_args.args[0])
        self.assertEqual(messages, ["通知已发送"])

    def test_query_access_and_bad_json_in_http_200(self):
        params = {"keyword": "测试", "env_file": self.account.name}
        with patch("services.queries.env2sess.env_to_request_session") as connect:
            reply = connect.return_value.get.return_value
            reply.status_code = 200
            reply.json.side_effect = [{"isSuccess": False, "message": "访问受限"}, ValueError(),
                                      {"isSuccess": False, "message": "请重新登录"}]
            denied = self.client.get("/api/ticket/search", query_string=params)
            self.assertEqual((denied.status_code, denied.json["code"]), (403, "restricted"))
            invalid = self.client.get("/api/ticket/purchasers", query_string=params)
            self.assertEqual(invalid.json["code"], "invalid_response")
            expired = self.client.get("/api/ticket/search", query_string=params)
            self.assertEqual((expired.status_code, expired.json["code"]), (401, "login_expired"))

    def test_bad_pagination_and_shared_query_contract(self):
        from services.queries import QueryError
        from tui_utils.ticket_query import fetch_events_page
        from utils.event.search import search_event_allcpp

        with patch("services.queries.app_proxy.new_program_session") as connect:
            result = self.client.get("/api/ticket/search?keyword=demo&page=none")
            self.assertEqual((result.status_code, result.json["code"]), (400, "invalid_input"))
            connect.assert_not_called()
            client = connect.return_value
            client.get.side_effect = TimeoutError()
            with self.assertRaises(QueryError) as error:
                search_event_allcpp("demo")
            self.assertEqual(error.exception.status, 504)
            client.close.assert_called_once()
            client.get.side_effect = None
            reply = client.get.return_value
            reply.status_code = 200
            reply.json.return_value = {"isSuccess": True, "result": {"list": [{"id": 5}], "total": 8}}
            self.assertEqual(fetch_events_page(client, "", "demo", 1), ([{"id": 5}], 8))

    def test_search_distinguishes_empty_timeout_expired_and_bad_data(self):
        params = {"keyword": "虚构活动", "env_file": self.account.name}
        with patch("services.queries.env2sess.env_to_request_session") as connect:
            client = connect.return_value
            empty = Mock(status_code=200)
            empty.json.return_value = {"isSuccess": True, "result": {"list": []}}
            invalid = Mock(status_code=200)
            invalid.json.return_value = {"isSuccess": True, "result": {}}
            client.get.side_effect = [
                empty, TimeoutError(), invalid, Mock(status_code=503), Mock(status_code=401),
            ]
            result = self.client.get("/api/ticket/search", query_string=params)
            self.assertEqual(result.json, {"success": True, "data": []})
            for status, code in [
                (504, "timeout"), (502, "invalid_response"), (502, "upstream"), (401, "login_expired"),
            ]:
                response = self.client.get("/api/ticket/search", query_string=params)
                self.assertEqual((response.status_code, response.json["code"]), (status, code))
                self.assertFalse(response.json["success"])
            self.assertEqual(client.close.call_count, 5)
        self.assertEqual(json.loads(self.account.read_text(encoding="utf-8"))["login_state"], "expired")


class StorageTests(IsolatedRuntime):
    def test_atomic_write_failure_and_exclusive_creation_keep_original(self):
        original = self.account.read_bytes()
        with patch("infrastructure.storage.os.replace", side_effect=PermissionError), \
                self.assertRaises(PermissionError):
            atomic_json(self.account, {"test": 1})
        with self.assertRaises(ValueError):
            atomic_json(self.account, {"value": float("nan")})
        with self.assertRaises(FileExistsError):
            atomic_json(self.account, {}, exclusive=True)
        self.assertEqual(original, self.account.read_bytes())
        created = self.root / "new.json"
        atomic_json(created, {"ok": True}, exclusive=True)
        self.assertEqual(json.loads(created.read_text(encoding="utf-8")), {"ok": True})
        self.assertFalse(list(self.root.glob("*.tmp")))

    def test_worker_log_rotation_redaction_and_age_limit(self):
        with patch.object(logs, "_MAX_BYTES", 180):
            log = logs.worker_logger("presale", "mock", self.root)
            try:
                for i in range(10):
                    log(f"第 {i} 条记录 token=private-cookie")
            finally:
                log.close()
        directory = self.root / "webui" / "logs"
        files = sorted(directory.glob("presale_mock.log*"))
        self.assertEqual(len(files), 3)
        for file in files:
            self.assertNotIn("private-cookie", file.read_text(encoding="utf-8"))
        self.assertIn("第 9 条", logs.read_tail(files[0], 1))
        unrelated = directory / "keep.log"
        unrelated.touch()
        old = time.time() - 10 * 86400
        for file in (files[2], unrelated):
            os.utime(file, (old, old))
        logs.prune_logs(self.root)
        self.assertFalse(files[2].exists())
        self.assertTrue(files[0].exists())
        self.assertTrue(unrelated.exists())

    def test_tail_filters_old_logs_and_discards_cut_off_lines(self):
        path = self.root / "legacy.log"
        path.write_text("token=" + "private" * 2000 + "\n末行 10000000000 https://test.invalid/hidden\n"
                        "最后一行 订单信息:secret-value", encoding="utf-8")
        with patch.object(logs, "_MAX_BYTES", 160):
            lines = logs.read_tail(path, 5).splitlines()
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("末行"))
        self.assertEqual(logs.read_tail(path, 1), lines[1])
        for private in ("private", "10000000000", "hidden", "secret-value"):
            self.assertNotIn(private, str(lines))

    def test_preflight_port_and_database_failures_do_not_start_a_service(self):
        with patch("infrastructure.preflight.socket.socket") as socket:
            for host, port in [("0.0.0.0", 5000), ("127.0.0.1", 0), ("localhost", 65536)]:
                with self.assertRaises(ValueError):
                    preflight.check(self.root, host, port)
            socket.assert_not_called()
            bind = socket.return_value.__enter__.return_value.bind
            bind.side_effect = OSError("in use")
            with self.assertRaisesRegex(RuntimeError, "5079"):
                preflight.check(self.root, "127.0.0.1", 5079)
            bind.assert_called_once_with(("127.0.0.1", 5079))
            bind.side_effect = None
            preflight.check(self.root, "127.0.0.1", 5079)
            self.assertTrue((self.root / "webui/logs").is_dir())
            (self.root / backup.DB).write_bytes(b"invalid sqlite file")
            with self.assertRaisesRegex(RuntimeError, "task_board"):
                preflight.check(self.root, "127.0.0.1", 5079)

    def test_backup_preview_restore_and_recovery_never_resume_workers(self):
        store = TaskStore(root=self.root)
        states = ("queued", "starting", "waiting", "running", "stopping", "success")
        ids = {}
        for index, status in enumerate(states):
            task, errors, _ = store.create_task({
                "mode": "resale", "env_file": self.account.name, "event_id": "activity",
                "ticket_id": str(index), "purchaser_ids": ["buyer"], "count": 1,
            })
            self.assertFalse(errors)
            ids[status] = task["task_id"]
            store.update_runtime(task["task_id"], status=status, process_id="obsolete", pid=1234)
        atomic_json(self.config, {"yhchat": {"enabled": False}})
        (self.root / "config/order_guard.sqlite3").write_bytes(b"out-of-scope")
        with backup.offline(self.root):
            archive = backup.snapshot(self.root)
            with ZipFile(archive) as z:
                self.assertNotIn("config/order_guard.sqlite3", z.namelist())
                self.assertIn(backup.DB, z.namelist())
            atomic_json(self.account, {"test": "before-restore"})
            count, rollback = backup.restore(self.root, archive)
            self.assertIsNone(rollback)
            self.assertEqual(count, len(states) + 3)
            self.assertEqual(store.get_task(ids["running"])["status"], "running")
            self.assertIn("before-restore", self.account.read_text(encoding="utf-8"))
            restored, rollback = backup.restore(self.root, archive, apply=True)
            self.assertEqual(restored, count)
            with ZipFile(rollback) as z:
                self.assertEqual(json.loads(z.read(self.account.name)), {"test": "before-restore"})
            self.assertIn("private-cookie", self.account.read_text(encoding="utf-8"))
        for status in states[:-1]:
            row = store.get_task(ids[status])
            self.assertEqual((row["status"], row["pid"], row["process_id"]), ("interrupted", None, None))
        self.assertEqual(store.get_task(ids["success"])["status"], "success")

    def test_restore_rejects_unsafe_or_corrupt_archives_before_replacing_anything(self):
        original = self.account.read_bytes()
        archive = self.root / "invalid.zip"
        with backup.offline(self.root):
            for name, content in [
                ("tasks/../environment_bad.json", "{}"), ("unknown.py", "x"), ("tasks/test.json", "[]"),
                ("environment_MOCK.json", "{}"), (backup.DB, "not a database"),
            ]:
                with self.subTest(name=name):
                    with ZipFile(archive, "w") as z:
                        z.writestr(self.account.name, '{"modified": true}')
                        z.writestr(name, content)
                    with self.assertRaises((ValueError, sqlite3.DatabaseError)):
                        backup.restore(self.root, archive, apply=True)
                    self.assertEqual(self.account.read_bytes(), original)
            self.assertFalse((self.root / "environment_bad.json").exists())
