# 把环境变量中的header，cookie转换为requests.Session
import requests
from infrastructure.storage import atomic_json
import os
from utils.vdevice.generate_env import init, generate_random_env
from utils.vdevice.latest import get_latest_ver

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
APP_HEADER_KEYS = (
    "User-Agent",
    "Accept-Language",
    "appHeader",
    "appVersion",
    "equipmentType",
    "deviceSpec",
    "deviceVersion",
    "mobileSource",
)


def env_to_request_session(env: dict, use_app_proxy: bool = True) -> requests.Session:
    from curl_cffi import requests as curl_requests

    # curl_cffi 会同时模拟 Chrome 的 TLS / HTTP2 指纹和配套请求头。
    session = curl_requests.Session(impersonate="chrome")

    # 登录/发码接口还需要 App 的设备头；保留 Chrome 的传输层头，只补充这些业务头。
    source_header = dict(env.get("header") or {})
    if "userAgent" in source_header:
        source_header["User-Agent"] = source_header.pop("userAgent")
    source_header.pop("Cookie", None)
    header_updates = {
        key: str(source_header[key])
        for key in APP_HEADER_KEYS
        if source_header.get(key)
    }
    if header_updates:
        session.headers.update(header_updates)

    if "cookie" in env and env["cookie"]:
        session.cookies.update(env["cookie"])

    # 处理代理设置
    if "proxy" in env and env["proxy"]:
        session.proxies = {
            "http": env["proxy"],
            "https": env["proxy"]
        }

    # curl_cffi 不支持 requests 的 urllib3 SourceIPAdapter，因此该模式忽略 exit_ip。
    if "exit_ip" in env and env["exit_ip"]:
        print("提示: Chrome 客户端模式暂不支持 exit_ip 源地址绑定，已忽略")

    # 全局代理配置只应用到 CPPticketer 自己的 Session，不修改系统代理。
    # 启用全局代理但获取失败时会抛错，避免悄悄回退到本机直连出口。
    if use_app_proxy:
        from utils.app_proxy import apply_program_proxy
        try:
            apply_program_proxy(session)
        except Exception:
            session.close()
            raise

    # 先请求www.allcpp.cn获取基础cookie
    try:
        session.get("https://www.allcpp.cn/", timeout=15, allow_redirects=False)
    except Exception as e:
        print(f"获取基础cookie失败: {type(e).__name__}")

    return session


def session_cookies_to_dict(session) -> dict:
    """兼容 requests 与 curl_cffi 的 Cookie 字典提取。"""
    cookies = getattr(session, "cookies", None)
    if not cookies:
        return {}

    try:
        if hasattr(cookies, "get_dict"):
            raw = cookies.get_dict()
        else:
            raw = dict(cookies)
        return {str(k): str(v) for k, v in raw.items()}
    except Exception:
        pass

    result = {}
    try:
        for item in cookies:
            if hasattr(item, "name") and hasattr(item, "value"):
                result[str(item.name)] = str(item.value)
            elif isinstance(item, str):
                value = None
                try:
                    value = cookies.get(item)
                except Exception:
                    pass
                if value is not None:
                    result[item] = str(value)
            elif isinstance(item, tuple) and len(item) >= 2:
                result[str(item[0])] = str(item[1])
    except Exception:
        pass
    return result


def request_session_to_env(session: requests.Session) -> dict:
    env = {}

    # 复制 header 并移除 Cookie 字段，避免重复设置
    header = dict(session.headers)
    if "Cookie" in header:
        del header["Cookie"]
    env["header"] = header  # 修复：复数

    # 设置 cookie
    env["cookie"] = session_cookies_to_dict(session)

    # 保存代理设置
    if hasattr(session, "proxies") and session.proxies:
        # 假设所有协议使用相同的代理
        env["proxy"] = session.proxies.get("http", session.proxies.get("https"))

    return env


def generate_environment_file(custom_name: str, proxy: str = None, exit_ip: str = None, *, root=None) -> str:
    """
    生成最新版本app的environment_xxx.json文件
    :param custom_name: 用户自定义的名称，将作为文件名的一部分
    :param proxy: 代理设置，格式为"socks5://host:port"，默认不使用代理
    :param exit_ip: 出口IP地址，用于云主机多IP绑定场景
    :return: 生成的文件路径
    """
    from webui.security import ENV_FILENAME_RE
    filename = f"environment_{custom_name}.json"
    if not ENV_FILENAME_RE.fullmatch(filename):
        raise ValueError("无效的环境名称")
    file_path = os.path.join(root or PROJECT_ROOT, filename)
    if os.path.exists(file_path):
        raise FileExistsError("该环境名称已存在")
    # 初始化环境列表
    init()

    # 获取最新的app版本
    latest_ver = get_latest_ver()
    if not latest_ver:
        raise Exception("无法获取最新的app版本")

    # 生成随机环境
    env = generate_random_env(latest_ver)

    # 移除header中可能存在的Cookie字段，避免重复设置
    if "header" in env and "Cookie" in env["header"]:
        del env["header"]["Cookie"]

    # 添加空的cookie字段
    env["cookie"] = {}

    # 添加代理设置
    if proxy:
        env["proxy"] = proxy

    # 添加出口IP设置
    if exit_ip:
        env["exit_ip"] = exit_ip

    atomic_json(file_path, env, exclusive=True)
    return file_path
