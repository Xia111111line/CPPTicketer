import requests
import re
import utils.urls
from utils.env2sess import env_to_request_session


def _format_error_response(resp) -> str:
    """把上游 HTML 错误压缩成可读的一行，避免前端 alert 整页源码。"""
    text = ""
    try:
        text = resp.text or ""
    except Exception:
        text = str(resp.content)

    content_type = (resp.headers.get("content-type") or "").lower()
    looks_html = "html" in content_type or "<html" in text.lower()
    if looks_html:
        title_match = re.search(r"<title[^>]*>(.*?)</title>", text, re.IGNORECASE | re.DOTALL)
        title = re.sub(r"<[^>]+>", " ", title_match.group(1)).strip() if title_match else ""
        message = f"ALLCPP 登录接口返回 HTTP {resp.status_code}"
        if title:
            message += f"（{title}）"
        return message

    message = re.sub(r"\s+", " ", text).strip()
    return message[:300] if message else f"ALLCPP 登录接口返回 HTTP {resp.status_code}"


def get_login_code(env:dict, country:str, phone:str) -> tuple[bool, str]:
    #使用env创建session，同时携带header和cookie
    session = env_to_request_session(env)
    url = utils.urls.USERBASE_URL_WEB + utils.urls.USER_LOGINCODE_URL.format(country=country, phone=phone)
    
    #get请求，获取验证码
    resp = session.get(url)

    
    if resp.status_code == 200:
        return True, "验证码已发送"
    else:
        return False, _format_error_response(resp)

def user_login_sms(env:dict, country:str, phone:str, code:str) -> tuple[requests.Session, bool, str]:
    #使用env创建session，同时携带header和cookie
    session = env_to_request_session(env)
    url = utils.urls.USERBASE_URL_WEB + utils.urls.USER_SMSLOGIN_URL
    data = {"phone": phone, "country": country, "phoneCode": code}

    #post请求，登录，urlencodedform
    #{
    #    "phone":?,
    #    "country:?",
    #    "phoneCode:?"
    #}
    #以上是请求体格式
    resp = session.post(url, data=data)
    
    if resp.status_code == 200:
        return session, True, "登录成功"
    else:
        return session, False, _format_error_response(resp)
