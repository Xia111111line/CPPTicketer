"""Local simulation, explicit real submission, and purchaser queries."""
from flask import Blueprint, jsonify, request

from core.orders import InvalidOrder, LoginExpired, OrderRequest
from services import queries
from services.orders import simulate, submit_confirmed
from services.orders_guard import OrderConflict
from webui.security import data_root

order_bp = Blueprint("order", __name__)


@order_bp.errorhandler(InvalidOrder)
def invalid_order(error):
    if isinstance(error, LoginExpired):
        return jsonify(success=False, code="login_expired", error=str(error)), 401
    return jsonify(success=False, error=str(error)), 409 if isinstance(error, OrderConflict) else 400


@order_bp.post("/test")
def test_order():
    order = OrderRequest.parse(request.get_json(silent=True))
    return jsonify(success=True, data=simulate(order, data_root()))


@order_bp.post("/submit")
def submit_order():
    data = request.get_json(silent=True)
    order = OrderRequest.parse(data)
    result = submit_confirmed(order, data_root(), data.get("confirmation_token"), data.get("confirmed"))
    return jsonify(success=True, data={
        **result.public(), "mode": order.mode, "results": list(result.results),
        "login_expired": any(row["login_expired"] for row in result.results),
    })


@order_bp.post("/purchasers")
def get_purchasers():
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        raise InvalidOrder("请提交账号信息")
    rows = queries.purchasers(payload.get("env_file"))
    return jsonify(success=True, data={"purchasers": rows, "count": len(rows)})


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
                    "message": "代理连接失败"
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
                    "message": f"直连请求失败，耗时 {elapsed_ms}ms"
                }
            })
        finally:
            session.close()
    except Exception:
        return jsonify({"success": False, "error": "无法测试连接"}), 500
