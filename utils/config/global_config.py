"""全局配置管理模块：通用代理列表（URL/API 导入）与云湖通知配置。"""
import copy
import json
import os
from pathlib import Path
from functools import wraps
from flask import current_app, has_app_context
from infrastructure.storage import atomic_json, json_lock
from typing import Any, Dict, List

# 全局配置文件路径
GLOBAL_CONFIG_FILE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "config", "global_config.json")

# 默认配置
DEFAULT_CONFIG = {
    "proxy": {
        "servers": [],          # 已导入的代理 URL 列表，例如 http://user:pass@host:port
        "api_url": "",          # 上次成功导入的 API 提取链接
        "api_protocol": "auto", # auto/http/https/socks5/socks5h，API 返回内容缺少协议时使用
    },
    "yhchat": {
        "token": "",
        "user_id": "",
        "enabled": False
    }
}


def _path():
    if has_app_context():
        return current_app.config["DATA_ROOT"] / "config" / "global_config.json"
    return GLOBAL_CONFIG_FILE


def _synchronized(function):
    @wraps(function)
    def locked(*args, **kwargs):
        with json_lock:
            return function(*args, **kwargs)
    return locked


def _normalize_api_protocol(value: Any) -> str:
    text = str(value or "auto").strip().lower()
    if text in ("socks5", "socks5h", "http", "https"):
        return text
    return "auto"


def normalize_proxy_config(raw: Any) -> Dict[str, Any]:
    """Return the generic proxy config shape, migrating the old provider schema."""
    if not isinstance(raw, dict):
        return copy.deepcopy(DEFAULT_CONFIG["proxy"])
    if any(key in raw for key in ("servers", "api_url", "api_protocol")):
        servers = raw.get("servers")
        if isinstance(servers, str):
            servers = [part.strip() for part in servers.splitlines() if part.strip()]
        if not isinstance(servers, list):
            servers = []
        clean_servers = []
        for item in servers:
            text = str(item).strip()
            if text and text not in clean_servers:
                clean_servers.append(text)
        return {
            "servers": clean_servers,
            "api_url": str(raw.get("api_url") or "").strip(),
            "api_protocol": _normalize_api_protocol(raw.get("api_protocol")),
        }
    # Legacy provider-based config: keep a previously saved generic API URL
    # when there is one, but drop the old provider-specific selection. Users
    # paste their current extraction URL/API key link in the new UI.
    legacy_api_url = ""
    legacy = raw.get("juliang")
    if isinstance(legacy, dict):
        legacy_api_url = str(legacy.get("api_url") or "").strip()
    return {"servers": [], "api_url": legacy_api_url, "api_protocol": "auto"}


def load_global_config(root=None) -> Dict[str, Any]:
    """加载全局配置，兼容旧版配置文件结构。"""
    path = Path(root) / "config" / "global_config.json" if root is not None else _path()
    if not os.path.exists(path):
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        with open(path, "r", encoding="utf-8") as f:
            config = json.load(f)
        merged = copy.deepcopy(DEFAULT_CONFIG)
        if isinstance(config.get("yhchat"), dict):
            merged["yhchat"].update(config["yhchat"])
        merged["proxy"] = normalize_proxy_config(config.get("proxy"))
        return merged
    except (OSError, ValueError, AttributeError) as exc:
        raise RuntimeError("本地配置无法读取，请先检查或恢复备份") from exc


def save_global_config(config: Dict[str, Any]) -> bool:
    """保存全局配置。写入前统一成新的通用代理结构。"""
    try:
        data = copy.deepcopy(config or {})
        merged = copy.deepcopy(DEFAULT_CONFIG)
        if isinstance(data.get("yhchat"), dict):
            merged["yhchat"].update(data["yhchat"])
        merged["proxy"] = normalize_proxy_config(data.get("proxy"))
        atomic_json(_path(), merged)
        return True
    except Exception as e:
        print(f"[全局配置] 保存配置失败: {e}")
        return False


def get_proxy_config() -> Dict[str, Any]:
    """获取通用代理配置: {servers, api_url, api_protocol}。"""
    return copy.deepcopy(load_global_config().get("proxy", DEFAULT_CONFIG["proxy"]))


@_synchronized
def set_proxy_config(servers: List[str] | None = None, api_url: str = "",
                     api_protocol: str = "auto") -> bool:
    """保存通用代理服务器列表和 API 来源信息。"""
    config = load_global_config()
    if isinstance(servers, str):
        servers = [part.strip() for part in servers.splitlines() if part.strip()]
    clean_servers = []
    for item in (servers or []):
        text = str(item).strip()
        if text and text not in clean_servers:
            clean_servers.append(text)
    config["proxy"] = {
        "servers": clean_servers,
        "api_url": str(api_url or "").strip(),
        "api_protocol": _normalize_api_protocol(api_protocol),
    }
    return save_global_config(config)


def get_yhchat_config(root=None) -> Dict[str, Any]:
    """获取云湖配置"""
    return load_global_config(root).get("yhchat", copy.deepcopy(DEFAULT_CONFIG["yhchat"]))


@_synchronized
def set_yhchat_config(token: str = "", user_id: str = "", enabled: bool = False) -> bool:
    """设置云湖配置"""
    config = load_global_config()
    config["yhchat"] = {
        "token": token,
        "user_id": user_id,
        "enabled": enabled
    }
    return save_global_config(config)


def get_current_proxy_config() -> Dict[str, Any]:
    """获取当前启用的代理列表，供代理池/程序级代理/下单函数使用。"""
    proxy_config = get_proxy_config()
    servers = list(proxy_config.get("servers") or [])
    if servers:
        return {
            "type": "generic",
            "config": {
                "servers": servers,
                "api_url": proxy_config.get("api_url", ""),
                "api_protocol": proxy_config.get("api_protocol", "auto"),
            },
            "servers": servers,
        }
    return {"type": "none", "config": {}}


def has_global_proxy() -> bool:
    return bool(get_proxy_config().get("servers"))
