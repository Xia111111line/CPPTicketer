"""Persistent task scheduler for CPPticketer's batch ticket workflows."""
from __future__ import annotations

import atexit
import logging
import threading
from datetime import datetime
from typing import Any

from infrastructure.logs import redact
from scheduler.ownership import SchedulerLock
from scheduler.schema import target_count
from webui.process_manager import TERMINAL, process_manager as default_process_manager
from webui.task_store import (
    ACTIVE_STATUSES, CONFIRM_STATUSES, READY_STATES, TaskStore, get_task_store, iso_now,
)

logger = logging.getLogger(__name__)

PRESALE_LEAD_MS = 10_000
MISSED_GRACE_MS = 30_000
TICK_INTERVAL_SECONDS = 0.5

STATUS_LABELS = {
    "idle": "待启动",
    "queued": "等待计划时间",
    "starting": "启动中",
    "waiting": "等待开售",
    "running": "抢票中",
    "stopped": "已停止",
    "success": "成功",
    "error": "异常",
    "interrupted": "已中断",
    "stopping": "停止中",
    "partial_success": "部分成功",
    "needs_review": "待核对",
}


def _ids(task_ids):
    ids = list(dict.fromkeys(str(item) for item in task_ids if item))
    if not ids:
        raise ValueError("请先选择任务")
    return ids


