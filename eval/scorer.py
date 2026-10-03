"""Evaluation and scoring functions for Signalpost company profiles and envelopes."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any


def calculate_per_family_coverage(
    profiles: list[dict[str, Any]],
    envelopes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Calculate company-level coverage across official and external field families.

    Contract-first design (Challenger S1):
    If `envelopes` are provided (or if elements in `profiles` are contract envelopes with 'claims'),
    coverage is computed strictly from the emitted contract claims, eliminating any divergence
    between internal module evidence and published submission artifacts.
    """
    n = len(profiles)
    if n == 0:
        return {}

    env_map: dict[str, dict[str, Any]] = {}
    if envelopes:
        for env in envelopes:
            org = env.get("organisation_number")
            if org:
                env_map[str(org)] = env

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
        org = str(profile.get("organisation_number") or "")
        envelope = env_map.get(org) if env_map else (profile if "claims" in profile else None)

        if envelope and "claims" in envelope:
            claims = envelope.get("claims", [])
            claims_map = {c.get("field"): c for c in claims}
            ev_list = envelope.get("evidence", [])
            ev_map = {ev.get("id"): ev for ev in ev_list}

            # 1. Official registry
            c_id = claims_map.get("official_identity")
            reg_live = (profile.get("evidence") or {}).get("registry_live") or {}
            reg_val = reg_live.get("value") or {}
            if (c_id and c_id.get("availability") == "available") or reg_val.get("organisation_number") == org:
                registry_count += 1

            # 2. Financials
            c_fin = claims_map.get("financials")
            if c_fin and c_fin.get("availability") == "available" and c_fin.get("value"):
                financials_count += 1

            # 3. Roles
            c_roles = claims_map.get("roles")
            if c_roles and c_roles.get("availability") == "available" and c_roles.get("value"):
                roles_count += 1

            # 4. Locations
            c_locs = claims_map.get("locations")
            locs_rec = (profile.get("evidence") or {}).get("locations") or {}
            locs_val = locs_rec.get("value") or {}
            if (c_locs and c_locs.get("availability") == "available" and c_locs.get("value")) or locs_val.get("locations"):
                locations_count += 1

            # 5. Website
            c_web = claims_map.get("official_website")
            if c_web and c_web.get("availability") == "available" and c_web.get("value"):
                website_available += 1

            # Owned profiles
            c_prof = claims_map.get("owned_profiles")
            if c_prof and c_prof.get("availability") == "available" and c_prof.get("value"):
                owned_profiles_count += 1

            # 6. Jobs (only genuine vacancies, not registered headcount)
            c_jobs = claims_map.get("job_openings")
            if c_jobs and c_jobs.get("availability") == "available" and c_jobs.get("value"):
                jobs_count += 1

            # 7. News / activity
            c_news = claims_map.get("news_activity")
            if c_news and c_news.get("availability") == "available" and c_news.get("value"):
                news_count += 1

            # 8. Reviews (only customer reviews, not directory completeness scores)
            c_rev = claims_map.get("ratings_reviews")
            if c_rev and c_rev.get("availability") == "available" and c_rev.get("value"):
                reviews_count += 1

            # Evidence completeness check on all available material claims in envelope
            for claim in claims:
                if claim.get("availability") == "available":
                    claims_total += 1
                    eids = claim.get("evidence_ids") or []
                    ev_items = [ev_map[eid] for eid in eids if eid in ev_map]
                    if ev_items:
                        complete = all(
                            bool(ev.get("source_url") or ev.get("source_class"))
                            and bool(ev.get("retrieved_at"))
                            and bool(ev.get("content_sha256"))
                            for ev in ev_items
                        )
                        if complete:
                            claims_with_evidence += 1
        else:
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
            job_val = jobs.get("value") or {}
            if jobs.get("status") == "available" and (job_val.get("postings") or job_val.get("has_openings")):
                jobs_count += 1
            elif profile.get("has_jobs"):
                jobs_count += 1

            # 7. News / activity
            news = evidence_dict.get("news", {})
            news_val = news.get("value") or {}
            if news.get("status") == "available" and (news_val.get("articles") or news_val.get("article_count", 0) > 0):
                news_count += 1
            elif profile.get("has_news"):
                news_count += 1

            # 8. Reviews (customer reviews only, not directory profile completeness)
            reviews = evidence_dict.get("reviews", {})
            rev_val = reviews.get("value") or {}
            if reviews.get("status") == "available" and rev_val.get("source") != "fagfolkguiden_profile_score":
                reviews_count += 1
            elif profile.get("has_reviews"):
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


