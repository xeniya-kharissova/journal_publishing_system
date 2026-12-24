"""Pure-Python thread-safe in-memory sliding-window rate limiter for auth endpoints."""

from collections import deque
from collections.abc import Callable, Collection
import math
import threading
import time

from fastapi import Depends, Request

from app.core.config import Settings, get_settings
from app.core.errors import TooManyRequestsError

DEFAULT_MAX_BUCKETS = 10_000


class SlidingWindowRateLimiter:
    """In-memory per-key sliding-window rate limiter with bounded memory and zero external infrastructure."""

    def __init__(self, *, max_buckets: int = DEFAULT_MAX_BUCKETS) -> None:
        self._lock = threading.Lock()
        self._max_buckets = max(1, int(max_buckets))
        self._buckets: dict[str, deque[float]] = {}
        self._bucket_windows: dict[str, int] = {}
        self._last_sweep_at: float | None = None

    def _delete_bucket_locked(self, bucket_key: str) -> None:
        """Delete a bucket and its tracked window metadata while holding self._lock."""
        self._buckets.pop(bucket_key, None)
        self._bucket_windows.pop(bucket_key, None)

    @staticmethod
    def _prune_bucket(bucket: deque[float], cutoff: float) -> None:
        """Drop all timestamps older than or equal to cutoff from the left of a bucket."""
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()

    def _evict_expired_locked(self, current_time: float, default_window: int) -> None:
        """Remove expired timestamps and delete empty buckets to prevent unbounded memory growth."""
        expired_keys: list[str] = []
        for bucket_key, bucket in self._buckets.items():
            window = self._bucket_windows.get(bucket_key, default_window)
            self._prune_bucket(bucket, current_time - window)
            if not bucket:
                expired_keys.append(bucket_key)
        for bucket_key in expired_keys:
            self._delete_bucket_locked(bucket_key)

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
            if self._last_sweep_at is None:
                self._last_sweep_at = current_time
            elif current_time - self._last_sweep_at >= effective_window:
                self._evict_expired_locked(current_time, effective_window)
                self._last_sweep_at = current_time

            bucket = self._buckets.get(key)
            if bucket is not None:
                self._prune_bucket(bucket, cutoff)
                if not bucket:
                    self._delete_bucket_locked(key)
                    bucket = None

            if bucket is not None and len(bucket) >= effective_limit:
                # Refresh LRU position while rejecting excess requests.
                self._buckets[key] = self._buckets.pop(key)
                oldest = bucket[0]
                retry_after = max(1, math.ceil(effective_window - (current_time - oldest)))
                return False, retry_after

            if bucket is None:
                if len(self._buckets) >= self._max_buckets:
                    self._evict_expired_locked(current_time, effective_window)
                    self._last_sweep_at = current_time
                while len(self._buckets) >= self._max_buckets:
                    self._delete_bucket_locked(next(iter(self._buckets)))
                bucket = deque()
                self._buckets[key] = bucket
            else:
                # Refresh LRU position on active key.
                self._buckets[key] = self._buckets.pop(key)

            self._bucket_windows[key] = effective_window
            bucket.append(current_time)
            return True, 0

    def reset(self) -> None:
        """Clear all tracked sliding-window buckets."""
        with self._lock:
            self._buckets.clear()
            self._bucket_windows.clear()
            self._last_sweep_at = None


_fallback_rate_limiter = SlidingWindowRateLimiter()


def extract_client_key(
    request: Request,
    *,
    trusted_proxies: Collection[str] | None = None,
) -> str:
    """Resolve client IP from direct socket address, honoring X-Forwarded-For only for trusted proxies.

    When the direct socket host is a configured trusted proxy, walks X-Forwarded-For from right to left
    and returns the rightmost hop that is not itself a trusted proxy—preventing clients from spoofing
    leftmost X-Forwarded-For entries even behind a reverse proxy.
    """
    client_host = request.client.host.strip() if request.client and request.client.host else ""
    if client_host and trusted_proxies and client_host in trusted_proxies:
        forwarded_for = request.headers.get("x-forwarded-for")
        if forwarded_for:
            hops = [hop.strip() for hop in forwarded_for.split(",") if hop.strip()]
            for hop in reversed(hops):
                if hop not in trusted_proxies:
                    return hop
            if hops:
                return hops[0]
    if client_host:
        return client_host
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
        client_key = extract_client_key(
            request,
            trusted_proxies=settings.rate_limit_trusted_proxy_set,
        )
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
