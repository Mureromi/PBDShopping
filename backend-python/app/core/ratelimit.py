from __future__ import annotations

import asyncio
import time
import weakref
from collections import defaultdict, deque

from fastapi import Request

from app.core.config import get_settings
from app.core.exceptions import RateLimitError


class SlidingWindowRateLimiter:
    """In-process sliding window limiter for single-worker dev/demo.

    Note: In multi-worker production deployments, swap this with a Redis Lua sliding window
    configured via REDIS_URL so limits are shared across worker processes.
    """

    def __init__(self) -> None:
        self._buckets: dict[str, deque[float]] = defaultdict(deque)
        self._locks_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            weakref.WeakKeyDictionary()
        )

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks_by_loop.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks_by_loop[loop] = lock
        return lock

    async def check(self, key: str, limit: int, window_seconds: int) -> None:
        now = time.monotonic()
        cutoff = now - window_seconds
        async with self._get_lock():
            dq = self._buckets[key]
            while dq and dq[0] <= cutoff:
                dq.popleft()
            if len(dq) >= limit:
                raise RateLimitError(f"请求过于频繁（{window_seconds}秒内最多 {limit} 次），请稍后重试")
            dq.append(now)

    def reset(self) -> None:
        self._buckets.clear()


_limiter = SlidingWindowRateLimiter()


def reset_rate_limits() -> None:
    """Reset in-process sliding windows (used strictly for test isolation)."""
    _limiter.reset()


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


def rate_limit_dep(scope: str, limit_attr: str):
    async def _dependency(request: Request) -> None:
        settings = get_settings()
        limit = getattr(settings, limit_attr, 60)
        key = f"{scope}:{client_ip(request)}"
        await _limiter.check(key, limit, settings.rate_limit_window_seconds)

    return _dependency
