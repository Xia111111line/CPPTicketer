"""Diagnostics without importing the Flask app or starting the scheduler."""
import importlib.util
import socket
import sqlite3
import sys
import tempfile
from contextlib import closing
from pathlib import Path


def check(root: Path, host: str, port: int):
    if sys.version_info < (3, 11):
        raise RuntimeError("请使用 Python 3.11 或以上版本")
    if host not in ("localhost", "127.0.0.1", "::1") or not 1 <= port <= 65535:
        raise ValueError("请使用本机地址和有效端口")
    dependencies = ("flask", "werkzeug", "requests", "curl_cffi", "rich",
                    "utils.config", "utils.config.global_config", "core.orders", "services.orders")
    missing = [name for name in dependencies if importlib.util.find_spec(name) is None]
    if missing:
        raise RuntimeError("缺少依赖或项目文件：" + ", ".join(missing))
    with socket.socket(socket.AF_INET6 if host == "::1" else socket.AF_INET) as sock:
        try:
            sock.bind((host, port))
        except OSError as exc:
            raise RuntimeError(f"无法使用端口 {port}，请关闭已有服务或更换端口") from exc
    for folder in (root, root / "config", root / "tasks", root / "webui" / "logs"):
        folder.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryFile(dir=folder) as handle:
            handle.write(b"ok")
    for db in ("task_board.sqlite3", "order_guard.sqlite3"):
        path = root / "config" / db
        if path.is_file():
            try:
                with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
                    if conn.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                        raise RuntimeError(f"{db} 自检未通过，请先恢复备份")
            except sqlite3.Error as exc:
                raise RuntimeError(f"{db} 无法读取，请检查权限和备份") from exc
