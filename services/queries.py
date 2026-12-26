"""Single normalization and failure contract for read-only web requests."""
from contextlib import contextmanager, suppress
import json

from infrastructure.storage import json_lock, update_json
from services.privacy import public_purchaser
from utils import app_proxy, env2sess
from utils.ticket import check
from utils.ticket.purchase import access_status
from utils.urls import BASE_URL_WEB
from webui.security import existing_env_file_path


class QueryError(Exception):
    def __init__(self, status=502, code="upstream", message="服务暂时不可用，请稍后再试"):
        self.status = status
        self.code = code
        super().__init__(message)


def _status(status):
    if status in (408, 504):
        raise QueryError(504, "timeout", "查询超时，请检查网络后重试")
    if status == 401:
        raise QueryError(401, "login_expired", "账号登录已过期，请重新登录")
    if status in (403, 429):
        raise QueryError(403, "restricted", "访问受限，请稍后在官方 App 核对")
    if not isinstance(status, int) or not 200 <= status < 300:
        raise QueryError()


def _format_error():
    return QueryError(502, "invalid_response", "服务返回的数据格式异常")


@contextmanager
def _client(filename, optional=False):
    path = None
    env = None
    client = None
    if filename or not optional:
        try:
            path = existing_env_file_path(filename)
            env = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(env, dict):
                raise ValueError("环境文件格式错误")
        except (ValueError, OSError) as exc:
            raise QueryError(400, "invalid_input", "请选择有效的账号环境") from exc
    try:
        client = env2sess.env_to_request_session(env) if path else app_proxy.new_program_session()
        yield client
    except QueryError as exc:
        if path and exc.status == 401:
            with json_lock, suppress(OSError, ValueError):
                latest = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(latest, dict) and latest.get("cookie") == env.get("cookie"):
                    update_json(path, {"login_state": "expired"})
        raise
    except Exception as exc:
        if "timeout" in type(exc).__name__.lower():
            raise QueryError(504, "timeout", "查询超时，请检查网络后重试") from exc
        raise QueryError() from exc
    finally:
        if client is not None:
            client.close()


def search_events(env_file, keyword, city, page, size):
    if not keyword or not 1 <= size <= 100 or page < 1:
        raise QueryError(400, "invalid_input", "请输入关键词并检查分页参数")
    with _client(env_file, optional=True) as client:
        rows, _ = fetch_events_page(client, city, keyword, page, size)
        return rows


def fetch_events_page(client, city, keyword, page_no, page_size=20):
    """Use the same provider response contract for terminal and browser searches."""
    try:
        response = client.get(
            BASE_URL_WEB + "allcpp/event/eventMainListV2.do", timeout=10,
            allow_redirects=False, params={
                "city": city or "", "isWannaGo": 0, "keyword": keyword or "",
                "pageNo": page_no, "pageSize": page_size, "sort": 1,
            },
        )
    except Exception as exc:
        if "timeout" in type(exc).__name__.lower():
            raise QueryError(504, "timeout", "查询超时，请检查网络后重试") from exc
        raise QueryError() from exc
    _status(response.status_code)
    try:
        data = response.json()
    except ValueError as exc:
        raise _format_error() from exc
    _status(access_status(response.status_code, data))
    if not isinstance(data, dict) or not isinstance(data.get("isSuccess"), bool):
        raise _format_error()
    if not data["isSuccess"]:
        raise QueryError()
    result = data.get("result")
    if not isinstance(result, dict):
        raise _format_error()
    rows = result.get("list")
    if not isinstance(rows, list) or not all(isinstance(item, dict) for item in rows):
        raise _format_error()
    try:
        return rows, max(len(rows), int(result.get("total") or 0))
    except (ValueError, TypeError, OverflowError) as exc:
        raise _format_error() from exc


def event_tickets(filename, event_id):
    if not event_id:
        raise QueryError(400, "invalid_input", "缺少活动 ID")
    with _client(filename) as client:
        data = check.get_ticket_type_list(client, event_id, 0)
        if data is None:
            _status(getattr(client, "_cpp_status", 502))
            raise _format_error()
        tickets = [{
            "id": t.get("id"), "name": t.get("ticketName") or t.get("name", ""),
            "square": t.get("square", ""), "price": t.get("ticketPrice") or t.get("price", 0),
            "remainder": t.get("remainderNum", 0), "purchase_limit": t.get("purchaseNum", 0),
            "is_real_name": t.get("realnameAuth") or t.get("isRealName", False),
            "sell_start_time": t.get("sellStartTime", 0), "sell_end_time": t.get("sellEndTime", 0),
            "description": t.get("ticketDescription", ""),
        } for t in data["ticketTypeList"]]
        return {"event": data.get("ticketMain", {}), "tickets": tickets, "count": len(tickets)}


def purchasers(filename):
    with _client(filename) as client:
        records = check.get_purchaser_list(client, 0)
        if records is None:
            _status(getattr(client, "_cpp_status", 502))
            raise _format_error()
        return [public_purchaser(p) for p in records]
