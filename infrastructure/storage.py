"""Replace complete JSON files, never truncate a live account file."""
import json
import os
import tempfile
import threading
from pathlib import Path

json_lock = threading.RLock()


def atomic_json(path, data, *, exclusive=False):
    target = Path(path)
    with json_lock:
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, mode="w", encoding="utf-8",
                                         delete=False, suffix=".tmp") as out:
            tmp = Path(out.name)
            try:
                json.dump(data, out, ensure_ascii=False, indent=2, allow_nan=False)
                out.write("\n")
                out.flush()
                os.fsync(out.fileno())
            except BaseException:
                out.close()
                tmp.unlink(missing_ok=True)
                raise
        try:
            if exclusive:
                if os.name == "nt":
                    os.rename(tmp, target)  # Windows rename never replaces an existing file
                else:
                    os.link(tmp, target)  # POSIX rename would overwrite another creator
            else:
                os.replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)


def update_json(path, changes: dict):
    """Merge only changed fields under the same lock used by Flask requests."""
    with json_lock:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for key, value in changes.items():
            if value is None:
                data.pop(key, None)
            else:
                data[key] = value
        atomic_json(path, data)
        return data
