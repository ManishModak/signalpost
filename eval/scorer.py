"""Evaluation and scoring functions for Signalpost company profiles and envelopes."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any


def calculate_per_family_coverage(profiles: list[dict[str, Any]]) -> dict[str, Any]:
    """Calculate company-level coverage across official and external field families."""
    n = len(profiles)
    if n == 0:
        return {}

    registry_count = 0
    financials_count = 0
    roles_count = 0
    locations_count = 0
    website_available = 0
    owned_profiles_count = 0
    jobs_count = 0
    news_count = 0
    reviews_count = 0
    claims_total = 0
    claims_with_evidence = 0

    for profile in profiles:
        evidence_dict = profile.get("evidence", {})

        # 1. Official registry
        reg_val = (evidence_dict.get("registry_live", {}).get("value") or {})
        if reg_val.get("organisation_number") == profile.get("organisation_number"):
            registry_count += 1

        # 2. Financials
        fin = evidence_dict.get("financials", {})
        if fin.get("status") == "available" and (fin.get("value") or {}).get("records"):
            financials_count += 1

        # 3. Roles
        roles = evidence_dict.get("roles", {})
        if roles.get("status") == "available" and (roles.get("value") or {}).get("roles"):
            roles_count += 1

        # 4. Locations
        locs = evidence_dict.get("locations", {})
        if locs.get("status") == "available" and (locs.get("value") or {}).get("locations"):
            locations_count += 1

        # 5. Website
        web = evidence_dict.get("website", {})
        web_val = web.get("value") or {}
        is_publishable = (web_val.get("identity_assessment") or {}).get("publishable", False) if "identity_assessment" in web_val else True
        if web.get("status") == "available" and is_publishable:
            website_available += 1
            # Owned profiles (social links on verified website)
            if web_val.get("social_links"):
                owned_profiles_count += 1

        # 6. Jobs (if present in external observations or modules)
        jobs = evidence_dict.get("jobs", {})
        if jobs.get("status") == "available" or profile.get("has_jobs"):
            jobs_count += 1

        # 7. News / activity
        news = evidence_dict.get("news", {})
        if news.get("status") == "available" or profile.get("has_news"):
            news_count += 1

        # 8. Reviews
        reviews = evidence_dict.get("reviews", {})
        if reviews.get("status") == "available" or profile.get("has_reviews"):
            reviews_count += 1

        # Evidence completeness check on all material claims
        for mod_name, mod_rec in evidence_dict.items():
            if isinstance(mod_rec, dict) and mod_rec.get("status") == "available":
                claims_total += 1
                has_source = bool(mod_rec.get("source_url") or mod_rec.get("source_class"))
                has_time = bool(mod_rec.get("retrieved_at"))
                has_hash = bool(mod_rec.get("content_sha256"))
                if has_source and has_time and has_hash:
                    claims_with_evidence += 1

    evidence_completeness_rate = claims_with_evidence / claims_total if claims_total > 0 else 1.0

    return {
        "total_companies": n,
        "official_identity": {
            "covered": registry_count,
            "rate": round(registry_count / n, 4),
        },
        "financials": {
            "covered": financials_count,
            "rate": round(financials_count / n, 4),
        },
        "roles": {
            "covered": roles_count,
            "rate": round(roles_count / n, 4),
        },
        "locations": {
            "covered": locations_count,
            "rate": round(locations_count / n, 4),
        },
        "verified_website": {
            "covered": website_available,
            "rate": round(website_available / n, 4),
        },
        "owned_profiles": {
            "covered": owned_profiles_count,
            "rate": round(owned_profiles_count / n, 4),
        },
        "workforce_jobs": {
            "covered": jobs_count,
            "rate": round(jobs_count / n, 4),
        },
        "news_activity": {
            "covered": news_count,
            "rate": round(news_count / n, 4),
        },
        "ratings_reviews": {
            "covered": reviews_count,
            "rate": round(reviews_count / n, 4),
        },
        "claims_total": claims_total,
        "claims_with_complete_evidence": claims_with_evidence,
        "evidence_completeness_rate": round(evidence_completeness_rate, 4),
    }


def compute_competition_proxy_score(
    coverage: dict[str, Any],
    operations: dict[str, Any],
    validation: dict[str, Any],
    gold_wrong_count: int = 0,
) -> dict[str, Any]:
    """Compute 100-point competition score according to the official Signalpost rubric."""
    # 50 Recall & Coverage
    # Official foundation (15 pts)
    id_rate = coverage.get("official_identity", {}).get("rate", 0.0)
    fin_rate = coverage.get("financials", {}).get("rate", 0.0)
    roles_rate = coverage.get("roles", {}).get("rate", 0.0)
    loc_rate = coverage.get("locations", {}).get("rate", 0.0)
    foundation_score = round(4.0 * id_rate + 4.0 * fin_rate + 4.0 * roles_rate + 3.0 * loc_rate, 2)

    # External recall & coverage (35 pts)
    web_rate = coverage.get("verified_website", {}).get("rate", 0.0)
    profiles_rate = coverage.get("owned_profiles", {}).get("rate", 0.0)
    jobs_rate = coverage.get("workforce_jobs", {}).get("rate", 0.0)
    news_rate = coverage.get("news_activity", {}).get("rate", 0.0)
    reviews_rate = coverage.get("ratings_reviews", {}).get("rate", 0.0)

    external_recall = round(
        10.0 * web_rate +
        7.0 * profiles_rate +
        7.0 * jobs_rate +
        6.0 * news_rate +
        5.0 * reviews_rate,
        2
    )
    total_recall = round(foundation_score + external_recall, 2)

    # 30 Precision and Evidence
    evidence_rate = coverage.get("evidence_completeness_rate", 1.0)
    batch_passed = validation.get("passed", False)
    zero_drops = validation.get("checks", {}).get("zero_silent_drops", False)

    precision_score = 0.0
    if batch_passed and zero_drops and gold_wrong_count == 0:
        precision_score = round(30.0 * evidence_rate, 2)

    # 12 Synthesis
    # Baseline deterministic synthesis is ~7.2 pts (as observed across public board)
    synthesis_score = 7.20

    # 8 UX
    # Baseline static report is ~1.6 - 3.2 pts
    ux_score = 3.20

    total_score = round(total_recall + precision_score + synthesis_score + ux_score, 2)
    qualified = (
        total_score >= 65.0
        and gold_wrong_count == 0
        and zero_drops
        and batch_passed
    )

    return {
        "total_score": total_score,
        "qualified": qualified,
        "qualification_bar": 65.0,
        "breakdown": {
            "recall_and_coverage": {
                "score": total_recall,
                "max": 50.0,
                "foundation": foundation_score,
                "external_recall": external_recall,
            },
            "precision_and_evidence": {
                "score": precision_score,
                "max": 30.0,
                "evidence_completeness_rate": evidence_rate,
                "wrong_company_count": gold_wrong_count,
            },
            "synthesis": {
                "score": synthesis_score,
                "max": 12.0,
            },
            "ux": {
                "score": ux_score,
                "max": 8.0,
            },
        },
    }
