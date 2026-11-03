"""Request-budget behaviour of the website crawl (Builderr allows 2,000 requests per 100 companies)."""

from __future__ import annotations

import io
import json
from typing import Any

from norway_company_agent import discovery, identity, website


class _FakeResponse(io.BytesIO):
    status = 200

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()


def test_robots_txt_is_fetched_once_per_origin(monkeypatch) -> None:
    fetched: list[str] = []

    def fake_open(request: Any, timeout: float) -> _FakeResponse:
        fetched.append(request.full_url)
        return _FakeResponse(b"User-agent: *\nDisallow: /private\n")

    monkeypatch.setattr(website, "assert_public_url", lambda url: None)
    monkeypatch.setattr(website.SAFE_OPENER, "open", fake_open)
    monkeypatch.setattr(website, "_ROBOTS_CACHE", {})

    assert website._robots_allowed("https://example.no/om-oss", 4.5)
    assert website._robots_allowed("https://example.no/kontakt", 4.5)
    assert not website._robots_allowed("https://example.no/private/x", 4.5)
    assert fetched == ["https://example.no/robots.txt"]


def test_an_unreadable_robots_file_blocks_the_site_and_a_missing_one_allows_it(monkeypatch) -> None:
    def fake_open(request: Any, timeout: float) -> _FakeResponse:
        host = request.full_url.split("/")[2]
        if host == "slow.no":
            raise TimeoutError("timed out")
        code = {"down.no": 503, "denied.no": 403, "missing.no": 404}[host]
        raise website.urllib.error.HTTPError(request.full_url, code, "", {}, None)

    monkeypatch.setattr(website, "assert_public_url", lambda url: None)
    monkeypatch.setattr(website.SAFE_OPENER, "open", fake_open)
    monkeypatch.setattr(website, "_ROBOTS_CACHE", {})

    assert not website._robots_allowed("https://slow.no/", 15.0)
    assert not website._robots_allowed("https://down.no/", 15.0)
    assert not website._robots_allowed("https://denied.no/", 15.0)
    assert website._robots_allowed("https://missing.no/", 15.0)


def test_an_unreachable_robots_file_reports_its_error_so_the_bare_domain_is_tried(monkeypatch) -> None:
    def fake_open(request: Any, timeout: float) -> _FakeResponse:
        raise website.urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] Hostname mismatch, certificate is not valid for 'www.example.no'")

    monkeypatch.setattr(website, "assert_public_url", lambda url: None)
    monkeypatch.setattr(website.SAFE_OPENER, "open", fake_open)
    monkeypatch.setattr(website, "_ROBOTS_CACHE", {})
    monkeypatch.setattr(website, "_ROBOTS_UNREACHABLE", {})

    record, metrics = website.fetch_website("https://www.example.no/")
    assert record["status"] == "source_error" and "hostname mismatch" in record["note"].lower()
    assert website._www_host_failed("https://www.example.no/", record)
    assert website._ROBOTS_CACHE == {} and metrics["requests"] == 1


def test_a_host_that_stops_resolving_before_its_robots_check_is_a_source_error_not_a_crash(monkeypatch) -> None:
    """Kaggle, Nov 3, 2026: expiring domains answered the homepage's DNS lookup and failed the robots one,
    and the ValueError crashed the company's website, jobs, news and reviews modules."""
    lookups: list[str] = []

    def flaky_getaddrinfo(host: str, *args: Any, **kwargs: Any) -> list[Any]:
        lookups.append(host)
        if len(lookups) == 1:
            return [(website.socket.AF_INET, website.socket.SOCK_STREAM, 6, "", ("93.184.215.14", 443))]
        raise website.socket.gaierror(-2, "Name or service not known")

    requested: list[str] = []

    def record_request(request: Any, timeout: float) -> _FakeResponse:
        requested.append(request.full_url)
        raise website.urllib.error.URLError("unexpected request")

    monkeypatch.setattr(website.socket, "getaddrinfo", flaky_getaddrinfo)
    monkeypatch.setattr(website.SAFE_OPENER, "open", record_request)
    monkeypatch.setattr(website, "_ROBOTS_CACHE", {})
    monkeypatch.setattr(website, "_ROBOTS_UNREACHABLE", {})

    record, _ = website.fetch_website("https://www.example.no/")
    assert record["status"] == "source_error" and "did not resolve" in record["note"]
    assert requested == [] and website._ROBOTS_UNREACHABLE == {}


