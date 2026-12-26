"""Read-only ticket queries. A rejected request is never retried here."""
import time

from utils.ticket.purchase import access_status
from utils.urls import GET_TICKET_TYPE_URL, GET_PURCHASER_LIST_URL, BASE_URL_WEB, TICKET_INFO_URL


def _fetch(session, path, base_delay, params=None):
    if base_delay:
        time.sleep(max(0.0, float(base_delay)))
    try:
        response = session.get(BASE_URL_WEB + path, params=params, timeout=10, allow_redirects=False)
        session._cpp_status = response.status_code
        if not 200 <= response.status_code < 300:
            return None
        try:
            data = response.json()
        except ValueError:
            # A malformed body on a 2xx response is not a transport failure.
            return None
        session._cpp_status = access_status(response.status_code, data)
        if session._cpp_status in (401, 403, 429):
            return None
        if isinstance(data, dict) and data.get("isSuccess") is False:
            session._cpp_status = 502
            return None
        return data
    except Exception as exc:
        session._cpp_status = 504 if "timeout" in type(exc).__name__.lower() else 502
        return None


def get_ticket_type_list(session, event_main_id: str, base_delay: float, debug_mode=False):
    data = _fetch(session, GET_TICKET_TYPE_URL, base_delay, {"eventMainId": event_main_id})
    if not isinstance(data, dict):
        return None
    result = data.get("result") if isinstance(data.get("result"), dict) else data
    main = result.get("ticketMain") or data.get("ticketMain") or {}
    if not isinstance(main, dict):
        return None
    tickets = result.get("ticketTypeList", data.get("ticketTypeList", main.get("ticketTypeList")))
    if not isinstance(tickets, list) or any(not isinstance(t, dict) for t in tickets):
        return None
    return {
        **data, "isSuccess": True, "ticketTypeList": tickets, "ticketMain": main,
        "result": {**result, "ticketMain": main, "ticketTypeList": tickets},
    }


def get_ticket_info(session, ticket_id: str, base_delay: float):
    return _fetch(session, TICKET_INFO_URL, base_delay, {"ticketId": ticket_id})


def get_purchaser_list(session, base_delay: float = 0.5):
    data = _fetch(session, GET_PURCHASER_LIST_URL, base_delay)
    if isinstance(data, dict):
        data = data.get("result", data)
    if isinstance(data, dict):
        data = data.get("list", data.get("purchaserList"))
    if not isinstance(data, list) or any(not isinstance(p, dict) for p in data):
        return None
    return data


def check_ticket_stock(session, ticket_id: str, event_main_id: str, base_delay: float) -> bool:
    data = get_ticket_type_list(session, event_main_id, base_delay)
    return any(str(t.get("id")) == str(ticket_id) and t.get("remainderNum", 0) > 0
               for t in (data or {}).get("ticketTypeList", []))


def check_ticket_status(ticket_info: dict) -> str:
    """
    检查票种状态
    Returns:
        - "ended": 已结束销售
        - "presale": 预售（未到开售时间）
        - "selling": 可售（正在销售）
    """
    now = int(time.time() * 1000)
    sell_start = ticket_info.get("sellStartTime", 0)
    sell_end = ticket_info.get("sellEndTime", 0)

    if now > sell_end:
        return "ended"
    elif now < sell_start:
        return "presale"
    else:
        return "selling"
