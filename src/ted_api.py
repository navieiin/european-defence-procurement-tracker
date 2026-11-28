"""
Minimal client for the TED search API with bounded retries.

Retries: HTTP 429 and 5xx responses, timeouts and connection errors.
Waits for Retry-After when the server sends it, otherwise uses exponential
backoff (10 s, 20 s, 40 s ... capped at 300 s). Any other HTTP error
(e.g. 400 for a bad query) fails immediately, because retrying cannot fix it.
"""

import time

import requests

SEARCH_URL = "https://api.ted.europa.eu/v3/notices/search"
# 501 included: TED's gateway returned it for a transient connection reset
RETRY_STATUSES = {429, 500, 501, 502, 503, 504}
MAX_WAIT_SECONDS = 900


class TedApiError(RuntimeError):
    pass


def backoff_seconds(attempt):
    return min(10 * (2 ** attempt), 300)


def retry_after_seconds(response):
    value = response.headers.get("Retry-After", "")
    if value.strip().isdigit():
        return min(int(value), MAX_WAIT_SECONDS)
    return None


class TedClient:
    def __init__(self, max_retries=8, timeout=60, session=None,
                 sleep=time.sleep, url=SEARCH_URL):
        self.max_retries = max_retries
        self.timeout = timeout
        self.session = session or requests.Session()
        self.sleep = sleep
        self.url = url
        self.requests_made = 0   # every HTTP attempt, including retries
        self.retries = 0

    def search(self, payload):
        problem = None
        for attempt in range(self.max_retries + 1):
            if attempt:
                self.retries += 1
            self.requests_made += 1
            try:
                response = self.session.post(self.url, json=payload,
                                             timeout=self.timeout)
            except (requests.Timeout, requests.ConnectionError) as error:
                problem = type(error).__name__
                wait = backoff_seconds(attempt)
            else:
                if response.status_code in RETRY_STATUSES:
                    problem = f"HTTP {response.status_code}"
                    wait = retry_after_seconds(response) or backoff_seconds(attempt)
                elif not response.ok:
                    raise TedApiError(
                        f"HTTP {response.status_code}: {response.text[:300]}")
                else:
                    return response.json()

            if attempt == self.max_retries:
                break
            print(f"  {problem}; retry {attempt + 1}/{self.max_retries} "
                  f"in {wait} s")
            self.sleep(wait)

        raise TedApiError(f"gave up after {self.max_retries} retries ({problem})")
