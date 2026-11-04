"""Tests for Milestone 4 Synthesis, HTML Viewer, and dynamic Scorer evaluation."""

from __future__ import annotations

import json
from pathlib import Path
import re
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from norway_company_agent.synthesis import build_claims_index, synthesize_company_profile
from norway_company_agent.viewer import generate_html_viewer
from eval.scorer import evaluate_synthesis, evaluate_ux, compute_competition_proxy_score


def _make_sample_profile(full: bool = True) -> dict[str, Any]:
    evidence: dict[str, Any] = {
        "registry_live": {
            "status": "available",
            "source_url": "https://data.brreg.no/enhetsregisteret/api/enheter/985589003",
            "retrieved_at": "2026-10-03T10:00:00Z",
            "content_sha256": "a" * 64,
            "value": {
                "organisation_number": "985589003",
                "name": "ARKITEKTFIRMA JON VIKØREN AS",
                "legal_form": "AS",
                "industry": {"kode": "71.112", "beskrivelse": "Arkitektvirksomhet"},
                "business_address": {"kommune": "SOGNDAL", "poststed": "SOGNDAL"},
                "registration_date": "2003-05-15",
            },
        },
        "financials": {
            "status": "available" if full else "not_available",
            "source_url": "https://data.brreg.no/regnskapsregisteret/regnskap/985589003",
            "retrieved_at": "2026-10-03T10:00:00Z",
            "content_sha256": "b" * 64,
            "value": {
                "records": [
                    {
                        "period": {"tilDato": "2024-12-31", "fraDato": "2024-01-01"},
                        "revenue": 4500000.0,
                        "operating_result": 620000.0,
                        "equity": 1800000.0,
                        "assets": 2900000.0,
                        "currency": "NOK",
                    }
                ]
            } if full else {},
        },
        "roles": {
            "status": "available",
            "source_url": "https://data.brreg.no/enhetsregisteret/api/enheter/985589003/roller",
            "retrieved_at": "2026-10-03T10:00:00Z",
            "content_sha256": "c" * 64,
            "value": {
                "roles": [
                    {"role_code": "DAGL", "role": "Daglig leder", "name": "Jon Vikøren"},
                    {"role_code": "LEDE", "role": "Styrets leder", "name": "Jon Vikøren"},
                ]
            },
        },
        "locations": {
            "status": "available",
            "source_url": "https://data.brreg.no/enhetsregisteret/api/underenheter?overordnetEnhet=985589003",
            "retrieved_at": "2026-10-03T10:00:00Z",
            "content_sha256": "d" * 64,
            "value": {
                "locations": [{"city": "SOGNDAL"}]
            },
        },
        "website": {
            "status": "available" if full else "not_found",
            "source_url": "https://www.arkjv.no/",
            "retrieved_at": "2026-10-03T10:00:00Z",
            "content_sha256": "e" * 64,
            "value": {
                "final_url": "https://www.arkjv.no/",
                "description": "Arkitektkontor med erfaring i bolig og næringsbygg",
                "identity_assessment": {"publishable": True},
                "social_links": [{"platform": "linkedin", "url": "https://linkedin.com/company/arkjv"}],
            } if full else {},
        },
        "jobs": {
            "status": "available" if full else "not_found",
            "source_url": "https://www.arkjv.no/karriere",
            "retrieved_at": "2026-10-03T10:00:00Z",
            "content_sha256": "f" * 64,
            "value": {
                "source": "json_ld_job_posting",
                "career_url": "https://www.arkjv.no/karriere",
                "has_openings": True,
                "posting_count": 1,
                "postings": [{"title": "Arkitekt"}],
            } if full else {},
        },
        "news": {
            "status": "not_found",
            "source_url": "",
            "retrieved_at": "2026-10-03T10:00:00Z",
            "content_sha256": "",
            "value": {},
        },
        "reviews": {
            "status": "available" if full else "not_found",
            "source_url": "https://www.fagfolkguiden.no/bedrift/arkitektfirma-jon-vikoren-as-985589003",
            "retrieved_at": "2026-10-03T10:00:00Z",
            "content_sha256": "g" * 64,
            "value": {
                "rating": 4.8,
                "review_count": 6,
                "scale": 5,
            } if full else {},
        },
    }
    return {
        "organisation_number": "985589003",
        "name": "ARKITEKTFIRMA JON VIKØREN AS",
        "created_at": "2026-10-03T10:00:00Z",
        "evidence": evidence,
    }


