from __future__ import annotations

import hashlib
import http.client
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

_domain_locks: dict[str, threading.Lock] = {}
_domain_last_request: dict[str, float] = {}
_limiter_lock = threading.Lock()


def polite_domain_delay(host: str, min_interval: float = 0.05) -> None:
    """Ensure polite per-domain spacing between concurrent requests."""
    host = host.lower().strip()
    if not host:
        return
    with _limiter_lock:
        if host not in _domain_locks:
            _domain_locks[host] = threading.Lock()
        lock = _domain_locks[host]
    with lock:
        now = time.monotonic()
        last = _domain_last_request.get(host, 0.0)
        delay = min_interval - (now - last)
        if delay > 0:
            time.sleep(delay)
        _domain_last_request[host] = time.monotonic()


@dataclass
class FetchResult:
    url: str
    status: int
    elapsed_ms: int
    bytes_received: int
    body: Any = None
    error: str | None = None
    content_sha256: str | None = None
    retrieved_at: str | None = None
    effective_at: str | None = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def fetch_json(url: str, *, timeout: float = 20.0, attempts: int = 3, min_domain_interval: float = 0.05) -> FetchResult:
    last_error = "request failed"
    host = (urllib.parse.urlparse(url).hostname or "").strip()
    for attempt in range(attempts):
        if host:
            polite_domain_delay(host, min_interval=min_domain_interval)
        started = time.monotonic()
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "builderr-signalpost-poc/0.1 (+https://builderr.ai)"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                elapsed = int((time.monotonic() - started) * 1000)
                return FetchResult(url, response.status, elapsed, len(raw), json.loads(raw), content_sha256=hashlib.sha256(raw).hexdigest(), retrieved_at=_utc_now())
        except urllib.error.HTTPError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            raw = exc.read()
            if exc.code in {404, 410}:
                return FetchResult(url, exc.code, elapsed, len(raw), error=f"HTTP {exc.code}", content_sha256=hashlib.sha256(raw).hexdigest(), retrieved_at=_utc_now())
            if exc.code == 429:
                time.sleep(1.0 * (2 ** attempt))
                last_error = f"HTTP 429 (Rate Limited)"
                continue
            last_error = f"HTTP {exc.code}"
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_error = type(exc).__name__
        if attempt + 1 < attempts:
            time.sleep(0.4 * (2**attempt))
    return FetchResult(url, 0, 0, 0, error=last_error, retrieved_at=_utc_now())

