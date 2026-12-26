"""WebUI API for reusable ticket task JSONs and batch scheduling."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path

from flask import Blueprint, Response, current_app, jsonify, request, send_file
from werkzeug.exceptions import BadRequest

from webui.security import ENV_FILENAME_RE
from webui.task_scheduler import STATUS_LABELS, TaskScheduler
from webui.task_store import ACTIVE_STATUSES, READY_STATES, TaskStore, task_config

task_bp = Blueprint("task", __name__)
MAX_IMPORT_FILES = 200
MAX_IMPORT_BYTES = 2 * 1024 * 1024
MAX_BATCH_BYTES = 32 * 1024 * 1024
SKIP_DIRS = {".git", ".venv", ".tmp", "__pycache__", "node_modules", "build", "dist",
             "config", "logs", ".ssh", ".aws", ".codex", "appdata", "windows"}


def _store() -> TaskStore:
    return current_app.extensions["task_store"]


def _scheduler() -> TaskScheduler:
    return current_app.extensions["task_scheduler"]


def _body():
    body = request.get_json(silent=True)
    if not isinstance(body, dict):
        raise BadRequest("请提交 JSON 对象")
    return body


def _task_public(task: dict, info=None) -> dict:
    info = info or _store().env_info(task.get("env_file", ""))
    item = dict(task)
    item.pop("json_path", None)
    status = item.get("status", "idle")
    item["status_label"] = STATUS_LABELS.get(status, status)
    item["login_state"] = info.get("login_state", "invalid")
    item["login_ready"] = info.get("login_state") in READY_STATES
    item["env_exists"] = bool(info.get("exists"))
    item["can_edit"] = status not in ACTIVE_STATUSES | {"queued"}
    item["effective_start_time_ms"] = (
        item.get("scheduled_start_ms") if not item["can_edit"] else None
    ) or item.get("start_time_ms")
    return item


def _snapshot(source):
    tasks = source.list_tasks()
    info = {name: source.env_info(name) for name in {t.get("env_file", "") for t in tasks}}
    return [_task_public(task, info[task.get("env_file", "")]) for task in tasks]


def _bad_request(message: str, extra: dict | None = None, status: int = 400):
    body = {"success": False, "error": message}
    if extra:
        body.update(extra)
    return jsonify(body), status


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
    except (ValueError, RecursionError):
        return None, "JSON 内容无法解析"


def _directory_files(path):
    if path.is_file():
        yield path
        return
    for root, dirs, files in os.walk(path, followlinks=False):
        dirs[:] = sorted(d for d in dirs if d.lower() not in SKIP_DIRS
                         and not (Path(root) / d).is_symlink())
        for name in sorted(files):
            if name.lower().endswith(".json") and not ENV_FILENAME_RE.fullmatch(name):
                yield Path(root) / name


def _read_import_entries():
    entries = []
    if request.files:
        files = request.files.getlist("files")
        if not files:
            raise ValueError("没有收到任务 JSON 文件")
        if len(files) > MAX_IMPORT_FILES:
            raise ValueError(f"一次最多导入 {MAX_IMPORT_FILES} 个文件")
        for upload in files:
            source = os.path.basename(upload.filename or "upload.json")
            if not source.lower().endswith(".json") or ENV_FILENAME_RE.fullmatch(source):
                entries.append((source, None, "只支持任务 JSON 文件"))
                continue
            payload, error = _decode_task_json(upload.read(MAX_IMPORT_BYTES + 1))
            entries.append((source, payload, error))
        return entries, "files"

    directory = str(_body().get("directory") or "").strip()
    if not directory:
        raise ValueError("请选择 JSON 文件或填写目录路径")
    path = Path(directory).expanduser()
    if not path.is_absolute():
        path = _store().root / path
    if not path.exists() or path.is_symlink() or path.name.lower() in SKIP_DIRS:
        raise ValueError("任务目录不存在或不可用")
    path = path.resolve()
    base = path.parent if path.is_file() else path
    used_bytes = 0
    for child in _directory_files(path):
        if len(entries) >= MAX_IMPORT_FILES:
            entries.append(("<directory-limit>", None, f"一次最多导入 {MAX_IMPORT_FILES} 个文件"))
            break
        source = str(child.relative_to(base))
        if (child.suffix.lower() != ".json" or child.is_symlink() or not child.is_file()
                or ENV_FILENAME_RE.fullmatch(child.name) or not child.resolve().is_relative_to(base)):
            entries.append((source, None, "只支持普通任务 JSON 文件"))
            continue
        try:
            with child.open("rb") as handle:
                data = handle.read(MAX_IMPORT_BYTES + 1)
        except OSError:
            entries.append((source, None, "读取文件失败"))
            continue
        used_bytes += len(data)
        if used_bytes > MAX_BATCH_BYTES:
            entries.append(("<directory-limit>", None, "本次扫描已超过 32MB，请分批导入"))
            break
        payload, error = _decode_task_json(data)
        entries.append((source, payload, error))
    return entries, "directory"


def _preview_or_import(import_now: bool):
    try:
        entries, source_type = _read_import_entries()
    except (OSError, RuntimeError):
        return _bad_request("无法读取任务目录")
    except ValueError as exc:
        return _bad_request(str(exc))
    items = _store().import_batch(entries, save=import_now)
    summary = {
        "total": len(items),
        "added": sum(1 for item in items if item["imported"]),
        "duplicates": sum(1 for item in items if item["duplicate"]),
        "invalid": sum(1 for item in items if not item["valid"]),
        "valid": sum(1 for item in items if item["valid"]),
        "importable": sum(1 for item in items if item["can_import"]),
    }
    return jsonify(success=True, data={"items": items, "summary": summary, "source_type": source_type})


@task_bp.get("/events")
def task_events():
    source = _store()

    def stream():
        last = None
        while True:
            generation = source.generation
            snapshot = _snapshot(source)
            if snapshot != last:
                payload = json.dumps({"type": "tasks", "data": snapshot}, ensure_ascii=False)
                yield f"data: {payload}\n\n"
                last = snapshot
            else:
                yield ": keepalive\n\n"
            source.wait_for_change(generation, timeout=15)

    return Response(stream(), mimetype="text/event-stream",
                    headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})


@task_bp.get("/list")
def list_tasks():
    return jsonify(success=True, data=_snapshot(_store()))


@task_bp.get("/detail")
def get_task_detail():
    task_id = str(request.args.get("task_id") or "")
    if not task_id:
        return _bad_request("缺少 task_id")
    task = _store().get_task(task_id)
    if not task:
        return _bad_request("任务不存在", status=404)
    return jsonify(success=True, data=_task_public(task))


@task_bp.route("/export", methods=["GET"])
def export_task():
    task_id = str(request.args.get("task_id") or "")
    task = _store().get_task(task_id) if task_id else None
    if not task:
        return _bad_request("任务不存在", status=404)
    config = task_config(task)
    data = json.dumps(config, ensure_ascii=False, indent=2).encode("utf-8") + b"\n"
    return send_file(
        io.BytesIO(data),
        mimetype="application/json",
        as_attachment=True,
        download_name=f"{task_id}.json",
    )


@task_bp.post("/regenerate")
def regenerate():
    task_id = str(_body().get("task_id") or "")
    try:
        if not _store().regenerate(task_id):
            return _bad_request("JSON 文件仍未同步，请检查目录权限", status=500)
    except ValueError as exc:
        return _bad_request(str(exc))
    return jsonify(success=True)


@task_bp.post("/create")
def create_task():
    task, errors, warnings = _store().create_task(_body())
    if errors:
        return _bad_request("；".join(errors), {"errors": errors, "warnings": warnings})
    return jsonify(success=True, data=_task_public(task), warnings=warnings)


@task_bp.post("/update")
def update_task():
    body = _body()
    task_id = str(body.get("task_id") or "").strip()
    if not task_id:
        return _bad_request("缺少 task_id")
    task, errors, warnings = _store().update_task(task_id, body)
    if errors:
        return _bad_request("；".join(errors), {"errors": errors, "warnings": warnings})
    return jsonify(success=True, data=_task_public(task), warnings=warnings)


@task_bp.post("/delete")
def delete_task():
    task_id = str(_body().get("task_id") or "").strip()
    if not task_id:
        return _bad_request("缺少 task_id")
    try:
        if not _scheduler().delete_task(task_id):
            return _bad_request("任务不存在", status=404)
    except RuntimeError as exc:
        return _bad_request(str(exc), status=409)
    return jsonify(success=True)


@task_bp.route("/start", methods=["POST"])
def start_tasks():
    try:
        body = _body()
        task_ids = body.get("task_ids") or []
        if not isinstance(task_ids, list):
            return _bad_request("task_ids 必须是数组")
        override = body.get("override_start_time_ms")
        write_back = body.get("write_back") is True
        result = _scheduler().start_tasks(
            task_ids,
            override_start_time_ms=override,
            write_back=write_back, confirm_restart=body.get("confirm_restart") is True,
            expected_revisions=body.get("expected_revisions"),
        )
        return jsonify({"success": True, "data": result})
    except ValueError as exc:
        return _bad_request(str(exc))


@task_bp.route("/stop", methods=["POST"])
def stop_tasks():
    try:
        body = _body()
        task_ids = body.get("task_ids") or []
        if not isinstance(task_ids, list):
            return _bad_request("task_ids 必须是数组")
        result = _scheduler().stop_tasks(task_ids)
        return jsonify({"success": True, "data": result})
    except ValueError as exc:
        return _bad_request(str(exc))


@task_bp.post("/stop_all")
def stop_all_tasks():
    return jsonify(success=True, data=_scheduler().stop_all())


@task_bp.post("/cleanup")
def cleanup_tasks():
    removed = _scheduler().cleanup_ended()
    return jsonify(success=True, data={"removed_ids": removed, "count": len(removed)})


@task_bp.get("/logs")
def task_logs():
    from infrastructure.logs import read_log_page

    task_id = str(request.args.get("task_id") or "")
    lines = request.args.get("lines", 160, type=int)
    task = _store().get_task(task_id) if task_id else None
    if not task:
        return _bad_request("任务不存在", status=404)
    return jsonify(success=True, data={
        **read_log_page(_store().root, task.get("mode"), task.get("process_id"),
                        lines or 160, request.args.get("cursor")),
        "process_id": task.get("process_id"),
        "status": task.get("status"),
        "message": task.get("message") or "",
    })


@task_bp.route("/preview_import", methods=["POST"])
def preview_import():
    return _preview_or_import(import_now=False)


@task_bp.route("/import", methods=["POST"])
def import_tasks():
    return _preview_or_import(import_now=True)
