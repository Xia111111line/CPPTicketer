"""Local, offline backup and restore for the existing data layout."""
import argparse
import json
import os
import re
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import datetime
from pathlib import Path
from zipfile import ZipFile, ZIP_DEFLATED

from scheduler.ownership import SchedulerLock
from scheduler.schema import DB_VERSION

ROOT = Path(__file__).resolve().parents[1]
ALLOWED = re.compile(r"(?:environment_[a-zA-Z0-9_-]+\.json|config/(?:global_config\.json|task_board\.sqlite3)|tasks/[a-zA-Z0-9_-]{4,80}\.json)")
DB = "config/task_board.sqlite3"


@contextmanager
def offline(root):
    folder = root / "config"
    folder.mkdir(parents=True, exist_ok=True)
    lock = SchedulerLock(folder)
    lock.acquire()
    try:
        yield
    finally:
        lock.release()


def validate_db(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as conn:
        if (conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok"
                or conn.execute("PRAGMA user_version").fetchone()[0] > DB_VERSION):
            raise ValueError("备份数据库不可用或版本过高")
        conn.execute("SELECT task_id,status,config_json FROM tasks LIMIT 1")


def snapshot(root):
    backups = root / "backups"
    backups.mkdir(exist_ok=True)
    output = backups / datetime.now().strftime("cpp-%Y%m%d-%H%M%S-%f.zip")
    with tempfile.TemporaryDirectory(dir=backups) as tmp:
        archive = Path(tmp) / "snapshot.zip"
        files = [*root.glob("environment_*.json"), *(root / "tasks").glob("*.json"),
                 root / "config/global_config.json", root / DB]
        with ZipFile(archive, "x", ZIP_DEFLATED) as z:
            for path in files:
                name = path.relative_to(root).as_posix()
                if not ALLOWED.fullmatch(name) or not path.is_file():
                    continue
                if path.is_symlink() or not path.resolve().is_relative_to(root):
                    raise ValueError("不支持指向外部的文件")
                if name == DB:
                    backup = Path(tmp) / "board.db"
                    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as src, \
                            closing(sqlite3.connect(backup)) as dest:
                        src.backup(dest)
                    validate_db(backup)
                    z.write(backup, name)
                else:
                    z.write(path, name)
        with ZipFile(archive) as z:
            if z.testzip():
                raise ValueError("备份读取校验失败")
        os.replace(archive, output)
    return output


def restore(root, source, *, apply=False):
    """Validate every entry before writing anything. Retain a rollback copy on disk."""
    with tempfile.TemporaryDirectory(dir=root / "config") as tmp, ZipFile(source) as z:
        stage = Path(tmp)
        entries = {}
        size = 0
        for entry in z.infolist():
            name = entry.filename
            size += entry.file_size
            if (not ALLOWED.fullmatch(name) or name.casefold() in entries
                    or size > 256 * 1024 * 1024 or len(entries) >= 10000):
                raise ValueError("备份包含未知、重复或超限文件")
            path = root / name
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError("不支持指向外部的文件")
            staged = stage / name
            staged.parent.mkdir(exist_ok=True)
            staged.write_bytes(z.read(entry))
            if name == DB:
                validate_db(staged)
                with closing(sqlite3.connect(staged)) as conn, conn:
                    conn.execute("""UPDATE tasks SET status='interrupted', pid=NULL, process_id=NULL,
                        message='从备份恢复，请核对订单后再启动'
                        WHERE status IN ('queued','starting','running','waiting','stopping')""")
            elif not isinstance(json.loads(staged.read_text(encoding="utf-8-sig")), dict):
                raise ValueError("备份 JSON 文件无效")
            entries[name.casefold()] = (staged, path)
        if not entries:
            raise ValueError("备份为空")
        if not apply:
            return len(entries), None
        rollback = snapshot(root)
        replaced = []
        try:
            for staged, path in entries.values():
                path.parent.mkdir(parents=True, exist_ok=True)
                if path == root / DB:
                    # SQLite's backup API also handles pre-existing WAL sidecars.
                    with closing(sqlite3.connect(staged)) as src, closing(sqlite3.connect(path)) as dest:
                        src.backup(dest)
                    validate_db(path)
                else:
                    os.replace(staged, path)
                replaced.append(path)
        except Exception as exc:
            raise RuntimeError(f"恢复中断，已更新 {len(replaced)} 项，恢复前备份在 {rollback}") from exc
        return len(entries), rollback


def main():
    parser = argparse.ArgumentParser(description="本地配置和任务备份，运行前请停止服务及终端任务")
    parser.add_argument("archive", nargs="?", type=Path, help="提供 ZIP 时默认仅检查内容")
    parser.add_argument("--apply", action="store_true", help="先备份，再覆盖同名文件并暂停恢复的任务")
    args = parser.parse_args()
    with offline(ROOT):
        if not args.archive:
            print("备份含账号凭据，请勿分享。", snapshot(ROOT))
        else:
            count, rollback = restore(ROOT, args.archive, apply=args.apply)
            print(f"恢复 {count} 项，原数据备份在 {rollback}" if rollback else f"校验通过，共 {count} 项，未覆盖数据")


if __name__ == "__main__":
    main()
