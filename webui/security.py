"""Loopback-only UI, signed local sessions and validated file selection."""
from ipaddress import ip_address
from pathlib import Path
import re
import secrets
from urllib.parse import urlsplit

from flask import current_app, has_app_context, jsonify, request, session

PROJECT_ROOT = Path(__file__).resolve().parents[1]
ENV_FILENAME_RE = re.compile(r"^environment_[A-Za-z0-9_-]+\.json$")


def data_root():
    return current_app.config["DATA_ROOT"] if has_app_context() else PROJECT_ROOT


def env_file_path(file_name: str) -> Path:
    if not isinstance(file_name, str) or not ENV_FILENAME_RE.fullmatch(file_name):
        raise ValueError("无效的环境文件名")
    path = data_root() / file_name
    if path.is_symlink() or path.resolve().parent != data_root():
        raise ValueError("无效的环境文件名")
    return path


def existing_env_file_path(file_name: str) -> Path:
    path = env_file_path(file_name)
    if not path.is_file():
        raise FileNotFoundError("环境文件不存在")
    return path


def is_local(host):
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def install_guards(app):
    @app.before_request
    def require_local_session():
        if not app.config["SESSION_GUARD"]:
            return None
        try:
            local = is_local(request.remote_addr) and is_local(urlsplit(request.host_url).hostname)
        except ValueError:
            local = False
        origin = request.headers.get("Origin")
        if (not local or (origin and origin != request.host_url.rstrip("/"))
                or request.headers.get("Sec-Fetch-Site") in ("cross-site", "same-site")):
            return jsonify(success=False, error="仅允许本机同源访问", code="origin_denied"), 403
        if not request.path.startswith("/api/") or request.path.startswith("/api/static/"):
            return None
        if request.path in ("/api/status", "/api/shutdown"):
            return None
        if not session.get("csrf"):
            return jsonify(success=False, error="会话已失效，请刷新页面", code="session_expired"), 401
        if request.method not in ("GET", "HEAD"):
            supplied = request.headers.get("X-CSRF-Token", "")
            if not secrets.compare_digest(session["csrf"].encode(), supplied.encode()):
                return jsonify(success=False, error="请求校验失败，请刷新页面", code="csrf"), 403
        return None

    @app.after_request
    def private_response(response):
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; frame-ancestors 'none'; object-src 'none'; base-uri 'none'; form-action 'self'"
        )
        if not request.path.startswith("/static/"):
            response.headers["Cache-Control"] = "no-store"
        if response.is_json and response.status_code >= 400:
            body = response.get_json(silent=True)
            if isinstance(body, dict):
                body.setdefault("success", False)
                body.setdefault("code", {400: "invalid_input", 404: "not_found", 409: "conflict",
                                         413: "too_large", 504: "timeout"}.get(response.status_code, "server_error"))
                if response.status_code == 500 and not body.get("errors"):
                    body["error"] = "服务内部错误，请检查本地配置和运行状态"
                response.set_data(app.json.dumps(body))
        return response