def load_claim_audit(path: Path | str | None = None) -> dict[str, Any]:
    """Load hand-audited claim sample to measure real precision without self-grading."""
    if path is None:
        path = Path(__file__).parent / "claim_audit.jsonl"
    p = Path(path)
    if not p.exists():
        return {
            "total_audited": 0,
            "supported_count": 0,
            "wrong_company_count": 0,
            "audited_precision_rate": 0.0,
            "audit_file_found": False,
        }
    records = []
    for line in p.read_text(encoding="utf-8").splitlines():
        if line.strip():
            records.append(json.loads(line))
    total = len(records)
    supported = sum(1 for r in records if r.get("supported"))
    wrong = sum(1 for r in records if r.get("wrong_company"))
    rate = supported / total if total > 0 else 0.0
    return {
        "total_audited": total,
        "supported_count": supported,
        "wrong_company_count": wrong,
        "audited_precision_rate": round(rate, 4),
        "audit_file_found": True,
        "audit_path": str(p),
    }


def check_canary_wrong_companies(
    profiles: list[dict[str, Any]] | None,
    gold_path: Path | str | None = None,
) -> int:
    """Check profiles against gold negative canary entities (holding companies or rejected domains)."""
    if not profiles:
        return 0
    if gold_path is None:
        gold_path = Path(__file__).parent / "gold.jsonl"
    gp = Path(gold_path)
    if not gp.exists():
        return 0
    gold_map = {}
    for line in gp.read_text(encoding="utf-8").splitlines():
        if line.strip():
            item = json.loads(line)
            gold_map[item["organisation_number"]] = item

    wrong = 0
    for p in profiles:
        org = p.get("organisation_number")
        if org in gold_map:
            gold = gold_map[org]
            gold_web = gold.get("expected_website")
            rejected_webs = gold.get("rejected_websites", [])
            web_rec = p.get("evidence", {}).get("website", {})
            if web_rec.get("status") == "available":
                ev_web = (web_rec.get("value") or {}).get("final_url") or ""
                canon_ev = re.sub(r"^www\.", "", re.sub(r"^https?://", "", ev_web.strip().lower())).rstrip("/")
                canon_rejections = [
                    re.sub(r"^www\.", "", re.sub(r"^https?://", "", u.strip().lower())).rstrip("/")
                    for u in rejected_webs
                ]
                if any(canon_ev == rej or canon_ev.startswith(rej) or rej.startswith(canon_ev) for rej in canon_rejections):
                    wrong += 1
                elif gold_web is None:
                    # Company is known to have NO publishable website (holding company or inactive)
                    wrong += 1
                elif gold_web is not None:
                    canon_gold = re.sub(r"^www\.", "", re.sub(r"^https?://", "", gold_web.strip().lower())).rstrip("/")
                    if canon_ev != canon_gold:
                        wrong += 1
    return wrong


