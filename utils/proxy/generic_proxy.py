"""Generic proxy URL/API-list support used by CPPticketer.

No provider-specific protocol is required: users can paste proxy URLs directly
or an HTTP(S) extraction API URL. API responses in common JSON/text shapes are
auto-detected and normalized into proxy URLs such as:

    http://user:pass@1.2.3.4:8080
    socks5h://1.2.3.4:1080

Provider credentials, if present in a proxy URL, are kept only to build the
proxy dictionary and are masked in UI/log output.
"""
from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any
from urllib.parse import quote, urlsplit

import requests

PROXY_SCHEMES = ("http", "https", "socks5", "socks5h", "socks4")
API_PROTOCOL_CHOICES = ("auto", "http", "https", "socks5", "socks5h")
DEFAULT_TEST_URL = "https://cp.allcpp.cn/"
DEFAULT_API_COUNT = 3
API_PLACEHOLDER_RE = re.compile(r"\{count\}|\{num\}|\{protocol\}", re.I)

_HOST_KEYS = ("ip", "host", "hostname", "proxy_ip", "proxyip", "server", "sever", "addr_ip")
_PORT_KEYS = ("port", "proxy_port", "proxyport", "server_port")
_USER_KEYS = (
    "username", "user", "account", "userid", "user_id", "user_name",
    "authkey", "auth_key", "http_user", "https_user", "socks5_user",
)
_PASS_KEYS = (
    "password", "pass", "pwd", "passwd", "authpwd", "auth_pwd",
    "http_pass", "https_pass", "socks5_pass",
)
_SCHEME_KEYS = ("protocol", "scheme", "proxy_type", "proxytype", "httptype", "type")
_PROXY_VALUE_KEYS = ("proxy", "proxy_url", "proxyurl", "ipport", "ip_port", "addr", "address", "url")
_MESSAGE_KEYS = ("msg", "message", "errmsg", "errormsg", "error_msg", "error", "reason", "desc", "info")


class ProxyImportError(RuntimeError):
    """A user-facing error raised when a proxy API cannot be imported."""


def normalize_api_protocol(value: Any) -> str:
    text = str(value or "auto").strip().lower()
    if text in ("", "auto", "自动"):
        return "auto"
    if text in ("socks5h", "socks5"):
        return text
    if text in ("http", "https"):
        return text
    return "auto"


def _first_value(record: dict, keys: tuple[str, ...]) -> Any:
    lowered = {str(k).lower(): v for k, v in record.items()}
    for key in keys:
        value = lowered.get(key.lower())
        if value not in (None, ""):
            return value
    return None


def parse_proxy_url(value: Any, default_scheme: str = "http") -> str | None:
    """Normalize one proxy URL. Returns None when the input is not a proxy URL."""
    if not isinstance(value, str):
        return None
    raw = value.strip().strip("\"'")
    if not raw:
        return None
    scheme = str(default_scheme or "http").strip().lower()
    if scheme not in PROXY_SCHEMES:
        scheme = "http"
    if "://" not in raw:
        # host:port:user:pass is a common plain-text provider format.
        if raw.count(":") == 3 and "@" not in raw and raw.count("[") == 0:
            host, port, user, password = raw.split(":", 3)
            if host and port.isdigit() and user:
                raw = f"{scheme}://{user}:{password}@{host}:{port}"
            else:
                raw = f"{scheme}://{raw}"
        else:
            raw = f"{scheme}://{raw}"
    try:
        parts = urlsplit(raw)
        scheme = parts.scheme.lower()
        if scheme not in PROXY_SCHEMES:
            return None
        if not parts.hostname or parts.port is None:
            return None
        if not (1 <= parts.port <= 65535):
            return None
        if any(ch.isspace() for ch in parts.netloc):
            return None
        if parts.path not in ("", "/"):
            return None
        return f"{scheme}://{parts.netloc}"
    except (ValueError, AttributeError):
        return None


