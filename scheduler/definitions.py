"""Validation and serialization for reusable, non-secret task JSON files."""
from __future__ import annotations

import hashlib
import json
import math
import re
import time
import uuid
from datetime import datetime, timezone
from typing import Any

from core.orders import InvalidOrder, OrderRequest

SCHEMA_VERSION = 1
TASK_ID_RE = re.compile(r"^[A-Za-z0-9_-]{4,80}$")
VALID_MODES = {"presale", "resale"}
VALID_ORDER_MODES = {"merge", "split"}

CONFIG_KEYS = (
    "schema_version", "task_id", "name", "env_file", "mode", "event_id",
    "ticket_id", "ticket_name", "purchaser_ids", "count", "start_time_ms",
    "time_offset", "delay", "burst_delay", "refresh_delay", "order_delay",
    "max_order_attempts", "presale_mode", "resale_mode", "aggressive_mode",
    "aggressive_delay", "aggressive_count", "debug_mode", "use_global_proxy",
    "created_at", "updated_at",
)


def task_config(task: dict) -> dict:
    return {key: task[key] for key in CONFIG_KEYS if key in task}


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
    except (TypeError, ValueError, OverflowError):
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
    if isinstance(value, bool) or (isinstance(value, float) and not value.is_integer()):
        errors.append(f"{label}必须是整数")
        return default
    try:
        result = int(value)
    except (TypeError, ValueError, OverflowError):
        errors.append(f"{label}必须是整数")
        return default
    if minimum is not None and result < minimum:
        errors.append(f"{label}不能小于 {minimum}")
        return default
    if maximum is not None and result > maximum:
        errors.append(f"{label}不能大于 {maximum}")
        return default
    return result