def test_claims_index_generation() -> None:
    """Verify that build_claims_index generates deterministic claims with complete provenance."""
    profile = _make_sample_profile(full=True)
    claims = build_claims_index(profile)

    expected_ids = {
        "CLM-ID-01", "CLM-FIN-01", "CLM-ROL-01", "CLM-LOC-01",
        "CLM-WEB-01", "CLM-JOB-01", "CLM-NWS-01", "CLM-REV-01", "CLM-CHG-01"
    }
    assert set(claims.keys()) == expected_ids

    for cid, claim in claims.items():
        assert claim["claim_id"] == cid
        assert "status" in claim
        assert "fact_summary" in claim
        assert len(claim["fact_summary"]) > 0
        if claim["status"] == "available":
            assert claim["source_url"] != ""
            assert claim["retrieved_at"] != ""
            assert len(claim["content_sha256"]) > 0

    assert "Sogndal" in claims["CLM-ID-01"]["fact_summary"]
    assert "Arkitektvirksomhet" in claims["CLM-ID-01"]["fact_summary"]
    assert "71.112" in claims["CLM-ID-01"]["fact_summary"]
    assert "4.50 MNOK" in claims["CLM-FIN-01"]["fact_summary"]
    assert "620k NOK" in claims["CLM-FIN-01"]["fact_summary"]
    assert "2024" in claims["CLM-FIN-01"]["fact_summary"]
    assert "Jon Vikøren" in claims["CLM-ROL-01"]["fact_summary"]


def test_synthesis_sentence_citations() -> None:
    """Verify synthesis produces cohesive text with strictly valid sentence-level citations."""
    profile = _make_sample_profile(full=True)
    synth = synthesize_company_profile(profile)

    assert "summary_text" in synth
    assert len(synth["summary_text"]) > 100
    assert synth["valid_citations"] is True
    assert len(synth["cited_ids"]) >= 5

    # Every sentence should carry at least one [CLM-...] citation or honest notes
    sentences = [s.strip() for s in re.split(r"(?<=[.!?])\s+", synth["summary_text"]) if s.strip()]
    for s in sentences:
        citations = re.findall(r"\[(CLM-[A-Z0-9]+-[0-9]+)\]", s)
        assert citations or "Unknown:" in s or "All primary field families" in s, f"Sentence missing citation: {s}"

    # Verify structured sections
    sec = synth["sections"]
    assert "what_it_does" in sec
    assert "latest_numbers" in sec
    assert "leadership" in sec
    assert "hiring" in sec
    assert "changes" in sec
    assert "unknowns" in sec


def test_synthesis_honest_unknowns() -> None:
    """Verify that absent data produces honest unknown notes without hallucinations."""
    sparse_profile = _make_sample_profile(full=False)
    synth = synthesize_company_profile(sparse_profile)

    assert synth["valid_citations"] is True
    sec = synth["sections"]
    unknown_items = sec["unknowns"]["items"]
    assert any("no website" in item for item in unknown_items)
    assert any("no annual accounts" in item for item in unknown_items)
    assert any("no open job postings" in item for item in unknown_items)
    assert any("no public customer reviews" in item for item in unknown_items)

    # Narrative explicitly acknowledges missing states
    assert "not publicly filed or currently unavailable" in synth["summary_text"]
    assert "No open job postings" in synth["summary_text"]


def test_html_viewer_generation() -> None:
    """Verify that generate_html_viewer creates a self-contained offline HTML file."""
    profile = _make_sample_profile(full=True)
    profile["synthesis"] = synthesize_company_profile(profile)
    envelope = {
        "run_id": "test-run",
        "organisation_number": profile["organisation_number"],
        "state": "complete",
        "started_at": "2026-10-03T10:00:00Z",
        "completed_at": "2026-10-03T10:00:05Z",
        "modules": {},
        "profile": profile,
    }

    with tempfile.TemporaryDirectory() as tmpdir:
        viewer_path = Path(tmpdir) / "test-viewer.html"
        generate_html_viewer([envelope], viewer_path, title="Signalpost Test Viewer")

        assert viewer_path.exists()
        content = viewer_path.read_text(encoding="utf-8")
        assert len(content) > 10_000
        assert "<!DOCTYPE html>" in content
        assert "Signalpost Test Viewer" in content
        assert "searchInput" in content
        assert "scrollToClaim" in content
        assert "compareTable" in content
        assert "changesList" in content
        # Zero external CDN dependencies
        assert "https://cdn." not in content
        assert "https://fonts.googleapis.com" not in content
        assert "https://unpkg.com" not in content


