"""Persistent task scheduler for CPPticketer's batch ticket workflows."""
from __future__ import annotations

import atexit
import logging
import threading
import time
from datetime import datetime
from typing import Any

from webui.process_manager import process_manager as default_process_manager
from webui.task_store import ACTIVE_STATUSES, TaskStore, get_task_store, iso_now, now_ms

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
}


class TaskScheduler:
    def __init__(self, store: TaskStore | None = None, process_manager: Any = None, clock=None):
        self.store = store or get_task_store()
        self.process_manager = process_manager or default_process_manager
        self.clock = clock or now_ms
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._atexit_registered = False

    # ------------------------------------------------------------------ lifecycle
    def start(self) -> None:
        with self._lock:
            if self._thread and self._thread.is_alive():
                return
            self.reconcile_startup()
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_loop,
                name="cppticketer-task-scheduler",
                daemon=True,
            )
            self._thread.start()
            if not self._atexit_registered:
                atexit.register(self.shutdown_active_tasks)
                self._atexit_registered = True

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=2)

    def shutdown_active_tasks(self) -> None:
        """On normal WebUI exit, stop owned workers but keep queued JSONs and schedules."""
        with self._lock:
            for task in self.store.list_tasks():
                if task.get("status") not in ACTIVE_STATUSES:
                    continue
                task_id = task.get("task_id")
                process_id = task.get("process_id")
                if process_id:
                    try:
                        self.process_manager.stop_process(process_id)
                    except Exception:
                        logger.exception("Failed to stop task worker during WebUI shutdown")
                if task_id:
                    self.store.update_runtime(
                        task_id,
                        status="interrupted",
                        message="WebUI 已关闭导致任务中断，请核对订单后手动决定是否启动",
                        pid=None,
                        ended_at=iso_now(),
                    )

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
        return message[:limit]

    # ------------------------------------------------------------------ startup/recovery
    def reconcile_startup(self, now_ms_value: int | None = None) -> None:
        """Recover durable records after a WebUI restart; never auto-repeat uncertain orders."""
        current = self.clock() if now_ms_value is None else int(now_ms_value)
        with self._lock:
            for task in self.store.list_tasks():
                status = task.get("status")
                task_id = task.get("task_id")
                if not task_id:
                    continue
                if status in ("starting", "waiting", "running"):
                    self.store.update_runtime(
                        task_id,
                        status="interrupted",
                        message="WebUI 重启导致任务中断，请核对订单后再决定是否重新启动",
                        pid=None,
                        ended_at=iso_now(),
                    )
                elif status == "queued":
                    scheduled = task.get("scheduled_start_ms")
                    if not scheduled or int(scheduled) <= current:
                        self.store.update_runtime(
                            task_id,
                            status="interrupted",
                            message="WebUI 重启时已错过计划时间，未自动启动，请核对后手动启动",
                            pid=None,
                            ended_at=iso_now(),
                        )
                    else:
                        # Future queued tasks stay queued and are restored to the scheduler.
                        if task.get("process_id") or task.get("pid"):
                            self.store.update_runtime(
                                task_id,
                                process_id=None,
                                pid=None,
                                message=f"已从磁盘恢复排队，计划于 {self._local_time(scheduled)} 开抢",
                            )

    # ------------------------------------------------------------------ process sync
    def _process_infos(self) -> dict[str, Any]:
        try:
            items = self.process_manager.get_all_processes()
        except Exception:
            logger.exception("Failed to read process list")
            return {}
        return {str(item.id): item for item in items}

    def _log_tail_for_task(self, task: dict, limit: int = 8000) -> str:
        process_id = task.get("process_id")
        if not process_id:
            return ""
        path = self.store.root / "webui" / "logs" / f"{task.get('mode', 'presale')}_{process_id}.log"
        try:
            if not path.is_file():
                return ""
            return path.read_text(encoding="utf-8", errors="replace")[-limit:]
        except Exception:
            return ""

    def _classify_finished_task(self, task: dict) -> tuple[str, str]:
        log_tail = self._log_tail_for_task(task)
        for line in reversed(log_tail.splitlines()):
            stripped = line.strip()
            if "进程异常" in stripped:
                return "error", self._safe_message(stripped)
            if "错误:" in stripped:
                return "error", self._safe_message(stripped)
            if "抢票结束，未成功" in stripped:
                return "error", "任务结束，未抢到票"
        return "stopped", "任务已停止"

    def _sync_processes(self, current: int | None = None) -> None:
        infos = self._process_infos()
        for task in self.store.list_tasks():
            task_id = task.get("task_id")
            status = task.get("status")
            if not task_id or status not in ACTIVE_STATUSES:
                continue

            process_id = task.get("process_id")
            info = infos.get(str(process_id)) if process_id else None
            if info is None:
                self.store.update_runtime(
                    task_id,
                    status="interrupted",
                    message="任务进程已不在管理中，请查看日志并核对订单",
                    pid=None,
                    ended_at=iso_now(),
                )
                continue

            pi_status = getattr(info, "status", "")
            pi_message = self._safe_message(getattr(info, "message", ""))
            pi_pid = getattr(info, "pid", None)

            if pi_status == "success":
                self.store.update_runtime(
                    task_id,
                    status="success",
                    message="抢票成功，请查看日志或支付链接",
                    pid=pi_pid,
                    ended_at=iso_now(),
                )
                continue

            if pi_status in ("stopped", "error"):
                if pi_status == "error":
                    final_status, final_message = "error", pi_message or "任务异常"
                else:
                    final_status, final_message = self._classify_finished_task(task)
                self.store.update_runtime(
                    task_id,
                    status=final_status,
                    message=final_message,
                    pid=pi_pid,
                    ended_at=iso_now(),
                )
                continue

            if pi_status in ("running", "starting"):
                if "等待开售中" in pi_message or "即将开抢" in pi_message:
                    new_status = "waiting"
                    new_message = pi_message
                elif "正在抢票中" in pi_message:
                    new_status = "running"
                    new_message = "正在抢票中"
                elif status == "starting" and not pi_message:
                    log_tail = self._log_tail_for_task(task, 4000)
                    if not any(marker in log_tail for marker in (
                            "开始检测余票", "开始抢票", "次下单", "[状态] 等待中")):
                        # Worker has just been launched; wait for its first meaningful log.
                        if pi_pid != task.get("pid"):
                            self.store.update_runtime(task_id, pid=pi_pid)
                        continue
                    new_status = "running"
                    new_message = "正在抢票中"
                else:
                    new_status = "running"
                    new_message = pi_message or "正在抢票中"
                if (new_status != status or new_message != (task.get("message") or "")
                        or pi_pid != task.get("pid")):
                    self.store.update_runtime(
                        task_id,
                        status=new_status,
                        message=new_message,
                        pid=pi_pid,
                    )

    # ------------------------------------------------------------------ launch
    def build_worker_config(self, task: dict, scheduled_start_ms: int | None = None) -> dict:
        config = {
            "env_file": task["env_file"],
            "event_id": task.get("event_id") or "",
            "ticket_id": task["ticket_id"],
            "purchaser_ids": ",".join(str(x) for x in task.get("purchaser_ids", [])),
            "debug_mode": bool(task.get("debug_mode", False)),
            "aggressive_mode": bool(task.get("aggressive_mode", False)),
            "aggressive_delay": int(task.get("aggressive_delay", 50)),
            "aggressive_count": int(task.get("aggressive_count", 20)),
            "use_global_proxy": bool(task.get("use_global_proxy", True)),
        }
        if task.get("mode") == "presale":
            config.update({
                "count": int(task.get("count", 1)),
                "delay": int(task.get("delay", 150)),
                "burst_delay": int(task.get("burst_delay", 70)),
                "time_offset": float(task.get("time_offset", 0)),
                "presale_mode": task.get("presale_mode", "merge"),
                "manual_start_time_ms": int(scheduled_start_ms) if scheduled_start_ms else None,
            })
        else:
            config.update({
                "ticket_count": int(task.get("count", 1)),
                "refresh_delay": float(task.get("refresh_delay", 1.0)),
                "order_delay": int(task.get("order_delay", 100)),
                "max_order_attempts": int(task.get("max_order_attempts", 10)),
                "resale_mode": task.get("resale_mode", "merge"),
                "stop_on_success": True,
            })
        return config

    def _launch_task(self, task: dict, current: int | None = None,
                     scheduled_start_ms: int | None = None,
                     override_start_time_ms: int | None = None) -> tuple[dict | None, str | None]:
        task_id = task.get("task_id")
        if not task_id:
            return None, "缺少任务 ID"
        if task.get("record_error"):
            return None, self._safe_message(task["record_error"])

        env_info = self.store.env_info(task.get("env_file", ""))
        if not env_info.get("exists"):
            message = "环境文件不存在，无法启动"
            self.store.update_runtime(task_id, status="error", message=message, ended_at=iso_now(), pid=None)
            return None, message
        if env_info.get("login_state") != "logged_in":
            message = "环境未登录或登录状态异常，请先登录后再启动"
            self.store.update_runtime(task_id, status="error", message=message, ended_at=iso_now(), pid=None)
            return None, message

        worker_config = self.build_worker_config(task, scheduled_start_ms)
        process_id = None
        try:
            process_id = self.process_manager.create_process(
                task.get("name") or task_id,
                task.get("mode") or "presale",
                worker_config,
            )
            ok = self.process_manager.start_process(process_id)
            if not ok:
                info = self.process_manager.get_process(process_id)
                message = self._safe_message(getattr(info, "message", "") or "启动进程失败")
                self.store.update_runtime(task_id, status="error", message=message,
                                          process_id=process_id, ended_at=iso_now(), pid=None)
                return None, message
            info = self.process_manager.get_process(process_id)
            pid = getattr(info, "pid", None)
        except Exception as exc:
            logger.exception("Failed to launch task %s", task_id)
            message = f"启动任务失败: {exc}"
            self.store.update_runtime(task_id, status="error", message=message, ended_at=iso_now(), pid=None)
            return None, message

        updated = self.store.update_runtime(
            task_id,
            status="starting",
            message="已启动，正在初始化",
            process_id=process_id,
            pid=pid,
            scheduled_start_ms=scheduled_start_ms,
            override_start_time_ms=override_start_time_ms,
            started_at=iso_now(),
            ended_at=None,
        )
        return updated, None

    def _launch_due_queued(self, current: int) -> None:
        for task in self.store.list_tasks():
            if task.get("status") != "queued":
                continue
            task_id = task.get("task_id")
            scheduled = task.get("scheduled_start_ms")
            if not task_id or not scheduled:
                if task_id:
                    self.store.update_runtime(
                        task_id, status="interrupted",
                        message="排程信息不完整，未自动启动", pid=None, ended_at=iso_now(),
                    )
                continue
            scheduled = int(scheduled)
            lead = PRESALE_LEAD_MS if task.get("mode") == "presale" else 0
            if current < scheduled - lead:
                continue
            if current > scheduled + MISSED_GRACE_MS:
                self.store.update_runtime(
                    task_id, status="interrupted",
                    message="已错过计划开抢时间，未自动启动，请核对订单后手动决定是否启动",
                    pid=None, ended_at=iso_now(),
                )
                continue
            self._launch_task(
                task,
                current=current,
                scheduled_start_ms=scheduled,
                override_start_time_ms=task.get("override_start_time_ms"),
            )

    # ------------------------------------------------------------------ public tick
    def tick_once(self, now_ms_value: int | None = None, launch: bool = True) -> None:
        current = self.clock() if now_ms_value is None else int(now_ms_value)
        with self._lock:
            self._sync_processes(current)
            if launch:
                self._launch_due_queued(current)

    # ------------------------------------------------------------------ task actions
    def start_tasks(self, task_ids: list[str], override_start_time_ms: int | None = None,
                    write_back: bool = False, now_ms_value: int | None = None) -> dict:
        current = self.clock() if now_ms_value is None else int(now_ms_value)
        override = None
        if override_start_time_ms not in (None, ""):
            try:
                override = int(override_start_time_ms)
            except (TypeError, ValueError):
                raise ValueError("统一抢票时间格式不正确")
            if override <= current:
                raise ValueError("统一抢票时间必须晚于当前时间")
        if write_back and override is None:
            raise ValueError("勾选写回时必须填写统一抢票时间")

        result = {"started": [], "queued": [], "skipped": [], "errors": []}
        ids = []
        for raw in task_ids or []:
            value = str(raw)
            if value and value not in ids:
                ids.append(value)
        if not ids:
            raise ValueError("请先选择任务")

        with self._lock:
            self._sync_processes(current)
            for task_id in ids:
                task = self.store.get_task(task_id)
                if not task:
                    result["errors"].append({"task_id": task_id, "error": "任务不存在"})
                    continue
                if task.get("record_error"):
                    result["errors"].append({"task_id": task_id, "error": task["record_error"]})
                    continue
                status = task.get("status")
                if status in ACTIVE_STATUSES:
                    result["skipped"].append({"task_id": task_id, "name": task.get("name", ""),
                                              "reason": f"任务正在运行（{STATUS_LABELS.get(status, status)}）"})
                    continue
                if status == "queued" and override is None:
                    result["skipped"].append({"task_id": task_id, "name": task.get("name", ""),
                                              "reason": "任务已排程，等待计划时间"})
                    continue

                env_info = self.store.env_info(task.get("env_file", ""))
                if not env_info.get("exists"):
                    result["errors"].append({"task_id": task_id, "name": task.get("name", ""),
                                              "error": "环境文件不存在"})
                    continue
                if env_info.get("login_state") != "logged_in":
                    result["errors"].append({"task_id": task_id, "name": task.get("name", ""),
                                              "error": "环境未登录或登录状态异常，请先登录"})
                    continue

                if write_back and override is not None:
                    try:
                        updated = self.store.set_start_time(task_id, override)
                    except Exception as exc:
                        result["errors"].append({"task_id": task_id, "name": task.get("name", ""),
                                                  "error": str(exc)})
                        continue
                    if updated:
                        task = updated
                    else:
                        result["errors"].append({"task_id": task_id, "error": "写入任务时间失败"})
                        continue

                effective = override if override is not None else task.get("start_time_ms")
                if effective not in (None, ""):
                    try:
                        effective = int(effective)
                    except (TypeError, ValueError):
                        effective = None

                if effective and effective > current:
                    detail = (
                        f"已排程，计划于 {self._local_time(effective)} 开抢"
                        if task.get("mode") == "presale"
                        else f"已排程，计划于 {self._local_time(effective)} 开始检测余票"
                    )
                    self.store.update_runtime(
                        task_id,
                        status="queued",
                        message=detail,
                        process_id=None,
                        pid=None,
                        scheduled_start_ms=effective,
                        override_start_time_ms=override,
                        started_at=None,
                        ended_at=None,
                    )
                    result["queued"].append({
                        "task_id": task_id, "name": task.get("name", ""),
                        "scheduled_start_ms": effective,
                        "scheduled_start_local": self._local_time(effective),
                    })
                    continue

                updated, error = self._launch_task(
                    task,
                    current=current,
                    scheduled_start_ms=None,
                    override_start_time_ms=None,
                )
                if error:
                    result["errors"].append({"task_id": task_id, "name": task.get("name", ""),
                                              "error": error})
                elif updated:
                    result["started"].append({
                        "task_id": task_id, "name": updated.get("name", ""),
                        "process_id": updated.get("process_id"),
                    })

            # Presale tasks scheduled within the preheat window can be launched immediately.
            self._launch_due_queued(current)
            self._sync_processes(current)

        return result

    def stop_tasks(self, task_ids: list[str], now_ms_value: int | None = None) -> dict:
        current = self.clock() if now_ms_value is None else int(now_ms_value)
        result = {"stopped": [], "skipped": [], "errors": []}
        ids = []
        for raw in task_ids or []:
            value = str(raw)
            if value and value not in ids:
                ids.append(value)
        if not ids:
            raise ValueError("请先选择任务")
        with self._lock:
            self._sync_processes(current)
            for task_id in ids:
                task = self.store.get_task(task_id)
                if not task:
                    result["errors"].append({"task_id": task_id, "error": "任务不存在"})
                    continue
                status = task.get("status")
                if status == "queued":
                    self.store.update_runtime(
                        task_id,
                        status="stopped",
                        message="已取消排队",
                        process_id=None,
                        pid=None,
                        scheduled_start_ms=None,
                        override_start_time_ms=None,
                        ended_at=iso_now(),
                    )
                    result["stopped"].append({"task_id": task_id, "name": task.get("name", "")})
                    continue
                if status in ACTIVE_STATUSES:
                    process_id = task.get("process_id")
                    try:
                        if process_id:
                            self.process_manager.stop_process(process_id)
                    except Exception as exc:
                        logger.exception("Failed to stop process for task %s", task_id)
                        result["errors"].append({"task_id": task_id, "error": f"停止进程失败: {exc}"})
                        continue
                    self.store.update_runtime(
                        task_id,
                        status="stopped",
                        message="已手动停止",
                        pid=None,
                        ended_at=iso_now(),
                    )
                    result["stopped"].append({"task_id": task_id, "name": task.get("name", "")})
                    continue
                result["skipped"].append({
                    "task_id": task_id, "name": task.get("name", ""),
                    "reason": f"当前状态为{STATUS_LABELS.get(status, status)}，无需停止",
                })
        return result

    def stop_all(self, now_ms_value: int | None = None) -> dict:
        with self._lock:
            self._sync_processes(self.clock() if now_ms_value is None else int(now_ms_value))
            ids = [
                task["task_id"] for task in self.store.list_tasks()
                if task.get("status") in ACTIVE_STATUSES or task.get("status") == "queued"
            ]
            if not ids:
                return {"stopped": [], "skipped": [], "errors": []}
            return self.stop_tasks(ids, now_ms_value=now_ms_value)

    def cleanup_ended(self) -> list[str]:
        with self._lock:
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
