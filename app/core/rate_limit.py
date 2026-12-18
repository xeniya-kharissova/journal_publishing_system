"""Pure-Python thread-safe in-memory sliding-window rate limiter for auth endpoints."""

from collections import defaultdict, deque
from collections.abc import Callable
import math
import threading
import time

from fastapi import Depends, Request

from app.core.config import Settings, get_settings
from app.core.errors import TooManyRequestsError


class SlidingWindowRateLimiter:
    """In-memory per-key sliding-window rate limiter with zero external infrastructure."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[str, deque[float]] = defaultdict(deque)

    def check_and_record(
        self,
        key: str,
        *,
        max_requests: int,
        window_seconds: int,
        now: float | None = None,
    ) -> tuple[bool, int]:
        """Record a request if under the sliding-window limit, else return (False, retry_after_seconds)."""
        current_time = time.monotonic() if now is None else now
        effective_window = max(1, int(window_seconds))
        effective_limit = max(1, int(max_requests))
        cutoff = current_time - effective_window

        with self._lock:
            bucket = self._buckets[key]
            while bucket and bucket[0] <= cutoff:
                bucket.popleft()

            if len(bucket) >= effective_limit:
                oldest = bucket[0]
                retry_after = max(1, math.ceil(effective_window - (current_time - oldest)))
                return False, retry_after

            bucket.append(current_time)
            return True, 0

    def reset(self) -> None:
        """Clear all tracked sliding-window buckets."""
        with self._lock:
            self._buckets.clear()


_fallback_rate_limiter = SlidingWindowRateLimiter()


def extract_client_key(request: Request) -> str:
    """Resolve client IP from X-Forwarded-For (first hop) or direct socket address."""
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        first_hop = forwarded_for.split(",", 1)[0].strip()
        if first_hop:
            return first_hop
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


def rate_limit_dependency(bucket_name: str, limit_setting_attr: str) -> Callable[..., None]:
    """Create a FastAPI dependency enforcing sliding-window rate limiting when enabled."""

    def _enforce_rate_limit(
        request: Request,
        settings: Settings = Depends(get_settings),
    ) -> None:
        if not settings.rate_limit_enabled:
            return

        limiter: SlidingWindowRateLimiter = getattr(
            request.app.state,
            "rate_limiter",
            _fallback_rate_limiter,
        )
        max_requests = int(getattr(settings, limit_setting_attr))
        window_seconds = int(settings.rate_limit_window_seconds)
        client_key = extract_client_key(request)
        allowed, retry_after = limiter.check_and_record(
            f"{bucket_name}:{client_key}",
            max_requests=max_requests,
            window_seconds=window_seconds,
        )
        if not allowed:
            raise TooManyRequestsError(
                "Too many requests. Please wait before trying again.",
                code="rate_limit_exceeded",
                retry_after_seconds=retry_after,
                details={
                    "endpoint": bucket_name,
                    "limit": max_requests,
                    "window_seconds": window_seconds,
                    "retry_after_seconds": retry_after,
                },
            )

    return _enforce_rate_limit
