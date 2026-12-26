"""Worker monitoring and local preferences. Launches go through the task scheduler."""
import hmac

from flask import Blueprint, current_app, jsonify, request

from infrastructure.logs import read_log_page, redact
from werkzeug.exceptions import BadRequest
from services import queries
from services.privacy import public_proxy
from utils.config import get_proxy_config
from utils.config import get_yhchat_config, set_yhchat_config
from webui.security import data_root

process_bp = Blueprint("process", __name__)


def _manager():
    return current_app.extensions["process_manager"]


def _public(info):
    data = info.to_dict()
    data.pop("config", None)
    data["message"] = redact(data.get("message", ""))
    return data


@process_bp.get("/list")
def list_processes():
    return jsonify(success=True, data=[_public(p) for p in _manager().get_all_processes()])


@process_bp.post("/create")
@process_bp.post("/start")
def retired_launch():
    return jsonify(success=False, code="use_tasks", error="请使用任务面板创建并确认启动任务"), 410


@process_bp.post("/stop")
def stop_process():
    process_id = (request.get_json(silent=True) or {}).get("process_id")
    if not process_id:
        return jsonify(success=False, error="缺少进程 ID"), 400
    tasks = current_app.extensions["task_store"].list_tasks()
    task = next((row for row in tasks if row.get("process_id") == process_id), None)
    if task:
        result = current_app.extensions["task_scheduler"].stop_tasks([task["task_id"]])
        if result.get("errors"):
            return jsonify(success=False, error="未确认进程退出，请重试"), 409
    elif not _manager().stop_process(process_id):
        return jsonify(success=False, error="未确认进程退出，请重试"), 409
    return jsonify(success=True)


@process_bp.get("/detail")
@process_bp.get("/logs")
def process_detail():
    info = _manager().get_process(request.args.get("process_id", ""))
    if not info:
        return jsonify(success=False, error="进程不存在"), 404
    page = read_log_page(data_root(), info.mode, info.id, request.args.get("lines", 120, type=int),
                         request.args.get("cursor"))
    page["logs"] = page["logs"].splitlines(keepends=True)
    return jsonify(success=True, data={"process": _public(info), **page})


@process_bp.post("/cleanup")
def cleanup_processes():
    current_app.extensions["task_scheduler"].tick_once(launch=False)
    _manager().cleanup_stopped()
    return jsonify(success=True)


@process_bp.get("/event_tickets")
def get_event_tickets():
    return jsonify(success=True, data=queries.event_tickets(
        request.args.get("env_file"), request.args.get("event_id")))


@process_bp.get("/purchasers")
def get_purchasers():
    rows = queries.purchasers(request.args.get("env_file"))
    return jsonify(success=True, data={"purchasers": rows, "count": len(rows)})


def _notification_view():
    settings = get_yhchat_config()
    return dict(enabled=bool(settings.get("enabled")), user_id=settings.get("user_id", ""),
                has_token=bool(settings.get("token")))


def _notification_input(data):
    saved = get_yhchat_config()
    token = str(data.get("token") or "").strip() or saved.get("token", "")
    user_id = str(data.get("user_id", saved.get("user_id", ""))).strip()
    if data.get("clear_token") is True:
        token = ""
    return token, user_id


@process_bp.get("/yhchat_config")
def get_yhchat_config_api():
    return jsonify(success=True, data=_notification_view())


@process_bp.post("/yhchat_config")
def save_yhchat_config_api():
    data = request.get_json()
    token, user_id = _notification_input(data)
    enabled = data.get("enabled") is True
    if enabled and (not token or not user_id):
        return jsonify(success=False, error="请填写云湖 Token 和接收用户 ID"), 400
    if not set_yhchat_config(token, user_id, enabled):
        return jsonify(success=False, error="保存配置失败"), 500
    return jsonify(success=True, data=_notification_view())


