from __future__ import annotations

import logging
import random
import time
from typing import Any, Self

import httpx

LOGGER = logging.getLogger("zotero_radar.http")


class HTTPError(RuntimeError):
    pass


class RetryClient:
    def __init__(
        self,
        *,
        timeout: float = 30,
        max_retries: int = 4,
        headers: dict[str, str] | None = None,
    ) -> None:
        default_headers = {
            "User-Agent": "ZoteroRadar/0.1 (+https://github.com/)",
            "Accept": "application/json",
        }
        default_headers.update(headers or {})
        self.client = httpx.Client(timeout=timeout, headers=default_headers, follow_redirects=True)
        self.max_retries = max_retries

    def close(self) -> None:
        self.client.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def request_json(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.client.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                )
                if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                    retry_after = response.headers.get("Retry-After", "")
                    try:
                        delay = min(float(retry_after), 30.0)
                    except ValueError:
                        delay = min(2**attempt + random.random(), 20.0)
                    raise HTTPError(f"HTTP {response.status_code}; retry in {delay:.1f}s")
                response.raise_for_status()
                return response.json()
            except httpx.HTTPStatusError as error:
                body = error.response.text[:500].replace("\n", " ")
                raise HTTPError(f"HTTP {error.response.status_code}: {body}") from error
            except (httpx.TransportError, ValueError, HTTPError) as error:
                last_error = error
                if attempt >= self.max_retries:
                    break
                delay = min(2**attempt + random.random(), 20.0)
                if isinstance(error, HTTPError) and "retry in" in str(error):
                    try:
                        delay = float(str(error).split("retry in", 1)[1].split("s", 1)[0])
                    except ValueError:
                        pass
                LOGGER.warning("请求失败（%s），%.1f 秒后重试", error, delay)
                time.sleep(delay)
        raise HTTPError(f"请求 {url} 失败：{last_error}") from last_error

    def request_text(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                response = self.client.request(method, url, params=params, headers=headers)
                if response.status_code in {408, 425, 429, 500, 502, 503, 504}:
                    retry_after = response.headers.get("Retry-After", "")
                    try:
                        delay = min(float(retry_after), 30.0)
                    except ValueError:
                        delay = min(2**attempt + random.random(), 20.0)
                    raise HTTPError(f"HTTP {response.status_code}; retry in {delay:.1f}s")
                response.raise_for_status()
                return response.text
            except httpx.HTTPStatusError as error:
                body = error.response.text[:500].replace("\n", " ")
                raise HTTPError(f"HTTP {error.response.status_code}: {body}") from error
            except (httpx.TransportError, HTTPError) as error:
                last_error = error
                if attempt >= self.max_retries:
                    break
                delay = min(2**attempt + random.random(), 20.0)
                if isinstance(error, HTTPError) and "retry in" in str(error):
                    try:
                        delay = float(str(error).split("retry in", 1)[1].split("s", 1)[0])
                    except ValueError:
                        pass
                LOGGER.warning("请求失败（%s），%.1f 秒后重试", error, delay)
                time.sleep(delay)
        raise HTTPError(f"请求 {url} 失败：{last_error}") from last_error
