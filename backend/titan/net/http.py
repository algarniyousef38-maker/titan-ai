"""Minimal HTTP client with retries. Injected into adapters so tests can
replace it. Never logs headers or query strings (they may carry keys)."""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Protocol


class HttpError(RuntimeError):
    def __init__(self, status: int, body: str, url_path: str):
        super().__init__(f"HTTP {status} on {url_path}")
        self.status, self.body, self.url_path = status, body, url_path


class HttpClient(Protocol):
    def get_json(self, base: str, path: str, params: dict | None = None,
                 headers: dict | None = None) -> Any: ...


@dataclass
class UrllibClient:
    timeout_s: float = 10.0
    retries: int = 3
    backoff_s: float = 0.5
    user_agent: str = "titan-ai/0.1"

    def get_json(self, base: str, path: str, params: dict | None = None, headers: dict | None = None) -> Any:
        qs = ("?" + urllib.parse.urlencode(params)) if params else ""
        req = urllib.request.Request(base.rstrip("/") + path + qs,
                                     headers={"User-Agent": self.user_agent, **(headers or {})})
        last: Exception | None = None
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(req, timeout=self.timeout_s) as r:
                    return json.loads(r.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                body = e.read().decode("utf-8", "replace")[:500]
                if e.code == 429 or e.code >= 500:
                    last = HttpError(e.code, body, path)
                else:
                    raise HttpError(e.code, body, path) from None
            except (urllib.error.URLError, TimeoutError) as e:
                last = e
            if attempt < self.retries:
                time.sleep(self.backoff_s * (2 ** attempt))
        assert last is not None
        raise last