@process_bp.post("/test_notification")
def test_notification():
    from utils.notification.yhchat import YHChatNotifier
    token, user_id = _notification_input(request.get_json())
    if not token or not user_id:
        return jsonify(success=False, error="请填写云湖 Token 和接收用户 ID"), 400
    if not YHChatNotifier(token, user_id).send_text("CPPTicketer 通知测试成功"):
        return jsonify(success=False, error="发送失败，请检查接收人和 Token"), 502
    return jsonify(success=True, message="测试通知已发送")


def _server_label(server):
    host = public_proxy(server)
    if host == server:
        return host
    # A reference can only select a credential already saved on this host.
    key = current_app.secret_key
    assert key
    secret = key.encode() if isinstance(key, str) else key
    tag = hmac.digest(secret, server.encode(), "sha256").hex()[:16]
    return f"[已保存-{tag}] {host}"


def _proxy_view():
    config = get_proxy_config()
    servers = [_server_label(server) for server in config["servers"]]
    return {"servers": servers, "api_url": "", "has_api_url": bool(config.get("api_url")),
            "api_protocol": config["api_protocol"], "enabled": bool(servers)}


def _resolve_servers(raw):
    if isinstance(raw, str):
        raw = raw.splitlines()
    if not isinstance(raw, list) or not all(isinstance(row, str) for row in raw):
        raise BadRequest()
    saved = {_server_label(server): server for server in get_proxy_config()["servers"]}
    rows = [row.strip() for row in raw if row.strip()]
    if any(row.startswith("[已保存-") and row not in saved for row in rows):
        raise BadRequest()
    return [saved.get(row, row) for row in rows]


@process_bp.get("/global_config")
def get_global_config():
    return jsonify(success=True, data={"yhchat": _notification_view(), "proxy": _proxy_view()})


@process_bp.post("/global_config")
def save_global_config():
    from utils.config import load_global_config, save_global_config as save
    from infrastructure.storage import json_lock
    data = request.get_json()
    with json_lock:
        config = load_global_config()
        if "proxy" in data:
            proxy = data["proxy"]
            if not isinstance(proxy, dict):
                return jsonify(success=False, error="代理配置格式不正确"), 400
            if "servers" in proxy:
                config["proxy"]["servers"] = _resolve_servers(proxy["servers"])
            if proxy.get("api_url") or proxy.get("has_api_url") is not True:
                config["proxy"]["api_url"] = proxy.get("api_url", "")
            if "api_protocol" in proxy:
                config["proxy"]["api_protocol"] = proxy["api_protocol"]
        if "yhchat" in data:
            settings = data["yhchat"]
            token, user = _notification_input(settings)
            config["yhchat"] = dict(enabled=settings.get("enabled") is True, user_id=user, token=token)
        if not save(config):
            return jsonify(success=False, error="保存配置失败"), 500
    return jsonify(success=True)


@process_bp.route('/time_offset', methods=['GET'])
def calculate_time_offset():
    """计算时间偏移量"""
    try:
        from utils.time_sync import calculate_time_offset as calc_offset

        offset = calc_offset()

        if offset is None:
            return jsonify({"success": False, "error": "计算时间偏移失败"}), 500

        return jsonify({
            "success": True,
            "data": {
                "offset": offset,
                "offset_ms": offset * 1000
            }
        })
    except BadRequest:
        return jsonify(success=False, error="内容无效或已变更，请刷新后重新填写"), 400


@process_bp.route('/proxy_config', methods=['GET'])
def get_proxy_config_api():
    """获取通用代理列表（代理 URL 或 API 导入后的 servers）"""
    return jsonify(success=True, data=_proxy_view())


