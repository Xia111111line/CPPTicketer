"""Account editing. Never return a credential-bearing record to the client."""
from contextlib import closing
from ipaddress import IPv4Address
import json
import re

from flask import Blueprint, current_app, jsonify, request

from infrastructure.storage import json_lock, update_json
from services.privacy import login_state, public_header, public_proxy
from utils.env2sess import env_to_request_session, generate_environment_file, session_cookies_to_dict
from webui.security import data_root, env_file_path, existing_env_file_path, ENV_FILENAME_RE

env_bp = Blueprint("env", __name__)


def _input():
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        raise ValueError("请求必须为 JSON 对象")
    return data


def _load(path):
    record = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(record, dict):
        raise ValueError("环境文件格式不正确")
    return record


def _summary(path, env):
    name = path.stem.removeprefix("environment_")
    display = str(env.get("display_name") or "").strip()[:40]
    state = login_state(env)
    header = public_header(env)
    return {
        "file": path.name, "name": display or name, "base_name": name, "display_name": display,
        "proxy": public_proxy(env.get("proxy")), "exit_ip": env.get("exit_ip", ""),
        "device_info": {key: header.get(key, "") for key in ("equipmentType", "appVersion")},
        "cookie_count": len(env.get("cookie") or {}), "has_login": state in ("stored", "verified"),
        "login_state": state, "updated_at_ms": path.stat().st_mtime_ns // 1_000_000,
    }


@env_bp.errorhandler(ValueError)
def invalid(error):
    message = "环境文件格式错误" if isinstance(error, json.JSONDecodeError) else str(error)
    return jsonify(success=False, error=message), 400


@env_bp.errorhandler(FileNotFoundError)
def missing(_):
    return jsonify(success=False, error="环境文件不存在"), 404


@env_bp.get("/list")
def list_env():
    rows = []
    for path in sorted(data_root().glob("environment_*.json")):
        if not ENV_FILENAME_RE.fullmatch(path.name) or path.is_symlink() or not path.is_file():
            continue
        try:
            rows.append(_summary(path, _load(path)))
        except (OSError, ValueError, TypeError, AttributeError):
            rows.append(dict(file=path.name, name=path.stem, error="环境文件损坏或不可读",
                             login_state="invalid", has_login=False))
    return jsonify(success=True, data=rows)


@env_bp.get("/detail")
def get_env_detail():
    path = existing_env_file_path(request.args.get("file"))
    env = _load(path)
    return jsonify(success=True, data={**_summary(path, env), "header": public_header(env)})


def _display(data):
    value = str(data.get("display_name") or "").strip()
    if len(value) > 40:
        raise ValueError("显示名称不能超过 40 个字符")
    return value


def _exit_ip(raw):
    if not raw:
        return None
    try:
        return str(IPv4Address(str(raw).strip()))
    except ValueError as exc:
        raise ValueError("出口 IP 格式不正确") from exc


@env_bp.post("/create")
def create_env():
    data = _input()
    name = str(data.get("name") or "").strip()
    display = _display(data)
    if not name or len(name) > 100:
        raise ValueError("请指定有效的环境名称")
    path = env_file_path(f"environment_{name}.json")
    try:
        generate_environment_file(name, str(data.get("proxy") or "").strip() or None,
                                  _exit_ip(data.get("exit_ip")), root=data_root())
    except FileExistsError:
        return jsonify(success=False, error="该环境名称已存在"), 409
    if display:
        update_json(path, {"display_name": display})
    return jsonify(success=True, data=dict(file=path.name, name=display or name, env_name=name,
                                            display_name=display))


@env_bp.post("/set_display_name")
def set_display_name():
    data = _input()
    path = existing_env_file_path(data.get("file"))
    env = update_json(path, {"display_name": _display(data) or None})
    return jsonify(success=True, data=_summary(path, env))


