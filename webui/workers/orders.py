"""Shared worker lifecycle. Emit only bounded, non-personal progress to the manager."""
from __future__ import annotations

import math
import time
from threading import Event

from core.orders import InvalidOrder, OrderRequest
from infrastructure.logs import worker_logger
from services.orders import execute, load_account, mark_expired, order_session, ticket_for_order, verify_order
from services.orders_guard import OrderConflict, OrderGuard
from utils.notification.yhchat import create_notifier_from_config
from webui.security import PROJECT_ROOT


def _seconds(value, maximum=3600):
    seconds = float(value)
    if not math.isfinite(seconds) or seconds < 0 or seconds > maximum:
        raise InvalidOrder("等待时间无效")
    return seconds


def _ready(mode, session, order, config, stop, report):
    if mode == "presale":
        start = config.get("manual_start_time_ms")
        if start in (None, ""):
            start = ticket_for_order(session, order).get("sellStartTime")
        if not start or int(start) <= 0:
            raise InvalidOrder("无法获取开售时间，未提交")
        offset = float(config.get("time_offset", 0))
        if not -60 <= offset <= 60:
            raise InvalidOrder("时间偏移超出范围")
        scheduled = int(start) / 1000
        # Positive offsets prepare the account early and never submit before
        # the confirmed sale time. A negative offset delays execution.
        deadline = scheduled - min(0.0, offset)
        prepare = scheduled - offset
        if time.time() < deadline:
            report("waiting", "正在等待计划时间")
        while not stop.is_set():
            now = time.time()
            if now > deadline + 30:
                raise InvalidOrder("已错过计划时间，未提交")
            if now >= prepare:
                if now >= deadline:
                    return ticket_for_order(session, order)
                # Check the selection early, then refresh it at the deadline.
                ticket_for_order(session, order)
                prepare = deadline
                continue
            stop.wait(min(prepare - now, 30.0))
        return None

    interval = max(1.0, _seconds(config.get("refresh_delay", 1)))
    report("running", "正在核对库存")
    while not stop.is_set():
        ticket = ticket_for_order(session, order)
        end = int(ticket.get("sellEndTime") or 0)
        if end and end <= time.time() * 1000:
            raise InvalidOrder("销售已结束")
        if int(ticket["remainderNum"]) >= (1 if order.mode == "separate" else order.count):
            return ticket
        stop.wait(interval)
    return None


def _notify(mode, config, result, log):
    if result.completed_count == 0:
        return
    try:
        notifier = create_notifier_from_config(config)
        if not notifier.enabled:
            return
        if result.status == "success":
            sent = notifier.notify_purchase_success("预售任务" if mode == "presale" else "回流任务",
                                                    "请在官方 App 核对订单")
        else:
            sent = notifier.notify_error(result.message)
        log("通知已发送" if sent else "发送通知失败")
    except Exception:
        log("发送通知失败")


def run_worker(mode, config, process_id, emit=None, stop_event=None):
    root = config.get("_data_root") or PROJECT_ROOT
    stop = stop_event if stop_event is not None else Event()
    log = worker_logger(mode, process_id, root=root)
    try:
        _process(mode, config, root, emit, stop, log)
    finally:
        if hasattr(log, "close"):
            log.close()


def _process(mode, config, root, emit, stop, log):
    target, completed = 1, 0
    submitted = False

    def report(status, message, done=0):
        nonlocal completed
        completed = done
        log(message)
        if emit:
            emit({"status": status, "message": message,
                  "completed_count": done, "target_count": target})

    try:
        count = config.get("count" if mode == "presale" else "ticket_count", 1)
        order = OrderRequest.parse(
            {**config, "count": count, "order_mode": config.get(f"{mode}_mode", "merge"),
             "use_proxy": config.get("use_global_proxy", True)},
            allow_missing_event=mode == "presale" and bool(config.get("manual_start_time_ms")),
            allow_anonymous=config.get("_non_personalized") is True,
        )
        target = order.count if order.mode == "separate" else 1
        if not order.event_id:
            raise InvalidOrder("请先补充活动 ID，以便核对票种")
        if stop.is_set():
            report("stopped", "已停止")
            return
        env, account = load_account(root, order.env_file)
        with order_session(env, order) as session:
            try:
                ticket = _ready(mode, session, order, config, stop, report)
            finally:
                if getattr(session, "_cpp_status", None) == 401:
                    mark_expired(root, order.env_file, account)
            if ticket is None or stop.is_set():
                report("stopped", "已停止")
                return
            verify_order(session, order, root, account, ticket)
            delay_key = "delay" if mode == "presale" else "order_delay"
            delay = _seconds(config.get(delay_key, 150), 600000) / 1000
            attempts = int(config.get("max_order_attempts", 3))
            report("running", "准备提交，请勿重复操作")
            submitted = True
            result = execute(
                order, session, OrderGuard(root), account, attempts=attempts,
                delay=delay, stop_event=stop,
                progress=lambda n: report("running", f"已提交 {n}/{target} 单", n),
            )
    except OrderConflict as exc:
        report("needs_review", str(exc), completed)
        return
    except InvalidOrder as exc:
        report("error", str(exc), completed)
        return
    except Exception:
        if submitted:
            report("needs_review", "结果不明，请先在官方 App 核对订单", completed)
        else:
            report("error", "任务准备失败，请检查账号和任务设置")
        return

    # IPC counts orders. A single combined order can contain multiple tickets.
    done = result.completed_count if order.mode == "separate" else int(result.completed_count > 0)
    report(result.status, result.message, done)
    _notify(mode, config, result, log)
