"""Owner login sessions and failed-login counters.

In memory by default (one process, local). With REDIS_URL set (cloud / docker
compose), sessions and lockout counters live in Redis, so they survive an app
restart and are shared by every instance. Session ids are stored hashed
(SHA-256), never raw. If Redis is unreachable, callers fail closed (no login).
"""
from __future__ import annotations

import hashlib
import os
import secrets
import threading
import time


def _h(sid: str) -> str:
    return hashlib.sha256(sid.encode()).hexdigest()


class MemorySessions:
    kind = "memory"

    def __init__(self, max_sessions: int = 20):
        self._s: dict[str, float] = {}
        self._f: dict[str, list[float]] = {}
        self._lock = threading.Lock()
        self.max_sessions = max_sessions

    def create(self, ttl_s: int) -> str:
        sid = secrets.token_urlsafe(32)
        now = time.time()
        with self._lock:
            for k in [k for k, v in self._s.items() if v < now]:
                del self._s[k]
            while len(self._s) >= self.max_sessions:
                del self._s[min(self._s, key=self._s.get)]
            self._s[_h(sid)] = now + ttl_s
        return sid

    def valid(self, sid: str | None) -> bool:
        if not sid:
            return False
        with self._lock:
            exp = self._s.get(_h(sid))
            if exp is None or exp < time.time():
                self._s.pop(_h(sid), None)
                return False
            return True

    def drop(self, sid: str | None) -> None:
        with self._lock:
            self._s.pop(_h(sid or ""), None)

    def failures(self, ip: str, window_s: int) -> int:
        now = time.time()
        with self._lock:
            self._f[ip] = [t for t in self._f.get(ip, []) if now - t < window_s]
            return len(self._f[ip])

    def fail(self, ip: str, window_s: int) -> None:
        with self._lock:
            self._f.setdefault(ip, []).append(time.time())


class RedisSessions:
    kind = "redis"
    PREFIX = "titan:"

    def __init__(self, url: str, client=None):
        if client is None:
            import redis
            client = redis.Redis.from_url(url, socket_timeout=3, socket_connect_timeout=3, decode_responses=True)
        self.r = client

    def create(self, ttl_s: int) -> str:
        sid = secrets.token_urlsafe(32)
        self.r.set(self.PREFIX + "sess:" + _h(sid), "1", ex=ttl_s)
        return sid

    def valid(self, sid: str | None) -> bool:
        return bool(sid) and self.r.exists(self.PREFIX + "sess:" + _h(sid)) == 1

    def drop(self, sid: str | None) -> None:
        if sid:
            self.r.delete(self.PREFIX + "sess:" + _h(sid))

    def failures(self, ip: str, window_s: int) -> int:
        return int(self.r.get(self.PREFIX + "fail:" + ip) or 0)

    def fail(self, ip: str, window_s: int) -> None:
        k = self.PREFIX + "fail:" + ip
        p = self.r.pipeline()
        p.incr(k)
        p.expire(k, window_s)
        p.execute()


def from_env():
    url = os.environ.get("REDIS_URL", "")
    return RedisSessions(url) if url.startswith(("redis://", "rediss://")) else MemorySessions()
