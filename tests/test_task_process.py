"""IPC tests use local synthetic workers only."""
from __future__ import annotations

import time
import unittest
from unittest.mock import Mock, patch

from webui.process_manager import ProcessInfo, SnipeProcessManager, _Handle


def _synthetic(config, process_id, emit, stop_event):
    case = config["case"]
    emit({"status": "waiting", "message": "等待中", "completed_count": 0, "target_count": 2})
    if case == "stop":
        stop_event.wait(15)
        emit({"status": "stopped", "message": "已停止", "target_count": 2})
        return
    emit({"status": "running", "message": "第一单抢票成功", "completed_count": 1, "target_count": 2})
    if case == "unknown":
        return
    emit({
        "status": "partial_success" if case == "partial" else "success",
        "message": "结果 token=do_not_expose", "completed_count": 2 if case == "complete" else 1,
        "target_count": 2,
    })


class TaskProcessTests(unittest.TestCase):
    def setUp(self):
        self.manager = SnipeProcessManager(worker_factory=lambda _: _synthetic)

    def tearDown(self):
        for pid in list(self.manager._handles):
            self.manager.stop_process(pid)

    def _start(self, case):
        pid = self.manager.create_process("测试", "presale", {
            "env_file": "environment_example.json",
            "presale_mode": "split", "count": 2, "case": case,
            "yhchat_token": "do_not_expose", "_data_root": "private",
        })
        self.assertTrue(self.manager.start_process(pid))
        self.assertFalse(self.manager.start_process(pid))
        return pid

    def _finish(self, pid):
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            info = self.manager.get_process(pid)
            if info.end_time:
                return info
            time.sleep(0.02)
        self.fail("合成 worker 未按时退出")

    def test_structured_result_overrides_earlier_per_order_success(self):
        for case, expected, completed in (
            ("unknown", "needs_review", 1),
            ("invalid_success", "needs_review", 1),
            ("partial", "partial_success", 1),
            ("complete", "success", 2),
        ):
            with self.subTest(case=case):
                pid = self._start(case)
                info = self._finish(pid)
                self.assertEqual(info.status, expected)
                self.assertEqual((info.completed_count, info.target_count), (completed, 2))
                self.assertNotIn("do_not_expose", str(info.to_dict()))
                self.assertNotIn("_data_root", str(info.to_dict()))
                self.assertNotIn(pid, self.manager._handles)
                self.assertIsNone(info.pid)
                self.manager.cleanup_stopped()
                self.assertEqual(self.manager.get_all_processes(), [])

    def test_cooperative_stop_and_detached_snapshots(self):
        pid = self._start("stop")
        snapshot = self.manager.get_all_processes()[0]
        snapshot.status = "error"
        self.assertNotEqual(self.manager.get_process(pid).status, "error")
        self.assertTrue(self.manager.stop_process(pid))
        self.assertEqual(self.manager.get_process(pid).status, "stopped")
        self.assertNotIn(pid, self.manager._handles)

    def test_failed_termination_retains_handle(self):
        process = Mock()
        process.is_alive.return_value = True
        receiver = Mock()
        receiver.poll.return_value = False
        handle = _Handle(process, receiver, Mock())
        self.manager.processes["test"] = ProcessInfo("test", "测试", "presale", "running")
        self.manager._handles["test"] = handle
        try:
            with patch("webui.process_manager.time.monotonic", side_effect=[0, 3]):
                self.assertFalse(self.manager.stop_process("test"))
            process.kill.assert_called_once()
            self.assertIn("test", self.manager._handles)
            self.assertEqual(self.manager.get_process("test").status, "stopping")
            process.close.assert_not_called()
        finally:
            self.manager._handles.clear()
