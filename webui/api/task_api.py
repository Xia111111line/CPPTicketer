"""WebUI API for reusable ticket task JSONs and batch scheduling."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path

from flask import Blueprint, jsonify, request, send_file

from webui.security import ENV_FILENAME_RE
from webui.task_scheduler import STATUS_LABELS, get_task_scheduler
from webui.task_store import TaskStore, get_task_store

task_bp = Blueprint("task", __name__)

store: TaskStore = get_task_store()
scheduler = get_task_scheduler()

MAX_IMPORT_FILES = 200
MAX_IMPORT_BYTES = 2 * 1024 * 1024
SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", "build", "dist"}

_RUNTIME_KEYS = {
    "status", "message", "process_id", "pid", "scheduled_start_ms",
    "override_start_time_ms", "record_created_at", "record_updated_at",
    "started_at", "ended_at", "json_path", "record_error",
}
_CONFIG_KEYS = (
    "schema_version", "task_id", "name", "env_file", "mode", "event_id",
    "ticket_id", "ticket_name", "purchaser_ids", "count", "start_time_ms",
    "time_offset", "delay", "burst_delay", "refresh_delay", "order_delay",
    "max_order_attempts", "presale_mode", "resale_mode", "aggressive_mode",
    "aggressive_delay", "aggressive_count", "debug_mode", "use_global_proxy",
    "created_at", "updated_at",
)


def _task_public(task: dict) -> dict:
    info = store.env_info(task.get("env_file", ""))
    item = dict(task)
    status = item.get("status", "idle")
    item["status_label"] = STATUS_LABELS.get(status, status)
    item["login_state"] = info.get("login_state", "invalid")
    item["login_ready"] = info.get("login_state") == "logged_in"
    item["env_exists"] = bool(info.get("exists"))
    item["can_edit"] = status not in {"queued", "starting", "waiting", "running"}
    item["effective_start_time_ms"] = (
        item.get("scheduled_start_ms")
        if status in {"queued", "starting", "waiting", "running"} and item.get("scheduled_start_ms")
        else item.get("start_time_ms")
    )
    return item


def _task_config(task: dict) -> dict:
    return {key: task[key] for key in _CONFIG_KEYS if key in task}


def _bad_request(message: str, extra: dict | None = None, status: int = 400):
    body = {"success": False, "error": message}
    if extra:
        body.update(extra)
    return jsonify(body), status


def _invalid_preview(source: str, error: str) -> dict:
    return {
        "source": source, "task_id": "", "name": "", "env_file": "", "mode": "",
        "event_id": "", "ticket_id": "", "ticket_name": "", "count": 0,
        "purchaser_count": 0, "start_time_ms": None, "login_state": "invalid",
        "duplicate": False, "errors": [error], "warnings": [], "valid": False,
        "can_import": False,
    }


def _decode_task_json(data: bytes) -> tuple[object | None, str | None]:
    if len(data) > MAX_IMPORT_BYTES:
        return None, f"文件超过 {MAX_IMPORT_BYTES // 1024}KB 限制"
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return None, "文件不是 UTF-8 编码"
    try:
        return json.loads(text), None
    except json.JSONDecodeError as exc:
        return None, f"JSON 解析失败: {exc.msg}（第 {exc.lineno} 行）"


def _read_import_entries() -> tuple[list[tuple[str, object | None, str | None]], str]:
    """Read uploaded files or a server-side directory as (source, payload, error) items."""
    if request.files:
        files = request.files.getlist("files")
        if not files:
            raise ValueError("没有收到任务 JSON 文件")
        if len(files) > MAX_IMPORT_FILES:
            raise ValueError(f"一次最多导入 {MAX_IMPORT_FILES} 个文件")
        entries = []
        for storage in files:
            source = os.path.basename(storage.filename or "upload.json")
            if not source.lower().endswith(".json"):
                entries.append((source, None, "只支持 .json 任务文件"))
                continue
            payload, error = _decode_task_json(storage.read(MAX_IMPORT_BYTES + 1))
            entries.append((source, payload, error))
        return entries, "files"

    body = request.get_json(silent=True) or {}
    directory = str(body.get("directory") or "").strip()
    if not directory:
        raise ValueError("请选择 JSON 文件或填写目录路径")
    path = Path(os.path.expanduser(directory))
    if not path.is_absolute():
        path = (store.root / path).resolve()
    else:
        path = path.resolve()
    if not path.exists():
        raise ValueError("任务目录不存在")
    if path.is_file():
        files = [path]
        base_dir = path.parent
    else:
        base_dir = path
        files = []
        for child in sorted(path.rglob("*.json")):
            if not child.is_file():
                continue
            if any(part in SKIP_DIRS for part in child.parts):
                continue
            if ENV_FILENAME_RE.fullmatch(child.name):
                continue
            files.append(child)
    truncated = len(files) > MAX_IMPORT_FILES
    files = files[:MAX_IMPORT_FILES]
    entries = []
    for child in files:
        try:
            source = str(child.relative_to(base_dir))
        except ValueError:
            source = child.name
        if not child.name.lower().endswith(".json"):
            entries.append((source, None, "只支持 .json 任务文件"))
            continue
        try:
            data = child.read_bytes()
        except OSError as exc:
            entries.append((source, None, f"读取文件失败: {exc}"))
            continue
        payload, error = _decode_task_json(data)
        entries.append((source, payload, error))
    if truncated:
        entries.append(("<directory-limit>", None, f"目录中的 JSON 文件超过 {MAX_IMPORT_FILES} 个，仅处理前 {MAX_IMPORT_FILES} 个"))
    return entries, "directory"


def _import_mode() -> bool:
    if request.files:
        return str(request.form.get("mode") or "preview") != "preview"
    body = request.get_json(silent=True) or {}
    return not bool(body.get("preview", False))


def _preview_or_import(import_now: bool):
    try:
        entries, source_type = _read_import_entries()
    except ValueError as exc:
        return _bad_request(str(exc))

    items = []
    added = 0
    duplicates = 0
    invalid = 0
    for source, payload, parse_error in entries:
        if parse_error:
            item = _invalid_preview(source, parse_error)
        elif import_now:
            item = store.import_task(payload, source=source)
        else:
            item = store.preview_task(payload, source=source)
        items.append(item)
        if item.get("imported"):
            added += 1
        elif item.get("duplicate"):
            duplicates += 1
        elif not item.get("valid", True):
            invalid += 1

    summary = {
        "total": len(items),
        "added": added,
        "duplicates": duplicates,
        "invalid": invalid,
        "valid": sum(1 for item in items if item.get("valid")),
        "importable": sum(1 for item in items if item.get("can_import")),
    }
    return jsonify({"success": True, "data": {"items": items, "summary": summary, "source_type": source_type}})


@task_bp.route("/list", methods=["GET"])
def list_tasks():
    try:
        scheduler.tick_once()
        tasks = [_task_public(task) for task in store.list_tasks()]
        return jsonify({"success": True, "data": tasks})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/detail", methods=["GET"])
def get_task_detail():
    task_id = str(request.args.get("task_id") or "")
    if not task_id:
        return _bad_request("缺少 task_id")
    try:
        scheduler.tick_once()
        task = store.get_task(task_id)
        if not task:
            return _bad_request("任务不存在", status=404)
        return jsonify({"success": True, "data": _task_public(task)})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/export", methods=["GET"])
def export_task():
    task_id = str(request.args.get("task_id") or "")
    task = store.get_task(task_id) if task_id else None
    if not task:
        return _bad_request("任务不存在", status=404)
    config = _task_config(task)
    data = json.dumps(config, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    return send_file(
        io.BytesIO(data),
        mimetype="application/json",
        as_attachment=True,
        download_name=f"{task_id}.json",
    )


@task_bp.route("/create", methods=["POST"])
def create_task():
    try:
        task, errors, warnings = store.create_task(request.get_json(silent=True) or {})
        if errors:
            return _bad_request("；".join(errors), {"errors": errors, "warnings": warnings})
        return jsonify({"success": True, "data": _task_public(task), "warnings": warnings})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/update", methods=["POST"])
def update_task():
    try:
        body = request.get_json(silent=True) or {}
        task_id = str(body.get("task_id") or "").strip()
        if not task_id:
            return _bad_request("缺少 task_id")
        task, errors, warnings = store.update_task(task_id, body)
        if errors:
            return _bad_request("；".join(errors), {"errors": errors, "warnings": warnings})
        return jsonify({"success": True, "data": _task_public(task), "warnings": warnings})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/delete", methods=["POST"])
def delete_task():
    try:
        body = request.get_json(silent=True) or {}
        task_id = str(body.get("task_id") or "").strip()
        if not task_id:
            return _bad_request("缺少 task_id")
        task = store.get_task(task_id)
        if not task:
            return _bad_request("任务不存在", status=404)
        if task.get("status") in {"queued", "starting", "waiting", "running"}:
            stopped = scheduler.stop_tasks([task_id])
            if stopped.get("errors"):
                return _bad_request("停止任务失败，未删除", status=500,
                                    extra={"errors": stopped["errors"]})
        store.delete_task(task_id)
        return jsonify({"success": True})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/start", methods=["POST"])
def start_tasks():
    try:
        body = request.get_json(silent=True) or {}
        task_ids = body.get("task_ids") or []
        if not isinstance(task_ids, list):
            return _bad_request("task_ids 必须是数组")
        override = body.get("override_start_time_ms")
        write_back = bool(body.get("write_back", False))
        result = scheduler.start_tasks(
            task_ids,
            override_start_time_ms=override,
            write_back=write_back,
        )
        return jsonify({"success": True, "data": result})
    except ValueError as exc:
        return _bad_request(str(exc))
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/stop", methods=["POST"])
def stop_tasks():
    try:
        body = request.get_json(silent=True) or {}
        task_ids = body.get("task_ids") or []
        if not isinstance(task_ids, list):
            return _bad_request("task_ids 必须是数组")
        result = scheduler.stop_tasks(task_ids)
        return jsonify({"success": True, "data": result})
    except ValueError as exc:
        return _bad_request(str(exc))
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/stop_all", methods=["POST"])
def stop_all_tasks():
    try:
        result = scheduler.stop_all()
        return jsonify({"success": True, "data": result})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/cleanup", methods=["POST"])
def cleanup_tasks():
    try:
        removed = scheduler.cleanup_ended()
        return jsonify({"success": True, "data": {"removed_ids": removed, "count": len(removed)}})
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/logs", methods=["GET"])
def task_logs():
    try:
        task_id = str(request.args.get("task_id") or "")
        lines = request.args.get("lines", 160, type=int)
        task = store.get_task(task_id) if task_id else None
        if not task:
            return _bad_request("任务不存在", status=404)
        return jsonify({
            "success": True,
            "data": {
                "logs": store.read_task_log(task_id, lines or 160),
                "process_id": task.get("process_id"),
                "status": task.get("status"),
                "message": task.get("message") or "",
            },
        })
    except Exception as exc:
        return jsonify({"success": False, "error": str(exc)}), 500


@task_bp.route("/preview_import", methods=["POST"])
def preview_import():
    return _preview_or_import(import_now=False)


@task_bp.route("/import", methods=["POST"])
def import_tasks():
    return _preview_or_import(import_now=True)
