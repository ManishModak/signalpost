"""Tests for Claim Availability, Evidence Spans, and Output Contract Invariants (FEEDBACK-2 C1, C2, C4, D1)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
import pytest

from norway_company_agent.batch import terminal_envelope


def _make_dummy_profile(
    org: str = "988814415",
    name: str = "TAKSTFORUM VEST AS",
    website_status: str = "not_found",
    website_val: dict[str, Any] | None = None,
    jobs_val: dict[str, Any] | None = None,
    news_val: dict[str, Any] | None = None,
    reviews_val: dict[str, Any] | None = None,
    emp_count: int | None = 5,
) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "registry_live": {
            "status": "available",
            "source_url": f"https://data.brreg.no/enhetsregisteret/api/enheter/{org}",
            "source_class": "official_register_live",
            "content_sha256": "1" * 64,
            "value": {
                "name": name,
                "org_form": "AS",
                "employees": emp_count,
            },
        },
        "financials": {
            "status": "available",
            "source_url": f"https://data.brreg.no/regnskapsregisteret/regnskap/{org}",
            "source_class": "public_register",
            "content_sha256": "2" * 64,
            "value": {
                "year": "2024",
                "revenue": 5000000,
                "operating_profit": 500000,
            },
        },
        "roles": {
            "status": "available",
            "source_url": f"https://data.brreg.no/enhetsregisteret/api/enheter/{org}/roller",
            "source_class": "public_register",
            "content_sha256": "3" * 64,
            "value": {
                "roles": [
                    {"name": "Ola Nordmann", "role": "Daglig leder", "role_code": "DAGL"},
                    {"name": "Kari Nordmann", "role": "Styrets leder", "role_code": "LEDE"},
                ],
            },
        },
    }

    if website_val is not None:
        evidence["website"] = {
            "status": website_status,
            "source_url": website_val.get("final_url", "https://example.no/"),
            "source_class": "company_owned",
            "content_sha256": "4" * 64,
            "value": website_val,
        }
    else:
        evidence["website"] = {
            "status": "not_found",
            "source_url": "https://data.brreg.no/enhetsregisteret/api/enheter",
            "source_class": "company_website_discovery",
            "content_sha256": None,
            "note": "No website found",
        }

    if jobs_val is not None:
        evidence["jobs"] = {
            "status": "available",
            "source_url": "https://example.no/karriere",
            "source_class": "verified_company_careers",
            "content_sha256": "5" * 64,
            "value": jobs_val,
        }
    else:
        evidence["jobs"] = {
            "status": "not_found",
            "source_url": "https://example.no/",
            "source_class": "company_career_and_jobs_discovery",
            "content_sha256": None,
            "note": "No vacancies",
        }

    if news_val is not None:
        evidence["news"] = {
            "status": "available",
            "source_url": "https://example.no/nyheter",
            "source_class": "verified_company_news_activity",
            "content_sha256": "6" * 64,
            "value": news_val,
        }
    else:
        evidence["news"] = {
            "status": "not_found",
            "source_url": "https://example.no/",
            "source_class": "company_site_news_activity",
            "content_sha256": None,
            "note": "No news",
        }

    if reviews_val is not None:
        evidence["reviews"] = {
            "status": "available",
            "source_url": "https://example.no/reviews",
            "source_class": "verified_site_embedded_rating",
            "content_sha256": "7" * 64,
            "value": reviews_val,
        }
    else:
        evidence["reviews"] = {
            "status": "not_found",
            "source_url": "https://www.fagfolkguiden.no",
            "source_class": "customer_reviews_discovery",
            "content_sha256": None,
            "note": "No reviews",
        }

    return {
        "organisation_number": org,
        "name": name,
        "evidence": evidence,
    }


def test_no_available_claim_has_null_or_empty_value() -> None:
    """C1: No claim marked 'available' has null or empty value."""
    # Profile with no job postings, no news, no reviews, but with headcount
    prof = _make_dummy_profile()
    env = terminal_envelope(
        prof,
        run_id="run-1",
        modules=["registry_live", "financials", "roles", "website", "jobs", "news", "reviews"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )

    for clm in env["claims"]:
        if clm["availability"] == "available":
            assert clm["value"] is not None, f"Claim {clm['field']} is available with null value"
            assert clm["value"] != "", f"Claim {clm['field']} is available with empty string"
            assert clm["value"] != [], f"Claim {clm['field']} is available with empty list"


def test_headcount_emitted_as_registered_employees_not_jobs() -> None:
    """C1: Headcount is emitted as registered_employees, never as job_openings."""
    prof = _make_dummy_profile(emp_count=42)
    env = terminal_envelope(
        prof,
        run_id="run-1",
        modules=["registry_live", "financials", "roles", "website", "jobs", "news", "reviews"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )

    claims_by_field = {c["field"]: c for c in env["claims"]}

    # registered_employees must be available with 42
    assert "registered_employees" in claims_by_field
    assert claims_by_field["registered_employees"]["availability"] == "available"
    assert claims_by_field["registered_employees"]["value"] == 42

    # job_openings must NOT be available
    assert "job_openings" in claims_by_field
    assert claims_by_field["job_openings"]["availability"] == "not_available"
    assert claims_by_field["job_openings"]["value"] is None


def test_job_openings_available_only_with_non_empty_postings() -> None:
    """C1: job_openings is available ONLY with non-empty postings list."""
    # With active postings
    prof_with_jobs = _make_dummy_profile(
        jobs_val={
            "postings": [{"title": "Senior Utvikler", "url": "https://example.no/karriere/dev"}],
        }
    )
    env1 = terminal_envelope(
        prof_with_jobs,
        run_id="run-1",
        modules=["registry_live", "financials", "roles", "website", "jobs", "news", "reviews"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )
    c1 = next(c for c in env1["claims"] if c["field"] == "job_openings")
    assert c1["availability"] == "available"
    assert len(c1["value"]) == 1
    assert c1["value"][0]["title"] == "Senior Utvikler"

    # With empty postings
    prof_empty_jobs = _make_dummy_profile(jobs_val={"postings": []})
    env2 = terminal_envelope(
        prof_empty_jobs,
        run_id="run-1",
        modules=["registry_live", "financials", "roles", "website", "jobs", "news", "reviews"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )
    c2 = next(c for c in env2["claims"] if c["field"] == "job_openings")
    assert c2["availability"] == "not_available"
    assert c2["value"] is None


def test_fagfolkguiden_profile_score_dropped_from_ratings_reviews() -> None:
    """C4: Fagfolkguiden directory profile score is dropped from ratings_reviews claim family."""
    # When evidence has only directory profile score (not customer reviews)
    prof = _make_dummy_profile(
        reviews_val={
            "source": "fagfolkguiden_profile_score",
            "score": 55,
            "scale": 100,
        }
    )
    env = terminal_envelope(
        prof,
        run_id="run-1",
        modules=["registry_live", "financials", "roles", "website", "jobs", "news", "reviews"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )
    c = next(c for c in env["claims"] if c["field"] == "ratings_reviews")
    assert c["availability"] == "not_available"
    assert c["value"] is None

    # When evidence has actual customer reviews
    prof_with_ratings = _make_dummy_profile(
        reviews_val={
            "source": "embedded_aggregate_rating",
            "rating": 4.8,
            "review_count": 25,
            "scale": 5,
        }
    )
    env2 = terminal_envelope(
        prof_with_ratings,
        run_id="run-1",
        modules=["registry_live", "financials", "roles", "website", "jobs", "news", "reviews"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )
    c2 = next(c for c in env2["claims"] if c["field"] == "ratings_reviews")

    assert c2["availability"] == "available"
    assert c2["value"]["rating"] == 4.8
    assert c2["value"]["review_count"] == 25


def test_evidence_claim_spans_are_not_placeholders() -> None:
    """C2: Every claim_span in evidence is real text, not generic single-word placeholders."""
    prof = _make_dummy_profile(
        website_status="available",
        website_val={
            "final_url": "https://takstforum.no/",
            "title": "Takstforum Vest AS | Eiendomstaksering",
            "identity_text_excerpt": "Takstforum Vest AS | Org.nr: 988 814 415 | Strandgaten 5, Bergen",
            "identity_assessment": {
                "proof_span": "Takstforum Vest AS | Org.nr: 988 814 415",
                "score": 1.0,
            },
        },
        jobs_val={
            "postings": [{"title": "Takstmann", "url": "https://takstforum.no/karriere"}],
        },
    )
    env = terminal_envelope(
        prof,
        run_id="run-1",
        modules=["registry_live", "financials", "roles", "website", "jobs", "news", "reviews"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )

    for ev in env["evidence"]:
        span = ev.get("claim_span", "")
        assert span, f"Evidence {ev['id']} has empty claim_span"
        assert span not in {"jobs", "reviews", "website", "financials", "roles"}, (
            f"Evidence {ev['id']} has placeholder word '{span}' as claim_span"
        )
        assert len(span) >= 5, f"Evidence {ev['id']} claim_span is too short: {span}"


def test_owned_profiles_claim_emitted_from_verified_website() -> None:
    """D1: owned_profiles claim is published from verified website social links."""
    prof = _make_dummy_profile(
        website_status="available",
        website_val={
            "final_url": "https://takstforum.no/",
            "title": "Takstforum Vest AS",
            "social_links": [
                {"platform": "facebook", "url": "https://facebook.com/takstforum"},
                {"platform": "linkedin", "url": "https://linkedin.com/company/takstforum"},
            ],
            "identity_assessment": {"score": 1.0, "proof_span": "Takstforum Vest AS 988814415"},
        },
    )
    env = terminal_envelope(
        prof,
        run_id="run-1",
        modules=["registry_live", "financials", "roles", "website", "jobs", "news", "reviews"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )


    c = next((c for c in env["claims"] if c["field"] == "owned_profiles"), None)
    assert c is not None
    assert c["availability"] == "available"
    assert len(c["value"]) == 2
    assert c["value"][0]["platform"] == "facebook"


def test_evidence_spans_never_invent_a_legal_form_or_vouch_for_a_rejected_site() -> None:
    """Spans state only registry facts, and a rejected website candidate is reported as rejected."""
    prof = _make_dummy_profile(name="GLOMMA BORETTSLAG", emp_count=None)
    prof["evidence"]["registry_live"]["value"] = {"name": "GLOMMA BORETTSLAG", "legal_form": "BRL", "employees": None}
    prof["evidence"]["website"] = {
        "status": "not_found",
        "source_url": "https://www.glomma.no/",
        "note": "Reverse proof rejected candidate: identity_gate_rejected: rejected_competing_org",
    }
    env = terminal_envelope(
        prof,
        run_id="run-1",
        modules=["registry_live", "website"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )

    spans = {ev["id"]: ev["claim_span"] for ev in env["evidence"]}
    assert spans["ev-registry_live"] == "Org.nr 988814415: GLOMMA BORETTSLAG, BRL, ansatte: ikke oppgitt"
    assert spans["ev-website"].startswith("Reverse proof rejected candidate")


def test_failed_module_span_reports_the_failure_not_empty_facts() -> None:
    prof = _make_dummy_profile()
    prof["evidence"]["roles"] = {"status": "source_error", "source_url": "https://data.brreg.no/x", "note": "HTTP 500"}
    env = terminal_envelope(
        prof,
        run_id="run-1",
        modules=["roles"],
        started_at="2026-10-03T10:00:00Z",
        completed_at="2026-10-03T10:00:01Z",
    )
    assert {ev["id"]: ev["claim_span"] for ev in env["evidence"]}["ev-roles"] == "HTTP 500"
