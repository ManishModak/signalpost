"""Tests for evaluation scorer and gold label verification."""

import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from eval.scorer import (
    calculate_per_family_coverage,
    compute_competition_proxy_score,
)


def test_gold_jsonl_integrity() -> None:
    """Verify gold.jsonl exists, has >= 40 rows, and valid schema."""
    gold_path = ROOT / "eval" / "gold.jsonl"
    assert gold_path.exists(), "eval/gold.jsonl must exist"

    lines = [line.strip() for line in gold_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(lines) >= 40, f"Expected at least 40 gold records, got {len(lines)}"

    required_keys = {"organisation_number", "name", "expected_website", "rejected_websites", "has_filed_financials"}
    seen_orgs = set()
    for idx, line in enumerate(lines):
        data = json.loads(line)
        missing = required_keys - set(data.keys())
        assert not missing, f"Row {idx} ({data.get('organisation_number')}) missing keys: {missing}"
        assert data["organisation_number"] not in seen_orgs, f"Duplicate org: {data['organisation_number']}"
        seen_orgs.add(data["organisation_number"])
        assert isinstance(data["rejected_websites"], list)


def test_gold_catches_deliberate_wrong_company() -> None:
    """Verify that wrong-company publications are detected by gold comparison."""
    gold_item = {
        "organisation_number": "914561302",
        "name": "APPELX AS",
        "expected_website": "http://www.appelx.no/",
        "rejected_websites": ["https://www.studiox.no/"],
    }

    # Case A: Correct publication -> 0 wrong
    mock_correct = {
        "organisation_number": "914561302",
        "evidence": {
            "website": {
                "status": "available",
                "value": {"final_url": "http://www.appelx.no/"},
            }
        },
    }

    # Case B: Rejected website published -> wrong company
    mock_rejected = {
        "organisation_number": "914561302",
        "evidence": {
            "website": {
                "status": "available",
                "value": {"final_url": "https://www.studiox.no/"},
            }
        },
    }

    # Case C: Mismatched arbitrary website published -> wrong company
    mock_mismatch = {
        "organisation_number": "914561302",
        "evidence": {
            "website": {
                "status": "available",
                "value": {"final_url": "https://www.randomwrongsite.com/"},
            }
        },
    }

    # Case D: Rejected/unpublishable website marked not_found -> 0 wrong (correct abstention)
    mock_abstain = {
        "organisation_number": "914561302",
        "evidence": {
            "website": {
                "status": "not_found",
                "value": {"final_url": "https://www.studiox.no/"},
            }
        },
    }

    def check_wrong(profile: dict, gold: dict) -> int:
        gold_web = gold.get("expected_website")
        rejected_webs = gold.get("rejected_websites", [])
        web_rec = profile.get("evidence", {}).get("website", {})
        is_available = web_rec.get("status") == "available"
        ev_web = (web_rec.get("value") or {}).get("final_url")
        if is_available and ev_web:
            import re
            canon_ev = re.sub(r"^www\.", "", re.sub(r"^https?://", "", ev_web.strip().lower())).rstrip("/")
            canon_rejections = [
                re.sub(r"^www\.", "", re.sub(r"^https?://", "", u.strip().lower())).rstrip("/")
                for u in rejected_webs
            ]
            if any(canon_ev == rej or canon_ev.startswith(rej) or rej.startswith(canon_ev) for rej in canon_rejections):
                return 1
            if gold_web is not None:
                canon_gold = re.sub(r"^www\.", "", re.sub(r"^https?://", "", gold_web.strip().lower())).rstrip("/")
                if canon_ev != canon_gold:
                    return 1
            if gold_web is None:
                return 1
        return 0

    assert check_wrong(mock_correct, gold_item) == 0
    assert check_wrong(mock_rejected, gold_item) == 1
    assert check_wrong(mock_mismatch, gold_item) == 1
    assert check_wrong(mock_abstain, gold_item) == 0


def test_scorer_penalties() -> None:
    """Verify that competition proxy scorer zeroes precision if wrong company occurs."""
    coverage = {
        "official_identity": {"rate": 1.0, "covered": 100},
        "financials": {"rate": 1.0, "covered": 100},
        "roles": {"rate": 1.0, "covered": 100},
        "locations": {"rate": 0.73, "covered": 73},
        "verified_website": {"rate": 0.02, "covered": 2},
        "owned_profiles": {"rate": 0.0, "covered": 0},
        "workforce_jobs": {"rate": 0.0, "covered": 0},
        "news_activity": {"rate": 0.0, "covered": 0},
        "ratings_reviews": {"rate": 0.0, "covered": 0},
        "evidence_completeness_rate": 1.0,
    }
    ops = {"p50_ms": 1500, "p95_ms": 4000, "requests": 500, "third_party_cost_usd": 0.0}
    val = {
        "passed": True,
        "duplicate_org_count": 0,
        "missing_org_count": 0,
        "dropped_org_count": 0,
        "checks": {"zero_silent_drops": True},
    }

    # Clean run
    score_clean = compute_competition_proxy_score(coverage, ops, val, gold_wrong_count=0)
    precision_clean = score_clean["breakdown"]["precision_and_evidence"]["score"]
    assert precision_clean > 0.0
    assert score_clean["total_score"] > 40.0

    # Run with 1 wrong company -> precision zeroed
    score_wrong = compute_competition_proxy_score(coverage, ops, val, gold_wrong_count=1)
    assert score_wrong["breakdown"]["precision_and_evidence"]["score"] == 0.0
    assert score_wrong["total_score"] == round(score_clean["total_score"] - precision_clean, 2)


def test_scorer_fails_closed_on_missing_audit_file() -> None:
    """Verify that a missing or non-existent audit file fails closed with 0 precision."""
    coverage = {
        "official_identity": {"rate": 1.0, "covered": 100},
        "financials": {"rate": 1.0, "covered": 100},
        "roles": {"rate": 1.0, "covered": 100},
        "locations": {"rate": 1.0, "covered": 100},
        "verified_website": {"rate": 1.0, "covered": 100},
        "owned_profiles": {"rate": 1.0, "covered": 100},
        "workforce_jobs": {"rate": 1.0, "covered": 100},
        "news_activity": {"rate": 1.0, "covered": 100},
        "ratings_reviews": {"rate": 1.0, "covered": 100},
        "evidence_completeness_rate": 1.0,
    }
    ops = {"p50_ms": 100, "p95_ms": 200, "requests": 10, "third_party_cost_usd": 0.0}
    val = {"passed": True, "checks": {"zero_silent_drops": True}}

    score = compute_competition_proxy_score(
        coverage, ops, val, gold_wrong_count=0,
        claim_audit_path="/non/existent/claim_audit.jsonl"
    )
    assert score["breakdown"]["precision_and_evidence"]["score"] == 0.0
    assert score["breakdown"]["precision_and_evidence"]["audited_claims"] == 0
    assert score["qualified"] is False


def test_scorer_catches_adversarial_degenerate_canaries() -> None:
    """Verify that an adversarial agent emitting fake websites for all companies is caught by canary checks."""
    coverage = {
        "official_identity": {"rate": 1.0, "covered": 100},
        "financials": {"rate": 1.0, "covered": 100},
        "roles": {"rate": 1.0, "covered": 100},
        "locations": {"rate": 1.0, "covered": 100},
        "verified_website": {"rate": 1.0, "covered": 100},
        "owned_profiles": {"rate": 1.0, "covered": 100},
        "workforce_jobs": {"rate": 1.0, "covered": 100},
        "news_activity": {"rate": 1.0, "covered": 100},
        "ratings_reviews": {"rate": 1.0, "covered": 100},
        "evidence_completeness_rate": 1.0,
    }
    ops = {"p50_ms": 100, "p95_ms": 200, "requests": 10, "third_party_cost_usd": 0.0}
    val = {"passed": True, "checks": {"zero_silent_drops": True}}

    # Adversarial profiles publishing fake website for known unpublishable canary (OUT OF BOUNDS AS: 927210657)
    adversarial_profiles = [
        {
            "organisation_number": "927210657",
            "evidence": {
                "website": {
                    "status": "available",
                    "value": {"final_url": "https://www.fakewebsite.no/"},
                }
            },
        }
    ]

    score = compute_competition_proxy_score(
        coverage, ops, val, gold_wrong_count=0,
        profiles=adversarial_profiles,
    )
    # Canary was violated -> precision zeroed, qualification denied
    assert score["breakdown"]["precision_and_evidence"]["score"] == 0.0
    assert score["breakdown"]["precision_and_evidence"]["wrong_company_count"] >= 1
    assert score["qualified"] is False
