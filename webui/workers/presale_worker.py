"""
预售模式抢票工作进程
"""
import json
import time
import random
import os
import sys
from datetime import datetime

# 添加项目根目录到路径
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

from utils.env2sess import env_to_request_session
from utils.ticket.purchase import submit_ticket_order_with_details
from utils.notification.yhchat import create_notifier_from_config
from webui.security import existing_env_file_path
from utils.proxy.generic_proxy import mask_proxy_url


def get_random_delay_ms(base_delay_ms: int) -> float:
    """
    生成随机延迟（基准延迟 ± 10-50ms）
    Args:
        base_delay_ms: 基准延迟（毫秒）
    Returns:
        随机延迟（秒）
    """
    random_offset = random.uniform(-0.05, 0.05)
    ms_delay = random.uniform(0.01, 0.05)
    actual_delay = (base_delay_ms / 1000) + random_offset + ms_delay
    return max(0.01, actual_delay)


def get_ticket_info(session, ticket_id, event_id, log_func):
    """
    通过活动 ID 获取票种列表，并返回目标票种（包含开售时间）。
    """
    try:
        from utils.urls import BASE_URL_WEB, GET_TICKET_TYPE_URL

        response = session.get(
            BASE_URL_WEB + GET_TICKET_TYPE_URL,
            params={"eventMainId": str(event_id)},
            timeout=10
        )
        try:
            data = response.json()
        except Exception:
            data = {}

        if not (200 <= response.status_code < 300) or not isinstance(data, dict):
            message = data.get("message", "") if isinstance(data, dict) else ""
            if not message:
                message = f"HTTP {response.status_code}"
            log_func(f"读取开售时间失败: 活动 {event_id}，{message}")
            return None

        result = data.get("result") if isinstance(data.get("result"), dict) else {}
        ticket_list = result.get("ticketTypeList") or data.get("ticketTypeList") or []
        if not ticket_list:
            message = data.get("message") or "票种列表为空"
            log_func(f"读取开售时间失败: 活动 {event_id}，{message}")
            return None

        for ticket in ticket_list:
            if str(ticket.get("id")) == str(ticket_id):
                return ticket

        log_func(f"活动 {event_id} 的票种列表中没有找到票种 {ticket_id}")
        return None
    except Exception as e:
        log_func(f"读取开售时间异常: {e}")
        return None


def wait_for_sale_start(sell_start_time_ms, time_offset, log_func, log_file, early_wakeup_seconds=0):
    """
    等待到开售时间
    Args:
        sell_start_time_ms: 开售时间（毫秒时间戳）
        time_offset: 时间偏移（秒）
        log_func: 日志函数
        log_file: 日志文件路径，用于写入状态标记
        early_wakeup_seconds: 提前醒来准备代理池的秒数
    Returns:
        实际开售时间（秒时间戳，考虑偏移）；缺少开售时间时返回 None
    """
    if not sell_start_time_ms:
        log_func("错误: 未获取到开票时间，本次任务停止，不会发送下单请求")
        return None

    # 转换为秒
    sell_start_time = sell_start_time_ms / 1000

    # time_offset = NTP时间 - 本地时间，因此本地时钟应提前 time_offset 触发。
    adjusted_sell_start = sell_start_time - time_offset
    wakeup_time = adjusted_sell_start - max(0, early_wakeup_seconds)

    current_time = time.time()

    # 格式化时间显示
    sell_start_str = datetime.fromtimestamp(sell_start_time).strftime("%Y-%m-%d %H:%M:%S")
    adjusted_str = datetime.fromtimestamp(adjusted_sell_start).strftime("%Y-%m-%d %H:%M:%S")

    log_func(f"计划开抢时间: {sell_start_str}")
    log_func(f"考虑时间偏移后: {adjusted_str}")

    # 如果还没到开售时间，等待
    wait_seconds = wakeup_time - current_time

    if wait_seconds > 0:
        log_func(f"[状态] 等待中 - 还剩 {wait_seconds:.1f} 秒")

        # 分段等待，避免长时间阻塞
        while wait_seconds > 0:
            if wait_seconds > 60:
                sleep_time = min(60, wait_seconds)
            elif wait_seconds > 10:
                sleep_time = min(10, wait_seconds)
            else:
                sleep_time = min(1, wait_seconds)

            time.sleep(sleep_time)
            current_time = time.time()
            wait_seconds = wakeup_time - current_time

            if wait_seconds > 0:
                log_func(f"[状态] 等待中 - 还剩 {wait_seconds:.1f} 秒")

        if early_wakeup_seconds > 0:
            remaining = max(0, adjusted_sell_start - time.time())
            log_func(f"[状态] 即将开抢 - 开始预热代理池，距正式开抢约 {remaining:.1f} 秒")
        else:
            log_func("[状态] 等待结束 - 开售时间到！开始抢票")
    else:
        if adjusted_sell_start > current_time:
            remaining = adjusted_sell_start - current_time
            log_func(f"[状态] 即将开抢 - 距离开抢还有 {remaining:.1f} 秒，开始预热代理池")
        else:
            log_func(f"开抢时间已过 {abs(adjusted_sell_start - current_time):.1f} 秒，立即开始抢票")

    return adjusted_sell_start


