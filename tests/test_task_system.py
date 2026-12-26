from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest import mock

from webui.process_manager import ProcessInfo
from webui.task_scheduler import PRESALE_LEAD_MS, TaskScheduler
from webui.task_store import TaskStore


class FakeProcessManager:
    def __init__(self):
        self.processes = {}
        self._sequence = 0

    def create_process(self, name, mode, config):
        self._sequence += 1
        process_id = f"p{self._sequence:04d}"
        self.processes[process_id] = ProcessInfo(
            id=process_id,
            name=name,
            mode=mode,
            status="starting",
            start_time="2026-01-01 00:00:00",
            config=config,
        )
        return process_id

    def start_process(self, process_id):
        info = self.processes[process_id]
        info.status = "running"
        info.pid = 20000 + self._sequence
        return True

    def get_process(self, process_id):
        return self.processes.get(process_id)

    def get_all_processes(self):
        return list(self.processes.values())

    def stop_process(self, process_id):
        info = self.processes.get(process_id)
        if info is None:
            return False
        info.status = "stopped"
        info.end_time = "2026-01-01 00:00:01"
        return True


class TaskSystemTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.now = 1_800_000_000_000
        self.write_env("environment_a.json", {"token": "x", "JSESSIONID": "y"})
        self.write_env("environment_b.json", {})
        self.store = TaskStore(root=self.root, clock=lambda: self.now)
        self.pm = FakeProcessManager()
        self.scheduler = TaskScheduler(self.store, self.pm, clock=lambda: self.now)
        self.created_files = []

    def tearDown(self):
        self.tmp.cleanup()

    def write_env(self, name, cookie):
        (self.root / name).write_text(
            json.dumps({"header": {}, "cookie": cookie}, ensure_ascii=False),
            encoding="utf-8",
        )

    def payload(self, **overrides):
        data = {
            "name": "测试预售任务",
            "env_file": "environment_a.json",
            "mode": "presale",
            "event_id": "7454",
            "ticket_id": "6525",
            "ticket_name": "DAY1 普通票",
            "purchaser_ids": ["1001"],
            "count": 1,
            "start_time_ms": self.now + 60_000,
            "delay": 150,
            "burst_delay": 70,
            "aggressive_mode": False,
            "aggressive_delay": 50,
            "aggressive_count": 20,
            "debug_mode": False,
            "use_global_proxy": True,
        }
        data.update(overrides)
        return data

    def create(self, **overrides):
        task, errors, warnings = self.store.create_task(self.payload(**overrides), now_ms_value=self.now)
        self.assertFalse(errors, errors)
        self.assertIsNotNone(task)
        self.created_files.append(task["task_id"])
        return task

    def test_edit_keeps_historical_totals_and_cleanup_protects_interrupted(self):
        task = self.create(presale_mode="split", count=2, purchaser_ids=["a", "b"])
        key = task["task_id"]
        self.store.update_runtime(key, status="partial_success", completed_count=1)
        edited, errors, _ = self.store.update_task(key, self.payload())
        self.assertFalse(errors)
        self.assertEqual((edited["completed_count"], edited["target_count"]), (1, 2))
        self.store.update_runtime(key, status="interrupted", end_reason="server_restart")
        self.assertFalse(self.store.cleanup_ended())
        self.assertIsNotNone(self.store.get_task(key))

    def test_task_json_is_reusable_and_contains_no_cookie(self):
        task = self.create()
        self.assertTrue(self.store.task_file_path(task["task_id"]).exists())

        saved = json.loads(self.store.task_file_path(task["task_id"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["schema_version"], 1)
        self.assertEqual(saved["env_file"], "environment_a.json")
        self.assertNotIn("cookie", saved)
        self.assertNotIn("token", saved)
        self.assertEqual(saved["purchaser_ids"], ["1001"])

        reloaded = TaskStore(root=self.root)
        rows = reloaded.list_tasks()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["task_id"], task["task_id"])
        self.assertEqual(rows[0]["status"], "idle")

        updated, errors, _ = reloaded.update_task(
            task["task_id"], self.payload(ticket_id="6526", ticket_name="DAY2 普通票"), now_ms_value=self.now
        )
        self.assertFalse(errors, errors)
        self.assertEqual(updated["ticket_id"], "6526")
        self.assertEqual(
            json.loads(self.store.task_file_path(task["task_id"]).read_text(encoding="utf-8"))["ticket_id"],
            "6526",
        )

    def test_past_start_time_rejected_for_new_task(self):
        task, errors, _ = self.store.create_task(
            self.payload(start_time_ms=self.now - 1), now_ms_value=self.now
        )
        self.assertIsNone(task)
        self.assertTrue(any("必须晚于当前时间" in error for error in errors))

    def test_import_dedupe_and_cleanup_are_persistent(self):
        payload = self.payload(start_time_ms=self.now + 60_000)
        preview = self.store.preview_task(payload, source="export.json", now_ms_value=self.now)
        self.assertTrue(preview["valid"])
        self.assertFalse(preview["duplicate"])
        self.assertTrue(preview["can_import"])

        imported = self.store.import_task(payload, source="export.json", now_ms_value=self.now)
        self.assertTrue(imported["imported"])
        self.assertEqual(len(self.store.list_tasks()), 1)

        duplicate = self.store.preview_task(payload, source="export2.json", now_ms_value=self.now)
        self.assertTrue(duplicate["duplicate"])
        skipped = self.store.import_task(payload, source="export2.json", now_ms_value=self.now)
        self.assertFalse(skipped["imported"])
        self.assertTrue(skipped["duplicate"])

        bad = self.store.preview_task(self.payload(env_file="environment_missing.json"), now_ms_value=self.now)
        self.assertFalse(bad["valid"])
        self.assertTrue(bad["errors"])

        task_id = imported["task_id"]
        self.store.update_runtime(task_id, status="stopped", message="已手动停止")
        removed = self.store.cleanup_ended()
        self.assertEqual(removed, [task_id])
        self.assertIsNone(self.store.get_task(task_id))
        self.assertTrue(self.store.task_file_path(task_id).exists(), "cleanup must keep task JSON files")

        reimported = self.store.import_task(payload, source="export.json", now_ms_value=self.now)
        self.assertTrue(reimported["imported"])

    def test_presale_queue_launches_before_start_and_never_too_early(self):
        task = self.create(start_time_ms=self.now + 60_000)
        result = self.scheduler.start_tasks([task["task_id"]], now_ms_value=self.now)
        self.assertEqual(len(result["queued"]), 1)
        self.assertEqual(len(self.pm.processes), 0)
        row = self.store.get_task(task["task_id"])
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["scheduled_start_ms"], self.now + 60_000)

        just_early = self.now + 60_000 - PRESALE_LEAD_MS - 1
        self.scheduler.tick_once(now_ms_value=just_early)
        self.assertEqual(len(self.pm.processes), 0, "must not launch before the preheat window")

        due = self.now + 60_000 - PRESALE_LEAD_MS
        self.scheduler.tick_once(now_ms_value=due)
        self.assertEqual(len(self.pm.processes), 1)
        worker = next(iter(self.pm.processes.values()))
        self.assertEqual(worker.config["manual_start_time_ms"], self.now + 60_000)
        self.assertEqual(worker.config["count"], 1)
        self.assertTrue(worker.config["use_global_proxy"])

        worker.status = "waiting"
        worker.message = "等待开售中，还剩 10 秒"
        self.scheduler.tick_once(now_ms_value=due + 1000)
        self.assertEqual(self.store.get_task(task["task_id"])["status"], "waiting")

        worker.status = "success"
        worker.completed_count = 1
        worker.message = "抢票成功"
        self.scheduler.tick_once(now_ms_value=due + 2000)
        final = self.store.get_task(task["task_id"])
        self.assertEqual(final["status"], "success")
        self.assertIn("抢票成功", final["message"])

    def test_resale_waits_for_scheduled_time(self):
        task = self.create(
            name="测试回流任务",
            mode="resale",
            event_id="7454",
            ticket_id="6526",
            start_time_ms=self.now + 30_000,
            refresh_delay=1.0,
            order_delay=100,
            max_order_attempts=10,
            resale_mode="merge",
        )
        result = self.scheduler.start_tasks([task["task_id"]], now_ms_value=self.now)
        self.assertEqual(len(result["queued"]), 1)
        self.scheduler.tick_once(now_ms_value=self.now + 29_999)
        self.assertEqual(len(self.pm.processes), 0)

        self.scheduler.tick_once(now_ms_value=self.now + 30_000)
        self.assertEqual(len(self.pm.processes), 1)
        worker = next(iter(self.pm.processes.values()))
        self.assertEqual(worker.config["ticket_count"], 1)
        self.assertEqual(worker.config["refresh_delay"], 1.0)
        self.assertNotIn("manual_start_time_ms", worker.config)

    def test_unified_time_override_and_write_back(self):
        task = self.create(start_time_ms=None, event_id="7454")
        override = self.now + 90_000
        result = self.scheduler.start_tasks(
            [task["task_id"]], override_start_time_ms=override, write_back=True, now_ms_value=self.now
        )
        self.assertEqual(len(result["queued"]), 1)
        row = self.store.get_task(task["task_id"])
        self.assertEqual(row["start_time_ms"], override)
        saved = json.loads(self.store.task_file_path(task["task_id"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["start_time_ms"], override)

        # A second start without an override must not pull an already-queued task forward.
        again = self.scheduler.start_tasks([task["task_id"]], now_ms_value=self.now + 1000)
        self.assertEqual(len(again["skipped"]), 1)
        self.assertEqual(self.pm.processes, {})

        with self.assertRaises(ValueError):
            self.scheduler.start_tasks([task["task_id"]], override_start_time_ms=self.now - 1,
                                       now_ms_value=self.now)

    def test_start_blocks_when_env_not_logged_in(self):
        task, errors, _ = self.store.create_task(
            self.payload(env_file="environment_b.json"), now_ms_value=self.now
        )
        self.assertFalse(errors, errors)
        result = self.scheduler.start_tasks([task["task_id"]], now_ms_value=self.now)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("未登录", result["errors"][0]["error"])
        self.assertEqual(self.pm.processes, {})
        self.assertEqual(self.store.get_task(task["task_id"])["status"], "idle")

    def test_stop_queued_and_running_tasks(self):
        queued_task = self.create(start_time_ms=self.now + 600_000)
        self.scheduler.start_tasks([queued_task["task_id"]], now_ms_value=self.now)
        stopped = self.scheduler.stop_tasks([queued_task["task_id"]], now_ms_value=self.now)
        self.assertEqual(len(stopped["stopped"]), 1)
        self.assertEqual(self.store.get_task(queued_task["task_id"])["status"], "stopped")

        running_task = self.create(
            name="立即预售", start_time_ms=None, event_id="7454",
            **{"ticket_id": "6527"},
        )
        result = self.scheduler.start_tasks([running_task["task_id"]], now_ms_value=self.now + 1000)
        self.assertEqual(len(result["started"]), 1)
        pid = self.store.get_task(running_task["task_id"])["process_id"]
        self.assertIsNotNone(pid)
        stopped = self.scheduler.stop_tasks([running_task["task_id"]], now_ms_value=self.now + 2000)
        self.assertEqual(len(stopped["stopped"]), 1)
        self.assertEqual(self.pm.processes[pid].status, "stopped")
        self.assertEqual(self.store.get_task(running_task["task_id"])["status"], "stopped")

    def test_startup_recovery_marks_interrupted_and_keeps_future_queue(self):
        running = self.create(name="运行中任务", start_time_ms=self.now + 60_000, ticket_id="6601")
        queued_future = self.create(name="未来任务", start_time_ms=self.now + 600_000, ticket_id="6602")
        queued_past = self.create(name="错过任务", start_time_ms=self.now + 60_000, ticket_id="6603")
        for task in (running, queued_future, queued_past):
            self.scheduler.start_tasks([task["task_id"]], now_ms_value=self.now)
        # Simulate the last persisted state immediately before a restart.
        self.store.update_runtime(running["task_id"], status="running")
        self.store.update_runtime(
            queued_past["task_id"], status="queued", scheduled_start_ms=self.now - 1000,
        )

        restarted = TaskScheduler(self.store, FakeProcessManager(), clock=lambda: self.now)
        restarted.reconcile_startup(now_ms_value=self.now)
        self.assertEqual(self.store.get_task(running["task_id"])["status"], "interrupted")
        self.assertEqual(self.store.get_task(queued_past["task_id"])["status"], "interrupted")
        self.assertEqual(self.store.get_task(queued_future["task_id"])["status"], "queued")
        self.assertEqual(len(restarted.process_manager.processes), 0)

    def test_use_global_proxy_false_reaches_worker_config(self):
        task = self.create(use_global_proxy=False)
        config = self.scheduler.build_worker_config(task, self.now + 60_000)
        self.assertFalse(config["use_global_proxy"])

    def test_one_owner_per_directory_releases_on_shutdown(self):
        second = TaskScheduler(TaskStore(root=self.root), FakeProcessManager())
        self.scheduler.start()
        try:
            with self.assertRaises(RuntimeError):
                second.start()
        finally:
            self.scheduler.shutdown()
        second.start()
        second.shutdown()

    def test_stale_schedule_cannot_start_twice(self):
        task = self.create()
        task_id = task["task_id"]
        self.scheduler.start_tasks([task_id])
        snapshot = self.store.get_task(task_id)
        second = TaskScheduler(TaskStore(root=self.root), FakeProcessManager())
        self.scheduler.tick_once(self.now + 60_000)
        updated, error = second._launch_task(snapshot, self.now + 60_000)
        self.assertIsNone(updated)
        self.assertIn("已变化", error)
        self.assertFalse(second.process_manager.processes)
        self.assertEqual(len(self.pm.processes), 1)

    def test_claim_precedes_start_and_persist_failure_reaps_worker(self):
        task_id = self.create(start_time_ms=None)["task_id"]
        original = self.store.update_runtime
        claims = []

        def fail_pid_update(*args, **kwargs):
            if kwargs.get("pid"):
                claims.append(self.store.get_task(task_id))
                raise sqlite3.OperationalError("test failure")
            return original(*args, **kwargs)

        with mock.patch.object(self.store, "update_runtime", side_effect=fail_pid_update):
            with self.assertLogs("webui.task_scheduler", level="ERROR"):
                result = self.scheduler.start_tasks([task_id])
        self.assertTrue(result["errors"])
        self.assertEqual(claims[0]["status"], "starting")
        self.assertEqual(self.pm.processes[claims[0]["process_id"]].status, "stopped")
        self.assertEqual(self.store.get_task(task_id)["status"], "needs_review")
        self.scheduler.tick_once()
        self.assertEqual(len(self.pm.processes), 1)

    def test_no_start_when_claim_fails(self):
        task_id = self.create(start_time_ms=None)["task_id"]
        with mock.patch.object(self.store, "update_runtime", side_effect=sqlite3.OperationalError):
            with self.assertRaises(sqlite3.OperationalError):
                self.scheduler.start_tasks([task_id])
        self.assertFalse(self.pm.processes)
        self.assertEqual(self.store.get_task(task_id)["status"], "idle")

    def test_stop_failure_keeps_record_and_process_until_verified(self):
        task_id = self.create(start_time_ms=None)["task_id"]
        self.scheduler.start_tasks([task_id])
        before = self.store.get_task(task_id)
        with mock.patch.object(self.pm, "stop_process", return_value=False):
            result = self.scheduler.stop_tasks([task_id])
            self.assertFalse(result["stopped"])
            self.assertTrue(result["errors"])
            with self.assertRaises(RuntimeError):
                self.scheduler.delete_task(task_id)
            self.assertFalse(self.store.delete_task(task_id))
            self.assertEqual(self.scheduler.cleanup_ended(), [])
            after = self.store.get_task(task_id)
            self.assertEqual(after["status"], "stopping")
            self.assertEqual(after["pid"], before["pid"])
            self.assertTrue(self.store.task_file_path(task_id).exists())
        self.assertTrue(self.scheduler.stop_tasks([task_id])["stopped"])
        self.assertTrue(self.scheduler.delete_task(task_id))

    def test_transient_process_snapshot_failure_does_not_lose_worker(self):
        task_id = self.create(start_time_ms=None)["task_id"]
        self.scheduler.start_tasks([task_id])
        before = self.store.get_task(task_id)
        with mock.patch.object(self.pm, "get_all_processes", side_effect=OSError):
            with self.assertLogs("webui.task_scheduler", level="ERROR"):
                self.scheduler.tick_once()
        self.assertEqual(before, self.store.get_task(task_id))

    def test_partial_outcome_and_unknown_cannot_restart_without_review(self):
        task_id = self.create(start_time_ms=None, count=2, presale_mode="split",
                              purchaser_ids=["1001", "1002"])["task_id"]
        self.scheduler.start_tasks([task_id])
        info = next(iter(self.pm.processes.values()))
        info.status = "partial_success"
        info.completed_count, info.target_count = 1, 2
        info.end_reason = "second_failed"
        self.scheduler.tick_once()
        record = self.store.get_task(task_id)
        self.assertEqual(record["status"], "partial_success")
        self.assertEqual((record["completed_count"], record["target_count"]), (1, 2))
        self.assertEqual(record["end_reason"], "second_failed")
        self.assertFalse(self.scheduler.cleanup_ended())
        self.assertTrue(self.scheduler.start_tasks([task_id])["errors"])
        self.store.update_runtime(task_id, status="needs_review")
        self.assertTrue(self.scheduler.start_tasks([task_id])["errors"])
        self.assertTrue(self.scheduler.start_tasks([task_id], confirm_restart=True)["started"])

    def test_expired_import_requires_new_time_and_rejects_unknown_version(self):
        payload = self.payload(start_time_ms=self.now - 1)
        for unsupported in [2, "1", True]:
            invalid = self.store.import_task({**payload, "schema_version": unsupported})
            self.assertFalse(invalid["valid"])
            self.assertFalse(invalid["imported"])
        task = self.store.import_task(payload)
        self.assertTrue(task["warnings"])
        self.assertTrue(task["imported"])
        result = self.scheduler.start_tasks([task["task_id"]])
        self.assertIn("重新选择", result["errors"][0]["error"])
        self.assertFalse(self.pm.processes)
        fixed = self.scheduler.start_tasks([task["task_id"]], override_start_time_ms=self.now + 60_000)
        self.assertTrue(fixed["queued"])

    def test_legacy_task_without_event_can_be_imported_but_never_started(self):
        payload = self.payload(event_id="")
        task = self.store.import_task(payload)
        self.assertTrue(task["imported"])
        self.assertTrue(task["warnings"])
        self.assertIn("活动 ID", self.scheduler.start_tasks([task["task_id"]])["errors"][0]["error"])
        self.assertFalse(self.pm.processes)
        self.assertTrue(self.store.create_task(payload)[1])
        self.store.update_task(task["task_id"], self.payload())
        self.assertTrue(self.scheduler.start_tasks([task["task_id"]])["queued"])

    def test_sqlite_first_json_pending_regeneration_keeps_runtime_private(self):
        with mock.patch("webui.task_store._write_json_atomic", side_effect=PermissionError):
            with self.assertLogs("webui.task_store", level="WARNING"):
                task, errors, warnings = self.store.create_task(self.payload())
        self.assertFalse(errors)
        self.assertTrue(warnings)
        self.assertTrue(task["json_pending"])
        self.store.update_runtime(task["task_id"], status="stopped")
        self.assertFalse(self.store.cleanup_ended(), "未写入 JSON 的定义不得因清理丢失")
        path = self.store.task_file_path(task["task_id"])
        self.assertFalse(path.exists())
        reopened = TaskStore(root=self.root)
        self.assertTrue(reopened.regenerate(task["task_id"]))
        self.assertFalse(reopened.get_task(task["task_id"])["json_pending"])
        config = json.loads(path.read_text(encoding="utf-8"))
        self.assertNotIn("json_pending", config)
        self.assertNotIn("target_count", config)
        self.assertEqual(config["ticket_id"], task["ticket_id"])
        with mock.patch.object(self.store, "_sync_json") as export:
            with mock.patch.object(self.store, "_connect", side_effect=sqlite3.OperationalError):
                with self.assertRaises(sqlite3.OperationalError):
                    self.store.create_task(self.payload())
            export.assert_not_called()

    def test_legacy_migration_has_verified_backup(self):
        path = self.root / "legacy.sqlite3"
        with closing(sqlite3.connect(path)) as conn:
            conn.execute("""
                CREATE TABLE tasks (
                    task_id TEXT PRIMARY KEY, name TEXT, json_path TEXT, config_json TEXT,
                    status TEXT, message TEXT, process_id TEXT, pid INTEGER,
                    scheduled_start_ms INTEGER, override_start_time_ms INTEGER,
                    created_at TEXT, updated_at TEXT, started_at TEXT, ended_at TEXT
                )
            """)
            conn.execute("INSERT INTO tasks (task_id, config_json, status) VALUES (?, ?, ?)",
                         ("old_task", json.dumps(self.payload(count=2, presale_mode="split")), "success"))
            conn.commit()
        with mock.patch("scheduler.schema._backup", side_effect=RuntimeError):
            with self.assertRaises(RuntimeError):
                TaskStore(root=self.root, db_path=path)
        upgraded = TaskStore(root=self.root, db_path=path)
        with closing(sqlite3.connect(upgraded.backup_path)) as original:
            self.assertEqual(original.execute("PRAGMA integrity_check").fetchone()[0], "ok")
            self.assertEqual(original.execute("PRAGMA user_version").fetchone()[0], 0)
            self.assertEqual(original.execute("SELECT status FROM tasks").fetchone()[0], "success")
        self.assertEqual(upgraded.get_task("old_task")["status"], "needs_review")
        self.assertEqual(upgraded.get_task("old_task")["target_count"], 2)
        self.assertIsNone(TaskStore(root=self.root, db_path=path).backup_path)

    def test_expired_login_and_cached_status_refresh(self):
        task = self.create()
        name = task["env_file"]
        with mock.patch("webui.task_store.json.load", wraps=json.load) as read:
            self.assertEqual(self.store.env_info(name)["login_state"], "stored")
            self.assertEqual(self.store.env_info(name)["login_state"], "stored")
            self.assertEqual(read.call_count, 1)
        (self.root / name).write_text(json.dumps({
            "cookie": {"token": "stored-but-no-longer-valid"}, "login_state": "expired",
        }), encoding="utf-8")
        self.assertEqual(self.store.env_info(name)["login_state"], "expired")
        self.assertTrue(self.scheduler.start_tasks([task["task_id"]])["errors"])


class TaskApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "environment_a.json").write_text(
            json.dumps({"header": {}, "cookie": {"token": "x"}}), encoding="utf-8"
        )
        self.now = 1_800_000_000_000
        self.store = TaskStore(root=self.root, clock=lambda: self.now)
        self.pm = FakeProcessManager()
        self.scheduler = TaskScheduler(self.store, self.pm, clock=lambda: self.now)
        from webui.app import create_app

        app = create_app(data_root=self.root, testing=True)
        app.extensions.update(task_store=self.store, task_scheduler=self.scheduler,
                              process_manager=self.pm)
        self.client = app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def payload(self):
        return {
            "name": "API 测试任务",
            "env_file": "environment_a.json",
            "mode": "presale",
            "event_id": "7454",
            "ticket_id": "6525",
            "purchaser_ids": ["1001"],
            "count": 1,
            "start_time_ms": self.now + 60_000,
            "use_global_proxy": True,
        }

    def test_crud_import_and_start_through_flask(self):
        response = self.client.post("/api/task/create", json=self.payload())
        self.assertEqual(response.status_code, 200, response.get_json())
        task = response.get_json()["data"]
        task_id = task["task_id"]

        listed = self.client.get("/api/task/list").get_json()
        self.assertTrue(listed["success"])
        self.assertEqual(len(listed["data"]), 1)
        self.assertEqual(listed["data"][0]["status"], "idle")

        exported = self.client.get(f"/api/task/export?task_id={task_id}")
        self.assertEqual(exported.status_code, 200)
        exported_json = json.loads(exported.data.decode("utf-8"))
        self.assertEqual(exported_json["ticket_id"], "6525")
        self.assertNotIn("cookie", exported_json)

        preview = self.client.post(
            "/api/task/preview_import",
            data={"files": (io.BytesIO(json.dumps(self.payload()).encode("utf-8")), "same.json")},
            content_type="multipart/form-data",
        )
        self.assertEqual(preview.status_code, 200)
        item = preview.get_json()["data"]["items"][0]
        self.assertTrue(item["duplicate"])

        # Future task queues and uses the batch override without touching PM yet.
        override = self.now + 120_000
        started = self.client.post(
            "/api/task/start",
            json={"task_ids": [task_id], "override_start_time_ms": override, "write_back": True},
        )
        self.assertEqual(started.status_code, 200, started.get_json())
        result = started.get_json()["data"]
        self.assertEqual(len(result["queued"]), 1)
        self.assertEqual(len(self.pm.processes), 0)
        row = self.store.get_task(task_id)
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["start_time_ms"], override)

        stopped = self.client.post("/api/task/stop", json={"task_ids": [task_id]})
        self.assertEqual(stopped.status_code, 200)
        self.assertEqual(self.store.get_task(task_id)["status"], "stopped")

        cleaned = self.client.post("/api/task/cleanup", json={})
        self.assertEqual(cleaned.get_json()["data"]["count"], 1)
        self.assertTrue(self.store.task_file_path(task_id).exists())

        deleted = self.client.post("/api/task/delete", json={"task_id": "does_not_exist"})
        self.assertEqual(deleted.status_code, 404)

    def test_reads_and_sse_never_launch_tasks(self):
        task_id = self.client.post("/api/task/create", json=self.payload()).get_json()["data"]["task_id"]
        self.store.update_runtime(task_id, status="queued", scheduled_start_ms=self.now)
        with mock.patch.object(self.scheduler, "tick_once", side_effect=AssertionError):
            listed = self.client.get("/api/task/list").get_json()["data"]
            self.assertEqual(listed[0]["status"], "queued")
            self.assertEqual(listed[0]["login_state"], "stored")
            self.assertTrue(listed[0]["login_ready"])
            self.assertEqual(self.client.get("/api/task/detail?task_id=" + task_id).status_code, 200)
            with self.client.get("/api/task/events", buffered=False) as response:
                self.assertEqual(response.mimetype, "text/event-stream")
                stream = iter(response.response)
                snapshot = json.loads(next(stream).decode().removeprefix("data: "))
                self.assertEqual(snapshot, {"type": "tasks", "data": listed})
                self.store.update_runtime(task_id, status="stopped")
                change = json.loads(next(stream).decode().removeprefix("data: "))
                self.assertEqual(change["data"][0]["status"], "stopped")
        self.assertFalse(self.pm.processes)

    def test_stale_page_cannot_overwrite_or_start_an_edited_task(self):
        created = self.client.post("/api/task/create", json=self.payload()).get_json()["data"]
        task_id, revision = created["task_id"], created["revision"]
        edit = {**self.payload(), "name": "另一页修改", "task_id": task_id, "expected_revision": revision}
        saved = self.client.post("/api/task/update", json=edit).get_json()["data"]
        self.assertGreater(saved["revision"], revision)
        stale = self.client.post("/api/task/update", json={**edit, "name": "覆盖"})
        self.assertEqual(stale.status_code, 400)
        self.assertEqual(self.store.get_task(task_id)["name"], "另一页修改")
        action = self.client.post("/api/task/start", json={
            "task_ids": [task_id], "expected_revisions": {task_id: revision},
        }).get_json()["data"]
        self.assertTrue(action["errors"])
        self.assertEqual(self.store.get_task(task_id)["status"], "idle")

    def test_batch_preview_and_import_agree_and_skip_private_directories(self):
        directory = self.root / "imports"
        directory.mkdir()
        for name in ("first", "second", "environment_private"):
            payload = dict(self.payload(), task_id=name)
            (directory / f"{name}.json").write_text(json.dumps(payload), encoding="utf-8")
        (directory / "config").mkdir()
        (directory / "config" / "private.json").write_text("{}", encoding="utf-8")
        (directory / "large.json").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
        for action in ("preview_import", "import"):
            data = self.client.post(f"/api/task/{action}", json={"directory": str(directory)}).get_json()
            summary = data["data"]["summary"]
            self.assertEqual(summary["total"], 3)
            self.assertEqual(summary["duplicates"], 1)
            self.assertEqual(summary["invalid"], 1)
            self.assertEqual(summary["importable" if action == "preview_import" else "added"], 1)
        self.assertEqual(len(self.store.list_tasks()), 1)

    def test_delete_refuses_failed_stop_and_regenerate_is_available(self):
        task, _, _ = self.store.create_task({**self.payload(), "start_time_ms": None})
        task_id = task["task_id"]
        self.client.post("/api/task/start", json={"task_ids": [task_id]})
        with mock.patch.object(self.pm, "stop_process", return_value=False):
            response = self.client.post("/api/task/delete", json={"task_id": task_id})
            self.assertEqual(response.status_code, 409)
            self.assertEqual(self.store.get_task(task_id)["status"], "stopping")
        path = self.store.task_file_path(task_id)
        path.unlink()
        response = self.client.post("/api/task/regenerate", json={"task_id": task_id})
        self.assertTrue(response.get_json()["success"])
        self.assertTrue(path.is_file())


if __name__ == "__main__":
    unittest.main()
