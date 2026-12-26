"""Persistent, reusable CPP ticket task definitions and runtime records."""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from infrastructure.logs import read_tail, redact
from infrastructure.storage import atomic_json as _write_json_atomic
from scheduler.definitions import (
    TASK_ID_RE, VALID_MODES, content_key, iso_now, normalize_task, now_ms, task_config,
)
from scheduler.schema import initialize, target_count
from services.privacy import login_state
from webui.security import ENV_FILENAME_RE, PROJECT_ROOT

logger = logging.getLogger(__name__)
READY_STATES = {"stored", "verified", "logged_in"}
ACTIVE_STATUSES = {"starting", "waiting", "running", "stopping"}
ENDED_STATUSES = ("stopped", "success", "error")
CONFIRM_STATUSES = {"success", "interrupted", "needs_review", "partial_success"}
VALID_STATUSES = ACTIVE_STATUSES | set(ENDED_STATUSES) | CONFIRM_STATUSES | {"idle", "queued"}


class TaskStore:
    """A small SQLite-backed store plus reusable task JSON files under tasks/."""

    def __init__(self, root: str | Path | None = None,
                 tasks_dir: str | Path | None = None,
                 db_path: str | Path | None = None, *, clock=None):
        self.root = Path(root or PROJECT_ROOT).resolve()
        self.tasks_dir = Path(tasks_dir or (self.root / "tasks")).resolve()
        self.db_path = Path(db_path or (self.root / "config" / "task_board.sqlite3")).resolve()
        self._lock = threading.RLock()
        self.tasks_dir.mkdir(parents=True, exist_ok=True)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.clock = clock or now_ms
        self.backup_path = initialize(self.db_path)
        self._changes = threading.Condition()
        self._generation = 0
        self._env_cache: dict[str, tuple[tuple[int, int, int], dict]] = {}

    @property
    def generation(self):
        with self._changes:
            return self._generation

    def wait_for_change(self, previous: int, timeout: float = 15) -> int:
        with self._changes:
            self._changes.wait_for(lambda: self._generation != previous, timeout)
            return self._generation

    # ------------------------------------------------------------------ database
    @contextmanager
    def _connect(self):
        conn = sqlite3.connect(str(self.db_path), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        try:
            yield conn
            conn.commit()
            if conn.total_changes:
                with self._changes:
                    self._generation += 1
                    self._changes.notify_all()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _row_to_task(row: sqlite3.Row) -> dict:
        try:
            config = json.loads(row["config_json"])
            if not isinstance(config, dict):
                raise ValueError("task config is not an object")
            config = task_config(config)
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
            "completed_count": row["completed_count"],
            "target_count": row["target_count"],
            "end_reason": row["end_reason"],
            "json_pending": bool(row["json_pending"]),
            "revision": row["revision"],
            "message": redact(row["message"] or ""),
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

    def list_tasks(self, statuses=None) -> list[dict]:
        query, params = "SELECT * FROM tasks", ()
        if statuses:
            params = tuple(statuses)
            query += " WHERE status IN (" + ",".join("?" for _ in params) + ")"
        with self._connect() as conn:
            rows = conn.execute(query + " ORDER BY created_at, task_id", params).fetchall()
        return [self._row_to_task(row) for row in rows]

    def get_task(self, task_id: str) -> dict | None:
        if not task_id:
            return None
        row = self._fetch_row(str(task_id))
        return self._row_to_task(row) if row else None

    # ------------------------------------------------------------------ env info
    def _env_path(self, env_file: str) -> Path:
        if not isinstance(env_file, str) or not ENV_FILENAME_RE.fullmatch(env_file):
            raise ValueError("无效的环境文件名")
        path = self.root / env_file
        if path.is_symlink() or path.resolve().parent != self.root:
            raise ValueError("无效的环境文件名")
        return path

    def env_info(self, env_file: str) -> dict:
        try:
            path = self._env_path(env_file)
            stat = path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size, stat.st_ino)
            with self._lock:
                cached = self._env_cache.get(env_file)
                if cached and stamp == cached[0]:
                    return dict(cached[1])
            with open(path, "r", encoding="utf-8") as handle:
                env = json.load(handle)
            if not isinstance(env, dict):
                raise ValueError("环境文件不是对象")
            cookie = env["cookie"] if isinstance(env.get("cookie"), dict) else {}
            info = {
                "exists": True,
                "login_state": login_state(env),
                "cookie_count": len(cookie),
                "updated_at_ms": stat.st_mtime_ns // 1_000_000,
                "error": "",
            }
            with self._lock:
                self._env_cache[env_file] = (stamp, info)
            return dict(info)
        except FileNotFoundError:
            return {"exists": False, "login_state": "missing", "cookie_count": 0,
                    "updated_at_ms": None, "error": "环境文件不存在"}
        except (OSError, ValueError):
            return {"exists": False, "login_state": "invalid", "cookie_count": 0,
                    "updated_at_ms": None, "error": "环境文件不可用"}

    def normalize_payload(self, payload, *, now_ms_value=None, **options):
        return normalize_task(
            payload, env_path=self._env_path,
            current_ms=self.clock() if now_ms_value is None else int(now_ms_value),
            **options,
        )

    # ------------------------------------------------------------------ file and CRUD
    def task_file_path(self, task_id: str) -> Path:
        if not TASK_ID_RE.fullmatch(str(task_id)):
            raise ValueError("无效的任务 ID")
        path = self.tasks_dir / f"{task_id}.json"
        if path.is_symlink() or path.resolve().parent != self.tasks_dir:
            raise ValueError("任务文件路径无效")
        return path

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

    def _sync_json(self, task: dict) -> bool:
        # A failed or interrupted export must never roll back the durable task.
        config = task_config(task)
        try:
            self._write_task_file(config)
            with self._connect() as conn:
                changed = conn.execute(
                    "UPDATE tasks SET json_pending=0 WHERE task_id=?", (task["task_id"],),
                ).rowcount
            return bool(changed)
        except (OSError, ValueError, sqlite3.Error):
            logger.warning("任务 JSON 暂未同步，稍后可重新生成 %s", task["task_id"])
            return False

    def regenerate(self, task_id: str) -> bool:
        with self._lock:
            task = self.get_task(task_id)
            if not task or task.get("record_error"):
                raise ValueError("任务不存在或配置损坏")
            with self._connect() as conn:
                conn.execute("UPDATE tasks SET json_pending=1 WHERE task_id=?", (task_id,))
            return self._sync_json(task)

    def _save(self, task: dict, *, new: bool, message: str = "") -> dict:
        path = self._json_path_for_db(self.task_file_path(task["task_id"]))
        params = (
            task["name"], path, json.dumps(task, ensure_ascii=False), target_count(task),
            task["updated_at"], task["task_id"],
        )
        with self._connect() as conn:
            if new:
                conn.execute(
                    "INSERT INTO tasks (name, json_path, config_json, target_count, updated_at, "
                    "task_id, message, created_at, json_pending) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1)",
                    params + (message, task["created_at"]),
                )
            else:
                conn.execute(
                    "UPDATE tasks SET name=?, json_path=?, config_json=?, "
                    "target_count=CASE WHEN status='idle' THEN ? ELSE target_count END, updated_at=?, "
                    "json_pending=1, revision=revision+1 WHERE task_id=?", params,
                )
        self._sync_json(task)
        saved = self.get_task(task["task_id"])
        if saved is None:
            raise ValueError("任务记录已被移除")
        return saved

    def create_task(self, payload: dict, now_ms_value: int | None = None,
                    ) -> tuple[dict | None, list[str], list[str]]:
        with self._lock:
            task, errors, warnings = self.normalize_payload(
                payload, now_ms_value=now_ms_value, generate_uuid=True,
                reject_past=True,
            )
            if errors:
                return None, errors, warnings
            assert task is not None
            if self.get_task(task["task_id"]):
                return None, ["任务 ID 已存在"], warnings
            saved = self._save(task, new=True, message="已创建任务")
            if saved["json_pending"]:
                warnings.append("任务已保存，JSON 文件写入失败，请重新生成")
            return saved, [], warnings

    def update_task(self, task_id: str, payload: dict, now_ms_value: int | None = None,
                    ) -> tuple[dict | None, list[str], list[str]]:
        with self._lock:
            existing = self.get_task(task_id)
            if not existing:
                return None, ["任务不存在"], []
            if "expected_revision" in payload and (
                type(payload["expected_revision"]) is not int
                or payload["expected_revision"] != existing["revision"]
            ):
                return None, ["任务已变化，请刷新后重新编辑"], []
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
            saved = self._save(task, new=False)
            if saved["json_pending"]:
                warnings.append("任务已保存，JSON 文件写入失败，请重新生成")
            return saved, [], warnings

    def import_index(self) -> tuple[set, dict]:
        tasks = self.list_tasks()
        return ({task["task_id"] for task in tasks},
                {content_key(task): task["task_id"] for task in tasks
                 if not task.get("record_error")})

    def _import(self, payload: Any, source: str, now_ms_value, index, save: bool) -> dict:
        task, errors, warnings = self.normalize_payload(
            payload, now_ms_value=now_ms_value, generate_uuid=False,
            reject_past=False,
        )
        task = task or {}
        duplicate_of = None
        info = self.env_info(task.get("env_file", ""))
        pending = imported = False
        if task:
            if info["exists"] and info["login_state"] not in READY_STATES:
                warnings.append("环境未登录或登录状态未知，启动前需要先登录该环境")
            if not errors:
                seen_ids, seen_keys = index if index is not None else self.import_index()
                key = content_key(task)
                task_id = task["task_id"]
                duplicate_of = task_id if task_id in seen_ids else seen_keys.get(key)
                if duplicate_of:
                    warnings.append("任务已存在，已跳过重复导入")
                else:
                    if save:
                        saved = self._save(task, new=True, message="已导入任务")
                        pending = saved["json_pending"]
                        imported = True
                        if pending:
                            warnings.append("任务已保存，JSON 文件写入失败，请重新生成")
                    seen_ids.add(task_id)
                    seen_keys[key] = task_id
        return {
            "source": source, "task_id": task.get("task_id", ""),
            "name": task.get("name", ""), "env_file": task.get("env_file", ""),
            "mode": task.get("mode", ""), "event_id": task.get("event_id", ""),
            "ticket_id": task.get("ticket_id", ""), "ticket_name": task.get("ticket_name", ""),
            "count": task.get("count", 0), "purchaser_count": len(task.get("purchaser_ids", [])),
            "start_time_ms": task.get("start_time_ms"), "login_state": info["login_state"],
            "duplicate": bool(duplicate_of), "duplicate_of": duplicate_of, "imported": imported,
            "errors": errors, "warnings": warnings, "valid": not errors,
            "can_import": not errors and not duplicate_of and not imported, "json_pending": pending,
        }

    def preview_task(self, payload: Any, source: str = "", now_ms_value=None, *, index=None) -> dict:
        return self._import(payload, source, now_ms_value, index, False)

    def import_task(self, payload: Any, source: str = "", now_ms_value=None, *, index=None) -> dict:
        with self._lock:
            return self._import(payload, source, now_ms_value, index, True)

    def import_batch(self, entries, *, save):
        with self._lock:
            index = self.import_index()
            current = self.clock()
            result = []
            for source, payload, error in entries:
                try:
                    item = self._import(payload, source, current, index, save)
                except (OSError, ValueError, sqlite3.Error):
                    item = self._import(None, source, current, index, False)
                    error = "任务无法保存，请检查任务文件名及目录权限"
                if error:
                    item.update(errors=[error], valid=False, can_import=False)
                result.append(item)
            return result

    def set_start_time(self, task_id: str, start_time_ms: int, *, expected_revision=None) -> dict:
        with self._lock:
            existing = self.get_task(task_id)
            if not existing:
                raise ValueError("任务不存在")
            if expected_revision is not None and existing["revision"] != expected_revision:
                raise ValueError("任务已变化，请重新核对")
            if existing.get("status") in ACTIVE_STATUSES:
                raise ValueError("任务正在运行，不能修改")
            if existing.get("record_error"):
                raise ValueError(existing["record_error"])
            config = task_config(existing)
            config["start_time_ms"] = int(start_time_ms)
            config["updated_at"] = iso_now()
            return self._save(config, new=False)

    def update_runtime(self, task_id: str, *, expected: dict | None = None, **fields) -> dict | None:
        allowed = {
            "status", "message", "process_id", "pid", "scheduled_start_ms",
            "override_start_time_ms", "started_at", "ended_at", "completed_count",
            "target_count", "end_reason",
        }
        if fields.keys() - allowed:
            raise ValueError("无效的任务运行字段")
        if "status" in fields and fields["status"] not in VALID_STATUSES:
            raise ValueError("无效的任务状态")
        assignments = [f"{key} = ?" for key in fields]
        assignments += ["updated_at = ?", "revision = revision + 1"]
        values = [*fields.values(), iso_now(), task_id]
        condition = "task_id=?"
        if expected is not None:
            condition += " AND status=? AND revision=?"
            values.extend((expected["status"], expected["revision"]))
        with self._lock:
            with self._connect() as conn:
                cursor = conn.execute(
                    f"UPDATE tasks SET {', '.join(assignments)} WHERE {condition}", values,
                )
                if cursor.rowcount != 1:
                    return None
            return self.get_task(task_id)

    def delete_task(self, task_id: str) -> bool:
        with self._lock:
            path = self.task_file_path(task_id)
            with self._connect() as conn:
                cursor = conn.execute(
                    "DELETE FROM tasks WHERE task_id=? AND status NOT IN "
                    "('queued','starting','waiting','running','stopping')", (task_id,),
                )
                if cursor.rowcount != 1:
                    return False
                path.unlink(missing_ok=True)
            return True

    def cleanup_ended(self) -> list[str]:
        with self._lock, self._connect() as conn:
            placeholders = ",".join("?" for _ in ENDED_STATUSES)
            rows = conn.execute(
                f"SELECT task_id FROM tasks WHERE json_pending=0 AND status IN ({placeholders})",
                ENDED_STATUSES,
            ).fetchall()
            conn.execute(f"DELETE FROM tasks WHERE json_pending=0 AND status IN ({placeholders})",
                         ENDED_STATUSES)
            return [row["task_id"] for row in rows]

    def read_task_log(self, task_id: str, lines: int = 120) -> str:
        task = self.get_task(task_id)
        if not task or task.get("mode") not in VALID_MODES:
            return ""
        process_id = task.get("process_id")
        if not process_id or not re.fullmatch(r"[A-Za-z0-9_-]+", process_id):
            return ""
        path = self.root / "webui" / "logs" / f"{task['mode']}_{process_id}.log"
        return read_tail(path, lines=lines)


_store_singleton: TaskStore | None = None
_store_lock = threading.Lock()


def get_task_store() -> TaskStore:
    global _store_singleton
    with _store_lock:
        if _store_singleton is None:
            _store_singleton = TaskStore()
        return _store_singleton