def mask_proxy_url(proxy: Any) -> str:
    """Mask credentials and keep only a recognizable host/port summary."""
    if isinstance(proxy, dict):
        proxy = proxy.get("http") or proxy.get("https") or ""
    if not proxy:
        return ""
    raw = str(proxy).strip()
    try:
        parts = urlsplit(raw if "://" in raw else f"http://{raw}")
        host = parts.hostname or ""
        port = parts.port
        scheme = parts.scheme.lower() if "://" in raw else "http"
        if ":" in host and not host.startswith("["):
            host = f"[{host}]"
        host_port = f"{host}:{port}" if port else host
        if parts.username is not None:
            user = parts.username or ""
            user_mask = (user[:2] + "***") if len(user) > 2 else "***"
            return f"{scheme}://{user_mask}@{host_port}"
        return f"{scheme}://{host_port}"
    except (ValueError, AttributeError):
        return "***"


def proxy_url_to_dict(proxy: str) -> dict[str, str]:
    return {"http": proxy, "https": proxy}


def _split_direct_tokens(text: str) -> list[str]:
    return [part.strip() for part in re.split(r"[\r\n,;]+", str(text or "")) if part.strip()]


def normalize_proxy_servers(value: Any, default_scheme: str = "http") -> tuple[list[str], list[str]]:
    """Validate servers from a list or text. Returns (valid_deduped, invalid_tokens)."""
    if value is None:
        return [], []
    if isinstance(value, str):
        tokens = _split_direct_tokens(value)
    elif isinstance(value, (list, tuple, set)):
        tokens = [str(x).strip() for x in value if str(x).strip()]
    else:
        return [], [str(value)]
    valid: list[str] = []
    invalid: list[str] = []
    seen = set()
    for token in tokens:
        if token.startswith("#"):
            continue
        normalized = parse_proxy_url(token, default_scheme)
        if normalized is None:
            invalid.append(token)
            continue
        if normalized not in seen:
            seen.add(normalized)
            valid.append(normalized)
    return valid, invalid


def parse_proxy_text(text: str, default_scheme: str = "http") -> tuple[list[str], list[str]]:
    return normalize_proxy_servers(text, default_scheme)


def is_api_url(value: Any) -> bool:
    """Heuristic: an HTTP(S) link with no credentials and an API-like path/query."""
    if not isinstance(value, str):
        return False
    raw = value.strip()
    if not raw.startswith(("http://", "https://")):
        return False
    try:
        parts = urlsplit(raw)
        if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
            return False
        if parts.username is not None or parts.password is not None:
            return False
        if parts.query or parts.fragment or parts.path not in ("", "/"):
            return True
        return parts.port is None
    except ValueError:
        return False


def _normalized_scheme(value: Any, protocol: str) -> str:
    scheme = str(value or "").strip().lower()
    if scheme in PROXY_SCHEMES:
        return scheme
    if scheme == "socks5h":
        return "socks5h"
    return "http" if protocol == "auto" else protocol


def _record_to_proxy(record: dict, protocol: str) -> str | None:
    if not isinstance(record, dict):
        return None
    fallback = "http" if protocol == "auto" else protocol

    # Some APIs return a complete proxy value ("ip:port" or a full URL).
    for value_key in _PROXY_VALUE_KEYS:
        value = _first_value(record, (value_key,))
        if isinstance(value, str) and value.strip():
            parsed = parse_proxy_url(value, fallback)
            if parsed:
                return parsed

    host = _first_value(record, _HOST_KEYS)
    port = _first_value(record, _PORT_KEYS)
    if host in (None, "") or port in (None, ""):
        return None
    host = str(host).strip()
    port_text = str(port).strip()
    if not port_text.isdigit() or not (1 <= int(port_text) <= 65535):
        return None
    if "://" in host:
        # "host" sometimes includes scheme/path.
        parsed = parse_proxy_url(host, fallback)
        if parsed:
            return parsed
    if any(ch.isspace() for ch in host):
        return None
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    user = _first_value(record, _USER_KEYS)
    password = _first_value(record, _PASS_KEYS)
    scheme = _normalized_scheme(_first_value(record, _SCHEME_KEYS), protocol)
    auth = ""
    if user not in (None, ""):
        auth = quote(str(user), safe="")
        if password not in (None, ""):
            auth += ":" + quote(str(password), safe="")
        auth += "@"
    return f"{scheme}://{auth}{host}:{port_text}"