@env_bp.post("/update_header")
@env_bp.post("/update")
def update_env():
    data = _input()
    path = existing_env_file_path(data.get("file"))
    config = {"header": data.get("header")} if request.path.endswith("update_header") else data.get("config")
    if not isinstance(config, dict):
        raise ValueError("缺少配置")
    changes = {}
    with json_lock:
        env = _load(path)
        if "proxy" in config and config["proxy"] != public_proxy(env.get("proxy")):
            changes["proxy"] = str(config["proxy"] or "").strip() or None
        if "exit_ip" in config:
            changes["exit_ip"] = _exit_ip(config["exit_ip"])
        if "header" in config:
            updates = config["header"]
            if not isinstance(updates, dict) or not all(
                    isinstance(v, str) and not re.search(r"[\r\n]", v) for v in updates.values()):
                raise ValueError("设备信息格式错误")
            changes["header"] = {**public_header(env), **public_header({"header": updates})}
        update_json(path, changes)
    return jsonify(success=True)


@env_bp.post("/delete")
def delete_env():
    path = existing_env_file_path(_input().get("file"))
    tasks = current_app.extensions["task_store"].list_tasks()
    if any(t.get("env_file") == path.name and t.get("status") in
           ("queued", "starting", "running", "waiting", "stopping") for t in tasks):
        return jsonify(success=False, error="请先停止引用此账号的任务"), 409
    with json_lock:
        path.unlink()
    return jsonify(success=True)


@env_bp.post("/test_exit_ip")
def test_exit_ip():
    # Never send the account's cookies to an IP diagnostic service.
    env = _load(existing_env_file_path(_input().get("file")))
    expected = _exit_ip(env.get("exit_ip"))
    if not expected:
        raise ValueError("该环境未设置出口 IP")
    with closing(env_to_request_session({"proxy": env.get("proxy")})) as client:
        client.cookies.clear()
        response = client.get("https://httpbin.org/ip", timeout=10)
        response.raise_for_status()
        ip = response.json().get("origin", "")
    return jsonify(success=True, data=dict(configured_ip=expected, actual_ip=ip,
                                            test_passed=expected in [s.strip() for s in ip.split(",")]))


def _save_cookies(path, before, client, *, verified):
    cookies = session_cookies_to_dict(client)
    if not cookies or (verified and not cookies.get("token")):
        return jsonify(success=False, error="未获得有效的登录凭据，已保留原配置"), 400
    with json_lock:
        if _load(path).get("cookie") != before.get("cookie"):
            return jsonify(success=False, error="账号已变更，请重试"), 409
        state = "verified" if verified else ("expired" if login_state(before) == "expired" else "stored")
        update_json(path, {"cookie": cookies, "login_state": state})
    return jsonify(success=True, data=dict(cookie_count=len(cookies), login_state=state))


@env_bp.post("/refresh_cookie")
def refresh_cookie():
    path = existing_env_file_path(_input().get("file"))
    env = _load(path)
    with closing(env_to_request_session(env)) as client:
        return _save_cookies(path, env, client, verified=False)


def _login_input():
    data = _input()
    country, phone = str(data.get("country", "86")).strip(), str(data.get("phone") or "").strip()
    if not re.fullmatch(r"\+?\d{1,4}", country) or not re.fullmatch(r"\d{5,18}", phone):
        raise ValueError("请正确填写区号和手机号")
    return existing_env_file_path(data.get("file")), country, phone, str(data.get("code") or "").strip()


@env_bp.post("/send_sms")
def send_sms():
    from utils.user.check import check_if_user_exists
    from utils.user.login import get_login_code

    path, country, phone, _ = _login_input()
    env = _load(path)
    if not check_if_user_exists(env, country, phone):
        raise ValueError("账号不存在或当前无法验证，请在官方 App 核对")
    ok, _ = get_login_code(env, country, phone)
    if not ok:
        raise ValueError("验证码发送失败，请检查号码或稍后再试")
    return jsonify(success=True, message="验证码已发送")


@env_bp.post("/login")
def login_account():
    from utils.user.login import user_login_sms

    path, country, phone, code = _login_input()
    if not code:
        raise ValueError("请输入验证码")
    env = _load(path)
    # A previously stored token must never make a failed login appear successful.
    client, ok, _ = user_login_sms({**env, "cookie": {}}, country, phone, code)
    with closing(client):
        if not ok:
            raise ValueError("登录失败，请核对验证码")
        return _save_cookies(path, env, client, verified=True)