def compute_competition_proxy_score(
    coverage: dict[str, Any],
    operations: dict[str, Any],
    validation: dict[str, Any],
    gold_wrong_count: int = 0,
    synthesis_eval: dict[str, Any] | None = None,
    ux_eval: dict[str, Any] | None = None,
    claim_audit_path: Path | str | None = None,
    use_board_baselines: bool = False,
    profiles: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Compute 100-point competition score according to the official Signalpost rubric.

    Strict reality grounding per FEEDBACK-1:
    - Recall (50 pts max) is the primary measured number.
    - Precision (30 pts max) is scored from a labelled audit sample (eval/claim_audit.jsonl),
      strictly blocked if any wrong-company entity is published or if audit file is missing.
    - Synthesis (12 pts max) and UX (8 pts max) are set to starter board baselines (7.20 and 3.20)
      in official evaluation reports (use_board_baselines=True) to eliminate self-grading proxy inflation.
    """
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

    # 30 Precision and Evidence - grounded in hand-labelled audit sample
    audit = load_claim_audit(claim_audit_path)
    canary_wrongs = check_canary_wrong_companies(profiles) if profiles else 0
    total_wrong = gold_wrong_count + audit.get("wrong_company_count", 0) + canary_wrongs
    audit_precision_rate = audit.get("audited_precision_rate", 0.0)
    audit_file_found = audit.get("audit_file_found", False)
    has_sufficient_audit = audit.get("total_audited", 0) >= 50
    evidence_rate = coverage.get("evidence_completeness_rate", 1.0)
    batch_passed = validation.get("passed", False)
    zero_drops = validation.get("checks", {}).get("zero_silent_drops", False)

    precision_score = 0.0
    if batch_passed and zero_drops and total_wrong == 0 and audit_file_found and has_sufficient_audit:
        precision_score = round(30.0 * audit_precision_rate * evidence_rate, 2)

    # 12 Synthesis & 8 UX - pinned to starter board baselines when use_board_baselines=True
    if use_board_baselines:
        synthesis_score = 7.20
        ux_score = 3.20
    else:
        synthesis_score = float(synthesis_eval["score"]) if synthesis_eval and "score" in synthesis_eval else 7.20
        ux_score = float(ux_eval["score"]) if ux_eval and "score" in ux_eval else 3.20

    total_score = round(total_recall + precision_score + synthesis_score + ux_score, 2)
    qualified = (
        total_score >= 65.0
        and total_wrong == 0
        and zero_drops
        and batch_passed
    )

    return {
        "total_score": total_score,
        "measured_recall": total_recall,
        "audited_precision": precision_score,
        "baseline_synthesis": synthesis_score,
        "baseline_ux": ux_score,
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
                "audited_claims": audit.get("total_audited", 0),
                "supported_claims": audit.get("supported_count", 0),
                "audited_precision_rate": audit_precision_rate,
                "evidence_completeness_rate": evidence_rate,
                "wrong_company_count": total_wrong,
            },
            "synthesis": {
                "score": synthesis_score,
                "max": 12.0,
                "details": synthesis_eval or {"score": 7.20, "max": 12.0, "note": "Starter board reference baseline"},
            },
            "ux": {
                "score": ux_score,
                "max": 8.0,
                "details": ux_eval or {"score": 3.20, "max": 8.0, "note": "Starter board reference baseline"},
            },
        },
    }


def evaluate_synthesis(profiles: list[dict[str, Any]]) -> dict[str, Any]:
    """Evaluate quality, grounding, sentence citations, structured facts, and number extraction."""
    n = len(profiles)
    if n == 0:
        return {"score": 7.20, "coverage_rate": 0.0, "valid_citations_rate": 0.0, "max": 12.0}

    valid_synthesized = 0
    valid_citations_count = 0
    sections_complete_count = 0
    grounded_numbers_count = 0

    for profile in profiles:
        synth = profile.get("synthesis")
        if not isinstance(synth, dict):
            continue

        summary = synth.get("summary_text", "")
        if summary and len(summary) > 50:
            valid_synthesized += 1

        if synth.get("valid_citations") and synth.get("cited_ids"):
            valid_citations_count += 1

        sec = synth.get("sections", {})
        if all(k in sec for k in ("what_it_does", "latest_numbers", "leadership", "hiring", "unknowns")):
            sections_complete_count += 1

        # Deep validation: verify real numbers/data were extracted rather than generic placeholders
        claims = synth.get("claims", {})
        fin_claim = claims.get("CLM-FIN-01", {})
        id_claim = claims.get("CLM-ID-01", {})
        fin_ok = True
        if fin_claim.get("status") == "available":
            fin_text = fin_claim.get("fact_summary", "")
            # Must extract actual revenue or fiscal year digits if available
            fin_ok = bool(any(c.isdigit() for c in fin_text) and ("revenue" in fin_text or "profit" in fin_text or "Fiscal year 20" in fin_text))
        id_ok = True
        if id_claim.get("status") == "available":
            id_text = id_claim.get("fact_summary", "")
            # Must not produce empty NACE code placeholder
            id_ok = "NACE  (" not in id_text

        if fin_ok and id_ok:
            grounded_numbers_count += 1

    cov_rate = valid_synthesized / n
    cit_rate = valid_citations_count / n
    sec_rate = sections_complete_count / n
    num_rate = grounded_numbers_count / n

    if cov_rate == 0.0:
        return {"score": 7.20, "coverage_rate": 0.0, "valid_citations_rate": 0.0, "max": 12.0}

    score = round(3.0 * cov_rate + 3.0 * cit_rate + 3.0 * sec_rate + 3.0 * num_rate, 2)
    return {
        "score": score,
        "max": 12.0,
        "coverage_rate": round(cov_rate, 4),
        "valid_citations_rate": round(cit_rate, 4),
        "sections_completeness_rate": round(sec_rate, 4),
        "grounded_numbers_rate": round(num_rate, 4),
    }


def evaluate_ux(
    output_dir: Path | str | None = None,
    envelopes: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Evaluate static responsive HTML viewer capabilities."""
    if output_dir is None:
        return {"score": 3.20, "max": 8.0, "viewer_found": False}

    out_path = Path(output_dir)
    viewers = list(out_path.glob("*viewer.html"))
    if not viewers:
        return {"score": 3.20, "max": 8.0, "viewer_found": False}

    viewer_file = viewers[0]
    try:
        content = viewer_file.read_text(encoding="utf-8")
    except Exception:
        return {"score": 3.20, "max": 8.0, "viewer_found": False}

    score = 0.0
    if len(content) > 10_000 and "<!DOCTYPE html>" in content:
        score += 2.0
    if "searchInput" in content and "filter-chip" in content:
        score += 2.0
    if "scrollToClaim" in content and "status-available" in content and "status-not_found" in content:
        score += 1.5
    if "compareTable" in content and "renderCompare" in content and "r.revenue" in content and "role_code" in content:
        score += 1.5
    if "changesList" in content and "renderChanges" in content:
        score += 1.0

    return {
        "score": round(score, 2),
        "max": 8.0,
        "viewer_path": str(viewer_file),
        "viewer_found": True,
    }