def _message_from_payload(payload: Any) -> str:
    if isinstance(payload, dict):
        for key in _MESSAGE_KEYS:
            for actual, value in payload.items():
                if str(actual).lower() == key and isinstance(value, (str, int, float)):
                    text = str(value).strip()
                    if text:
                        return text[:200]
    return ""


def extract_proxy_values(payload: Any, protocol: str = "auto") -> list[str]:
    """Recursively collect proxy URLs from common JSON structures."""
    protocol = normalize_api_protocol(protocol)
    found: list[str] = []
    fallback = "http" if protocol == "auto" else protocol

    def walk(node: Any) -> None:
        if isinstance(node, str):
            text = node.strip()
            if not text:
                return
            parsed = parse_proxy_url(text, fallback)
            if parsed:
                found.append(parsed)
            return
        if isinstance(node, list):
            for item in node:
                walk(item)
            return
        if isinstance(node, dict):
            candidate = _record_to_proxy(node, protocol)
            if candidate:
                found.append(candidate)
                return
            for key, value in node.items():
                low = str(key).lower()
                if low in _MESSAGE_KEYS:
                    continue
                if isinstance(value, (dict, list)):
                    walk(value)
                elif isinstance(value, str) and low in (
                    "data", "result", "proxy", "proxies", "proxy_list", "list", "ips", "ip_list",
                ):
                    # A JSON string inside a data field.
                    try:
                        nested = json.loads(value)
                    except Exception:
                        nested = None
                    if nested is not None:
                        walk(nested)
                    else:
                        walk(value)

    walk(payload)
    deduped: list[str] = []
    seen = set()
    for proxy in found:
        if proxy not in seen:
            seen.add(proxy)
            deduped.append(proxy)
    return deduped


def parse_proxy_api_response_text(text: str, protocol: str = "auto") -> list[str]:
    """Parse a proxy API body (JSON/tree or plain text) into proxy URLs."""
    protocol = normalize_api_protocol(protocol)
    raw = str(text or "").strip()
    if not raw:
        raise ProxyImportError("代理 API 返回为空")
    payload: Any = None
    try:
        payload = json.loads(raw)
    except Exception:
        payload = None
    if payload is not None:
        proxies = extract_proxy_values(payload, protocol)
        if proxies:
            return proxies
        message = _message_from_payload(payload)
        raise ProxyImportError("代理 API 未返回可用代理" + (f": {message}" if message else ""))
    proxies = []
    for token in re.split(r"[\s,;]+", raw):
        parsed = parse_proxy_url(token, "http" if protocol == "auto" else protocol)
        if parsed:
            proxies.append(parsed)
    deduped: list[str] = []
    for proxy in proxies:
        if proxy not in deduped:
            deduped.append(proxy)
    if not deduped:
        raise ProxyImportError("代理 API 返回内容中未识别到代理")
    return deduped


def fetch_proxy_api(api_url: str, protocol: str = "auto", timeout: float = 15) -> list[str]:
    """Fetch and auto-parse proxies from an HTTP(S) extraction link."""
    raw = str(api_url or "").strip()
    try:
        parts = urlsplit(raw)
        valid_url = parts.scheme.lower() in ("http", "https") and bool(parts.hostname)
    except ValueError:
        valid_url = False
    if not valid_url:
        raise ProxyImportError("代理 API 地址必须是 http(s) 链接")
    protocol = normalize_api_protocol(protocol)
    request_url = raw
    protocol_fallback = "http" if protocol == "auto" else protocol
    if API_PLACEHOLDER_RE.search(request_url):
        request_url = re.sub(r"\{count\}|\{num\}", str(DEFAULT_API_COUNT), request_url, flags=re.I)
        request_url = re.sub(r"\{protocol\}", protocol_fallback, request_url, flags=re.I)
    session = requests.Session()
    try:
        session.trust_env = False
        response = session.get(
            request_url,
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0"},
        )
        response.raise_for_status()
        return parse_proxy_api_response_text(response.text, protocol)
    except requests.RequestException as exc:
        raise ProxyImportError(f"代理 API 请求失败: {str(exc)[:180]}") from exc
    finally:
        session.close()


