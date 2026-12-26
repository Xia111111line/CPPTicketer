"""Bounded, privacy-filtered local logs. Old log files also pass through the filter."""
import hmac
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import re
import secrets
import time

ROOT = Path(__file__).resolve().parents[1]
_MAX_BYTES = 1024 * 1024
_CURSOR_KEY = secrets.token_bytes(32)
_PRIVATE = re.compile(
    r"(?i)(?:订单信息|支付链接|购买人ID|配置|验证码|身份证|手机号|token|cookie|password|authorization|"
    r"purchaser_ids?|idcard|mobile|phone|order_?info|pay_?url|api_key|secret|JSESSIONID)"
    r"""["']?\s*[:=：]"""
)
_URL = re.compile(r"(?i)\b(?:https?|socks5h?)://\S+")
_NUMBER = re.compile(r"(?<!\d)\d{10,19}[xX]?(?!\d)")


def redact(text):
    def clean(line):
        match = _PRIVATE.search(line)
        if match:
            line = line[:match.start()] + "[敏感字段已隐藏]"
        return _NUMBER.sub("****", _URL.sub("[链接已隐藏]", line))
    return "\n".join(clean(line) for line in str(text).splitlines())


def prune_logs(root=ROOT, days=7):
    cutoff = time.time() - days * 86400
    for path in (Path(root) / "webui" / "logs").glob("*.log*"):
        if not re.fullmatch(r"(?:presale|resale)_[\w-]+\.log(?:\.[12])?", path.name):
            continue
        try:
            if path.is_file() and path.stat().st_mtime < cutoff:
                path.unlink()
        except OSError:
            logging.getLogger(__name__).warning("旧日志清理失败")


def worker_logger(mode, process_id, root=None):
    if mode not in ("presale", "resale") or not re.fullmatch(r"[\w-]+", str(process_id)):
        raise ValueError("无效的日志标识")
    folder = Path(root or ROOT) / "webui" / "logs"
    folder.mkdir(parents=True, exist_ok=True)
    logger = logging.Logger(f"worker.{mode}.{process_id}", level=logging.INFO)
    handler = RotatingFileHandler(folder / f"{mode}_{process_id}.log", maxBytes=_MAX_BYTES,
                                  backupCount=2, encoding="utf-8", delay=True)
    handler.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] %(message)s",
                                           "%Y-%m-%d %H:%M:%S"))
    logger.addHandler(handler)

    def log(message, level=None):
        safe = redact(message).replace("\n", " ")[:1000]
        if level is None:
            level = "ERROR" if re.search("异常|错误|失败", safe) else (
                "WARNING" if re.search("核对|警告|部分成功", safe) else "INFO")
        logger.log(getattr(logging, str(level).upper(), logging.INFO), "%s", safe)
    setattr(log, "close", handler.close)
    return log


def _tail_bytes(stream, end, count):
    pos = end
    parts = []
    breaks = 0
    lower = max(0, pos - _MAX_BYTES)
    while pos > lower and breaks <= count:
        size = min(pos - lower, 8192)
        pos -= size
        stream.seek(pos)
        block = stream.read(size)
        parts.append(block)
        breaks += block.count(b"\n")
    data = b"".join(reversed(parts))
    return data.partition(b"\n")[2] if pos else data


def _render(data, count):
    rows = data.decode("utf-8", errors="replace").splitlines()
    return redact("\n".join(rows[-count:]))


def read_tail(path, lines=120):
    """Read a bounded tail backwards in blocks, discarding any truncated first line."""
    count = min(1000, max(1, int(lines)))
    path = Path(path)
    if path.is_symlink():
        return ""
    try:
        with path.open("rb") as stream:
            return _render(_tail_bytes(stream, stream.seek(0, 2), count), count)
    except FileNotFoundError:
        return ""


def _cursor(stream, stat, offset):
    """Bind the boundary to this file and a short prefix/suffix to catch truncate-and-refill."""
    size = min(offset, 128)
    stream.seek(0)
    head = stream.read(size)
    stream.seek(offset - size)
    tail = stream.read(size)
    if offset and (len(tail) != size or not tail.endswith(b"\n")):
        return None
    identity = f"{stream.name}:{stat.st_dev}:{stat.st_ino}:{offset}:".encode()
    signature = hmac.digest(_CURSOR_KEY, identity + head + tail, "sha256").hex()
    return f"{offset}.{signature}"


def read_log_page(root, mode, process_id, lines=120, cursor=None):
    """Read only complete records. On rotation, stale or untrusted cursors, resend a safe tail."""
    empty = {"logs": "", "reset": True, "cursor": None}
    if (mode not in ("presale", "resale") or not isinstance(process_id, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", process_id)):
        return empty
    path = Path(root) / "webui" / "logs" / f"{mode}_{process_id}.log"
    if path.is_symlink():
        return empty
    count = min(500, max(1, int(lines)))
    try:
        with path.open("rb") as stream:
            stat = os.fstat(stream.fileno())
            end = stat.st_size
            match = re.fullmatch(r"([0-9]{1,20})\.[a-f0-9]{64}", cursor or "")
            offset = int(match[1]) if match else -1
            valid = (0 <= offset <= end and end - offset <= _MAX_BYTES and
                     hmac.compare_digest(_cursor(stream, stat, offset) or "", cursor))
            if valid:
                if offset == end:
                    return {"logs": "", "reset": False, "cursor": cursor}
                stream.seek(offset)
                data = stream.read(end - offset)
                # Check again in case the file was replaced in place during the read.
                valid = len(data) == end - offset and _cursor(stream, stat, offset) == cursor
            if not valid:
                data = _tail_bytes(stream, end, count)
            if os.fstat(stream.fileno()).st_size < end:
                return empty
            # Hold an unfinished UTF-8 sequence or credential until the entire line arrives.
            boundary = data.rfind(b"\n") + 1
            next_offset = offset if valid else 0
            if boundary:
                next_offset = end - len(data) + boundary
            return {"logs": _render(data[:boundary], count), "reset": not valid,
                    "cursor": _cursor(stream, stat, next_offset)}
    except FileNotFoundError:
        return empty
