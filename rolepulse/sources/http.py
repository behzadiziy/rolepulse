"""Shared HTTP client. Every source goes through this — one place for
headers, timeouts, retries and connection pooling."""

import time
from xml.etree import ElementTree

import requests

RETRY_STATUS = {429, 500, 502, 503, 504}


class HttpClient:
    def __init__(self, user_agent: str, timeout: int = 25, retries: int = 2):
        self.timeout = timeout
        self.retries = retries
        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": user_agent,
            "Accept": "application/json, text/xml, */*",
        })

    def get(self, url: str, **kwargs) -> requests.Response:
        last_error: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                response = self.session.get(url, timeout=self.timeout, **kwargs)
                if response.status_code in RETRY_STATUS and attempt < self.retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                response.raise_for_status()
                return response
            except requests.RequestException as exc:
                last_error = exc
                if attempt < self.retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
        raise last_error  # type: ignore[misc]

    def get_json(self, url: str, **kwargs):
        return self.get(url, **kwargs).json()

    def get_xml(self, url: str, **kwargs) -> ElementTree.Element:
        return ElementTree.fromstring(self.get(url, **kwargs).content)

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> "HttpClient":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()
