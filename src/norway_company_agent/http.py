from __future__ import annotations

import hashlib
import http.client
import json
import random
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

class RequestCounter(urllib.request.BaseHandler):
    """Counts every outbound HTTP(S) request urllib sends, including retries and redirect hops.

    Builderr limits each 100-company shard to 2,000 outbound requests, so the runner reads
    `total` for the run-wide budget and `thread_count()` for per-company accounting.
    """

    handler_order = 100

    def __init__(self) -> None:
        self.total = 0
        self._lock = threading.Lock()
        self._local = threading.local()

    def thread_count(self) -> int:
        return getattr(self._local, "count", 0)

    def http_request(self, req: urllib.request.Request) -> urllib.request.Request:
        with self._lock:
            self.total += 1
        self._local.count = self.thread_count() + 1
        return req

    https_request = http_request


REQUEST_COUNTER = RequestCounter()
urllib.request.install_opener(urllib.request.build_opener(REQUEST_COUNTER))

_domain_locks: dict[str, threading.Lock] = {}
_domain_last_request: dict[str, float] = {}
_limiter_lock = threading.Lock()
# Extra spacing a host has asked for (429/503); shared by every thread so they all slow down.
_host_backoff: dict[str, float] = {}

# The registry publishes no rate limit; 5 requests/second per process is a courtesy pace
# (3 parallel shard runs stay at 15/s), and 429/503 responses slow it down further.
REGISTRY_INTERVAL = 0.2
MAX_HOST_BACKOFF = 5.0
MAX_RETRY_AFTER = 30.0


def polite_domain_delay(host: str, min_interval: float = 0.05) -> None:
    """Space requests to one host at least `min_interval` apart (or wider while the host is backing us off)."""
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
        delay = max(min_interval, _host_backoff.get(host, 0.0)) - (now - last)
        if delay > 0:
            time.sleep(delay)
        _domain_last_request[host] = time.monotonic()


def _throttled(host: str) -> None:
    """Widen the host's spacing after a 429/503 (doubling, capped)."""
    with _limiter_lock:
        _host_backoff[host] = min(MAX_HOST_BACKOFF, max(0.5, _host_backoff.get(host, 0.0) * 2))


def _recovered(host: str) -> None:
    """Ease the host's spacing back after a success."""
    with _limiter_lock:
        if host in _host_backoff:
            _host_backoff[host] *= 0.9
            if _host_backoff[host] < 0.05:
                del _host_backoff[host]


def _retry_wait(exc: urllib.error.HTTPError, attempt: int) -> float:
    """Seconds to wait before retrying: the server's Retry-After if given, else exponential, plus jitter."""
    try:
        wait = float(exc.headers.get("Retry-After", ""))
    except (TypeError, ValueError, AttributeError):
        wait = 1.0 * (2**attempt)
    return min(MAX_RETRY_AFTER, wait) + random.uniform(0, 0.5)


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


def fetch_json(url: str, *, timeout: float = 20.0, attempts: int = 4, min_domain_interval: float = REGISTRY_INTERVAL) -> FetchResult:
    """GET a JSON API with per-host pacing; retries 429/503 (honouring Retry-After), 5xx and network errors."""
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
                _recovered(host)
                return FetchResult(url, response.status, elapsed, len(raw), json.loads(raw), content_sha256=hashlib.sha256(raw).hexdigest(), retrieved_at=_utc_now())
        except urllib.error.HTTPError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            raw = exc.read()
            if exc.code in {404, 410}:
                return FetchResult(url, exc.code, elapsed, len(raw), error=f"HTTP {exc.code}", content_sha256=hashlib.sha256(raw).hexdigest(), retrieved_at=_utc_now())
            if exc.code in {429, 503}:
                _throttled(host)
                last_error = f"HTTP {exc.code} (Rate Limited)"
                if attempt + 1 < attempts:
                    time.sleep(_retry_wait(exc, attempt))
                continue
            last_error = f"HTTP {exc.code}"
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            last_error = type(exc).__name__
        if attempt + 1 < attempts:
            time.sleep(0.4 * (2**attempt) + random.uniform(0, 0.2))
    return FetchResult(url, 0, 0, 0, error=last_error, retrieved_at=_utc_now())

