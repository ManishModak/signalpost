from __future__ import annotations

import hashlib
import http.client
import json
import random
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import certifi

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


def _tls_context() -> ssl.SSLContext:
    """TLS context shared by every opener: the OS trust store plus Mozilla's roots (certifi).

    A host with a stale CA bundle then still verifies sites on newer chains (macOS lacked
    ISRG Root X2 on Oct 25, 2026, so Let's Encrypt "YE" sites failed there but not on Linux).
    It offers ALPN http/1.1 like urllib's own default context: some site firewalls answer 403 to a
    TLS hello without ALPN (christinef.no, teknisksenter.no, urmakerkarlsson.no on Oct 26, 2026).
    """
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    context.set_alpn_protocols(["http/1.1"])
    return context


TLS_CONTEXT = _tls_context()
REQUEST_COUNTER = RequestCounter()
urllib.request.install_opener(urllib.request.build_opener(REQUEST_COUNTER, urllib.request.HTTPSHandler(context=TLS_CONTEXT)))

_domain_locks: dict[str, threading.Lock] = {}
_domain_last_request: dict[str, float] = {}
_limiter_lock = threading.Lock()
# Extra spacing a service has asked for (429/503), keyed by `_service(url)`; shared by every thread so they all slow down.
_host_backoff: dict[str, float] = {}
# Per-service outage breaker: service -> [consecutive failures, time of the first one, open until (0 = closed)].
_circuit: dict[str, list[float]] = {}

# The registry publishes no rate limit; 5 requests/second per process is a courtesy pace
# (3 parallel shard runs stay at 15/s), and 429/503 responses slow it down further.
REGISTRY_INTERVAL = 0.2
MAX_HOST_BACKOFF = 5.0
MAX_RETRY_AFTER = 30.0
# A service that has failed (503, 5xx, network) 6 times in a row for at least 30 s is down, not busy: skip it
# for 120 s, then let one probe through. Brreg's accounts API was down for hours on Oct 25 2026 while the
# entity register stayed up; retrying it cost 4 requests per company and slowed every data.brreg.no call.
CIRCUIT_FAILURES = 6
CIRCUIT_MIN_SPAN = 30.0
CIRCUIT_COOLDOWN = 120.0


def _service(url: str) -> str:
    """Host plus first path segment, e.g. data.brreg.no/regnskapsregisteret: the unit that slows down or fails."""
    parsed = urllib.parse.urlparse(url)
    return f"{(parsed.hostname or '').lower()}/{parsed.path.strip('/').split('/', 1)[0]}"


def _space(key: str, interval: float) -> None:
    """Start calls sharing `key` at least `interval` seconds apart."""
    with _limiter_lock:
        lock = _domain_locks.setdefault(key, threading.Lock())
    with lock:
        delay = interval - (time.monotonic() - _domain_last_request.get(key, 0.0))
        if delay > 0:
            time.sleep(delay)
        _domain_last_request[key] = time.monotonic()


def polite_domain_delay(host: str, min_interval: float = 0.05, backoff_key: str | None = None) -> None:
    """Space requests to one host at least `min_interval` apart.

    A host or service (`backoff_key`) that asked us to slow down waits its wider spacing on its own lock first,
    so a struggling API never holds up the host's other services.
    """
    host = host.lower().strip()
    if not host:
        return
    key = backoff_key or host
    backoff = _host_backoff.get(key, 0.0)
    if backoff > min_interval:
        _space("backoff:" + key, backoff)
    _space(host, min_interval)


def _throttled(key: str) -> None:
    """Widen a service's spacing after a 429/503 (doubling, capped)."""
    with _limiter_lock:
        _host_backoff[key] = min(MAX_HOST_BACKOFF, max(0.5, _host_backoff.get(key, 0.0) * 2))


def _recovered(key: str) -> None:
    """Ease a service's spacing back after a success."""
    with _limiter_lock:
        if key in _host_backoff:
            _host_backoff[key] *= 0.9
            if _host_backoff[key] < 0.05:
                del _host_backoff[key]


def _circuit_open(service: str) -> bool:
    """True while the service is skipped; once the cooldown ends, the first caller goes through as the probe."""
    with _limiter_lock:
        state = _circuit.get(service)
        if not state or not state[2]:
            return False
        now = time.monotonic()
        if now < state[2]:
            return True
        state[2] = now + CIRCUIT_COOLDOWN  # hold everyone else until the probe answers
        return False


def _record_failure(service: str) -> None:
    with _limiter_lock:
        now = time.monotonic()
        state = _circuit.setdefault(service, [0, now, 0.0])
        state[0] += 1
        if state[0] >= CIRCUIT_FAILURES and now - state[1] >= CIRCUIT_MIN_SPAN:
            state[2] = now + CIRCUIT_COOLDOWN


def _record_success(service: str) -> None:
    with _limiter_lock:
        _circuit.pop(service, None)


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
    """GET a JSON API with per-host pacing; retries 429/503 (honouring Retry-After), 5xx and network errors.

    A service that keeps failing is skipped without a request (see CIRCUIT_FAILURES), so an outage of one
    API costs neither time nor request budget for the rest of the run.
    """
    last_error = "request failed"
    host = (urllib.parse.urlparse(url).hostname or "").strip()
    service = _service(url)
    for attempt in range(attempts):
        if _circuit_open(service):
            return FetchResult(url, 0, 0, 0, error=f"{last_error if attempt else 'Service unavailable'}; skipped: {service} failed repeatedly", retrieved_at=_utc_now())
        if host:
            polite_domain_delay(host, min_interval=min_domain_interval, backoff_key=service)
        started = time.monotonic()
        request = urllib.request.Request(
            url,
            headers={"Accept": "application/json", "User-Agent": "builderr-signalpost-poc/0.1 (+https://builderr.ai)"},
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
                elapsed = int((time.monotonic() - started) * 1000)
                body = json.loads(raw)
                _recovered(service)
                _record_success(service)
                return FetchResult(url, response.status, elapsed, len(raw), body, content_sha256=hashlib.sha256(raw).hexdigest(), retrieved_at=_utc_now())
        except urllib.error.HTTPError as exc:
            elapsed = int((time.monotonic() - started) * 1000)
            raw = exc.read()
            if exc.code in {404, 410}:
                _record_success(service)  # the service answered
                return FetchResult(url, exc.code, elapsed, len(raw), error=f"HTTP {exc.code}", content_sha256=hashlib.sha256(raw).hexdigest(), retrieved_at=_utc_now())
            if exc.code in {429, 503}:
                _throttled(service)
                if exc.code == 503:
                    _record_failure(service)
                last_error = f"HTTP {exc.code} ({'Rate Limited' if exc.code == 429 else 'Service Unavailable'})"
                if attempt + 1 < attempts:
                    time.sleep(_retry_wait(exc, attempt))
                continue
            if exc.code >= 500:
                _record_failure(service)
            last_error = f"HTTP {exc.code}"
        except (urllib.error.URLError, http.client.HTTPException, ConnectionError, TimeoutError, OSError, json.JSONDecodeError) as exc:
            _record_failure(service)
            last_error = type(exc).__name__
        if attempt + 1 < attempts:
            time.sleep(0.4 * (2**attempt) + random.uniform(0, 0.2))
    return FetchResult(url, 0, 0, 0, error=last_error, retrieved_at=_utc_now())