def presale_worker(config: dict, process_id: str):
    """
    预售模式抢票工作进程
    """
    # 日志文件路径 - 使用绝对路径
    script_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    log_dir = os.path.join(script_dir, "logs")
    os.makedirs(log_dir, exist_ok=True)
    log_file = os.path.join(log_dir, f"presale_{process_id}.log")

    def log(message):
        timestamp = time.strftime("%Y-%m-%d %H:%M:%S")
        log_msg = f"[{timestamp}] {message}"
        print(log_msg)
        with open(log_file, "a", encoding="utf-8") as f:
            f.write(log_msg + "\n")

    # 初始化云湖通知器
    notifier = create_notifier_from_config(config)
    if notifier.enabled:
        log("云湖通知已启用")

    try:
        log(f"预售模式进程 {process_id} 启动")
        log(f"配置: {json.dumps(config, ensure_ascii=False)}")

        # 加载环境
        env_file = config.get("env_file")
        try:
            env_path = existing_env_file_path(env_file)
        except (ValueError, FileNotFoundError):
            log(f"错误: 环境文件不存在 {env_file}")
            return

        with open(env_path, "r", encoding="utf-8") as f:
            env = json.load(f)

        # 创建会话
        use_global_proxy = bool(config.get("use_global_proxy", True))
        session = env_to_request_session(env, use_app_proxy=use_global_proxy)
        log("会话创建成功")

        # 获取配置
        ticket_id = config.get("ticket_id")
        event_id = str(config.get("event_id") or "").strip()
        purchaser_ids = config.get("purchaser_ids", "")
        ticket_count = config.get("count", 1)  # 前端使用count
        delay_ms = config.get("delay", 150)  # 普通模式延迟(毫秒)
        burst_delay_ms = config.get("burst_delay", 70)  # 爆发模式延迟(毫秒)
        time_offset = config.get("time_offset", 0)  # 时间偏移(秒)
        debug_mode = config.get("debug_mode", False)
        presale_mode = config.get("presale_mode", "merge")
        # 猛攻模式配置
        aggressive_mode = config.get("aggressive_mode", False)
        aggressive_delay_ms = config.get("aggressive_delay", 50)  # 猛攻延迟(毫秒)
        aggressive_count = config.get("aggressive_count", 20)  # 猛攻次数
        
        # 使用全局通用代理列表（URL/API 导入后保存的 servers）。
        proxy_type = "none"
        proxy_config = {}
        if use_global_proxy:
            try:
                from utils.config import get_current_proxy_config
                current_proxy = get_current_proxy_config()
                proxy_type = current_proxy.get("type", "none")
                proxy_config = current_proxy.get("config", {})
                if proxy_type != "none":
                    log(f"[代理] 使用全局代理列表: {len(proxy_config.get('servers') or [])} 个")
            except Exception as e:
                log(f"获取全局代理配置失败: {e}")

        if not ticket_id:
            log("错误: 未设置票种ID")
            return

        log(f"票种ID: {ticket_id}")
        log(f"购买数量: {ticket_count}")
        log(f"抢票延迟: {delay_ms}ms")
        log(f"爆发延迟: {burst_delay_ms}ms")
        log(f"时间偏移: {time_offset*1000:.2f}ms")
        if aggressive_mode:
            log(f"猛攻模式: 启用 (延迟{aggressive_delay_ms}ms, 次数{aggressive_count})")

        # 解析购买者ID
        purchaser_id_list = [pid.strip() for pid in purchaser_ids.split(",") if pid.strip()]

        # 手动填写的时间优先；未填写时再尝试从票种接口读取开售时间。
        manual_start_time_ms = config.get("manual_start_time_ms")
        if manual_start_time_ms not in (None, ""):
            try:
                manual_start_time_ms = int(manual_start_time_ms)
                if manual_start_time_ms <= 0:
                    raise ValueError
            except (TypeError, ValueError):
                log("错误: 手动填写的抢票时间格式无效，本次任务停止，不会发送下单请求")
                return
            start_time_ms = manual_start_time_ms
            start_time_str = datetime.fromtimestamp(start_time_ms / 1000).strftime("%Y-%m-%d %H:%M:%S")
            log(f"[开票时间] 使用手动填写的抢票时间: {start_time_str}")
        else:
            if not event_id:
                log("错误: 未填写“抢票时间”，且未提供活动ID，无法读取开售时间。本次任务停止，不会发送下单请求。")
                return

            log(f"正在读取活动 {event_id} 的票种信息...")
            ticket_info = get_ticket_info(session, ticket_id, event_id, log)
            sell_start_time_ms = None
            if ticket_info:
                sell_start_time_ms = ticket_info.get("sellStartTime")
                ticket_name = ticket_info.get("ticketName") or ticket_info.get("name", "")
                log(f"票种名称: {ticket_name}")

            if not sell_start_time_ms:
                log("错误: 未获取到票种开售时间，且未填写“抢票时间”。本次任务停止，不会发送下单请求。")
                return

            start_time_ms = sell_start_time_ms
            log("[开票时间] 使用票种接口返回的开售时间")

        # 提前 5 秒醒来启动代理池，避免数小时等待期间持续消耗代理额度。
        start_time = wait_for_sale_start(start_time_ms, time_offset, log, log_file, early_wakeup_seconds=5)
        if start_time is None:
            return

        # 初始化代理池
        proxy_pool = None
        if proxy_type != "none":
            try:
                from utils.proxy.proxy_pool import get_proxy_pool
                proxy_pool = get_proxy_pool(process_id, proxy_type, proxy_config)
                if proxy_pool:
                    log(f"[代理池] 已启动，共 {len(proxy_config.get('servers') or [])} 个代理")
                    status = proxy_pool.get_status()
                    log(f"[代理池] 当前可用: {status['valid_count']}/{status['target_size']} 个")
                else:
                    log(f"[代理] 代理已禁用或未配置")
            except Exception as e:
                log(f"[代理池] 启动失败: {e}")

        if proxy_pool:
            log(f"[代理池] 已启用，轮换使用代理列表")

        # 等完代理预热后的最后几秒
        remaining = start_time - time.time()
        if remaining > 0:
            log(f"[状态] 等待中 - 还剩 {remaining:.1f} 秒")
            while remaining > 0:
                time.sleep(min(1, remaining))
                remaining = start_time - time.time()
        log("[状态] 等待结束 - 开售时间到！开始抢票")

        burst_mode_end_time = start_time + 2  # 爆发模式持续2秒

        log(f"开始抢票... 前2秒使用爆发模式({burst_delay_ms}ms)，之后使用正常模式({delay_ms}ms)")
        log(f"实际开抢时间: {time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(start_time))}")

        # 初始化抢票循环变量
        order_count = 0
        success_count = 0  # 成功订单数（分离模式下可能有多单）
        aggressive_remaining = 0  # 剩余猛攻次数
        in_aggressive_mode = False  # 是否在猛攻模式中

        # 分离模式：需要抢ticket_count单；合并模式：只需成功1单
        target_success = ticket_count if presale_mode == "split" else 1

        log(f"目标：成功抢购 {target_success} 单")

        while success_count < target_success:
            try:
                current_time = time.time()

                # 判断是否在爆发模式时间内（开抢后2秒内）
                in_burst_mode = current_time < burst_mode_end_time

                # 计算本次延迟
                if in_aggressive_mode:
                    delay = get_random_delay_ms(aggressive_delay_ms)
                    mode_text = f"猛攻模式(剩余{aggressive_remaining}次)"
                elif in_burst_mode:
                    delay = get_random_delay_ms(burst_delay_ms)
                    mode_text = "爆发模式"
                else:
                    delay = get_random_delay_ms(delay_ms)
                    mode_text = "正常模式"

                log(f"[{mode_text}] 第{order_count+1}次下单，延迟: {delay*1000:.2f}ms")

                time.sleep(delay)

                # 检查是否需要从代理池获取新代理（预热好的代理）
                if proxy_pool and (order_count % 5 == 0 or not session.proxies):  # 每5次请求或没有代理时，尝试获取缓存代理
                    try:
                        cached_proxy = proxy_pool.get_proxy()
                        if cached_proxy:
                            session.proxies = cached_proxy
                            log(f"[代理池] 切换到代理: {mask_proxy_url(cached_proxy)}")
                    except Exception as e:
                        log(f"[代理池] 获取代理失败: {e}")

                # 提交订单
                if presale_mode == "split" and purchaser_id_list:
                    purchaser_id = purchaser_id_list[success_count % len(purchaser_id_list)]
                    result, retry, should_stop, details = submit_ticket_order_with_details(session, ticket_id, purchaser_id, debug_mode, 1, notifier, use_global_proxy_rotation=use_global_proxy)
                else:
                    result, retry, should_stop, details = submit_ticket_order_with_details(session, ticket_id, purchaser_ids, debug_mode, ticket_count, notifier, use_global_proxy_rotation=use_global_proxy)

                order_count += 1
                
                # 检查是否应该停止（限购等情况）
                if should_stop:
                    message = details.get("message", "") if details else ""
                    log(f"检测到限购或不可重试错误: {message}")
                    log("停止抢票")
                    break

                # 检查是否需要切换代理（请求频繁或失败）
                if proxy_pool and details:
                    message = details.get("message", "")
                    # 请求频繁、ACL、连接失败等情况都切换代理
                    if any(kw in message for kw in ["频繁", "acl", "custom", "proxy", "连接"]):
                        try:
                            log(f"[代理池] 检测到'{message[:20]}...'，切换到新代理")
                            new_proxy = proxy_pool.get_proxy()
                            if new_proxy:
                                session.proxies = new_proxy
                                log(f"[代理池] 已切换到新代理: {mask_proxy_url(new_proxy)}")
                        except Exception as e:
                            log(f"[代理池] 切换代理失败: {e}")

                # 检查是否需要进入猛攻模式（仅对通道拥挤触发）
                message = details.get("message", "") if details else ""
                if aggressive_mode and not in_aggressive_mode and not result:
                    if "拥挤" in message:
                        in_aggressive_mode = True
                        aggressive_remaining = aggressive_count
                        log(f"[猛攻模式] 检测到通道拥挤，启动猛攻模式！高速重试{aggressive_count}次")

                # 如果在猛攻模式中，递减计数
                if in_aggressive_mode:
                    aggressive_remaining -= 1
                    if aggressive_remaining <= 0:
                        in_aggressive_mode = False
                        log("[猛攻模式] 高速重试次数用完，恢复正常模式")

                if result:
                    success_count += 1
                    pay_url = details.get("pay_url") if details else None
                    order_info = details.get("order_info") if details else None
                    log(f"第 {success_count}/{target_success} 单抢票成功！共尝试 {order_count} 次")
                    if in_aggressive_mode:
                        log("[猛攻模式] 下单成功，退出猛攻模式")
                        in_aggressive_mode = False
                        aggressive_remaining = 0
                    if order_info:
                        log(f"订单信息: {order_info}")
                    if pay_url:
                        log(f"支付链接: {pay_url}")
                    else:
                        # 如果没有支付链接，尝试生成
                        try:
                            from utils.payment.alipay_convert import AiliPay
                            alipay = AiliPay()
                            pay_url = alipay.convert_alipay_to_h5(order_info)
                            if pay_url:
                                log(f"支付链接: {pay_url}")
                        except Exception as e:
                            log(f"支付链接生成失败: {e}")

                    # 发送抢票成功通知
                    try:
                        if notifier.enabled:
                            notifier.notify_purchase_success("预售抢票", f"票种ID: {ticket_id}", pay_url, order_info)
                    except Exception:
                        pass  # 通知失败不影响抢票

                    # 如果已达到目标，退出循环
                    if success_count >= target_success:
                        break

                    # 分离模式下，抢下一单前稍微延迟
                    if presale_mode == "split":
                        log("等待1秒后抢下一单...")
                        time.sleep(1)
                else:
                    # 检查是否是余票不足
                    if "余票" in message:
                        log(f"[余票不足] {message}")
                        if in_aggressive_mode:
                            in_aggressive_mode = False
                            aggressive_remaining = 0
                            log("[猛攻模式] 余票不足，退出猛攻模式")
                        # 余票不足时继续尝试，因为可能会有回流票

                    if not retry:
                        log(f"无需重试，抢票失败 (尝试 {order_count} 次)")
                        if details and details.get("message"):
                            log(f"失败原因: {details['message']}")
                        break

                    if order_count % 10 == 0:
                        log(f"已尝试 {order_count} 次...")

            except Exception as e:
                log(f"下单异常: {e}")
                time.sleep(1)

        if success_count == 0:
            log(f"抢票结束，未成功。共尝试 {order_count} 次")
        elif success_count < target_success:
            log(f"抢票结束，部分成功。成功 {success_count}/{target_success} 单，共尝试 {order_count} 次")
        else:
            log(f"抢票成功！共成功 {success_count} 单，尝试 {order_count} 次")

    except Exception as e:
        log(f"进程异常: {e}")
        import traceback
        log(traceback.format_exc())
    finally:
        # 停止代理池
        try:
            if proxy_pool:
                from utils.proxy.proxy_pool import stop_proxy_pool
                stop_proxy_pool(process_id)
                log("[代理池] 已停止")
        except:
            pass


if __name__ == "__main__":
    # 测试
    test_config = {
        "env_file": "environment_test.json",
        "ticket_id": "1234",
        "purchaser_ids": "123,456",
        "count": 1,
        "delay": 150,
        "burst_delay": 70,
        "debug_mode": True
    }
    presale_worker(test_config, "test")
