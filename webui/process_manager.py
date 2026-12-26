"""Thread-safe worker lifecycle and bounded, structured IPC."""
from __future__ import annotations

import logging
import multiprocessing
import threading
import time
import uuid
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from multiprocessing.process import BaseProcess
from multiprocessing.connection import wait
from typing import Callable, Protocol

from infrastructure.logs import redact


class _Receiver(Protocol):
    def poll(self) -> bool: ...
    def recv(self) -> dict: ...
    def close(self) -> None: ...


class _Signal(Protocol):
    def set(self) -> None: ...

logger = logging.getLogger(__name__)

RUNNING = {"starting", "waiting", "running", "stopping"}
TERMINAL = {"stopped", "success", "partial_success", "error", "needs_review"}


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _text(value) -> str:
    return redact(str(value or "").replace("\r", " ").replace("\n", " "))[:220]


def _run_worker(worker, config, process_id, sender, stop_event):
    """Keep the sending end exclusively in the child so a crash produces EOF."""
    def emit(event):
        if isinstance(event, dict):
            message = {key: event[key] for key in (
                "status", "completed_count", "target_count",
            ) if key in event}
            message["message"] = _text(event.get("message"))
            message["end_reason"] = _text(event.get("end_reason") or event.get("reason"))
            sender.send(message)

    parent = multiprocessing.parent_process()
    if parent is not None:
        # Wake up long waits if the WebUI was killed without calling shutdown.
        def watch_parent(sentinel):
            wait([sentinel])
            stop_event.set()

        threading.Thread(target=watch_parent, args=(parent.sentinel,), daemon=True).start()
    try:
        worker(config, process_id, emit, stop_event)
    finally:
        sender.close()


@dataclass
class ProcessInfo:
    id: str
    name: str
    mode: str
    status: str
    pid: int | None = None
    start_time: str | None = None
    end_time: str | None = None
    message: str = ""
    config: dict = field(default_factory=dict, repr=False)
    completed_count: int = 0
    target_count: int = 1
    end_reason: str = ""

    def to_dict(self):
        return asdict(replace(self, config={"env_file": self.config.get("env_file", "")}))


@dataclass
class _Handle:
    process: BaseProcess
    receiver: _Receiver
    stop_event: _Signal
    final: dict | None = None


