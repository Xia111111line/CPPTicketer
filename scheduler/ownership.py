"""Only one scheduler may manage a data directory, including after a restart."""
from __future__ import annotations

import sys
from typing import BinaryIO
from pathlib import Path


class SchedulerLock:
    def __init__(self, directory: Path):
        self.path = directory / "task_scheduler.lock"
        self._file: BinaryIO | None = None

    def acquire(self) -> None:
        if self._file is not None:
            return
        handle = self.path.open("a+b")
        try:
            if sys.platform == "win32":
                import msvcrt

                if not handle.tell():
                    handle.write(b"\0")
                    handle.flush()
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            handle.close()
            raise RuntimeError("无法独占任务数据目录，请检查权限或关闭其他 WebUI 实例") from exc
        self._file = handle

    def release(self) -> None:
        # Leave the file in place. Unlinking it can let a third process lock a
        # different inode while an existing process still owns the old one.
        if self._file is not None:
            self._file.close()
            self._file = None
