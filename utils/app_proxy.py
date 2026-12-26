"""对 CPPticketer 自身请求生效的全局代理（通用 URL 列表轮换），不修改 Windows 系统代理。"""
import threading

from utils.config import get_current_proxy_config
from utils.proxy.generic_proxy import CycleProxyManager


_lock = threading.RLock()
_manager = None
_manager_signature = None


def _get_manager():
    """按当前全局代理 URL 列表获取/复用轮换管理器。"""
    global _manager, _manager_signature

    current = get_current_proxy_config()
    servers = list(current.get("config", {}).get("servers") or []) if current.get("type") != "none" else []
    if not servers:
        _manager = None
        _manager_signature = None
        return None, None
    signature = tuple(servers)
    if _manager is None or _manager_signature != signature:
        _manager = CycleProxyManager(servers)
        _manager_signature = signature
    return "generic", _manager


def fetch_program_proxy(force_refresh=False):
    """按全局代理列表获取一个出口（轮换）；列表为空时返回 None（直连）。"""
    with _lock:
        proxy_type, manager = _get_manager()
        if proxy_type is None:
            return None
        proxy = manager.rotate_proxy() if force_refresh else manager.get_current_proxy()
        if not proxy:
            raise RuntimeError("全局代理列表为空，请到“进程管理 → 代理配置”重新导入代理")
        return proxy


def apply_program_proxy(session, force_refresh=False):
    """给一个 Session 应用全局代理；列表为空则保持直连。"""
    proxy = fetch_program_proxy(force_refresh=force_refresh)
    if proxy:
        session.proxies = dict(proxy)
    return proxy


def rotate_session_proxy(session) -> bool:
    """在 ACL/请求频繁时切换到列表中的下一个代理；未配置全局代理时返回 False。"""
    with _lock:
        _, manager = _get_manager()
        if manager is None:
            return False
        proxy = manager.rotate_proxy()
        if not proxy:
            return False
        session.proxies = dict(proxy)
        return True


def new_program_session():
    """创建带 Chrome 指纹和全局代理的 Session（用于没有环境的公开查询）。"""
    from curl_cffi import requests as curl_requests

    session = curl_requests.Session(impersonate="chrome")
    try:
        apply_program_proxy(session)
        return session
    except Exception:
        session.close()
        raise
