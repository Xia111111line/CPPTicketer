"""Shared execution rules for WebUI, terminal and background orders."""
from __future__ import annotations

import json
import time
from contextlib import contextmanager, suppress
from multiprocessing import parent_process
from pathlib import Path
from threading import Event

from core.orders import InvalidOrder, LoginExpired, OrderRequest, OrderResult
from infrastructure.storage import json_lock, update_json
from services.privacy import login_state
from services.orders_guard import CONFIRM_TTL, OrderConflict, OrderGuard
from utils.env2sess import env_to_request_session
from utils.ticket.check import get_purchaser_list, get_ticket_type_list
from utils.ticket.purchase import submit_once
from webui.security import ENV_FILENAME_RE


def load_account(root, name):
    if not isinstance(name, str) or not ENV_FILENAME_RE.fullmatch(name):
        raise InvalidOrder("环境文件名无效")
    root = Path(root).resolve()
    path = root / name
    if path.is_symlink() or path.resolve().parent != root or not path.is_file():
        raise InvalidOrder("环境文件不存在或路径不安全")
    try:
        env = json.loads(path.read_text(encoding="utf-8"))
        token = env["cookie"]["token"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise InvalidOrder("环境文件不可用，请检查登录状态") from exc
    if login_state(env) == "expired":
        raise LoginExpired()
    if not isinstance(token, str) or login_state(env) not in ("stored", "verified"):
        raise InvalidOrder("请先登录当前账号")
    return env, token


def simulate(order: OrderRequest, root):
    """Local only. Session initialization can access the network and must not occur here."""
    _, account = load_account(root, order.env_file)
    return {
        "status": "simulated", "message": "模拟校验通过，未提交订单",
        "confirmation_token": OrderGuard(root).issue(order, account), "expires_in": CONFIRM_TTL,
        "completed_count": 0, "target_count": order.count, "mode": order.mode,
    }


def mark_expired(root, env_file, account):
    """Do not expire a different account that logged in during the request."""
    with json_lock, suppress(OSError, InvalidOrder, ValueError):
        if load_account(root, env_file)[1] == account:
            update_json(Path(root) / env_file, {"login_state": "expired"})


def _raise_access_error(session):
    status = getattr(session, "_cpp_status", None)
    if status == 401:
        raise LoginExpired()
    if status in (403, 429):
        raise InvalidOrder("访问受限，已停止，请稍后在官方 App 核对")
    if status in (408, 504):
        raise InvalidOrder("提交前查询超时，未提交订单")


def ticket_for_order(session, order):
    if not order.event_id:
        raise InvalidOrder("请先补充活动 ID，以便核对票种")
    data = get_ticket_type_list(session, order.event_id, 0)
    if not data:
        _raise_access_error(session)
        raise InvalidOrder("票种查询未成功，请检查账号和平台状态")
    rows = data.get("ticketTypeList") or (data.get("result") or {}).get("ticketTypeList") or []
    for row in rows:
        if str(row.get("id")) == order.ticket_id:
            return row
    raise InvalidOrder("票种与活动不匹配，请重新选择")


def verify_order(session, order, root, account, ticket=None):
    """Recheck with the selected account only after confirmation; never trust cached UI data."""
    try:
        if ticket is None:
            ticket = ticket_for_order(session, order)
        try:
            now = int(time.time() * 1000)
            start = int(ticket.get("sellStartTime") or 0)
            end = int(ticket.get("sellEndTime") or 0)
            limit = int(ticket.get("purchaseNum") or 0)
        except (ValueError, TypeError, OverflowError) as exc:
            raise InvalidOrder("无法核对票种销售时间或限购数量") from exc
        if now < start or (end and now >= end):
            raise InvalidOrder("当前不在票种销售时间内，未提交")
        if 0 < limit < order.count:
            raise InvalidOrder("购票数量超出票种限购数量，未提交")
        if order.purchaser_ids:
            buyers = get_purchaser_list(session, 0)
            if buyers is None:
                _raise_access_error(session)
                raise InvalidOrder("无法核对购买人，请检查账号登录状态")
            available = {str(p["id"]) for p in buyers if p.get("id") is not None}
            if not set(order.purchaser_ids).issubset(available):
                raise InvalidOrder("有购买人不属于当前账号，请重新选择")
        elif ticket.get("realnameAuth") or ticket.get("isRealName"):
            raise InvalidOrder("实名票种必须选择购买人")
        if load_account(root, order.env_file)[1] != account:
            raise InvalidOrder("账号登录信息已变化，未提交")
    except InvalidOrder as exc:
        if getattr(session, "_cpp_status", None) == 401:
            mark_expired(root, order.env_file, account)
            raise LoginExpired() from exc
        raise


@contextmanager
def order_session(env, order):
    try:
        session = env_to_request_session(env, use_app_proxy=order.use_proxy)
    except Exception as exc:
        raise InvalidOrder("无法初始化会话，未提交订单") from exc
    try:
        yield session
    finally:
        with suppress(Exception):
            session.close()


def submit_confirmed(order: OrderRequest, root, confirmation_token, confirmed):
    if confirmed is not True:
        raise OrderConflict("请明确确认提交真实订单")
    env, account = load_account(root, order.env_file)
    guard = OrderGuard(root)
    guard.consume(order, account, confirmation_token)
    with order_session(env, order) as session:
        verify_order(session, order, root, account)
        return execute(order, session, guard, account)


def execute(order: OrderRequest, session, guard, account, *, attempts=1,
            delay=2.0, stop_event=None, progress=None):
    """Each recipient is attempted independently and completed batches are never resubmitted."""
    stop = stop_event if stop_event is not None else Event()
    completed = 0
    results: list[dict] = []
    attempts = min(3, max(1, int(attempts)))

    def finish(status, message):
        if completed and status in ("stopped", "error"):
            status = "partial_success"
        if 0 < completed < order.count:
            message = f"已提交 {completed}/{order.count} 张。{message}"
        return OrderResult(status, message, completed, order.count, tuple(results))

    for buyers, count in order.batches():
        if stop.is_set():
            return finish("stopped", "已停止")
        try:
            owner = guard.claim(order, account, buyers)
        except OrderConflict as exc:
            if not completed:
                raise
            return finish("needs_review", str(exc))
        except Exception:
            return finish("error", "无法核对重复提交，已停止")
        for index in range(attempts):
            wait = max(2.0, delay) * 2 ** (index - 1) if index else 0
            if index and not guard.renew(owner, wait):
                return finish("needs_review", "本地防重记录已过期，请先核对订单")
            if stop.is_set() or (wait and stop.wait(wait)):
                guard.finish(owner, "stopped")
                return finish("stopped", "已停止")
            if index or completed:
                try:
                    if load_account(guard.root, order.env_file)[1] != account:
                        raise InvalidOrder("账号登录信息已变化")
                except InvalidOrder as exc:
                    guard.finish(owner, "stopped")
                    return finish("error", str(exc))
            parent = parent_process()
            if stop.is_set() or (parent is not None and not parent.is_alive()):
                guard.finish(owner, "stopped")
                return finish("stopped", "已停止")
            try:
                result = submit_once(session, order.ticket_id, ",".join(buyers), count)
            except Exception:
                return finish("needs_review", "提交结果不明，请先在官方 App 核对订单")
            if result.outcome != "retryable":
                break
        if result.expired:
            mark_expired(guard.root, order.env_file, account)
        success = result.outcome == "success"
        if success:
            completed += count
        results.append({
            "status": result.outcome, "message": result.message,
            "completed_count": count if success else 0, "target_count": count,
            "login_expired": result.expired,
        })
        try:
            guard.finish(owner, result.outcome)
        except Exception:
            return finish("needs_review", "本地记录异常，请在官方 App 核对订单")
        if result.outcome == "unknown":
            return finish("needs_review", result.message)
        if not success:
            return finish("error", result.message)
        if completed < order.count and progress:
            progress(completed)
        if completed < order.count and stop.wait(max(1.0, delay)):
            return finish("stopped", "已停止")
    return finish("success", "已提交全部订单，请在官方 App 核对并支付")
