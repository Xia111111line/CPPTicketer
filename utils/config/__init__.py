# 全局配置模块
from .global_config import (
    load_global_config,
    save_global_config,
    get_proxy_config,
    set_proxy_config,
    get_yhchat_config,
    set_yhchat_config,
    get_current_proxy_config,
    has_global_proxy,
)

__all__ = [
    'load_global_config',
    'save_global_config',
    'get_proxy_config',
    'set_proxy_config',
    'get_yhchat_config',
    'set_yhchat_config',
    'get_current_proxy_config',
    'has_global_proxy',
]