def test_a_site_whose_https_robots_file_fails_tls_is_still_read_over_http(monkeypatch) -> None:
    """The homepage's http and www./bare fallbacks also apply when it is robots.txt that can't connect."""
    class Page(_FakeResponse):
        headers = {"content-type": "text/html; charset=utf-8"}

        def geturl(self) -> str:
            return "http://www.example.no/"

    def fake_open(request: Any, timeout: float) -> _FakeResponse:
        url = request.full_url
        if url.startswith("https://"):
            raise website.urllib.error.URLError("[SSL: CERTIFICATE_VERIFY_FAILED] self-signed certificate")
        if url.endswith("/robots.txt"):
            raise website.urllib.error.HTTPError(url, 404, "", {}, None)
        return Page(b"<html><head><title>Example AS</title></head><body>Example AS, org.nr 123 456 789</body></html>")

    monkeypatch.setattr(website, "assert_public_url", lambda url: None)
    monkeypatch.setattr(website.SAFE_OPENER, "open", fake_open)
    monkeypatch.setattr(website, "_ROBOTS_CACHE", {})
    monkeypatch.setattr(website, "_ROBOTS_UNREACHABLE", {})

    record, _ = website.fetch_website("https://www.example.no/", max_pages=0)
    assert record["status"] == "available" and record["value"]["final_url"] == "http://www.example.no/"


def _staged_fixture(monkeypatch, passes: bool) -> list[list[str]]:
    crawled: list[list[str]] = []

    def fake_fetch_website(url: str, **kwargs: Any) -> tuple[dict[str, Any], dict[str, Any]]:
        value = {"registered_domain": "example.no", "pages": [{"url": url}], "social_links": [], "crawl_errors": [], "_uncrawled_links": [url + "nyheter", url + "karriere"]}
        return {"field": "website", "status": "available", "value": value}, {"requests": 5, "bytes": 0, "latencies_ms": []}

    def fake_crawl(value: dict[str, Any], links: list[str], **kwargs: Any) -> dict[str, Any]:
        crawled.append(links)
        value["pages"].extend({"url": link} for link in links)
        return {"requests": len(links), "bytes": 0, "latencies_ms": []}

    def fake_gate(profile: dict[str, Any], record: dict[str, Any]) -> dict[str, Any]:
        record["status"] = "available" if passes else "not_found"
        return {"website": record}

    monkeypatch.setattr(discovery, "generate_website_candidates", lambda profile, max_candidates: [{"url": "https://example.no/", "source": "name_slug"}])
    monkeypatch.setattr(website, "fetch_website", fake_fetch_website)
    monkeypatch.setattr(website, "crawl_pages", fake_crawl)
    monkeypatch.setattr(identity, "apply_website_identity_gate", fake_gate)
    return crawled


def test_rejected_candidate_skips_the_remaining_subpages(monkeypatch) -> None:
    crawled = _staged_fixture(monkeypatch, passes=False)
    record, metrics = website.fetch_company_website({"organisation_number": "123456789", "name": "Example AS"})
    assert record["status"] == "not_found"
    assert crawled == []
    assert metrics["requests"] == 5


def test_passing_candidate_crawls_the_remaining_subpages_before_the_final_gate(monkeypatch) -> None:
    crawled = _staged_fixture(monkeypatch, passes=True)
    record, metrics = website.fetch_company_website({"organisation_number": "123456789", "name": "Example AS"})
    assert record["status"] == "available"
    assert crawled == [["https://example.no/nyheter", "https://example.no/karriere"]]
    assert [page["url"] for page in record["value"]["pages"]][-2:] == crawled[0]
    assert "_uncrawled_links" not in record["value"]
    assert metrics["requests"] == 7


def test_near_miss_needs_full_name_and_one_registry_match() -> None:
    def record(status: str, matched: list[str], independent: int) -> dict[str, Any]:
        assessment = {"status": status, "legal_name_tokens": ["sensorlink"], "matched_tokens": matched, "independent_matches_count": independent}
        return {"value": {"identity_assessment": assessment}}

    assert website._near_miss(record("related_or_uncertain", ["sensorlink"], 1))
    assert not website._near_miss(record("related_or_uncertain", ["sensorlink"], 0))
    assert not website._near_miss(record("related_or_uncertain", [], 1))
    assert not website._near_miss(record("rejected_competing_org", ["sensorlink"], 2))


def test_om_company_pages_rank_as_about_pages() -> None:
    from bs4 import BeautifulSoup

    html = '<a href="/om-datafunn/">Om Datafunn</a><a href="/fiske">Les mer om fiske</a><a href="/historie">Om oss og historie</a><a href="/om-datafunn/faq/">FAQ</a>'
    links = website._priority_links("https://datafunn.no/", BeautifulSoup(html, "lxml"))
    assert links == ["https://datafunn.no/historie", "https://datafunn.no/om-datafunn/"]


