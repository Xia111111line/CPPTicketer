"""Persistent, reusable CPP ticket task definitions and runtime records."""
from __future__ import annotations

import copy
import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from webui.security import ENV_FILENAME_RE, PROJECT_ROOT

SCHEMA_VERSION = 1
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
ACTIVE_STATUSES = {"starting", "waiting", "running"}
ENDED_STATUSES = ("stopped", "success", "error", "interrupted")
VALID_MODES = {"presale", "resale"}
VALID_ORDER_MODES = {"merge", "split"}
VALID_STATUSES = {
    "idle",
    "queued",
    "starting",
    "waiting",
    "running",
    "stopped",
    "success",
    "error",
    "interrupted",
}

_DB_COLUMNS = (
    "task_id",
    "name",
    "json_path",
    "config_json",
    "status",
    "message",
    "process_id",
    "pid",
    "scheduled_start_ms",
    "override_start_time_ms",
    "created_at",
    "updated_at",
    "started_at",
    "ended_at",
)


def now_ms() -> int:
    return int(time.time() * 1000)


def iso_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def _as_bool(value: Any, default: bool = False) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _as_float(value: Any, default: float, label: str, errors: list[str],
              minimum: float | None = None, maximum: float | None = None) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        errors.append(f"{label}必须是数字")
        return default
    if not math.isfinite(result):
        errors.append(f"{label}必须是有限数字")
        return default
    if minimum is not None and result < minimum:
        errors.append(f"{label}不能小于 {minimum}")
        return default
    if maximum is not None and result > maximum:
        errors.append(f"{label}不能大于 {maximum}")
        return default
    return result


def _as_int(value: Any, default: int, label: str, errors: list[str],
            minimum: int | None = None, maximum: int | None = None) -> int:
    if isinstance(value, bool):
        errors.append(f"{label}必须是整数")
        return default
    try:
        result = int(value)
    except (TypeError, ValueError):
        errors.append(f"{label}必须是整数")
        return default
    if minimum is not None and result < minimum:
        errors.append(f"{label}不能小于 {minimum}")
        return default
    if maximum is not None and result > maximum:
        errors.append(f"{label}不能大于 {maximum}")
        return default
    return result


