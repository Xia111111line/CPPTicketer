"""Upgrade the legacy task board without altering reusable JSON definitions."""
from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path

DB_VERSION = 1

_ADDITIONS = {
    "completed_count": "INTEGER NOT NULL DEFAULT 0",
    "target_count": "INTEGER NOT NULL DEFAULT 1",
    "end_reason": "TEXT NOT NULL DEFAULT ''",
    "json_pending": "INTEGER NOT NULL DEFAULT 0",
    "revision": "INTEGER NOT NULL DEFAULT 0",
}


def target_count(config: dict) -> int:
    if config.get(f"{config.get('mode')}_mode") == "split":
        return int(config["count"])
    return 1


def _backup(conn: sqlite3.Connection, path: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    destination = path.with_name(f"{path.name}.{stamp}.bak")
    with closing(sqlite3.connect(str(destination))) as backup:
        conn.backup(backup)
        if backup.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise RuntimeError("任务数据库备份校验失败，已取消升级")
        if (backup.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]
                != conn.execute("SELECT COUNT(*) FROM tasks").fetchone()[0]):
            raise RuntimeError("任务数据库备份记录数不一致，已取消升级")
    return destination


def initialize(path: Path) -> Path | None:
    with closing(sqlite3.connect(str(path), timeout=10)) as conn:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version > DB_VERSION:
            raise RuntimeError("任务数据库版本更高，请升级程序")
        columns = {r[1] for r in conn.execute("PRAGMA table_info(tasks)")}
        backup = None
        if columns and version < DB_VERSION:
            backup = _backup(conn, path)
        conn.execute("PRAGMA journal_mode=WAL")
        if version == DB_VERSION:
            return None
        with conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("PRAGMA user_version").fetchone()[0] == DB_VERSION:
                return backup
            conn.execute("""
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
            """)
            for name, definition in _ADDITIONS.items():
                if name not in columns:
                    conn.execute(f"ALTER TABLE tasks ADD COLUMN {name} {definition}")
            if columns and "target_count" not in columns:
                for task_id, raw, status in conn.execute("SELECT task_id, config_json, status FROM tasks"):
                    try:
                        target = target_count(json.loads(raw))
                    except (TypeError, ValueError, KeyError, AttributeError):
                        continue
                    # Older workers only logged per-order successes. A split
                    # order's last outcome cannot be inferred from those logs.
                    uncertain = status == "success" and target > 1
                    conn.execute(
                        "UPDATE tasks SET target_count=?, completed_count=?, status=? WHERE task_id=?",
                        (target, int(status == "success" and not uncertain),
                         "needs_review" if uncertain else status, task_id),
                    )
                    if uncertain:
                        conn.execute(
                            "UPDATE tasks SET message=?, end_reason=? WHERE task_id=?",
                            ("旧版分单任务结果待核对", "legacy_split", task_id),
                        )
            conn.execute("CREATE INDEX IF NOT EXISTS tasks_status ON tasks(status, scheduled_start_ms)")
            conn.execute(f"PRAGMA user_version={DB_VERSION}")
        return backup
