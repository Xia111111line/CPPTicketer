"""按通用代理 URL 列表轮换的进程级代理池。

列表由界面/接口统一导入（手工代理 URL 或提取 API 自动解析），不再有
服务商预设，也不在后台反复调用提示词里的固定 API。
"""
from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from .generic_proxy import CycleProxyManager, mask_proxy_url, proxy_url_to_dict


class ProxyPool:
    """Each worker process gets one list-backed round-robin proxy pool."""

    def __init__(self, proxy_type: str = "generic", config: Dict[str, Any] | None = None):
        self.proxy_type = "none"
        self.config: Dict[str, Any] = {}
        self._servers: List[str] = []
        self._index = 0
        self._lock = threading.RLock()
        self._started = False
        self.set_config(proxy_type, config)

    def start(self):
        if not self._servers:
            print("[代理池] 代理列表为空，保持直连")
            return
        if not self._started:
            self._started = True
            print(f"[代理池] 已启用通用代理列表，共 {len(self._servers)} 个代理")

    def stop(self):
        self._started = False

    def is_configured(self) -> bool:
        return bool(self._servers) and self.proxy_type != "none"

    def set_config(self, proxy_type: str, config: Dict[str, Any] | None = None):
        config = config or {}
        servers = config.get("servers") if isinstance(config, dict) else None
        servers = [str(s).strip() for s in (servers or []) if str(s).strip()]
        with self._lock:
            changed = servers != self._servers
            self._servers = list(dict.fromkeys(servers))
            self.config = dict(config) if isinstance(config, dict) else {}
            self.proxy_type = "generic" if self._servers and proxy_type != "none" else "none"
            if changed:
                self._index = 0

    def get_proxy(self) -> Optional[Dict[str, str]]:
        with self._lock:
            if not self._servers or self.proxy_type == "none":
                return None
            proxy = self._servers[self._index % len(self._servers)]
            self._index += 1
        return proxy_url_to_dict(proxy)

    def get_next_proxy(self) -> Optional[Dict[str, str]]:
        return self.get_proxy()

    def mark_proxy_failed(self, proxy_dict: Dict[str, str]):
        # The list is configurable by the user; rotation happens on the next get_proxy().
        return None

    def get_servers(self) -> List[str]:
        return list(self._servers)

    def get_status(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "proxy_type": self.proxy_type,
                "cache_size": len(self._servers),
                "valid_count": len(self._servers),
                "target_size": len(self._servers),
                "configured": self.is_configured(),
                "proxies": [
                    {"proxy": mask_proxy_url(server), "is_valid": True, "failed_count": 0}
                    for server in self._servers
                ],
            }


# 全局代理池实例（每个抢票进程独立一个）
_proxy_pools: Dict[str, ProxyPool] = {}


def get_proxy_pool(process_id: str = "default", proxy_type: str = "generic",
                   config: Dict[str, Any] | None = None) -> Optional[ProxyPool]:
    global _proxy_pools
    if proxy_type == "none":
        return None
    if not config or not config.get("servers"):
        return None
    if process_id not in _proxy_pools:
        pool = ProxyPool("generic", config)
        pool.start()
        _proxy_pools[process_id] = pool
    else:
        _proxy_pools[process_id].set_config("generic", config)
    return _proxy_pools[process_id]


def stop_proxy_pool(process_id: str):
    global _proxy_pools
    if process_id in _proxy_pools:
        _proxy_pools[process_id].stop()
        del _proxy_pools[process_id]


def stop_all_proxy_pools():
    global _proxy_pools
    for pool in _proxy_pools.values():
        pool.stop()
    _proxy_pools.clear()


def get_proxy_manager(proxy_type: str, config: Dict[str, Any] | None = None):
    """Get a round-robin manager for non-pool callers (kept as a small common API)."""
    if proxy_type == "none" or not config:
        return None
    servers = [str(s).strip() for s in (config.get("servers") or []) if str(s).strip()]
    return CycleProxyManager(servers) if servers else None
