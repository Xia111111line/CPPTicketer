from contextlib import closing
from utils import urls
from utils.env2sess import env_to_request_session


def check_if_user_exists(env: dict, country: str, phone: str) -> bool:
    url = urls.USERBASE_URL_WEB + urls.USER_CHECK_URL.format(country=country, phone=phone)
    with closing(env_to_request_session(env)) as session:
        resp = session.get(url, timeout=10, allow_redirects=False)
        return resp.status_code == 200 and resp.content == b"true"
