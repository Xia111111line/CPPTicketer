"""Single-attempt transport. Unknown results always require a manual check."""
import random
import time

from core.orders import Attempt
from utils.signer.gen import generate_signature
from utils.urls import PAY_TICKET_URL, BASE_URL_WEB


def access_status(status, result=None):
    """Recognize application-level rejections even when HTTP is successful."""
    if status in (401, 403, 429):
        return status
    if not isinstance(result, dict) or result.get("isSuccess") is True:
        return status
    message = str(result.get("message") or "").lower()
    if any(word in message for word in (
        "未登录", "登录失效", "登录已失效", "登录过期", "登录已过期", "重新登录", "请先登录", "请登录",
    )):
        return 401
    if any(word in message for word in ("acl", "频繁", "受限", "风控", "限流", "禁止访问", "too many requests")):
        return 403
    return status


def check_ip_blocked(response, result) -> bool:
    return access_status(response.status_code, result) in (401, 403, 429)


def generate_signature_params(ticket_type_id: str) -> dict:
    """
    生成签名参数
    """
    charset = "ABCDEFGHJKMNPQRSTWXYZ"
    nonce = ''.join(random.choices(charset, k=5))
    timestamp = int(time.time() * 1000)
    sign = generate_signature(timestamp, nonce, ticket_type_id)

    return {
        "nonce": nonce,
        "timeStamp": str(timestamp),
        "sign": sign
    }


_UNKNOWN = Attempt("unknown", "提交结果不明，已停止。请先在官方 App 核对订单")
_RESTRICTED = Attempt("restricted", "访问受限或登录失效，已停止提交")


def classify_response(response) -> Attempt:
    """Only a recognized explicit refusal can be considered for a retry."""
    if response.status_code == 401:
        return Attempt("restricted", "登录已失效，请重新登录", expired=True)
    if check_ip_blocked(response, None):
        return _RESTRICTED
    if not 200 <= response.status_code < 300:
        return _UNKNOWN
    try:
        result = response.json()
    except Exception:
        return _UNKNOWN
    if not isinstance(result, dict):
        return _UNKNOWN
    if result.get("isSuccess") is True:
        return Attempt("success", "已提交，请在官方 App 核对并支付")
    if access_status(response.status_code, result) == 401:
        return Attempt("restricted", "登录已失效，请重新登录", expired=True)
    if check_ip_blocked(response, result):
        return _RESTRICTED
    message = str(result.get("message", ""))
    if any(s in message for s in ("超时", "结果未知", "处理中", "重复", "已购买", "已有订单")):
        return _UNKNOWN
    if result.get("isSuccess") is not False:
        return _UNKNOWN
    if any(s in message for s in ("限购", "已售罄", "余票不足", "停售", "实名", "已结束")):
        return Attempt("failed", "订单未获受理，请在官方 App 检查库存及购票资格")
    if any(s in message for s in ("开票时间未到", "未开始", "通道拥挤")):
        return Attempt("retryable", "平台暂未受理订单")
    return Attempt("failed", "平台未受理订单，请在官方 App 检查")


def submit_once(session, ticket_id: str, purchaser_id: str, count: int) -> Attempt:
    try:
        data = {
            **generate_signature_params(ticket_id),
            "ticketTypeId": ticket_id,
            "count": count,
            "purchaserIds": purchaser_id,
        }
    except Exception:
        return Attempt("failed", "无法准备订单，未提交")
    try:
        response = session.post(
            BASE_URL_WEB + PAY_TICKET_URL, json=data, timeout=10, allow_redirects=False
        )
        return classify_response(response)
    except Exception:
        # The server may already have accepted the order.
        return _UNKNOWN