class TaskScheduler:
    def __init__(self, store: TaskStore | None = None, process_manager: Any = None, clock=None):
        self.store = store or get_task_store()
        self.process_manager = process_manager or default_process_manager
        self.clock = clock or self.store.clock
        self._lock = threading.RLock()
        self._owner = SchedulerLock(self.store.db_path.parent)
        self._owns_data = False
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._atexit_registered = False

    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self._owner.acquire()
            try:
                self.reconcile_startup()
                self._stop_event.clear()
                self._thread = threading.Thread(
                    target=self._run_loop, name="cppticketer-task-scheduler", daemon=True,
                )
                self._thread.start()
                self._owns_data = True
            except BaseException:
                self._owner.release()
                raise
            if not self._atexit_registered:
                atexit.register(self.shutdown)
                self._atexit_registered = True

    def shutdown(self) -> None:
        """Prevent new starts, preserve future queues and verify all workers exit."""
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join()
        with self._lock:
            if not self._owns_data:
                return
            self.shutdown_active_tasks()
            self._owner.release()
            self._owns_data = False
            if self._atexit_registered:
                atexit.unregister(self.shutdown)
                self._atexit_registered = False

    stop = shutdown

    def shutdown_active_tasks(self) -> None:
        with self._lock:
            self._sync_processes()
            failed = []
            active = self.store.list_tasks(ACTIVE_STATUSES)
            self._signal_batch(active)
            for task in active:
                if not self._stop_worker(task, shutting_down=True):
                    failed.append(task["task_id"])
            if failed:
                raise RuntimeError("部分进程尚未确认退出，请检查任务状态")

    def _run_loop(self) -> None:
        while not self._stop_event.is_set():
            try:
                self.tick_once()
            except Exception:
                logger.exception("Task scheduler tick failed")
            self._stop_event.wait(TICK_INTERVAL_SECONDS)

    # ------------------------------------------------------------------ time helpers
    @staticmethod
    def _local_time(ms: int | None) -> str:
        if not ms:
            return "-"
        return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M:%S")

    @staticmethod
    def _safe_message(text: Any, limit: int = 220) -> str:
        message = str(text or "").strip().replace("\r", " ").replace("\n", " ")
        return redact(message)[:limit]

    def reconcile_startup(self, now_ms_value: int | None = None) -> None:
        current = self.clock() if now_ms_value is None else int(now_ms_value)
        with self._lock:
            for task in self.store.list_tasks(ACTIVE_STATUSES | {"queued"}):
                if task["status"] == "queued":
                    if (task.get("scheduled_start_ms") or 0) > current:
                        if task.get("process_id") or task.get("pid"):
                            self.store.update_runtime(
                                task["task_id"], expected=task, process_id=None, pid=None,
                            )
                        continue
                    message, reason = "已错过计划时间，请重新选择时间", "missed_schedule"
                else:
                    message, reason = "WebUI 重启导致任务中断，请核对订单", "server_restart"
                self.store.update_runtime(
                    task["task_id"], expected=task, status="interrupted", message=message,
                    end_reason=reason, pid=None, ended_at=iso_now(),
                )

    def _sync_processes(self) -> None:
        try:
            infos = {item.id: item for item in self.process_manager.get_all_processes()}
        except Exception:
            # Absence and failure to read a snapshot have different meanings.
            logger.exception("Failed to read process list")
            return
        for task in self.store.list_tasks(ACTIVE_STATUSES):
            info = infos.get(task["process_id"])
            if info is None:
                if task["status"] != "stopping":
                    self.store.update_runtime(
                        task["task_id"], expected=task, status="needs_review",
                        message="进程状态未知，请先核对订单", end_reason="process_missing",
                        pid=None, ended_at=iso_now(),
                    )
                continue
            self._sync_one(task, info)

    def _sync_one(self, task, info):
        status = info.status
        if status not in ACTIVE_STATUSES | TERMINAL:
            return
        if task["status"] == "stopping" and status in ACTIVE_STATUSES:
            return
        fields = {
            "status": status, "pid": info.pid,
            "completed_count": info.completed_count, "target_count": info.target_count,
            "message": self._safe_message(info.message) or STATUS_LABELS[status],
        }
        if status in TERMINAL:
            fields.update(pid=None, ended_at=iso_now(),
                          end_reason=self._safe_message(info.end_reason or status))
        if any(task.get(key) != value for key, value in fields.items()):
            self.store.update_runtime(task["task_id"], expected=task, **fields)

    def build_worker_config(self, task: dict, scheduled_start_ms: int | None = None) -> dict:
        config = {
            "_data_root": str(self.store.root),
            "env_file": task["env_file"],
            "max_order_attempts": min(3, int(task.get("max_order_attempts", 3))),
            "event_id": task.get("event_id") or "",
            "ticket_id": task["ticket_id"],
            "purchaser_ids": ",".join(str(x) for x in task.get("purchaser_ids", [])),
            "debug_mode": bool(task.get("debug_mode", False)),
            "use_global_proxy": bool(task.get("use_global_proxy", True)),
        }
        if task.get("mode") == "presale":
            config.update({
                "count": int(task.get("count", 1)),
                "delay": int(task.get("delay", 150)),
                "time_offset": float(task.get("time_offset", 0)),
                "presale_mode": task.get("presale_mode", "merge"),
                "manual_start_time_ms": int(scheduled_start_ms) if scheduled_start_ms else None,
            })
        else:
            config.update({
                "ticket_count": int(task.get("count", 1)),
                "refresh_delay": float(task.get("refresh_delay", 1.0)),
                "order_delay": int(task.get("order_delay", 100)),
                "resale_mode": task.get("resale_mode", "merge"),
                "stop_on_success": True,
            })
        return config

    def _env_error(self, task):
        if task.get("record_error"):
            return self._safe_message(task["record_error"])
        if not task.get("event_id"):
            return "请先编辑任务补充活动 ID，以便提交前核对票种"
        info = self.store.env_info(task.get("env_file", ""))
        if not info["exists"]:
            return "环境文件不存在或配置无效"
        if info["login_state"] not in READY_STATES:
            return "环境未登录或已过期，请先登录"
        return None

    def _launch_task(self, task, scheduled_start_ms=None, override_start_time_ms=None):
        task_id = task["task_id"]
        error = self._env_error(task)
        if error:
            self.store.update_runtime(
                task_id, expected=task, status="error", message=error, end_reason="invalid_env",
                ended_at=iso_now(), pid=None,
            )
            return None, error

        # Commit the claim first. A stale queue snapshot or another scheduler
        # cannot claim the same revision, even if the process fails to spawn.
        claimed = self.store.update_runtime(
            task_id, expected=task, status="starting", message="正在启动",
            process_id=None, pid=None, scheduled_start_ms=scheduled_start_ms,
            override_start_time_ms=override_start_time_ms, started_at=iso_now(),
            ended_at=None, end_reason="", completed_count=0, target_count=target_count(task),
        )
        if not claimed:
            return None, "任务状态已变化，请刷新后检查"

        process_id = None
        attempted = False
        try:
            config = self.build_worker_config(task, scheduled_start_ms)
            process_id = self.process_manager.create_process(task["name"], task["mode"], config)
            reserved = self.store.update_runtime(task_id, expected=claimed, process_id=process_id)
            if reserved is None:
                raise RuntimeError("任务记录已变化")
            attempted = True
            if not self.process_manager.start_process(process_id):
                attempted = False
                raise RuntimeError("进程启动失败")
            info = self.process_manager.get_process(process_id)
            if info is None:
                raise RuntimeError("进程信息不可用")
            updated = self.store.update_runtime(
                task_id, expected=reserved, pid=info.pid, message="已启动，正在初始化",
            )
            if updated is None:
                raise RuntimeError("进程状态无法保存")
            return updated, None
        except Exception:
            logger.exception("Failed to start or record worker for task %s", task_id)
            stopped = True
            if process_id:
                try:
                    stopped = self.process_manager.stop_process(process_id)
                except Exception:
                    stopped = False
            if not stopped:
                status, message = "stopping", "无法确认进程退出，请再次停止"
            elif attempted:
                status, message = "needs_review", "启动后状态写入失败，请核对订单"
            else:
                status, message = "error", "启动失败，请检查本地配置"
            self.store.update_runtime(
                task_id, status=status, message=message, process_id=process_id,
                end_reason="start_failed", ended_at=iso_now() if stopped else None,
            )
            return None, message

    def _launch_due_queued(self, current: int) -> None:
        for task in self.store.list_tasks({"queued"}):
            scheduled = task["scheduled_start_ms"]
            lead = 0
            if task.get("mode") == "presale":
                lead = max(PRESALE_LEAD_MS, int(1000 * task.get("time_offset", 0)))
            if scheduled and current < scheduled - lead:
                continue
            if not scheduled or current > scheduled + MISSED_GRACE_MS:
                self.store.update_runtime(
                    task["task_id"], expected=task, status="interrupted",
                    message="计划时间无效或已经错过，请重新选择", end_reason="missed_schedule",
                    pid=None, ended_at=iso_now(),
                )
                continue
            self._launch_task(task, scheduled, task["override_start_time_ms"])

    def tick_once(self, now_ms_value: int | None = None, launch: bool = True) -> None:
        current = self.clock() if now_ms_value is None else int(now_ms_value)
        with self._lock:
            self._sync_processes()
            if launch and not self._stop_event.is_set():
                self._launch_due_queued(current)

    def start_tasks(self, task_ids: list[str], override_start_time_ms: int | None = None,
                    write_back: bool = False, now_ms_value: int | None = None,
                    confirm_restart: bool = False, expected_revisions: dict | None = None) -> dict:
        current = self.clock() if now_ms_value is None else int(now_ms_value)
        override = None
        if override_start_time_ms not in (None, ""):
            try:
                override = int(override_start_time_ms)
                self._local_time(override)
            except (TypeError, ValueError, OverflowError, OSError):
                raise ValueError("统一抢票时间格式不正确")
            if override <= current:
                raise ValueError("统一抢票时间必须晚于当前时间")
        if write_back and override is None:
            raise ValueError("勾选写回时必须填写统一抢票时间")
        if expected_revisions is not None and not isinstance(expected_revisions, dict):
            raise ValueError("任务版本格式无效")

        result: dict[str, list[dict]] = {"started": [], "queued": [], "skipped": [], "errors": []}
        with self._lock:
            if self._stop_event.is_set():
                raise ValueError("调度器正在关闭")
            self._sync_processes()
            for task_id in _ids(task_ids):
                task = self.store.get_task(task_id)
                if not task:
                    result["errors"].append({"task_id": task_id, "error": "任务不存在"})
                    continue
                row = {"task_id": task_id, "name": task.get("name", "")}
                if expected_revisions is not None and (
                    type(expected_revisions.get(task_id)) is not int
                    or expected_revisions[task_id] != task["revision"]
                ):
                    result["errors"].append({**row, "error": "任务已变化，请刷新后重新核对"})
                    continue
                status = task.get("status")
                if status in ACTIVE_STATUSES or (status == "queued" and override is None):
                    result["skipped"].append({**row, "reason": STATUS_LABELS[status]})
                    continue
                if status in CONFIRM_STATUSES and not confirm_restart:
                    result["errors"].append({**row, "error": "存在历史订单风险，请先核对后确认重启"})
                    continue
                error = self._env_error(task)
                if error:
                    result["errors"].append({**row, "error": error})
                    continue

                effective = override if override is not None else task.get("start_time_ms")
                if effective is not None and effective <= current:
                    result["errors"].append({**row, "error": "抢票时间已过，请重新选择时间"})
                    continue
                if write_back and override is not None:
                    try:
                        task = self.store.set_start_time(task_id, override, expected_revision=task["revision"])
                    except (ValueError, OSError):
                        result["errors"].append({**row, "error": "写入任务时间失败"})
                        continue
                    if task.get("json_pending"):
                        row["warning"] = "时间已写入数据库，请重新生成 JSON 文件"
                if effective:
                    local_time = self._local_time(effective)
                    queued = self.store.update_runtime(
                        task_id, expected=task, status="queued", message=f"已排程，计划于 {local_time} 启动",
                        process_id=None, pid=None, scheduled_start_ms=effective,
                        override_start_time_ms=override, started_at=None, ended_at=None,
                        end_reason="", completed_count=0, target_count=target_count(task),
                    )
                    if not queued:
                        result["errors"].append({**row, "error": "任务状态已变化，请刷新后检查"})
                        continue
                    result["queued"].append({
                        **row, "scheduled_start_ms": effective, "scheduled_start_local": local_time,
                    })
                else:
                    updated, error = self._launch_task(task)
                    if error:
                        result["errors"].append({**row, "error": error})
                    elif updated:
                        result["started"].append({**row, "process_id": updated.get("process_id")})

            self._launch_due_queued(current)
            self._sync_processes()
        return result

    def _signal_batch(self, tasks):
        signal = getattr(self.process_manager, "request_stop", None)
        if signal is not None:
            try:
                signal([t["process_id"] for t in tasks if t and t["status"] in ACTIVE_STATUSES])
            except Exception:
                # The per-worker path will still try to stop and verify each one.
                logger.exception("Failed to signal all workers")

    def _stop_worker(self, task, *, shutting_down=False) -> bool:
        task_id = task["task_id"]
        process_id = task.get("process_id")
        stopping = self.store.update_runtime(
            task_id, expected=task, status="stopping", message="正在停止",
        )
        if stopping is None:
            return False
        info = None
        try:
            if process_id and self.process_manager.stop_process(process_id):
                info = self.process_manager.get_process(process_id)
        except Exception:
            logger.exception("Stop failed for task %s", task_id)
        if info is None or info.status not in TERMINAL:
            self.store.update_runtime(
                task_id, expected=stopping, status="stopping",
                message="无法确认进程已退出，请再次停止", end_reason="stop_failed",
            )
            return False
        if info.status == "stopped" and shutting_down:
            self.store.update_runtime(
                task_id, expected=stopping, status="interrupted", pid=None, ended_at=iso_now(),
                message="WebUI 已关闭，请核对订单", end_reason="shutdown",
            )
        else:
            self._sync_one(stopping, info)
        return True

    def stop_tasks(self, task_ids: list[str], now_ms_value: int | None = None) -> dict:
        result: dict[str, list[dict]] = {"stopped": [], "skipped": [], "errors": []}
        with self._lock:
            self._sync_processes()
            tasks = {task_id: self.store.get_task(task_id) for task_id in _ids(task_ids)}
            self._signal_batch(tasks.values())
            for task_id, task in tasks.items():
                if not task:
                    result["errors"].append({"task_id": task_id, "error": "任务不存在"})
                    continue
                row = {"task_id": task_id, "name": task.get("name", "")}
                status = task["status"]
                if status == "queued":
                    stopped = self.store.update_runtime(
                        task_id, expected=task, status="stopped", message="已取消排队",
                        process_id=None, pid=None, scheduled_start_ms=None,
                        override_start_time_ms=None, ended_at=iso_now(), end_reason="cancelled",
                    ) is not None
                elif status in ACTIVE_STATUSES:
                    stopped = self._stop_worker(task)
                else:
                    result["skipped"].append({**row, "reason": f"当前状态为{STATUS_LABELS.get(status, status)}"})
                    continue
                if stopped:
                    result["stopped"].append(row)
                else:
                    result["errors"].append({**row, "error": "未能确认进程退出，请再次停止"})
        return result

    def stop_all(self, now_ms_value: int | None = None) -> dict:
        with self._lock:
            tasks = self.store.list_tasks(ACTIVE_STATUSES | {"queued"})
            if not tasks:
                return {"stopped": [], "skipped": [], "errors": []}
            return self.stop_tasks([t["task_id"] for t in tasks], now_ms_value)

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            task = self.store.get_task(task_id)
            if not task:
                return False
            if task["status"] in ACTIVE_STATUSES | {"queued"}:
                result = self.stop_tasks([task_id])
                if result["errors"]:
                    raise RuntimeError("停止任务失败，未删除")
                task = self.store.get_task(task_id)
                if task and task["status"] in CONFIRM_STATUSES:
                    raise RuntimeError("停止时产生了需要核对的任务结果，已保留记录")
            return self.store.delete_task(task_id)

    def cleanup_ended(self) -> list[str]:
        with self._lock:
            self._sync_processes()
            return self.store.cleanup_ended()


_scheduler_singleton: TaskScheduler | None = None
_scheduler_lock = threading.Lock()


def get_task_scheduler() -> TaskScheduler:
    global _scheduler_singleton
    with _scheduler_lock:
        if _scheduler_singleton is None:
            _scheduler_singleton = TaskScheduler()
        return _scheduler_singleton


def start_task_scheduler() -> TaskScheduler:
    scheduler = get_task_scheduler()
    scheduler.start()
    return scheduler