def content_key(task: dict) -> str:
    """Compare the inputs that affect execution, excluding display-only metadata."""
    keys = (
        "env_file", "mode", "event_id", "ticket_id", "purchaser_ids", "count",
        "start_time_ms", "time_offset", "delay", "refresh_delay", "order_delay",
        "max_order_attempts", "presale_mode", "resale_mode", "use_global_proxy",
    )
    inputs = {key: task.get(key) for key in keys}
    return hashlib.sha256(json.dumps(inputs, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _task_id(task, supplied, existing, generate_uuid, warnings):
    if existing:
        return existing["task_id"]
    if supplied:
        if TASK_ID_RE.fullmatch(supplied):
            return supplied
        warnings.append("task_id 包含非法字符，已重新生成")
    return "t_" + (uuid.uuid4().hex[:12] if generate_uuid else content_key(task)[:12])


def _order_mode(payload, name, errors):
    value = str(payload.get(name) or payload.get("order_mode") or "merge").strip().lower()
    value = {"separate": "split", "combined": "merge"}.get(value, value)
    if value not in VALID_ORDER_MODES:
        errors.append(f"{name} 必须是 merge 或 split")
    return value


def normalize_task(payload, *, env_path, current_ms, existing=None, generate_uuid=False,
                   reject_past=False) -> tuple[dict | None, list[str], list[str]]:
    errors, warnings = [], []
    if not isinstance(payload, dict):
        return None, ["任务 JSON 必须是对象"], []
    version = payload.get("schema_version", SCHEMA_VERSION)
    if type(version) is not int or version != SCHEMA_VERSION:
        errors.append("不支持的 schema_version，请使用版本 1")
    env_file = str(payload.get("env_file") or "").strip()
    try:
        if not env_path(env_file).is_file():
            errors.append("env_file 对应的环境文件不存在")
    except (ValueError, OSError):
        errors.append("环境文件名无效")
    mode = str(payload.get("mode") or "").strip().lower()
    if mode not in VALID_MODES:
        errors.append("mode 必须是 presale 或 resale")
    ticket_id = str(payload.get("ticket_id") or "").strip()
    event_id = str(payload.get("event_id") or "").strip()
    if not event_id:
        if reject_past:
            errors.append("请填写活动 ID，以便提交前核对票种")
        else:
            warnings.append("旧版任务缺少活动 ID，请在启动前编辑补全")

    raw_ids = payload.get("purchaser_ids", [])
    if isinstance(raw_ids, str):
        raw_ids = [s for s in re.split(r"[,，\s]+", raw_ids.strip()) if s]
    purchaser_ids = []
    default_count = len(raw_ids) if isinstance(raw_ids, (tuple, list)) else 1
    count = _as_int(payload.get("count", default_count), default_count, "购买数量", errors, 1, 200)
    presale_mode = _order_mode(payload, "presale_mode", errors)
    resale_mode = _order_mode(payload, "resale_mode", errors)
    use_proxy = _as_bool(payload.get("use_global_proxy"), True)
    try:
        order = OrderRequest.parse({
            "env_file": env_file, "event_id": event_id, "ticket_id": ticket_id,
            "count": count, "purchaser_ids": raw_ids, "use_proxy": use_proxy,
            "order_mode": presale_mode if mode == "presale" else resale_mode,
        }, allow_missing_event=True)
        purchaser_ids = list(order.purchaser_ids)
    except InvalidOrder as exc:
        errors.append(str(exc))

    start_time_ms = None
    raw_start = payload.get("start_time_ms")
    if raw_start not in (None, ""):
        start_time_ms = _as_int(raw_start, 0, "抢票时间", errors, 1, 253402214399000)
        if start_time_ms and start_time_ms <= current_ms:
            if reject_past:
                errors.append("抢票时间必须晚于当前时间")
            else:
                warnings.append("抢票时间已经过去，启动前请重新选择时间")

    ticket_name = str(payload.get("ticket_name") or "").strip()[:160]
    default_name = f"{'预售' if mode == 'presale' else '回流'} {ticket_name or ticket_id or '任务'}"
    created = (existing or {}).get("created_at") or payload.get("created_at") or iso_now()
    task = {
        "schema_version": SCHEMA_VERSION,
        "name": (str(payload.get("name") or "").strip() or default_name)[:80],
        "env_file": env_file, "mode": mode, "event_id": event_id,
        "ticket_id": ticket_id, "ticket_name": ticket_name, "purchaser_ids": purchaser_ids,
        "count": count, "start_time_ms": start_time_ms,
        "time_offset": _as_float(payload.get("time_offset", 0) or 0, 0.0, "时间偏移", errors, -60, 60),
        "delay": _as_int(payload.get("delay", 150), 150, "抢票延迟", errors, 0, 600000),
        "refresh_delay": _as_float(payload.get("refresh_delay", 1.0), 1.0, "回流刷新间隔", errors, 0.1, 3600),
        "order_delay": _as_int(payload.get("order_delay", 100), 100, "回流下单延迟", errors, 10, 600000),
        "max_order_attempts": _as_int(payload.get("max_order_attempts", 3), 3, "最大下单次数", errors, 1, 100),
        "presale_mode": presale_mode, "resale_mode": resale_mode,
        "debug_mode": _as_bool(payload.get("debug_mode"), False), "use_global_proxy": use_proxy,
        "created_at": str(created), "updated_at": iso_now(),
        # Keep legacy fields round-trippable. They do not alter worker policy.
        "burst_delay": _as_int(payload.get("burst_delay", 70), 70, "爆发延迟", errors, 10, 600000),
        "aggressive_mode": _as_bool(payload.get("aggressive_mode"), False),
        "aggressive_delay": _as_int(payload.get("aggressive_delay", 50), 50, "猛攻延迟", errors, 10, 600000),
        "aggressive_count": _as_int(payload.get("aggressive_count", 20), 20, "猛攻次数", errors, 1, 100),
    }
    task["task_id"] = _task_id(task, str(payload.get("task_id") or "").strip(),
                               existing, generate_uuid, warnings)
    if task["max_order_attempts"] > 3:
        warnings.append("最大下单次数将按 3 次上限执行")
    return task, errors, warnings
