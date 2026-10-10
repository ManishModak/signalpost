"""Request-budget behaviour of the website crawl (Builderr allows 2,000 requests per 100 companies)."""

from __future__ import annotations

import io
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

    result = http.fetch_json("https://data.brreg.no/x")
    assert result.status == 200 and result.body == {"ok": True}
    assert len(calls) == 2
    assert any(3.0 <= wait <= 3.5 for wait in sleeps)
    assert http._host_backoff["data.brreg.no"] == 0.45  # widened to 0.5 on the 429, eased once on success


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
