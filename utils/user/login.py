"""Account login. Never echo the provider response, URL, or SMS code."""
from contextlib import closing
from utils import urls
from utils.env2sess import env_to_request_session


def get_login_code(env: dict, country: str, phone: str) -> tuple[bool, str]:
    url = urls.USERBASE_URL_WEB + urls.USER_LOGINCODE_URL.format(country=country, phone=phone)
    with closing(env_to_request_session(env)) as session:
        resp = session.get(url, timeout=10, allow_redirects=False)
        if resp.status_code == 200:
            return True, "验证码已发送"
        return False, f"验证码发送失败（HTTP {resp.status_code}）"


def user_login_sms(env: dict, country: str, phone: str, code: str):
    session = env_to_request_session({**env, "cookie": {}})
    try:
        resp = session.post(urls.USERBASE_URL_WEB + urls.USER_SMSLOGIN_URL,
                            data={"phone": phone, "country": country, "phoneCode": code}, timeout=10, allow_redirects=False)
        if resp.status_code == 200 and session.cookies.get("token"):
            return session, True, "登录成功"
        return session, False, "登录失败，请核对验证码"
    except Exception:
        session.close()
        raise
