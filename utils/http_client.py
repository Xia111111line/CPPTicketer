"""Compatibility HTTP client with bounded requests and normal HTTPS verification."""
import atexit

import requests


class HttpClient:
    def __init__(self):
        self.session = requests.Session()

    def request(self, method, url, **kwargs):
        kwargs.setdefault("timeout", (3, 10))
        return self.session.request(method, url, **kwargs)

    def get(self, url, **kwargs):
        return self.request("GET", url, **kwargs)

    def post(self, url, **kwargs):
        return self.request("POST", url, **kwargs)

    def put(self, url, **kwargs):
        return self.request("PUT", url, **kwargs)

    def delete(self, url, **kwargs):
        return self.request("DELETE", url, **kwargs)

    def close(self):
        self.session.close()


http = HttpClient()
atexit.register(http.close)
