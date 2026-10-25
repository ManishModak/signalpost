"""Unit tests for M3 external families: jobs, news, and ratings/reviews."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import json
import urllib.error
from pathlib import Path
from unittest.mock import MagicMock, patch

from norway_company_agent.jobs import fetch_company_jobs
from norway_company_agent.news import fetch_company_news
from norway_company_agent.reviews import (
    _extract_embedded_aggregate_rating,
    _extract_fagfolkguiden_rating,
    fetch_company_reviews,
)


def test_jobs_from_jsonld_job_posting() -> None:
    profile = {"organisation_number": "999888777", "name": "TECH NORDIC AS"}
    website_record = {
        "status": "available",
        "source_url": "https://technordic.no/",
        "content_sha256": "a" * 64,
        "retrieved_at": "2026-10-02T12:00:00Z",
        "value": {
            "final_url": "https://technordic.no/",
            "json_ld": [
                {
                    "@context": "https://schema.org",
                    "@type": "JobPosting",
                    "title": "Senior Python Developer",
                    "description": "Building scalable backend pipelines",
                    "employmentType": "FULL_TIME",
                    "datePosted": "2026-09-15",
                }
            ],
            "pages": [],
        },
    }

    rec, metrics = fetch_company_jobs(profile, website_record)
    assert rec["status"] == "available"
    assert rec["source_url"] == "https://technordic.no/"
    assert rec["content_sha256"] == "a" * 64
    assert len(rec["content_sha256"]) == 64
    assert rec["value"]["strategy"] == "careers_and_job_postings_v1"
    assert rec["value"]["has_openings"] is True
    assert rec["value"]["posting_count"] == 1
    assert rec["value"]["postings"][0]["title"] == "Senior Python Developer"


def test_jobs_from_career_secondary_page() -> None:
    profile = {"organisation_number": "999888777", "name": "BYGGMESTER NILSEN AS"}
    website_record = {
        "status": "available",
        "source_url": "https://nilsen-bygg.no/",
        "content_sha256": "b" * 64,
        "retrieved_at": "2026-10-02T12:00:00Z",
        "value": {
            "final_url": "https://nilsen-bygg.no/",
            "pages": [
                {
                    "url": "https://nilsen-bygg.no/karriere",
                    "title": "Karriere og ledige stillinger",
                    "main_text_excerpt": "Vi søker tømrer i 100% fast stilling til prosjekter i Oslo. Søknadsfrist 15. oktober.",
                    "content_sha256": "c" * 64,
                }
            ],
        },
    }

    rec, metrics = fetch_company_jobs(profile, website_record)
    assert rec["status"] == "available"
    assert rec["source_url"] == "https://nilsen-bygg.no/karriere"
    assert rec["content_sha256"] == "c" * 64
    assert rec["value"]["source"] == "verified_careers_page"
    assert rec["value"]["has_openings"] is True


def test_jobs_ignore_pages_without_an_actual_vacancy() -> None:
    """Privacy pages mentioning recruitment and open-application careers pages are not openings."""
    def site(pages: list[dict]) -> dict:
        return {"status": "available", "source_url": "https://example.no/", "value": {
            "final_url": "https://example.no/", "pages": pages}}
    junk = [
        {"url": "https://example.no/personvern", "title": "Rekruttering",
         "main_text_excerpt": "Vi behandler personopplysninger ved rekruttering og om arbeidsplass."},
        {"url": "https://example.no/karriere", "title": "Ledige stillinger",
         "main_text_excerpt": "Vi trenger alltid nye medarbeidere. Send en uoppfordret søknad."},
    ]
    rec, _ = fetch_company_jobs({"organisation_number": "999888777"}, site(junk))
    assert rec["status"] == "not_found"


def test_jobs_from_workforce_statement() -> None:
    profile = {"organisation_number": "917065101", "name": "VALVOLINE OIL AS"}
    website_record = {
        "status": "available",
        "source_url": "https://www.valvoline.no/",
        "content_sha256": "v" * 64,
        "retrieved_at": "2026-10-02T12:00:00Z",
        "value": {
            "final_url": "https://www.valvoline.no/",
            "pages": [
                {
                    "url": "https://www.valvoline.no/om-oss",
                    "title": "Om oss - Valvoline Oil",
                    "main_text_excerpt": "Om oss 12 ansatte 69 år i markedet 3000+ produkter",
                    "content_sha256": "w" * 64,
                }
            ],
        },
    }

    rec, metrics = fetch_company_jobs(profile, website_record)
    assert rec["status"] == "available"
    assert rec["source_url"] == "https://www.valvoline.no/om-oss"
    assert rec["value"]["source"] == "verified_site_workforce_statement"
    assert rec["value"]["workforce_count"] == 12


def test_jobs_from_official_registry_workforce() -> None:
    profile = {
        "organisation_number": "999888777",
        "name": "INDUSTRI NORGE AS",
        "evidence": {
            "registry_live": {
                "status": "available",
                "source_url": "https://data.brreg.no/enhetsregisteret/api/enheter/999888777",
                "content_sha256": "r" * 64,
                "retrieved_at": "2026-10-02T12:00:00Z",
                "value": {"employees": 45},
            }
        },
    }

    rec, metrics = fetch_company_jobs(profile, None)
    assert rec["status"] == "available"
    assert "https://data.brreg.no/enhetsregisteret/api/enheter/999888777" in rec["source_url"]
    assert rec["value"]["source"] == "official_registry_workforce"
    assert rec["value"]["workforce_count"] == 45
    assert rec["content_sha256"] == "r" * 64


def test_jobs_honest_abstention() -> None:
    profile = {"organisation_number": "999888777", "name": "HOLDING INVEST AS"}
    # No website
    rec, metrics = fetch_company_jobs(profile, None)
    assert rec["status"] == "not_found"
    assert rec["value"] is None or rec["value"] != 0
    assert "No active job postings" in rec["note"]

    # Website without careers
    website_record = {
        "status": "available",
        "source_url": "https://holdinginvest.no/",
        "content_sha256": "d" * 64,
        "retrieved_at": "2026-10-02T12:00:00Z",
        "value": {
            "final_url": "https://holdinginvest.no/",
            "pages": [{"url": "https://holdinginvest.no/om-oss", "title": "Om oss", "main_text_excerpt": "Passiv kapitalforvaltning"}],
        },
    }
    rec2, _ = fetch_company_jobs(profile, website_record)
    assert rec2["status"] == "not_found"
    assert "No active job postings" in rec2["note"]


def test_news_from_jsonld_articles() -> None:
    profile = {"organisation_number": "999888777", "name": "CLEANTECH AS"}
    website_record = {
        "status": "available",
        "source_url": "https://cleantech.no/",
        "content_sha256": "e" * 64,
        "retrieved_at": "2026-10-02T12:00:00Z",
        "value": {
            "final_url": "https://cleantech.no/",
            "json_ld": [
                {
                    "@context": "https://schema.org",
                    "@type": "NewsArticle",
                    "headline": "CleanTech lanserer ny bioreaktor i Rogaland",
                    "datePublished": "2026-08-10",
                    "description": "Ny teknologi reduserer utslipp med 40 prosent.",
                }
            ],
            "pages": [],
        },
    }

    rec, metrics = fetch_company_news(profile, website_record)
    assert rec["status"] == "available"
    assert rec["source_url"] == "https://cleantech.no/"
    assert rec["content_sha256"] == "e" * 64
    assert rec["value"]["strategy"] == "company_site_news_and_activity_v1"
    assert rec["value"]["source"] == "json_ld_articles"
    assert rec["value"]["article_count"] == 1
    assert "bioreaktor" in rec["value"]["articles"][0]["headline"]


def test_news_from_news_secondary_pages() -> None:
    profile = {"organisation_number": "999888777", "name": "RITTAL AS"}
    website_record = {
        "status": "available",
        "source_url": "https://www.rittal.com/no-no/",
        "content_sha256": "f" * 64,
        "retrieved_at": "2026-10-02T12:00:00Z",
        "value": {
            "final_url": "https://www.rittal.com/no-no/",
            "pages": [
                {
                    "url": "https://www.rittal.com/no-no/Selskap/Presse/Pressemeldinger",
                    "title": "Pressemeldinger",
                    "main_text_excerpt": "Oversikt over pressemeldinger",
                    "content_sha256": "1" * 64,
                },
                {
                    "url": "https://www.rittal.com/no-no/Selskap/Presse/Pressemeldinger/Blue_e_chiller",
                    "title": "Ny Blue e+ Chiller for industri",
                    "main_text_excerpt": "Rittal styrker nå sitt tilbud innen væskekjøling.",
                    "content_sha256": "2" * 64,
                },
            ],
        },
    }

    rec, metrics = fetch_company_news(profile, website_record)
    assert rec["status"] == "available"
    # Specific article URL preferred over archive index
    assert rec["source_url"] == "https://www.rittal.com/no-no/Selskap/Presse/Pressemeldinger/Blue_e_chiller"
    assert rec["content_sha256"] == "2" * 64
    assert rec["value"]["captured_news_pages"] == 1  # the "Pressemeldinger" index is a navigation title, not news


def test_reviews_from_embedded_aggregate_rating() -> None:
    profile = {"organisation_number": "999888777", "name": "HOTEL FJORD AS"}
    website_record = {
        "status": "available",
        "source_url": "https://hotelfjord.no/",
        "content_sha256": "7" * 64,
        "retrieved_at": "2026-10-02T12:00:00Z",
        "value": {
            "final_url": "https://hotelfjord.no/",
            "json_ld": [
                {
                    "@context": "https://schema.org",
                    "@type": "LocalBusiness",
                    "name": "Hotel Fjord",
                    "aggregateRating": {
                        "@type": "AggregateRating",
                        "ratingValue": "4.8",
                        "reviewCount": "128",
                    },
                }
            ],
            "pages": [],
        },
    }

    rec, metrics = fetch_company_reviews(profile, website_record)
    assert rec["status"] == "available"
    assert rec["source_url"] == "https://hotelfjord.no/"
    assert rec["value"]["source"] == "embedded_aggregate_rating"
    assert rec["value"]["rating"] == 4.8
    assert rec["value"]["review_count"] == 128


def test_reviews_from_fagfolkguiden_mock() -> None:
    profile = {"organisation_number": "988814415", "name": "TAKSTFORUM VEST AS"}
    mock_html = b"""
    <html>
      <head><title>TAKSTFORUM VEST AS</title></head>
      <body>
        <h1>TAKSTFORUM VEST AS</h1>
        <p>Org.nr: 988 814 415</p>
        <p>Kvalitetsscore Mangelfull 24 Totalscore 24 / 100 Scoren beregnes basert p\xc3\xa5 profil-fullf\xc3\xb8ring</p>
        <p>Google Reviews Se vurderingen fra Google</p>
      </body>
    </html>
    """

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = mock_html
        mock_urlopen.return_value.__enter__.return_value = mock_response

        rec, metrics = fetch_company_reviews(profile, None)
        assert rec["status"] == "available"
        assert "takstforum-vest-as-988814415" in rec["source_url"]
        assert rec["value"]["source"] == "fagfolkguiden_profile_score"
        assert rec["value"]["score"] == 24
        assert rec["value"]["scale"] == 100
        assert len(rec["content_sha256"]) == 64


def test_fagfolkguiden_timeout_is_retried_once_and_only_final_answers_are_cached(tmp_path) -> None:
    profile = {"organisation_number": "988814415", "name": "TAKSTFORUM VEST AS"}
    page = MagicMock(status=200)
    page.read.return_value = b"<h1>TAKSTFORUM VEST AS</h1><p>Org.nr: 988 814 415</p><p>Totalscore 24 / 100</p>"
    ok = MagicMock()
    ok.__enter__.return_value = page
    timeout = urllib.error.URLError(TimeoutError("timed out"))
    missing = urllib.error.HTTPError("https://www.fagfolkguiden.no", 404, "Not Found", {}, None)

    with patch("urllib.request.urlopen", side_effect=[timeout, ok]):
        rec, metrics = fetch_company_reviews(profile, None, tmp_path / "a")
    assert rec["status"] == "available" and metrics["requests"] == 2
    assert (tmp_path / "a" / "988814415.html").read_bytes() == page.read.return_value

    with patch("urllib.request.urlopen", side_effect=[missing]) as urlopen:
        rec, _ = fetch_company_reviews(profile, None, tmp_path / "b")
    assert rec["status"] == "not_found" and urlopen.call_count == 1
    assert (tmp_path / "b" / "988814415.html").read_bytes() == b""

    with patch("urllib.request.urlopen", side_effect=[timeout, timeout]):
        rec, _ = fetch_company_reviews(profile, None, tmp_path / "c")
    assert rec["status"] == "not_found" and not (tmp_path / "c" / "988814415.html").exists()


def test_reviews_fagfolkguiden_identity_mismatch_rejected() -> None:
    profile = {"organisation_number": "988814415", "name": "TAKSTFORUM VEST AS"}
    # HTML does not contain exact org number or name
    mismatched_html = b"""
    <html>
      <body>
        <h1>ANNET SELSKAP AS</h1>
        <p>Org.nr: 111 222 333</p>
      </body>
    </html>
    """

    with patch("urllib.request.urlopen") as mock_urlopen:
        mock_response = MagicMock()
        mock_response.status = 200
        mock_response.read.return_value = mismatched_html
        mock_urlopen.return_value.__enter__.return_value = mock_response

        rec, metrics = fetch_company_reviews(profile, None)
        # Must be rejected because reverse proof failed
        assert rec["status"] == "not_found"
        assert "No verified customer ratings" in rec["note"]


def test_news_ignores_undated_old_and_navigation_articles() -> None:
    """SEO-plugin Article markup on standing pages, or years-old posts, is not news."""
    recent = (datetime.now(timezone.utc) - timedelta(days=30)).isoformat()
    def site(articles: list[dict]) -> dict:
        return {"status": "available", "source_url": "https://example.no/", "value": {
            "final_url": "https://example.no/", "title": "Example", "pages": [], "json_ld": articles}}
    stale = [
        {"@type": "Article", "headline": "Referanser", "datePublished": recent},
        {"@type": "Article", "headline": "Kontakt old", "datePublished": "2015-05-28"},
        {"@type": "Article", "headline": "Example"},
    ]
    rec, _ = fetch_company_news({"organisation_number": "999888777"}, site(stale))
    assert rec["status"] == "not_found"
    rec, _ = fetch_company_news({"organisation_number": "999888777"}, site(stale + [{"@type": "NewsArticle", "headline": "Ny avtale med Equinor", "datePublished": recent}]))
    assert rec["status"] == "available"
    assert [a["headline"] for a in rec["value"]["articles"]] == ["Ny avtale med Equinor"]

    # Branded navigation titles and old undated news-path posts are dropped too.
    nav = [{"@type": "Article", "headline": h, "datePublished": recent}
           for h in ("Personvern - Example", "Personvernerklæring - Example", "Historia - Example", "Press &amp; Media - Example")]
    rec, _ = fetch_company_news({"organisation_number": "999888777"}, site(nav))
    assert rec["status"] == "not_found"
    old_page = {"url": "https://example.no/nyheter/agrisja", "title": "Vi deltok på Agrisjå 2021",
                "main_text_excerpt": "Vi delte stand med NTE."}
    record = site([])
    record["value"]["pages"] = [old_page]
    rec, _ = fetch_company_news({"organisation_number": "999888777"}, record)
    assert rec["status"] == "not_found"


def test_newspaper_articles_are_not_published_as_company_news() -> None:
    """A newspaper's own site is full of dated articles about others; none of them is news about the publisher."""
    recent = (datetime.now(timezone.utc) - timedelta(days=10)).isoformat()
    record = {"status": "available", "source_url": "https://www.indre.no/", "value": {
        "final_url": "https://www.indre.no/", "title": "Indre Akershus Blad", "pages": [],
        "json_ld": [{"@type": "NewsArticle", "headline": "Felleskjøpet Bjørkelangen skal ansette ny siloleder", "datePublished": recent}]}}
    rec, _ = fetch_company_news({"organisation_number": "912960277", "industry_code": "58.130"}, record)
    assert rec["status"] == "not_found"
    assert "Media publisher" in rec["note"]