@process_bp.route('/proxy_config', methods=['POST'])
def save_proxy_config_api():
    """保存手工编辑/粘贴后的通用代理 URL 列表"""
    try:
        data = request.get_json(silent=True) or {}
        from utils.config import set_proxy_config
        from utils.proxy.generic_proxy import normalize_proxy_servers, normalize_api_protocol
        if "servers_text" in data:
            raw_servers = data.get("servers_text") or ""
        elif "servers" in data:
            raw_servers = data.get("servers") or []
        else:
            raw_servers = get_proxy_config().get("servers", [])
        valid, invalid = normalize_proxy_servers(_resolve_servers(raw_servers))
        if invalid:
            return jsonify({
                "success": False,
                "error": f"有 {len(invalid)} 条代理地址无法识别，请检查格式",
                "invalid_count": len(invalid),
            }), 400
        if "api_url" in data:
            api_url = str(data.get("api_url") or "").strip()
        else:
            api_url = get_proxy_config().get("api_url", "")
        if api_url:
            from urllib.parse import urlsplit
            parsed = urlsplit(api_url)
            if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
                return jsonify({"success": False, "error": "API 地址必须是 http(s) 链接"}), 400
        protocol = normalize_api_protocol(data.get("api_protocol", get_proxy_config().get("api_protocol", "auto")))
        if not set_proxy_config(servers=valid, api_url=api_url, api_protocol=protocol):
            return jsonify({"success": False, "error": "保存代理配置失败"}), 500
        return jsonify({
            "success": True,
            "data": _proxy_view()
        })
    except BadRequest:
        return jsonify(success=False, error="内容无效或已变更，请刷新后重新填写"), 400


@process_bp.route('/proxy_import', methods=['POST'])
def import_proxy_config_api():
    """统一识别粘贴内容：直接代理 URL，或提取 API 链接；成功后立即保存"""
    try:
        data = request.get_json(silent=True) or {}
        text = str(data.get("input") or data.get("text") or "").strip()
        if not text:
            return jsonify({"success": False, "error": "请输入代理 URL 或 API 提取链接"}), 400
        from utils.config import set_proxy_config
        from utils.proxy.generic_proxy import ProxyImportError, import_proxy_input, normalize_api_protocol
        protocol = normalize_api_protocol(data.get("api_protocol", "auto"))
        try:
            result = import_proxy_input(text, api_protocol=protocol)
        except ProxyImportError as exc:
            return jsonify({"success": False, "error": redact(exc)}), 400
        servers = result["servers"]
        if not servers:
            errors = [redact(x) for x in result.get("errors", [])] or ["未识别到可用代理"]
            return jsonify({"success": False, "error": "；".join(errors), "errors": errors}), 400
        api_url = result.get("api_url", "")
        if not set_proxy_config(servers=servers, api_url=api_url, api_protocol=protocol):
            return jsonify({"success": False, "error": "保存代理配置失败"}), 500
        message = f"已识别并导入 {len(servers)} 个代理"
        errors = [redact(x) for x in result.get("errors", [])]
        if errors:
            message += f"（另有 {len(errors)} 条未识别）"
        return jsonify({
            "success": True,
            "data": {
                **_proxy_view(),
                "enabled": True, "direct_count": result.get("direct_count", 0),
                "api_count": result.get("api_count", 0), "errors": errors, "message": message,
            }
        })
    except BadRequest:
        return jsonify(success=False, error="内容无效或已变更，请刷新后重新填写"), 400


@process_bp.route('/test_proxy', methods=['POST'])
def test_proxy():
    """测试当前全局代理，或 POST servers 传入待测试的代理 URL 列表"""
    try:
        data = request.get_json(silent=True) or {}
        from utils.proxy.generic_proxy import normalize_proxy_servers, test_proxy_servers
        if data.get("servers") is not None:
            raw_servers = data.get("servers") or []
        else:
            raw_servers = get_proxy_config().get("servers", [])
        valid, invalid = normalize_proxy_servers(_resolve_servers(raw_servers))
        if invalid:
            return jsonify({"success": False, "error": f"有 {len(invalid)} 条代理地址无法识别"}), 400
        if not valid:
            return jsonify({"success": False, "error": "没有可测试的代理"}), 400
        results = test_proxy_servers(valid)
        reachable = sum(1 for item in results if item.get("success"))
        return jsonify({
            "success": True,
            "data": {"total": len(valid), "reachable": reachable, "results": results}
        })
    except BadRequest:
        return jsonify(success=False, error="内容无效或已变更，请刷新后重新填写"), 400
