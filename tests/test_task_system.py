from __future__ import annotations

import io
import json
import tempfile
import unittest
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
        self.store = TaskStore(root=self.root)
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

        worker.message = "等待开售中，还剩 10 秒"
        self.scheduler.tick_once(now_ms_value=due + 1000)
        self.assertEqual(self.store.get_task(task["task_id"])["status"], "waiting")

        worker.status = "success"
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
        for task, status in (
            (running, "running"),
            (queued_future, "queued"),
            (queued_past, "queued"),
        ):
            self.scheduler.start_tasks([task["task_id"]], now_ms_value=self.now)
            self.store.update_runtime(task["task_id"], status=status)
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


class TaskApiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / "environment_a.json").write_text(
            json.dumps({"header": {}, "cookie": {"token": "x"}}), encoding="utf-8"
        )
        self.now = 1_800_000_000_000
        self.store = TaskStore(root=self.root)
        self.pm = FakeProcessManager()
        self.scheduler = TaskScheduler(self.store, self.pm, clock=lambda: self.now)
        import webui.api.task_api as task_api

        self.task_api = task_api
        self.patches = [
            mock.patch.object(task_api, "store", self.store),
            mock.patch.object(task_api, "scheduler", self.scheduler),
        ]
        for p in self.patches:
            p.start()
        from webui.app import create_app

        self.client = create_app().test_client()

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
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


if __name__ == "__main__":
    unittest.main()
