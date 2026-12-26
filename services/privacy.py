"""Public views of private on-disk account records."""
from urllib.parse import urlsplit


def login_state(env: dict) -> str:
    cookies = env.get("cookie") or {}
    if not isinstance(cookies, dict):
        return "invalid"
    if not str(cookies.get("token") or "").strip():
        return "unverified" if cookies else "not_logged_in"
    state = env.get("login_state")
    return state if state in ("expired", "verified") else "stored"


def public_purchaser(p: dict) -> dict:
    document = str(p.get("idcard") or "")
    return {
        "id": p.get("id"), "realname": p.get("realname", ""),
        "idcard": ("****" + document[-4:] if len(document) > 4 else "****") if document else "",
        "isSelf": bool(p.get("isSelf")),
    }


def public_proxy(value) -> str:
    if not value:
        return ""
    try:
        url = urlsplit(str(value))
        if url.hostname and url.scheme in ("http", "https", "socks5", "socks5h"):
            return f"{url.scheme}://{url.hostname}" + (f":{url.port}" if url.port else "")
    except ValueError:
        pass
    return "已设置"


def public_header(env):
    from utils.env2sess import APP_HEADER_KEYS
    return {key: value for key, value in (env.get("header") or {}).items()
            if key in APP_HEADER_KEYS or key == "userAgent"}