def test_scorer_synthesis_and_ux_evaluation() -> None:
    """Verify that eval/scorer grades synthesis and UX dynamically."""
    profile = _make_sample_profile(full=True)
    profile["synthesis"] = synthesize_company_profile(profile)
    envelope = {
        "run_id": "test-run",
        "organisation_number": profile["organisation_number"],
        "state": "complete",
        "started_at": "2026-10-03T10:00:00Z",
        "completed_at": "2026-10-03T10:00:05Z",
        "modules": {},
        "profile": profile,
    }

    # Evaluate synthesis
    synth_res = evaluate_synthesis([profile])
    assert synth_res["score"] == 12.0
    assert synth_res["coverage_rate"] == 1.0
    assert synth_res["valid_citations_rate"] == 1.0

    # Evaluate UX
    with tempfile.TemporaryDirectory() as tmpdir:
        viewer_path = Path(tmpdir) / "viewer.html"
        generate_html_viewer([envelope], viewer_path)
        ux_res = evaluate_ux(tmpdir, [envelope])
        assert ux_res["score"] == 8.0
        assert ux_res["viewer_found"] is True

    # Test full proxy score integration
    coverage = {
        "official_identity": {"rate": 1.0, "covered": 1},
        "financials": {"rate": 1.0, "covered": 1},
        "roles": {"rate": 1.0, "covered": 1},
        "locations": {"rate": 1.0, "covered": 1},
        "verified_website": {"rate": 1.0, "covered": 1},
        "owned_profiles": {"rate": 1.0, "covered": 1},
        "workforce_jobs": {"rate": 1.0, "covered": 1},
        "news_activity": {"rate": 0.0, "covered": 0},
        "ratings_reviews": {"rate": 1.0, "covered": 1},
        "evidence_completeness_rate": 1.0,
    }
    ops = {"p50_ms": 100, "p95_ms": 200, "requests": 10, "third_party_cost_usd": 0.0}
    val = {"passed": True, "checks": {"zero_silent_drops": True}}

    score = compute_competition_proxy_score(
        coverage=coverage,
        operations=ops,
        validation=val,
        gold_wrong_count=0,
        synthesis_eval=synth_res,
        ux_eval=ux_res,
    )
    assert score["breakdown"]["synthesis"]["score"] == 12.0
    assert score["breakdown"]["ux"]["score"] == 8.0
    assert score["total_score"] >= 65.0
    assert score["qualified"] is True


