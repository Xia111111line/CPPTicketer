"""Terminal order preview and confirmation. No transient account files are written."""
from datetime import datetime
import time
import uuid

from rich.prompt import Prompt
from core.orders import InvalidOrder, OrderRequest
from services.orders import simulate, submit_confirmed
from webui.security import data_root


def reset_selection(config, env_file, event_id=None):
    config.update(env_file=env_file, event_id=event_id, ticket_info=None,
                  purchaser_ids=None, ticket_count=1, purchase_limit=None)
    if "presale_time" in config:
        config["presale_time"] = None


def set_interval(app, config, key, title, minimum):
    value = Prompt.ask(f"{title}（毫秒，至少 {minimum}）", default=str(config.get(key, minimum)))
    try:
        delay = int(value)
        if not minimum <= delay <= 600000:
            raise ValueError
        config[key] = delay
    except ValueError:
        app.console.print(f"请输入 {minimum} 至 600000 之间的整数，本次未修改")
        Prompt.ask("按回车键继续", default="")


def order_from_config(config, mode=None):
    ticket = config.get("ticket_info") or {}
    real = bool(ticket.get("realnameAuth") or ticket.get("isRealName"))
    count = config.get("ticket_count")
    limit = ticket.get("purchaseNum")
    if isinstance(limit, int) and limit > 0 and isinstance(count, int) and count > limit:
        raise InvalidOrder("购买数量超出票种限购数量")
    return OrderRequest.parse({
        "env_file": config.get("env_file"), "event_id": config.get("event_id"),
        "ticket_id": ticket.get("id"), "count": count,
        "purchaser_ids": config.get("purchaser_ids") if real else [],
        "order_mode": config.get(f"{mode}_mode", "merge") if real and mode else "merge",
    }, allow_anonymous=not real)


def show_summary(app, order, config):
    info = config["ticket_info"]
    app.console.print(f"账号环境 {order.env_file}    活动 {order.event_id}")
    app.console.print(f"票种 {info.get('ticketName') or info.get('name', '')} ({order.ticket_id})",
                      markup=False)
    app.console.print(f"购买数量 {order.count} 张    购买人 {len(order.purchaser_ids)} 位")
    app.console.print("按购买人拆单" if order.mode == "separate" else "合并提交")
    if order.purchaser_ids:
        app.console.print("购买人尾号 " + "、".join("****" + p[-3:] for p in order.purchaser_ids))


def manual_order(app):
    config = app.order_config
    try:
        order = order_from_config(config)
        preview = simulate(order, data_root())
        app.console.print(preview["message"])
        show_summary(app, order, config)
        if Prompt.ask("确定提交真实订单并占用购票资格？", choices=["y", "n"], default="n") != "y":
            app.console.print("仅完成本地模拟")
            return
        result = submit_confirmed(order, data_root(), preview["confirmation_token"], True)
        app.console.print(result.message)
    except InvalidOrder as exc:
        app.console.print(str(exc))
    except (Exception, KeyboardInterrupt):
        app.console.print("操作已中断，请先在官方 App 核对订单")
    finally:
        Prompt.ask("按回车键继续", default="")


def run_task(app, mode):
    from webui.workers.orders import run_worker

    config = getattr(app, f"{mode}_config")
    try:
        order = order_from_config(config, mode)
        show_summary(app, order, config)
        options = {
            "env_file": order.env_file, "event_id": order.event_id, "ticket_id": order.ticket_id,
            "purchaser_ids": order.purchaser_ids, "_non_personalized": not order.purchaser_ids,
            f"{mode}_mode": "split" if order.mode == "separate" else "merge",
            "_data_root": str(data_root()),
        }
        if mode == "presale":
            start = datetime.strptime(config.get("presale_time") or "", "%Y-%m-%d %H:%M:%S")
            options.update(count=order.count, manual_start_time_ms=int(start.timestamp() * 1000),
                           delay=config.get("presale_delay", 150))
            app.console.print(f"计划提交时间 {start}")
        else:
            options.update(ticket_count=order.count, refresh_delay=config["refresh_delay"] / 1000,
                           order_delay=config["order_delay"])
            app.console.print("有库存时将提交真实订单")
        if Prompt.ask("确认启动真实购票任务？", choices=["y", "n"], default="n") != "y":
            return
        if mode == "presale" and start.timestamp() <= time.time():
            raise InvalidOrder("计划时间已过，请重新选择")
        app.console.print("按 Ctrl+C 中止。中断后请先核对官方订单")
        run_worker(mode, options, uuid.uuid4().hex, emit=lambda event: app.console.print(event["message"]))
    except InvalidOrder as exc:
        app.console.print(str(exc))
    except ValueError:
        app.console.print("请检查开售时间和配置")
    except (Exception, KeyboardInterrupt):
        app.console.print("任务已中断，请先在官方 App 核对订单")
    finally:
        Prompt.ask("按回车键继续", default="")
