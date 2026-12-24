"""
下单测试API
"""
import os
import sys
import json
from flask import Blueprint, jsonify, request
from webui.security import existing_env_file_path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))

order_bp = Blueprint('order', __name__)


@order_bp.route('/test', methods=['POST'])
def test_order():
    """测试下单"""
    try:
        data = request.get_json()
        env_file = data.get('env_file')
        ticket_id = data.get('ticket_id')
        purchaser_ids = data.get('purchaser_ids', '')
        count = data.get('count', 1)
        debug_mode = data.get('debug_mode', False)
        order_mode = data.get('order_mode', 'separate')  # 'separate' 分离模式, 'combined' 合并模式
        use_proxy = data.get('use_proxy', True)

        try:
            file_path = existing_env_file_path(env_file)
        except (ValueError, FileNotFoundError) as e:
            return jsonify({"success": False, "error": str(e)}), 400

        if not ticket_id:
            return jsonify({"success": False, "error": "缺少票种ID"}), 400

        with open(file_path, "r", encoding="utf-8") as f:
            env = json.load(f)

        from utils.env2sess import env_to_request_session
        from utils.ticket.purchase import submit_ticket_order_with_details

        from utils.config import get_current_proxy_config
        proxy_type = "generic" if use_proxy and get_current_proxy_config().get("type") != "none" else "none"
        session = env_to_request_session(env, use_app_proxy=use_proxy)

        # 处理购买者ID
        if order_mode == 'combined':
            # 合并模式：所有购买者一起下单
            result, retry, should_stop, details = submit_ticket_order_with_details(session, ticket_id, purchaser_ids, debug_mode, count, None, use_global_proxy_rotation=use_proxy)
            return jsonify({
                "success": True,
                "data": {
                    "result": result,
                    "retry": retry,
                    "should_stop": should_stop,
                    "mode": "combined",
                    "use_proxy": use_proxy and proxy_type != "none",
                    "proxy_type": proxy_type,
                    "pay_url": details.get("pay_url"),
                    "order_info": details.get("order_info"),
                    "message": details.get("message")
                }
            })
        else:
            # 分离模式：每个购买者单独下单
            purchaser_list = [p.strip() for p in purchaser_ids.split(',') if p.strip()]
            results = []

            for purchaser_id in purchaser_list:
                result, retry, should_stop, details = submit_ticket_order_with_details(session, ticket_id, purchaser_id, debug_mode, 1, None, use_global_proxy_rotation=use_proxy)
                results.append({
                    "purchaser_id": purchaser_id,
                    "result": result,
                    "retry": retry,
                    "should_stop": should_stop,
                    "pay_url": details.get("pay_url"),
                    "order_info": details.get("order_info"),
                    "message": details.get("message")
                })

                if should_stop:
                    break

            return jsonify({
                "success": True,
                "data": {
                    "results": results,
                    "mode": "separate",
                    "use_proxy": use_proxy and proxy_type != "none",
                    "proxy_type": proxy_type,
                    "total": len(purchaser_list),
                    "success_count": sum(1 for r in results if r["result"])
                }
            })

    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@order_bp.route('/purchasers', methods=['POST'])
def get_purchasers():
    """获取购买人列表"""
    try:
        data = request.get_json()
        env_file = data.get('env_file')

        try:
            file_path = existing_env_file_path(env_file)
        except (ValueError, FileNotFoundError) as e:
            return jsonify({"success": False, "error": str(e)}), 400

        with open(file_path, "r", encoding="utf-8") as f:
            env = json.load(f)

        from utils.env2sess import env_to_request_session
        from utils.ticket.check import get_purchaser_list

        session = env_to_request_session(env)
        purchasers = get_purchaser_list(session)

        if purchasers is None:
            return jsonify({"success": False, "error": "获取购买人列表失败，请检查是否已登录"}), 400

        # 格式化购买人信息（与TUI保持一致）
        formatted_purchasers = []
        for p in purchasers:
            formatted_purchasers.append({
                "id": p.get("id"),
                "realname": p.get("realname", ""),
                "idcard": p.get("idcard", ""),
                "mobile": p.get("mobile", ""),
                "isSelf": p.get("isSelf", False)
            })

        return jsonify({
            "success": True,
            "data": {
                "purchasers": formatted_purchasers,
                "count": len(formatted_purchasers)
            }
        })

    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500


@order_bp.route('/test_proxy_latency', methods=['POST'])
def test_proxy_latency():
    """测试全局代理列表（或直连）访问 cp.allcpp.cn 的延迟"""
    try:
        import requests
        import time
        from utils.config import get_proxy_config
        from utils.proxy.generic_proxy import test_proxy_servers

        url = "https://cp.allcpp.cn/"
        proxy_config = get_proxy_config()
        servers = proxy_config.get("servers") or []

        if servers:
            results = test_proxy_servers(servers, timeout=10, target_url=url)
            successes = [item for item in results if item.get("success")]
            chosen = min(successes, key=lambda item: item.get("latency_ms", 10 ** 9)) if successes else (results[0] if results else None)
            if not chosen:
                return jsonify({"success": False, "error": "没有可测试的代理"}), 400
            if successes:
                return jsonify({
                    "success": True,
                    "data": {
                        "use_proxy": True, "proxy_type": "generic", "proxy": chosen.get("proxy"),
                        "url": url, "latency_ms": chosen.get("latency_ms"),
                        "status_code": chosen.get("status_code"),
                        "message": f"连接成功，延迟 {chosen.get('latency_ms')}ms (HTTP {chosen.get('status_code')})"
                    }
                })
            return jsonify({
                "success": True,
                "data": {
                    "use_proxy": True, "proxy_type": "generic", "proxy": chosen.get("proxy"),
                    "url": url, "latency_ms": chosen.get("latency_ms", 0),
                    "status_code": "PROXY_ERROR",
                    "message": f"代理连接失败: {chosen.get('error') or '未知错误'}"
                }
            })

        session = requests.Session()
        session.trust_env = False
        started = time.time()
        try:
            response = session.get(url, timeout=10, headers={
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.0'
            })
            elapsed_ms = int((time.time() - started) * 1000)
            return jsonify({
                "success": True,
                "data": {
                    "use_proxy": False, "proxy_type": "none", "proxy": None,
                    "url": url, "latency_ms": elapsed_ms, "status_code": response.status_code,
                    "message": f"直连成功，延迟 {elapsed_ms}ms (HTTP {response.status_code})"
                }
            })
        except Exception as e:
            elapsed_ms = int((time.time() - started) * 1000)
            status_code = "TIMEOUT" if isinstance(e, requests.exceptions.Timeout) else "ERROR"
            return jsonify({
                "success": True,
                "data": {
                    "use_proxy": False, "proxy_type": "none", "proxy": None,
                    "url": url, "latency_ms": elapsed_ms, "status_code": status_code,
                    "message": f"直连请求失败，耗时 {elapsed_ms}ms: {str(e)[:100]}"
                }
            })
        finally:
            session.close()
    except Exception as e:
        return jsonify({"success": False, "error": str(e)}), 500