def _write_json_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    with open(tmp, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(tmp, path)


class TaskStore:
    """A small SQLite-backed store plus reusable task JSON files under tasks/."""

    def __init__(self, root: str | Path | None = None,
                 tasks_dir: str | Path | None = None,
                 db_path: str | Path | None = None):
        self.root = Path(root or PROJECT_ROOT).resolve()
        self.tasks_dir = Path(tasks_dir or (self.root / "tasks")).resolve()
        self.db_path = Path(db_path or (self.root / "config" / "task_board.sqlite3")).resolve()
        self._lock = threading.RLock()
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()

    # ------------------------------------------------------------------ database
    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    json_path TEXT NOT NULL,
                    config_json TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'idle',
                    message TEXT NOT NULL DEFAULT '',
                    process_id TEXT,
                    pid INTEGER,
                    scheduled_start_ms INTEGER,
                    override_start_time_ms INTEGER,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    started_at TEXT,
                    ended_at TEXT
                )
                """
            )

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> dict:
        try:
            config = json.loads(row["config_json"])
            if not isinstance(config, dict):
                raise ValueError("task config is not an object")
        except Exception as exc:
            config = {
                "task_id": row["task_id"],
                "name": row["name"],
                "record_error": f"任务配置 JSON 损坏: {exc}",
            }
        config.update({
            "task_id": row["task_id"],
            "name": row["name"],
            "json_path": row["json_path"],
            "status": row["status"],
            "message": row["message"],
            "process_id": row["process_id"],
            "pid": row["pid"],
            "scheduled_start_ms": row["scheduled_start_ms"],
            "override_start_time_ms": row["override_start_time_ms"],
            "record_created_at": row["created_at"],
            "record_updated_at": row["updated_at"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
        })
        return config

    def _fetch_row(self, task_id: str) -> sqlite3.Row | None:
        with self._connect() as conn:
            return conn.execute(
                "SELECT * FROM tasks WHERE task_id = ?", (task_id,)
            ).fetchone()

    def list_tasks(self) -> list[dict]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM tasks ORDER BY created_at ASC, task_id ASC"
            ).fetchall()
        return [self._row_to_task(row) for row in rows]

    def get_task(self, task_id: str) -> dict | None:
        if not task_id:
            return None
        row = self._fetch_row(str(task_id))
        return self._row_to_task(row) if row else None

    @staticmethod
    def _content_key(task: dict) -> str:
        """A behavior-level fingerprint used to detect duplicate imports with different ids."""
        core = {
            "env_file": task.get("env_file"),
            "mode": task.get("mode"),
            "event_id": task.get("event_id"),
            "ticket_id": task.get("ticket_id"),
            "purchaser_ids": list(task.get("purchaser_ids") or []),
            "count": task.get("count"),
            "start_time_ms": task.get("start_time_ms"),
            "time_offset": task.get("time_offset"),
            "delay": task.get("delay"),
            "burst_delay": task.get("burst_delay"),
            "refresh_delay": task.get("refresh_delay"),
            "order_delay": task.get("order_delay"),
            "max_order_attempts": task.get("max_order_attempts"),
            "presale_mode": task.get("presale_mode"),
            "resale_mode": task.get("resale_mode"),
            "aggressive_mode": task.get("aggressive_mode"),
            "aggressive_delay": task.get("aggressive_delay"),
            "aggressive_count": task.get("aggressive_count"),
            "use_global_proxy": task.get("use_global_proxy"),
        }
        return hashlib.sha1(
            json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()

    def _find_content_duplicate(self, task: dict) -> str | None:
        key = self._content_key(task)
        for existing in self.list_tasks():
            if existing.get("record_error"):
                continue
            if existing.get("task_id") == task.get("task_id"):
                continue
            if self._content_key(existing) == key:
                return str(existing.get("task_id"))
        return None

    # ------------------------------------------------------------------ env info
    def _env_path(self, env_file: str) -> Path:
        if not isinstance(env_file, str) or not ENV_FILENAME_RE.fullmatch(env_file):
            raise ValueError("无效的环境文件名")
        path = (self.root / env_file).resolve()
        if path.parent != self.root:
            raise ValueError("无效的环境文件名")
        return path

    def env_info(self, env_file: str) -> dict:
        try:
            path = self._env_path(env_file)
        except Exception as exc:
            return {"exists": False, "login_state": "invalid", "cookie_count": 0,
                    "updated_at_ms": None, "error": str(exc)}
        if not path.is_file():
            return {"exists": False, "login_state": "missing", "cookie_count": 0,
                    "updated_at_ms": None, "error": "环境文件不存在"}
        try:
            with open(path, "r", encoding="utf-8") as handle:
                env = json.load(handle)
            if not isinstance(env, dict):
                raise ValueError("环境文件不是对象")
            cookie = env.get("cookie") if isinstance(env.get("cookie"), dict) else {}
            cookie_count = len(cookie)
            has_token = bool(str(cookie.get("token") or "").strip())
            if has_token:
                login_state = "logged_in"
            elif cookie_count:
                login_state = "unverified"
            else:
                login_state = "not_logged_in"
            return {
                "exists": True,
                "login_state": login_state,
                "cookie_count": cookie_count,
                "updated_at_ms": int(path.stat().st_mtime * 1000),
                "error": "",
            }
        except Exception as exc:
            return {"exists": True, "login_state": "invalid", "cookie_count": 0,
                    "updated_at_ms": None, "error": str(exc)}

    # ------------------------------------------------------------------ normalize
    def normalize_payload(self, payload: Any, *, now_ms_value: int | None = None,
                          existing: dict | None = None, generate_uuid: bool = False,
                          deterministic_id: bool = True, reject_past: bool = False,
                          ) -> tuple[dict | None, list[str], list[str]]:
        errors: list[str] = []
        warnings: list[str] = []
        current_ms = now_ms() if now_ms_value is None else int(now_ms_value)

        if not isinstance(payload, dict):
            return None, ["任务 JSON 必须是对象"], []

        env_file = str(payload.get("env_file") or "").strip()
        if not env_file:
            errors.append("env_file 不能为空")
        else:
            try:
                env_path = self._env_path(env_file)
                if not env_path.is_file():
                    errors.append("env_file 对应的环境文件不存在")
            except Exception as exc:
                errors.append(f"env_file 无效: {exc}")

        mode = str(payload.get("mode") or "").strip().lower()
        if mode not in VALID_MODES:
            errors.append("mode 必须是 presale 或 resale")

        ticket_id = str(payload.get("ticket_id") or "").strip()
        if not ticket_id:
            errors.append("ticket_id 不能为空")
        elif len(ticket_id) > 80:
            errors.append("ticket_id 过长")

        event_id = str(payload.get("event_id") or "").strip()
        if len(event_id) > 80:
            errors.append("event_id 过长")

        raw_ids = payload.get("purchaser_ids", [])
        if isinstance(raw_ids, str):
            raw_ids = re.split(r"[,，\s]+", raw_ids.strip())
        purchaser_ids: list[str] = []
        if raw_ids is None:
            raw_ids = []
        if not isinstance(raw_ids, (list, tuple)):
            errors.append("purchaser_ids 必须是数组或逗号分隔字符串")
        else:
            for item in raw_ids:
                if item is None:
                    continue
                value = str(item).strip()
                if value:
                    purchaser_ids.append(value)
        if not purchaser_ids:
            errors.append("purchaser_ids 不能为空")
        elif len(set(purchaser_ids)) != len(purchaser_ids):
            errors.append("purchaser_ids 中有重复的购买人")

        if payload.get("count") in (None, "") and purchaser_ids:
            default_count = len(purchaser_ids)
        else:
            default_count = 1
        count = _as_int(payload.get("count", default_count), default_count, "购买数量", errors, 1, 200)
        if purchaser_ids and count != len(purchaser_ids):
            errors.append(f"购买数量({count})与购买人数({len(purchaser_ids)})不一致")

        start_time_ms = None
        raw_start = payload.get("start_time_ms")
        if raw_start not in (None, ""):
            start_time_ms = _as_int(raw_start, 0, "抢票时间", errors)
            if start_time_ms <= 0:
                errors.append("抢票时间必须是毫秒时间戳")
                start_time_ms = None
            elif start_time_ms <= current_ms:
                if reject_past:
                    errors.append("抢票时间必须晚于当前时间")
                else:
                    warnings.append("抢票时间已经过去，启动后将立即开始")

        if mode == "resale" and not event_id:
            errors.append("回流模式必须填写 event_id")
        if mode == "presale" and not event_id and not start_time_ms:
            errors.append("预售未填写抢票时间时必须填写 event_id，以便读取开售时间")

        time_offset = _as_float(payload.get("time_offset", 0) or 0, 0.0, "时间偏移", errors, -60, 60)
        delay = _as_int(payload.get("delay", 150), 150, "抢票延迟", errors, 0, 600000)
        burst_delay = _as_int(payload.get("burst_delay", 70), 70, "爆发延迟", errors, 10, 600000)
        refresh_delay = _as_float(payload.get("refresh_delay", 1.0), 1.0, "回流刷新间隔", errors, 0.1, 3600)
        order_delay = _as_int(payload.get("order_delay", 100), 100, "回流下单延迟", errors, 10, 600000)
        max_order_attempts = _as_int(payload.get("max_order_attempts", 10), 10, "最大下单次数", errors, 1, 100)
        aggressive_delay = _as_int(payload.get("aggressive_delay", 50), 50, "猛攻延迟", errors, 10, 600000)
        aggressive_count = _as_int(payload.get("aggressive_count", 20), 20, "猛攻次数", errors, 1, 100)

        order_mode_alias = payload.get("order_mode")
        presale_mode = str(payload.get("presale_mode") or order_mode_alias or "merge").strip().lower()
        resale_mode = str(payload.get("resale_mode") or order_mode_alias or "merge").strip().lower()
        if presale_mode not in VALID_ORDER_MODES:
            errors.append("presale_mode 必须是 merge 或 split")
        if resale_mode not in VALID_ORDER_MODES:
            errors.append("resale_mode 必须是 merge 或 split")

        aggressive_mode = _as_bool(payload.get("aggressive_mode"), False)
        debug_mode = _as_bool(payload.get("debug_mode"), False)
        use_global_proxy = _as_bool(payload.get("use_global_proxy"), True)
        ticket_name = str(payload.get("ticket_name") or "").strip()[:160]

        default_name = f"{'预售' if mode == 'presale' else '回流'} {ticket_name or ticket_id or '任务'}"
        name = str(payload.get("name") or default_name).strip()[:80] or default_name

        # Resolve task id.
        task_id = ""
        if existing and existing.get("task_id"):
            task_id = str(existing["task_id"])
        else:
            supplied = str(payload.get("task_id") or "").strip()
            if supplied and TASK_ID_RE.fullmatch(supplied):
                task_id = supplied
            elif supplied:
                warnings.append("task_id 包含非法字符，已重新生成")
            if not task_id:
                if generate_uuid:
                    task_id = "t_" + uuid.uuid4().hex[:12]
                elif deterministic_id:
                    core = {
                        "env_file": env_file,
                        "mode": mode,
                        "event_id": event_id,
                        "ticket_id": ticket_id,
                        "purchaser_ids": purchaser_ids,
                        "count": count,
                        "start_time_ms": start_time_ms,
                    }
                    digest = hashlib.sha1(
                        json.dumps(core, ensure_ascii=False, sort_keys=True).encode("utf-8")
                    ).hexdigest()
                    task_id = "t_" + digest[:12]

        created_at = ""
        if existing and existing.get("created_at"):
            created_at = str(existing["created_at"])
        elif payload.get("created_at"):
            created_at = str(payload["created_at"])
        else:
            created_at = iso_now()

        task = {
            "schema_version": SCHEMA_VERSION,
            "task_id": task_id,
            "name": name,
            "env_file": env_file,
            "mode": mode,
            "event_id": event_id,
            "ticket_id": ticket_id,
            "ticket_name": ticket_name,
            "purchaser_ids": purchaser_ids,
            "count": count,
            "start_time_ms": start_time_ms,
            "time_offset": time_offset,
            "delay": delay,
            "burst_delay": burst_delay,
            "refresh_delay": refresh_delay,
            "order_delay": order_delay,
            "max_order_attempts": max_order_attempts,
            "presale_mode": presale_mode,
            "resale_mode": resale_mode,
            "aggressive_mode": aggressive_mode,
            "aggressive_delay": aggressive_delay,
            "aggressive_count": aggressive_count,
            "debug_mode": debug_mode,
            "use_global_proxy": use_global_proxy,
            "created_at": created_at,
            "updated_at": iso_now(),
        }
        return task, errors, warnings

    # ------------------------------------------------------------------ file and CRUD
    def task_file_path(self, task_id: str) -> Path:
        if not TASK_ID_RE.fullmatch(str(task_id)):
            raise ValueError("无效的任务 ID")
        return (self.tasks_dir / f"{task_id}.json").resolve()

    def _json_path_for_db(self, path: Path) -> str:
        try:
            return str(path.relative_to(self.root).as_posix())
        except ValueError:
            return str(path)

    def _write_task_file(self, task: dict) -> Path:
        path = self.task_file_path(task["task_id"])
        if path.parent != self.tasks_dir:
            raise ValueError("无效的任务文件路径")
        _write_json_atomic(path, task)
        return path

    def _insert_task(self, task: dict, path: Path, *, message: str = "已导入任务") -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks
                (task_id, name, json_path, config_json, status, message,
                 created_at, updated_at)
                VALUES (?, ?, ?, ?, 'idle', ?, ?, ?)
                """,
                (
                    task["task_id"], task["name"], self._json_path_for_db(path),
                    json.dumps(task, ensure_ascii=False),
                    message, task["created_at"], task["updated_at"],
                ),
            )

    def create_task(self, payload: dict, now_ms_value: int | None = None,
                    ) -> tuple[dict | None, list[str], list[str]]:
        with self._lock:
            task, errors, warnings = self.normalize_payload(
                payload, now_ms_value=now_ms_value, generate_uuid=True,
                deterministic_id=False, reject_past=True,
            )
            if errors:
                return None, errors, warnings
            assert task is not None
            if self.get_task(task["task_id"]):
                return None, ["任务 ID 已存在"], warnings
            path = self._write_task_file(task)
            self._insert_task(task, path)
            return self.get_task(task["task_id"]), [], warnings

    def update_task(self, task_id: str, payload: dict, now_ms_value: int | None = None,
                    ) -> tuple[dict | None, list[str], list[str]]:
        with self._lock:
            existing = self.get_task(task_id)
            if not existing:
                return None, ["任务不存在"], []
            if existing.get("status") in ACTIVE_STATUSES or existing.get("status") == "queued":
                return None, ["任务正在运行或等待开抢，请先停止后再修改"], []
            if existing.get("record_error"):
                return None, [existing["record_error"]], []
            task, errors, warnings = self.normalize_payload(
                payload, now_ms_value=now_ms_value, existing=existing,
                reject_past=True,
            )
            if errors:
                return None, errors, warnings
            assert task is not None
            path = self._write_task_file(task)
            with self._connect() as conn:
                conn.execute(
                    "UPDATE tasks SET name = ?, json_path = ?, config_json = ?, updated_at = ? "
                    "WHERE task_id = ?",
                    (
                        task["name"], self._json_path_for_db(path),
                        json.dumps(task, ensure_ascii=False),
                        task["updated_at"], task_id,
                    ),
                )
            return self.get_task(task_id), [], warnings

    def preview_task(self, payload: Any, source: str = "",
                     now_ms_value: int | None = None) -> dict:
        current_ms = now_ms() if now_ms_value is None else int(now_ms_value)
        task, errors, warnings = self.normalize_payload(
            payload, now_ms_value=current_ms, generate_uuid=False,
            deterministic_id=True, reject_past=False,
        )
        payload_obj = payload if isinstance(payload, dict) else {}
        info = {"exists": False, "login_state": "invalid", "cookie_count": 0}
        duplicate = False
        duplicate_of = None
        if task:
            info = self.env_info(task["env_file"])
            if info["exists"] and info["login_state"] != "logged_in":
                warnings.append("环境未登录或登录状态未知，启动前需要先登录该环境")
            duplicate_of = self.get_task(task["task_id"])["task_id"] if self.get_task(task["task_id"]) else None
            if not duplicate_of:
                duplicate_of = self._find_content_duplicate(task)
            duplicate = bool(duplicate_of)
        return {
            "source": source,
            "task_id": task.get("task_id") if task else "",
            "name": task.get("name") if task else str(payload_obj.get("name") or ""),
            "env_file": task.get("env_file") if task else str(payload_obj.get("env_file") or ""),
            "mode": task.get("mode") if task else "",
            "event_id": task.get("event_id") if task else "",
            "ticket_id": task.get("ticket_id") if task else "",
            "ticket_name": task.get("ticket_name") if task else "",
            "count": task.get("count") if task else 0,
            "purchaser_count": len(task.get("purchaser_ids", [])) if task else 0,
            "start_time_ms": task.get("start_time_ms") if task else None,
            "login_state": info.get("login_state", "invalid"),
            "duplicate": duplicate,
            "duplicate_of": duplicate_of,
            "errors": errors,
            "warnings": warnings,
            "valid": not errors,
            "can_import": not errors and not duplicate,
        }

    def import_task(self, payload: Any, source: str = "",
                    now_ms_value: int | None = None) -> dict:
        with self._lock:
            current_ms = now_ms() if now_ms_value is None else int(now_ms_value)
            task, errors, warnings = self.normalize_payload(
                payload, now_ms_value=current_ms, generate_uuid=False,
                deterministic_id=True, reject_past=False,
            )
            info = {"login_state": "invalid"}
            # If task_id can't be derived because the payload is unusable, preview_task gives a consistent row.
            if errors or task is None:
                row = self.preview_task(payload, source, current_ms)
                row.update({"imported": False, "duplicate": False})
                return row
            info = self.env_info(task["env_file"])
            if info["exists"] and info["login_state"] != "logged_in":
                warnings.append("环境未登录或登录状态未知，启动前需要先登录该环境")
            duplicate_of = self.get_task(task["task_id"])["task_id"] if self.get_task(task["task_id"]) else None
            if not duplicate_of:
                duplicate_of = self._find_content_duplicate(task)
            if duplicate_of:
                return {
                    "source": source, "task_id": task["task_id"], "name": task["name"],
                    "env_file": task["env_file"], "mode": task["mode"],
                    "event_id": task["event_id"], "ticket_id": task["ticket_id"],
                    "ticket_name": task["ticket_name"], "count": task["count"],
                    "purchaser_count": len(task["purchaser_ids"]),
                    "start_time_ms": task["start_time_ms"],
                    "login_state": info["login_state"],
                    "duplicate": True, "duplicate_of": duplicate_of, "imported": False, "valid": True,
                    "errors": [], "warnings": warnings + ["任务已存在，已跳过重复导入"],
                }
            path = self._write_task_file(task)
            self._insert_task(task, path)
            return {
                "source": source, "task_id": task["task_id"], "name": task["name"],
                "env_file": task["env_file"], "mode": task["mode"],
                "event_id": task["event_id"], "ticket_id": task["ticket_id"],
                "ticket_name": task["ticket_name"], "count": task["count"],
                "purchaser_count": len(task["purchaser_ids"]),
                "start_time_ms": task["start_time_ms"],
                "login_state": info["login_state"],
                "duplicate": False, "imported": True, "valid": True,
                "duplicate_of": None,
                "errors": [], "warnings": warnings,
            }

    def set_start_time(self, task_id: str, start_time_ms: int) -> dict | None:
        with self._lock:
            existing = self.get_task(task_id)
            if not existing:
                raise ValueError("任务不存在")
            if existing.get("status") in ACTIVE_STATUSES:
                raise ValueError("任务正在运行，不能修改")
            if existing.get("record_error"):
                raise ValueError(existing["record_error"])
            config = {
                key: value for key, value in existing.items()
                if key not in {
                    "status", "message", "process_id", "pid", "scheduled_start_ms",
                    "override_start_time_ms", "record_created_at", "record_updated_at",
                    "started_at", "ended_at", "json_path", "record_error",
                }
            }
            config["start_time_ms"] = int(start_time_ms)
            config["updated_at"] = iso_now()
            path = self._write_task_file(config)
            with self._connect() as conn:
                conn.execute(
                    "UPDATE tasks SET json_path = ?, config_json = ?, updated_at = ? "
                    "WHERE task_id = ?",
                    (
                        self._json_path_for_db(path),
                        json.dumps(config, ensure_ascii=False),
                        config["updated_at"], task_id,
                    ),
                )
            return self.get_task(task_id)

    def update_runtime(self, task_id: str, **fields: Any) -> dict | None:
        allowed = {
            "status", "message", "process_id", "pid", "scheduled_start_ms",
            "override_start_time_ms", "started_at", "ended_at",
        }
        updates = {key: value for key, value in fields.items() if key in allowed}
        if "status" in updates and updates["status"] not in VALID_STATUSES:
            raise ValueError("无效的任务状态")
        with self._lock, self._connect() as conn:
            if not self._fetch_row(task_id):
                return None
            sets = [f"{key} = ?" for key in updates]
            values = [updates[key] for key in updates]
            sets.append("updated_at = ?")
            values.append(iso_now())
            values.append(task_id)
            conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE task_id = ?", values)
        return self.get_task(task_id)

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            row = self._fetch_row(task_id)
            if not row:
                return False
            with self._connect() as conn:
                conn.execute("DELETE FROM tasks WHERE task_id = ?", (task_id,))
            try:
                path = self.task_file_path(task_id)
                if path.is_file():
                    path.unlink()
            except OSError:
                pass
            return True

    def cleanup_ended(self) -> list[str]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT task_id FROM tasks WHERE status IN ('stopped','success','error','interrupted')"
            ).fetchall()
            ids = [row["task_id"] for row in rows]
            if ids:
                placeholders = ",".join("?" for _ in ids)
                conn.execute(f"DELETE FROM tasks WHERE task_id IN ({placeholders})", ids)
            return ids

    def reset_runtime_to_idle(self, task_id: str) -> dict | None:
        return self.update_runtime(
            task_id, status="idle", message="", process_id=None, pid=None,
            scheduled_start_ms=None, override_start_time_ms=None,
            started_at=None, ended_at=None,
        )

    def read_task_log(self, task_id: str, lines: int = 120) -> str:
        task = self.get_task(task_id)
        if not task or not task.get("process_id"):
            return ""
        safe_lines = max(1, min(int(lines or 120), 1000))
        log_path = self.root / "webui" / "logs" / f"{task.get('mode', 'presale')}_{task['process_id']}.log"
        try:
            if not log_path.is_file():
                return ""
            content = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
            return "\n".join(content[-safe_lines:])
        except Exception as exc:
            return f"读取日志失败: {exc}"


_store_singleton: TaskStore | None = None
_store_lock = threading.Lock()


def get_task_store() -> TaskStore:
    global _store_singleton
    with _store_lock:
        if _store_singleton is None:
            _store_singleton = TaskStore()
        return _store_singleton