def test_documented_command_writes_the_viewer_next_to_the_envelopes(monkeypatch, tmp_path) -> None:
    """The one evaluator command produces viewer.html beside the envelopes without extra flags."""
    import importlib.util

    spec = importlib.util.spec_from_file_location("signalpost_runner", ROOT / "src" / "signalpost" / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    calls: list[dict] = []
    monkeypatch.setattr(run, "run_batch", lambda **kwargs: calls.append(kwargs))
    monkeypatch.setattr(sys, "argv", ["run", "--input", "batch.jsonl", "--output", str(tmp_path / "out" / "envelopes.jsonl")])
    run.main()
    assert calls[0]["viewer_path"] == tmp_path / "out" / "viewer.html"


def test_viewer_shows_absent_facts_as_absent_and_keeps_page_text_inside_the_script(tmp_path) -> None:
    """No defaults stand in for missing registry facts, and a page excerpt cannot close the data script."""
    from norway_company_agent.viewer import company_view

    bare = {"organisation_number": "123456789", "name": "TOM AS", "evidence": {}}
    view = company_view(bare)
    assert (view["legal_form"], view["municipality"], view["employees"], view["website"]) == (None, None, None, None)
    assert view["accounts"] == [] and view["facts"] == []

    hostile = {**bare, "synthesis": {"sections": {"what_it_does": {"text": "</script><script>alert(1)</script>"}}}}
    page = generate_html_viewer([hostile], tmp_path / "viewer.html").read_text(encoding="utf-8")
    assert page.count("</script>") == 1
    assert "100.0% Complete" not in page and "100% complete" not in page


def test_viewer_keeps_customer_ratings_apart_from_directory_scores() -> None:
    """A Google rating found via the directory is a customer rating; the directory's own profile score is not."""
    from norway_company_agent.viewer import company_view

    def view(value: dict) -> dict:
        reviews = {"status": "available", "source_url": "https://fagfolkguiden.no/bedrift/x", "value": value}
        return company_view({"organisation_number": "123456789", "name": "X AS", "evidence": {"reviews": reviews}})["review"]

    rated = view({"rating": 4.8, "review_count": 23, "scale": 5})
    assert (rated["rating"], rated["count"], rated["scale"]) == (4.8, 23, 5)
    scored = view({"source": "fagfolkguiden_profile_score", "score": 80, "scale": 100})
    assert scored["rating"] is None and scored["score"] == 80


def _role_profile(roles: list[dict[str, Any]]) -> dict[str, Any]:
    profile = _make_sample_profile(full=True)
    profile["evidence"]["roles"]["value"] = {"roles": roles}
    return profile


def test_leadership_counts_board_members_only_not_the_accountant() -> None:
    profile = _role_profile([
        {"role_code": "DAGL", "role": "Daglig leder", "name": "Kari Nordmann"},
        {"role_code": "LEDE", "role": "Styrets leder", "name": "Ola Nordmann"},
        {"role_code": "MEDL", "role": "Styremedlem", "name": "Per Hansen"},
        {"role_code": "REGN", "role": "Regnskapsfører", "name": ["BAUTA REGNSKAP AS"]},
    ])
    text = build_claims_index(profile)["CLM-ROL-01"]["fact_summary"]
    assert "1 other board member(s)" in text


def test_directory_score_without_a_rating_is_stated_not_reported_as_missing() -> None:
    profile = _make_sample_profile(full=True)
    profile["evidence"]["reviews"]["value"] = {"source": "fagfolkguiden_profile_score", "score": 24, "scale": 100}
    claim = build_claims_index(profile)["CLM-REV-01"]
    assert claim["status"] == "available"
    assert claim["fact_summary"].startswith("Directory profile score 24/100")
    assert "not a customer rating" in claim["fact_summary"]


def test_customer_rating_claim_reads_the_reviews_module_fields() -> None:
    claim = build_claims_index(_make_sample_profile(full=True))["CLM-REV-01"]
    assert claim["fact_summary"] == "Customer rating 4.8/5 from 6 review(s)."


def test_website_quote_is_cut_at_a_word_boundary() -> None:
    profile = _make_sample_profile(full=True)
    profile["evidence"]["website"]["value"]["description"] = "Rask og trygg oppfølging " * 12
    text = build_claims_index(profile)["CLM-WEB-01"]["fact_summary"]
    quote = text.split('says: "', 1)[1].split('"', 1)[0]
    assert quote.endswith("…") and len(quote) <= 161
    assert set(quote[:-1].split()) <= {"Rask", "og", "trygg", "oppfølging"}


def test_revenue_trend_names_the_fall_from_last_year_before_the_longer_change() -> None:
    profile = _make_sample_profile(full=True)
    profile["evidence"]["financials"]["value"]["records"] = [
        {"period": {"tilDato": "2025-12-31"}, "revenue": 2_544_829.0},
        {"period": {"tilDato": "2024-12-31"}, "revenue": 9_067_988.0},
        {"period": {"tilDato": "2023-12-31"}, "revenue": 1_607_005.0},
    ]
    text = build_claims_index(profile)["CLM-FIN-01"]["fact_summary"]
    assert "revenue down 72% from 2024 (9.07 MNOK); up 58% since 2023 (1.61 MNOK)" in text


def test_resigned_board_members_are_not_counted() -> None:
    profile = _role_profile([
        {"role_code": "LEDE", "role": "Styrets leder", "name": "Ola Nordmann"},
        {"role_code": "MEDL", "role": "Styremedlem", "name": "Per Hansen"},
        {"role_code": "MEDL", "role": "Styremedlem", "name": "Kari Fratrådt", "inactive": True},
    ])
    assert "1 other board member(s)" in build_claims_index(profile)["CLM-ROL-01"]["fact_summary"]


def test_news_claim_reads_the_articles_the_news_module_writes() -> None:
    profile = _make_sample_profile(full=True)
    profile["evidence"]["news"] = {
        "status": "available", "source_url": "https://www.arkjv.no/aktuelt/ny-skole", "retrieved_at": "2026-10-03T10:00:00Z",
        "value": {"source": "json_ld_articles", "article_count": 2, "articles": [{"headline": "Vi tegner ny skole i Sogndal"}, {"headline": "Eldre"}]},
    }
    text = build_claims_index(profile)["CLM-NWS-01"]["fact_summary"]
    assert text == "Published 2 recent news article(s) on its website, including: 'Vi tegner ny skole i Sogndal'."


def test_a_headcount_on_the_website_is_not_called_a_careers_page() -> None:
    profile = _make_sample_profile(full=True)
    profile["evidence"]["jobs"]["value"] = {
        "source": "verified_site_workforce_statement", "career_url": "https://www.arkjv.no/om-oss/",
        "statement": "10 ansatte", "workforce_count": 10,
    }
    text = build_claims_index(profile)["CLM-JOB-01"]["fact_summary"]
    assert text == 'Its website states "10 ansatte" (https://www.arkjv.no/om-oss/); no open job postings found.'
    assert "career" not in text.lower()


def test_job_postings_are_counted_from_the_jobs_module_fields() -> None:
    text = build_claims_index(_make_sample_profile(full=True))["CLM-JOB-01"]["fact_summary"]
    assert text == "1 open job posting(s) published on its website (https://www.arkjv.no/karriere)."