def _split_import_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    for raw_line in re.split(r"[\r\n]+", str(text or "")):
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        # Keep API URLs (which can contain commas/semicolons in a query) intact.
        if is_api_url(line) or (parse_proxy_url(line) is not None):
            tokens.append(line)
        else:
            tokens.extend(part.strip() for part in re.split(r"[,;]+", line) if part.strip())
    return tokens


def import_proxy_input(text: str, api_protocol: str = "auto", timeout: float = 15) -> dict[str, Any]:
    """Auto-detect a pasted block containing proxy URLs and/or API extraction URLs."""
    tokens = _split_import_tokens(text)
    if not tokens:
        raise ProxyImportError("请输入代理 URL 或 API 提取链接")
    protocol = normalize_api_protocol(api_protocol)
    protocol_fallback = "http" if protocol == "auto" else protocol
    servers: list[str] = []
    api_urls: list[str] = []
    errors: list[str] = []
    direct_count = 0
    api_count = 0
    seen = set()
    for index, token in enumerate(tokens, start=1):
        if is_api_url(token):
            try:
                fetched = fetch_proxy_api(token, protocol=protocol, timeout=timeout)
            except ProxyImportError as exc:
                errors.append(f"第 {index} 条 API 导入失败: {exc}")
                continue
            api_urls.append(token)
            for proxy in fetched:
                if proxy not in seen:
                    seen.add(proxy)
                    servers.append(proxy)
                    api_count += 1
            continue
        parsed = parse_proxy_url(token, protocol_fallback)
        if parsed is None:
            errors.append(f"第 {index} 条不是有效的代理 URL 或 API 地址")
            continue
        if parsed not in seen:
            seen.add(parsed)
            servers.append(parsed)
            direct_count += 1
    return {
        "servers": servers,
        "api_urls": api_urls,
        "api_url": api_urls[0] if api_urls else "",
        "errors": errors,
        "direct_count": direct_count,
        "api_count": api_count,
        "api_protocol": protocol,
    }


def test_proxy_servers(servers: list[str] | str, timeout: float = 8,
                       target_url: str = DEFAULT_TEST_URL) -> list[dict[str, Any]]:
    """Test the supplied proxy URLs against the target URL; returns one result per input."""
    valid, invalid = normalize_proxy_servers(servers)
    results: list[dict[str, Any]] = []
    for token in invalid:
        results.append({
            "proxy": mask_proxy_url(token), "success": False, "latency_ms": 0,
            "status_code": None, "error": "不是有效的代理 URL",
        })

    def test_one(proxy: str) -> dict[str, Any]:
        session = requests.Session()
        try:
            session.trust_env = False
            session.proxies = proxy_url_to_dict(proxy)
            started = time.time()
            response = session.get(
                target_url, timeout=timeout,
                headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.0"},
            )
            elapsed = int((time.time() - started) * 1000)
            return {
                "proxy": mask_proxy_url(proxy), "success": response.status_code < 500,
                "latency_ms": elapsed, "status_code": response.status_code, "error": "",
            }
        except Exception as exc:
            return {
                "proxy": mask_proxy_url(proxy), "success": False, "latency_ms": 0,
                "status_code": None, "error": str(exc)[:180],
            }
        finally:
            session.close()

    if valid:
        with ThreadPoolExecutor(max_workers=min(5, len(valid))) as executor:
            results.extend(executor.map(test_one, valid))
    return results


class CycleProxyManager:
    """Round-robin manager for a static normalized proxy-server list."""

    def __init__(self, servers: list[str]):
        self.servers = list(servers or [])
        self._index = 0
        self._lock = threading.RLock()
        self.proxy_remain_seconds = 0

    def is_configured(self) -> bool:
        return bool(self.servers)

    def _next(self) -> dict[str, str] | None:
        if not self.servers:
            return None
        with self._lock:
            proxy = self.servers[self._index % len(self.servers)]
            self._index += 1
        return proxy_url_to_dict(proxy)

    def get_current_proxy(self, *args, **kwargs) -> dict[str, str] | None:
        return self._next()

    def rotate_proxy(self, *args, **kwargs) -> dict[str, str] | None:
        return self._next()

    def fetch_proxy(self) -> dict[str, str] | None:
        return self._next()

    def get_servers(self) -> list[str]:
        return list(self.servers)