class SnipeProcessManager:
    def __init__(self, *, worker_factory: Callable | None = None, context=None):
        self.processes: dict[str, ProcessInfo] = {}
        self._handles: dict[str, _Handle] = {}
        self._lock = threading.RLock()
        self._context = context or multiprocessing.get_context("spawn")
        self._worker_factory = worker_factory or self._resolve_worker

    @staticmethod
    def _resolve_worker(mode):
        if mode == "presale":
            from webui.workers.presale_worker import presale_worker
            return presale_worker
        from webui.workers.resale_worker import resale_worker
        return resale_worker

    def create_process(self, name: str, mode: str, config: dict) -> str:
        if mode not in {"presale", "resale"}:
            raise ValueError("无效任务模式")
        process_id = uuid.uuid4().hex
        count = int(config.get("count" if mode == "presale" else "ticket_count", 1))
        target = count if config.get(f"{mode}_mode") == "split" else 1
        with self._lock:
            self.processes[process_id] = ProcessInfo(
                id=process_id, name=name, mode=mode, status="starting",
                config=dict(config), target_count=target,
            )
        return process_id

    def start_process(self, process_id: str) -> bool:
        with self._lock:
            info = self.processes.get(process_id)
            if info is None or info.status != "starting" or process_id in self._handles:
                return False

            receiver = sender = None
            try:
                worker = self._worker_factory(info.mode)
                stop_event = self._context.Event()
                receiver, sender = self._context.Pipe(duplex=False)
                process = self._context.Process(
                    target=_run_worker,
                    args=(worker, info.config, process_id, sender, stop_event),
                    daemon=False,
                )
                process.start()
                self._handles[process_id] = _Handle(process, receiver, stop_event)
                info.pid = process.pid
                info.start_time = _now()
                info.status = "running"
                return True
            except Exception as exc:
                if receiver is not None:
                    receiver.close()
                info.status = "error"
                info.end_time = _now()
                info.end_reason = "start_failed"
                info.message = _text(exc)
                return False
            finally:
                if sender is not None:
                    sender.close()
                # Do not retain account or order details in process history.
                info.config = {"env_file": info.config.get("env_file", "")}

    @staticmethod
    def _drain(info: ProcessInfo, handle: _Handle):
        try:
            while handle.receiver.poll():
                event = handle.receiver.recv()
                if handle.final is not None or not isinstance(event, dict):
                    continue
                status = event.get("status")
                if not isinstance(status, str) or status not in RUNNING | TERMINAL:
                    continue
                completed = event.get("completed_count", info.completed_count)
                target = event.get("target_count", info.target_count)
                if (type(completed) is not int or type(target) is not int
                        or target != info.target_count
                        or not info.completed_count <= completed <= info.target_count):
                    continue
                info.completed_count = completed
                if status in TERMINAL:
                    handle.final = event
                elif info.status != "stopping":
                    info.status = status
                    info.message = _text(event.get("message"))
        except (EOFError, OSError):
            # An abrupt exit can leave an incomplete final message.
            pass

    def _collect(self, info: ProcessInfo, handle: _Handle) -> bool:
        self._drain(info, handle)
        process = handle.process
        if process.is_alive():
            return False

        process.join()
        self._drain(info, handle)
        final = handle.final or {}
        status = final.get("status")
        if (process.exitcode != 0 or not status
                or (status == "success" and info.completed_count != info.target_count)
                or (status == "partial_success" and not 0 < info.completed_count < info.target_count)):
            info.status = "needs_review"
            info.message = "进程未返回可信的最终结果，请核对订单后再操作"
            info.end_reason = "worker_exit_unknown"
        else:
            if status in {"error", "stopped"} and info.completed_count:
                status = "partial_success" if info.completed_count < info.target_count else "needs_review"
            info.status = status
            info.message = _text(final.get("message"))
            info.end_reason = _text(final.get("end_reason") or final.get("reason") or status)
        info.end_time = _now()
        info.pid = None
        handle.receiver.close()
        process.close()
        del self._handles[info.id]
        return True

    def request_stop(self, process_ids) -> None:
        """Signal the entire batch before waiting for the first worker."""
        with self._lock:
            for process_id in process_ids:
                handle = self._handles.get(process_id)
                if handle:
                    handle.stop_event.set()
                    info = self.processes[process_id]
                    info.status = "stopping"
                    info.message = "正在停止"

    def stop_process(self, process_id: str) -> bool:
        with self._lock:
            info = self.processes.get(process_id)
            if not info:
                return False
            handle = self._handles.get(process_id)
            if not handle:
                if info.status == "starting":
                    info.status = "stopped"
                    info.end_time = _now()
                    info.end_reason = "cancelled_before_start"
                return info.status in TERMINAL
            info.status = "stopping"
            info.message = "正在停止"
            try:
                handle.stop_event.set()
                deadline = time.monotonic() + 1.5
                while time.monotonic() < deadline:
                    if self._collect(info, handle):
                        return True
                    handle.process.join(timeout=0.05)
                for action in (handle.process.terminate, handle.process.kill):
                    if self._collect(info, handle):
                        return True
                    action()
                    handle.process.join(timeout=1)
                if self._collect(info, handle):
                    return True
            except Exception:
                logger.exception("Worker stop failed for %s", process_id)
            info.message = "尚未确认进程退出，请再次停止或检查进程"
            return False

    def get_process(self, process_id: str) -> ProcessInfo | None:
        with self._lock:
            info = self.processes.get(process_id)
            if not info:
                return None
            if process_id in self._handles:
                self._collect(info, self._handles[process_id])
            return replace(info, config=info.config.copy())

    def get_all_processes(self) -> list[ProcessInfo]:
        with self._lock:
            for pid, handle in list(self._handles.items()):
                self._collect(self.processes[pid], handle)
            return [replace(info, config=info.config.copy()) for info in self.processes.values()]

    def cleanup_stopped(self):
        with self._lock:
            for pid, info in list(self.processes.items()):
                if info.status in TERMINAL and pid not in self._handles:
                    del self.processes[pid]


process_manager = SnipeProcessManager()
