"""Bellek içi kayan pencereli hız sınırlayıcı (Rate Limiter)."""

import threading
import time
from collections import defaultdict, deque

from fastapi import HTTPException, Request, status

from app.config import get_settings


class SlidingWindowRateLimiter:
    """IP ve rota grubuna göre kayan pencereli istek sınırlayıcı."""

    def __init__(self) -> None:
        self._hits: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def check(self, key: str, limit: int, window_seconds: int) -> None:
        """Limit aşılırsa HTTP 429 fırlatır."""
        now = time.monotonic()
        cutoff = now - window_seconds
        with self._lock:
            bucket = self._hits[key]
            while bucket and bucket[0] < cutoff:
                bucket.popleft()
            if len(bucket) >= limit:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Çok fazla istek gönderdiniz. Lütfen bir süre bekleyip tekrar deneyin.",
                )
            bucket.append(now)

    def reset(self) -> None:
        """Testler için tüm sayaçları sıfırlar."""
        with self._lock:
            self._hits.clear()


rate_limiter = SlidingWindowRateLimiter()


def get_client_ip(request: Request) -> str:
    """İstemci IP adresini güvenli şekilde alır."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return "unknown"


def rate_limit(scope: str, limit: int, window_seconds: int = 60):
    """FastAPI rota bağımlılığı olarak hız sınırı uygular."""

    def _dependency(request: Request) -> None:
        settings = get_settings()
        if not settings.RATE_LIMIT_ENABLED:
            return
        client_ip = get_client_ip(request)
        rate_limiter.check(f"{scope}:{client_ip}", limit=limit, window_seconds=window_seconds)

    return _dependency
