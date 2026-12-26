"""Account storage and local-only order validation for the optional Tk client."""

import json
import sqlite3
from contextlib import closing
from urllib.parse import urlsplit

from core.orders import InvalidOrder, OrderRequest
from infrastructure.storage import atomic_json, json_lock
from services.privacy import login_state, public_header, public_proxy
from utils.env2sess import env_to_request_session, session_cookies_to_dict
from utils.user.login import user_login_sms
from webui.security import data_root, existing_env_file_path


def read_env(name, expected=None):
    with json_lock:
        path = existing_env_file_path(name)
        stamp = path.stat()
        version = (stamp.st_ino, stamp.st_mtime_ns, stamp.st_size)
        if expected is not None and expected != version:
            raise InvalidOrder("账号文件已变更，请刷新账号并重新选择活动和购买人")
        env = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(env, dict):
            raise InvalidOrder("账号文件格式不正确")
        return env, version


def summary(env):
    state = {
        "stored": "已保存凭据",
        "verified": "已验证登录",
        "expired": "登录已过期",
        "unverified": "未验证",
        "not_logged_in": "未登录",
        "invalid": "账号格式异常",
    }[login_state(env)]
    proxy = public_proxy(env.get("proxy")) or "未设置"
    return f"登录状态　{state}     代理　{proxy}"


def _save(name, version, **changes):
    with json_lock:
        env, _ = read_env(name, version)
        if "header" in changes:
            # Keep legacy device settings outside the editable allowlist.
            header = {k: v for k, v in env.get("header", {}).items() if k.lower() != "cookie"}
            changes["header"] = {**header, **changes["header"]}
        atomic_json(existing_env_file_path(name), {**env, **changes})


def edit_env(name, version, header, proxy, clear_proxy):
    changes = {"header": public_header({"header": header})}
    if any("\r" in value or "\n" in value for value in changes["header"].values()):
        raise InvalidOrder("设备信息不能换行")
    if clear_proxy:
        changes["proxy"] = ""
    elif proxy:
        endpoint = urlsplit(proxy)
        if (
            endpoint.scheme not in ("https", "http", "socks5", "socks5h")
            or not endpoint.hostname
            or not endpoint.port
        ):
            raise InvalidOrder("请输入含协议、主机和端口的完整代理地址")
        changes["proxy"] = proxy
    _save(name, version, **changes)


def delete_env(name, version):
    # Check the existing task database without creating or migrating it.
    db = data_root() / "config" / "task_board.sqlite3"
    with json_lock:
        read_env(name, version)
        if db.exists():
            with closing(sqlite3.connect(db.as_uri() + "?mode=ro", uri=True)) as conn:
                for (raw,) in conn.execute(
                    "SELECT config_json FROM tasks WHERE status IN ('queued','starting','running','waiting','stopping')"
                ):
                    if json.loads(raw).get("env_file") == name:
                        raise InvalidOrder("请在 WebUI 中先停止引用此账号的任务")
        existing_env_file_path(name).unlink()


def refresh_cookie(name, version):
    env, _ = read_env(name, version)
    with closing(env_to_request_session(env)) as client:
        cookies = session_cookies_to_dict(client)
    if not cookies or (env.get("cookie", {}).get("token") and not cookies.get("token")):
        raise InvalidOrder("凭据刷新失败，已保留原配置")
    state = "expired" if login_state(env) == "expired" else "stored"
    _save(name, version, cookie=cookies, login_state=state)


def login(name, version, country, phone, code):
    env, _ = read_env(name, version)
    client, ok, _ = user_login_sms({**env, "cookie": {}}, country, phone, code)
    with closing(client):
        cookies = session_cookies_to_dict(client)
    if not ok or not cookies.get("token"):
        raise InvalidOrder("登录失败，请核对验证码")
    _save(name, version, cookie=cookies, login_state="verified")


def simulate(name, version, event, ticket, buyers, count, mode):
    """Only inspect a local snapshot. Never create a session or confirmation."""
    env, _ = read_env(name, version)
    if login_state(env) not in ("stored", "verified"):
        raise InvalidOrder("请先登录当前账号")
    request = OrderRequest.parse(
        {
            "env_file": name,
            "event_id": event,
            "ticket_id": ticket.get("id"),
            "purchaser_ids": [p.get("id") for p in buyers],
            "count": count,
            "order_mode": mode,
        },
        allow_anonymous=not ticket.get("is_real_name"),
    )
    if 0 < int(ticket.get("purchase_limit") or 0) < request.count:
        raise InvalidOrder("购票数量超出票种限购数量")
    return f"本地校验通过，共 {request.count} 张，模拟 {len(list(request.batches()))} 单。未发送真实订单。"