def test_one_link_per_section_comes_before_sub_pages() -> None:
    from bs4 import BeautifulSoup

    html = (
        '<a href="/about-volue/management">Management</a><a href="/about-volue">About</a>'
        '<a href="/about-volue/corporate-governance">Governance</a><a href="/contact-us">Contact</a>'
    )
    links = website._priority_links("https://www.volue.com/", BeautifulSoup(html, "lxml"))
    assert links[:3] == ["https://www.volue.com/about-volue", "https://www.volue.com/about-volue/management", "https://www.volue.com/contact-us"]


def test_rate_limited_registry_call_honours_retry_after_and_slows_the_host(monkeypatch) -> None:
    import email.message
    import urllib.error

    from norway_company_agent import http

    calls: list[str] = []
    sleeps: list[float] = []

    def fake_urlopen(request: Any, timeout: float) -> _FakeResponse:
        calls.append(request.full_url)
        if len(calls) == 1:
            headers = email.message.Message()
            headers["Retry-After"] = "3"
            raise urllib.error.HTTPError(request.full_url, 429, "Too Many Requests", headers, io.BytesIO(b""))
        return _FakeResponse(b'{"ok": true}')

    monkeypatch.setattr(http.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(http.time, "sleep", sleeps.append)
    monkeypatch.setattr(http, "_host_backoff", {})
    monkeypatch.setattr(http, "_circuit", {})

    result = http.fetch_json("https://data.brreg.no/x")
    assert result.status == 200 and result.body == {"ok": True}
    assert len(calls) == 2
    assert any(3.0 <= wait <= 3.5 for wait in sleeps)
    assert http._host_backoff["data.brreg.no/x"] == 0.45  # widened to 0.5 on the 429, eased once on success


def _outage(monkeypatch, http) -> tuple[list[str], list[float]]:
    """Accounts API answers 503, the entity register 200; a fake clock advances 10 s per sleep call or request."""
    import email.message
    import urllib.error

    calls: list[str] = []
    clock = [1000.0]

    def fake_urlopen(request: Any, timeout: float) -> _FakeResponse:
        calls.append(request.full_url)
        clock[0] += 10.0
        if "/regnskapsregisteret/" in request.full_url:
            raise urllib.error.HTTPError(request.full_url, 503, "Service Unavailable", email.message.Message(), io.BytesIO(b"<html>Tjenesten er utilgjengelig</html>"))
        return _FakeResponse(b'{"ok": true}')

    monkeypatch.setattr(http.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(http.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(http.time, "sleep", lambda s: None)
    monkeypatch.setattr(http, "_host_backoff", {})
    monkeypatch.setattr(http, "_circuit", {})
    monkeypatch.setattr(http, "_domain_last_request", {})
    return calls, clock


def test_an_api_outage_opens_its_circuit_and_stops_spending_requests(monkeypatch) -> None:
    from norway_company_agent import http

    calls, _ = _outage(monkeypatch, http)
    accounts = "https://data.brreg.no/regnskapsregisteret/regnskap/{}"
    assert http.fetch_json(accounts.format("913229169")).error == "HTTP 503 (Service Unavailable)"
    assert len(calls) == 4  # a short failure streak is still retried in full
    second = http.fetch_json(accounts.format("923609016"))
    assert len(calls) == 6  # the 6th failure, 50 s into the streak, opens the circuit and stops the retries
    assert "skipped" in second.error
    skipped = http.fetch_json(accounts.format("926685708"))
    assert len(calls) == 6  # no request while the circuit is open
    assert skipped.status == 0 and skipped.error.startswith("Service unavailable; skipped")


def test_a_short_blip_is_retried_and_never_skips_companies(monkeypatch) -> None:
    from norway_company_agent import http

    calls, clock = _outage(monkeypatch, http)
    real_urlopen = http.urllib.request.urlopen

    def fast_failures(request: Any, timeout: float) -> _FakeResponse:
        clock[0] -= 9.0  # 1 s per request instead of 10: 8 failures within 8 s
        return real_urlopen(request, timeout)

    monkeypatch.setattr(http.urllib.request, "urlopen", fast_failures)
    accounts = "https://data.brreg.no/regnskapsregisteret/regnskap/{}"
    for org in ("913229169", "923609016"):
        http.fetch_json(accounts.format(org))
    before = len(calls)
    http.fetch_json(accounts.format("926685708"))
    assert len(calls) == before + 4  # still fetched (and retried): a blip is not an outage


def test_an_outage_of_one_brreg_api_does_not_hold_up_the_entity_register(monkeypatch) -> None:
    from norway_company_agent import http

    calls, _ = _outage(monkeypatch, http)
    http.fetch_json("https://data.brreg.no/regnskapsregisteret/regnskap/913229169")
    assert http._host_backoff.get("data.brreg.no/regnskapsregisteret", 0) >= 0.5
    result = http.fetch_json("https://data.brreg.no/enhetsregisteret/api/enheter/913229169")
    assert result.status == 200
    assert "data.brreg.no/enhetsregisteret" not in http._host_backoff
    assert "backoff:data.brreg.no/enhetsregisteret" not in http._domain_last_request  # never waited on the slow lane


def test_after_the_cooldown_one_probe_goes_out_and_a_success_closes_the_circuit(monkeypatch) -> None:
    from norway_company_agent import http

    calls, clock = _outage(monkeypatch, http)
    accounts = "https://data.brreg.no/regnskapsregisteret/regnskap/{}"
    for org in ("913229169", "923609016"):
        http.fetch_json(accounts.format(org))
    clock[0] += http.CIRCUIT_COOLDOWN + 1
    monkeypatch.setattr(http.urllib.request, "urlopen", lambda request, timeout: calls.append(request.full_url) or _FakeResponse(b'{"ok": true}'))
    before = len(calls)
    assert http.fetch_json(accounts.format("926685708")).status == 200
    assert len(calls) == before + 1
    assert "data.brreg.no/regnskapsregisteret" not in http._circuit


def test_module_crash_is_reported_as_source_error_not_budget_cut(monkeypatch, tmp_path) -> None:
    import importlib.util
    import json
    from pathlib import Path

    from norway_company_agent.evidence import evidence

    # Load the real runner by path: a root-level signalpost/ shim can shadow the src package.
    spec = importlib.util.spec_from_file_location("signalpost_runner", Path(__file__).parents[1] / "src" / "signalpost" / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)

    def fake_bulk(path: Any, orgs: Any) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        profile = {"organisation_number": "123456789", "name": "Example AS", "evidence": {"registry": evidence("registry", "available", "official_registry_bulk", "https://data.brreg.no/x", value={})}}
        return [profile], {}

    def crash(profile: dict[str, Any]) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(run, "profiles_from_bulk", fake_bulk)
    monkeypatch.setattr(run, "fetch_official_modules", lambda org, modules: ({}, []))
    monkeypatch.setattr(run, "fetch_company_website", crash)
    source = tmp_path / "in.jsonl"
    source.write_text(json.dumps({"organisation_number": "123456789"}) + "\n")

    run.run_batch(source, tmp_path / "out.jsonl", modules=["registry", "website"], checkpoint_file=tmp_path / "cp.jsonl")
    row = json.loads((tmp_path / "cp.jsonl").read_text())
    assert row["evidence"]["website"]["status"] == "source_error"
    assert "boom" in row["evidence"]["website"]["note"]


def test_group_structure_is_not_fetched_when_the_registry_says_no_group() -> None:
    from norway_company_agent.http import FetchResult
    from norway_company_agent.official import fetch_official_modules

    def run(in_group: bool) -> tuple[list[str], dict[str, Any]]:
        fetched: list[str] = []

        def fake_fetch(url: str) -> FetchResult:
            fetched.append(url)
            body = {"organisasjonsnummer": "123456789", "navn": "Example AS", "erIKonsern": in_group} if url.endswith("/enheter/123456789") else {}
            return FetchResult(url, 200, 1, 1, body)

        records, _ = fetch_official_modules("123456789", {"registry_live", "group"}, fetcher=fake_fetch)
        return fetched, records

    fetched, records = run(in_group=False)
    assert not any("konsernstruktur" in url for url in fetched)
    assert records["group"]["status"] == "not_applicable"

    fetched, records = run(in_group=True)
    assert any("konsernstruktur" in url for url in fetched)


def test_a_heavy_subpage_is_still_read(monkeypatch) -> None:
    """A 1.3 MB privacy page (builder sites inline their scripts) can carry the org number the gate needs."""

    class _Page(io.BytesIO):
        headers = {"content-type": "text/html; charset=utf-8"}

        def geturl(self) -> str:
            return "https://example.no/personvern"

        def __enter__(self) -> "_Page":
            return self

        def __exit__(self, *args: Any) -> None:
            self.close()

    body = b"<html><body><script>" + b"x" * 1_300_000 + b"</script><footer>Example AS, Organisasjonsnummer: 922 601 348</footer></body></html>"
    monkeypatch.setattr(website, "_robots_allowed", lambda url, timeout: True)
    monkeypatch.setattr(website.SAFE_OPENER, "open", lambda request, timeout: _Page(body))
    value = {"registered_domain": "example.no", "pages": [], "social_links": [], "crawl_errors": []}

    website.crawl_pages(value, ["https://example.no/personvern"], timeout=4.5, max_bytes=website.HOMEPAGE_MAX_BYTES)

    assert value["crawl_errors"] == []
    assert "922 601 348" in json.dumps(value["pages"], ensure_ascii=False)
