"""Deterministic, citation-grounded synthesis module for Norwegian company intelligence profiles.

Generates structured executive summaries and grounded claims with sentence-level
citations, explicitly documenting unknown states without hallucination.
"""

from __future__ import annotations

import re
from typing import Any


def _money(value: float, currency: str) -> str:
    """Format an amount compactly, e.g. 4.18 MNOK or 950k NOK."""
    if abs(value) >= 1_000_000:
        return f"{value / 1_000_000:,.2f} M{currency}"
    if abs(value) >= 1_000:
        return f"{value / 1_000:,.0f}k {currency}"
    return f"{value:,.0f} {currency}"


def _clip(text: str, limit: int) -> str:
    """Shorten text to at most `limit` characters at a word boundary, marking the cut with an ellipsis."""
    text = " ".join(text.split())
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:-–—")
    return f"{cut}…"


def _period_year(record: dict[str, Any]) -> str:
    period = record.get("period")
    if isinstance(period, dict):
        return str(period.get("tilDato") or period.get("fraDato") or "")[:4]
    return str(period or record.get("year") or "")[:4]


def _revenue_trend(records: list[dict[str, Any]], currency: str) -> str | None:
    """Describe revenue change against the previous filed year and, with three or more years, the first year.

    Records are newest-first. Naming the year-on-year change first keeps a multi-year comparison
    from hiding a recent fall (e.g. up since 2023 but down sharply from 2024).
    """
    points = [(_period_year(r), r.get("revenue")) for r in records if r.get("revenue") is not None and _period_year(r)]
    if len(points) < 2:
        return None

    def change(base_year: str, base: float, label: str) -> str | None:
        if base_year == points[0][0] or not base:
            return None
        ratio = (points[0][1] - base) / abs(base)
        direction = "up" if ratio > 0.02 else "down" if ratio < -0.02 else "flat"
        amount = f" {abs(ratio):.0%}" if direction != "flat" else ""
        return f"{direction}{amount} {label} {base_year} ({_money(base, currency)})"

    parts = [change(points[1][0], points[1][1], "from")]
    if len(points) >= 3:
        parts.append(change(points[-1][0], points[-1][1], "since"))
    parts = [part for part in parts if part]
    return f"Revenue {'; '.join(parts)}" if parts else None


def build_claims_index(profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """Build a deterministic, citation-ready claims index for all accepted evidence records."""
    claims: dict[str, dict[str, Any]] = {}
    evidence = profile.get("evidence", {})
    org_nr = profile.get("organisation_number", "")
    legal_name = profile.get("name", "")

    # 1. Official Registry Claim [CLM-ID-01]
    reg_rec = evidence.get("registry_live") or evidence.get("registry") or {}
    reg_val = reg_rec.get("value") or {}
    reg_status = reg_rec.get("status", "not_found")
    if reg_status == "available" and reg_val:
        industry = reg_val.get("industry") or reg_val.get("nace") or reg_val.get("naeringskode1") or {}
        nace_desc = (industry.get("beskrivelse") or industry.get("description") if isinstance(industry, dict) else "") or "Unspecified sector"
        nace_code = (industry.get("kode") or industry.get("code") if isinstance(industry, dict) else "") or ""

        org_form = reg_val.get("legal_form") or reg_val.get("org_form") or reg_val.get("organisasjonsform") or {}
        form_code = org_form if isinstance(org_form, str) else (org_form.get("kode") or org_form.get("code") or "AS")

        founded = reg_val.get("founded") or reg_val.get("stiftelsesdato") or reg_val.get("registration_date") or reg_val.get("registreringsdatoEnhetsregisteret")

        addr = reg_val.get("business_address") or reg_val.get("forretningsadresse") or reg_val.get("postal_address") or reg_val.get("postadresse") or {}
        municipality = (addr.get("kommune") or addr.get("poststed") or addr.get("municipality") if isinstance(addr, dict) else "") or "Norway"

        parts = [f"{legal_name} ({org_nr}) is a Norwegian {form_code} based in {municipality.title()}"]
        if founded:
            parts[0] += f", founded {founded}"
        activity = reg_val.get("activity")
        if activity:
            parts.append(f"Registered activity: \"{activity.strip().rstrip('.').strip()}\"")
        if nace_code:
            parts.append(f"Industry: {nace_desc} (NACE {nace_code})")
        if reg_val.get("in_group"):
            parts.append("The registry marks it as part of a corporate group")
        if reg_val.get("bankrupt"):
            parts.append("The registry records a bankruptcy")
        if reg_val.get("liquidating"):
            parts.append("The registry records that it is being wound up")
        fact_summary = "; ".join(parts)
    else:
        fact_summary = f"Official registry record for {org_nr} is unavailable"

    claims["CLM-ID-01"] = {
        "claim_id": "CLM-ID-01",
        "family": "official_identity",
        "title": "Official Entity Registration",
        "status": reg_status,
        "source_url": reg_rec.get("source_url") or f"https://data.brreg.no/enhetsregisteret/api/enheter/{org_nr}",
        "retrieved_at": reg_rec.get("retrieved_at") or profile.get("created_at") or "",
        "content_sha256": reg_rec.get("content_sha256") or "",
        "fact_summary": fact_summary,
    }

    # 2. Financial Accounts Claim [CLM-FIN-01]
    fin_rec = evidence.get("financials") or {}
    fin_val = fin_rec.get("value") or {}
    fin_status = fin_rec.get("status", "not_found")
    records = fin_val.get("records") or []
    if fin_status == "available" and records:
        latest = records[0]
        period = latest.get("period") or {}
        if isinstance(period, dict):
            year = (period.get("tilDato") or period.get("fraDato") or "")[:4] or latest.get("year", "latest")
        elif isinstance(period, str) and len(period) >= 4:
            year = period[:4]
        else:
            year = latest.get("year", "latest")

        rev = (
            latest.get("revenue")
            if latest.get("revenue") is not None
            else latest.get("sales_revenue")
            if latest.get("sales_revenue") is not None
            else latest.get("salgsinntekter")
            if latest.get("salgsinntekter") is not None
            else latest.get("total_operating_income")
        )
        profit = (
            latest.get("operating_result")
            if latest.get("operating_result") is not None
            else latest.get("operating_profit")
            if latest.get("operating_profit") is not None
            else latest.get("driftsresultat")
            if latest.get("driftsresultat") is not None
            else latest.get("annual_result")
            if latest.get("annual_result") is not None
            else latest.get("annual_profit")
        )
        equity = (
            latest.get("equity")
            if latest.get("equity") is not None
            else latest.get("total_equity")
            if latest.get("total_equity") is not None
            else latest.get("egenkapital")
        )
        assets = (
            latest.get("assets")
            if latest.get("assets") is not None
            else latest.get("total_assets")
            if latest.get("total_assets") is not None
            else latest.get("sum_eiendeler")
        )
        currency = latest.get("currency") or "NOK"

        parts = []
        if rev is not None:
            parts.append(f"revenue {_money(rev, currency)}")
        if profit is not None:
            margin = f" ({profit / rev:.0%} margin)" if rev else ""
            parts.append(f"operating result {_money(profit, currency)}{margin}")
        if equity is not None:
            ratio = f" ({equity / assets:.0%} of assets)" if assets else ""
            parts.append(f"equity {_money(equity, currency)}{ratio}")
        fact_summary = f"In {year}: {', '.join(parts) or 'accounts filed without headline figures'}"
        trend = _revenue_trend(records, currency)
        if trend:
            fact_summary += f"; {trend[0].lower()}{trend[1:]}"
    else:
        fact_summary = f"Annual statutory accounts are not available in public registry (status: {fin_status})"

    claims["CLM-FIN-01"] = {
        "claim_id": "CLM-FIN-01",
        "family": "financials",
        "title": "Annual Statutory Accounts",
        "status": fin_status,
        "source_url": fin_rec.get("source_url") or f"https://data.brreg.no/regnskapsregisteret/regnskap/{org_nr}",
        "retrieved_at": fin_rec.get("retrieved_at") or profile.get("created_at") or "",
        "content_sha256": fin_rec.get("content_sha256") or "",
        "fact_summary": fact_summary,
    }

    # 3. Leadership & Roles Claim [CLM-ROL-01]
    roles_rec = evidence.get("roles") or {}
    roles_val = roles_rec.get("value") or {}
    roles_status = roles_rec.get("status", "not_found")
    role_list = roles_val.get("roles") or []
    if roles_status == "available" and role_list:
        def _get_name(r: dict) -> str | None:
            n = r.get("name")
            if isinstance(n, str):
                return n.strip() or None
            if isinstance(n, (list, tuple)):
                return " ".join(str(x) for x in n if x).strip() or None
            if isinstance(n, dict):
                return " ".join(str(v) for v in n.values() if v).strip() or None
            return None

        role_list = [r for r in role_list if not r.get("inactive")]  # resigned roles are history, not the board
        ceo = None
        chair = None
        for r in role_list:
            r_desc = str(r.get("role") or r.get("type_description") or "").lower()
            r_code = str(r.get("role_code") or r.get("type") or "").upper()
            n = _get_name(r)
            if not ceo and ("daglig" in r_desc or r_code == "DAGL"):
                ceo = n
            if not chair and ("styrets" in r_desc or r_code == "LEDE"):
                chair = n

        # Board members only (code MEDL): the accountant, auditor and contact roles are not board seats.
        members = []
        for r in role_list:
            r_desc = str(r.get("role") or r.get("type_description") or "").lower()
            r_code = str(r.get("role_code") or r.get("type") or "").upper()
            n = _get_name(r)
            is_board = r_code == "MEDL" or "styremedlem" in r_desc
            if is_board and n and n != ceo and n != chair and n not in members:
                members.append(n)

        leadership_parts = []
        if ceo:
            leadership_parts.append(f"CEO (daglig leder) {ceo}")
        if chair:
            leadership_parts.append(f"board chair {chair}")
        if members:
            leadership_parts.append(f"{len(members)} other board member(s)")
        fact_summary = ("; ".join(leadership_parts) if leadership_parts else f"{len(role_list)} registered roles")
        fact_summary = fact_summary[0].upper() + fact_summary[1:]
    else:
        fact_summary = f"Corporate roles and board members not found (status: {roles_status})"

    claims["CLM-ROL-01"] = {
        "claim_id": "CLM-ROL-01",
        "family": "roles",
        "title": "Corporate Governance & Roles",
        "status": roles_status,
        "source_url": roles_rec.get("source_url") or f"https://data.brreg.no/enhetsregisteret/api/enheter/{org_nr}/roller",
        "retrieved_at": roles_rec.get("retrieved_at") or profile.get("created_at") or "",
        "content_sha256": roles_rec.get("content_sha256") or "",
        "fact_summary": fact_summary,
    }

    # 4. Locations & Subunits Claim [CLM-LOC-01]
    loc_rec = evidence.get("locations") or {}
    loc_val = loc_rec.get("value") or {}
    loc_status = loc_rec.get("status", "not_found")
    subunits = loc_val.get("locations") or []
    if loc_status == "available" and subunits:
        sub_count = len(subunits)
        cities = list(dict.fromkeys(s.get("city") or s.get("poststed") for s in subunits if s.get("city") or s.get("poststed")))
        cities_str = f" in {', '.join(cities[:3])}" if cities else ""
        fact_summary = f"Operates {sub_count} registered business subunit establishment(s){cities_str}."
    else:
        fact_summary = f"No separate subunit establishments registered (status: {loc_status})."

    claims["CLM-LOC-01"] = {
        "claim_id": "CLM-LOC-01",
        "family": "locations",
        "title": "Registered Locations & Subunits",
        "status": loc_status,
        "source_url": loc_rec.get("source_url") or f"https://data.brreg.no/enhetsregisteret/api/underenheter?overordnetEnhet={org_nr}",
        "retrieved_at": loc_rec.get("retrieved_at") or profile.get("created_at") or "",
        "content_sha256": loc_rec.get("content_sha256") or "",
        "fact_summary": fact_summary,
    }

    # 5. Verified Corporate Website [CLM-WEB-01]
    web_rec = evidence.get("website") or {}
    web_val = web_rec.get("value") or {}
    web_status = web_rec.get("status", "not_found")
    is_publishable = (web_val.get("identity_assessment") or {}).get("publishable", False) if "identity_assessment" in web_val else (web_status == "available")
    if web_status == "available" and is_publishable:
        final_url = web_val.get("final_url") or web_val.get("requested_url")
        desc = web_val.get("description") or web_val.get("title") or "Verified company website"
        socials = web_val.get("social_links") or []
        social_platforms = [s.get("platform") for s in socials if s.get("platform")]
        social_str = f" with verified owned profiles ({', '.join(social_platforms)})" if social_platforms else ""
        fact_summary = f"Its website {final_url} says: \"{_clip(desc, 160)}\"{social_str}."
    else:
        fact_summary = f"No verified corporate website established for entity (status: not_found)."

    claims["CLM-WEB-01"] = {
        "claim_id": "CLM-WEB-01",
        "family": "verified_website",
        "title": "Corporate Website & Owned Profiles",
        "status": "available" if (web_status == "available" and is_publishable) else "not_found",
        "source_url": web_val.get("final_url") or web_val.get("requested_url") or "",
        "retrieved_at": web_rec.get("retrieved_at") or profile.get("created_at") or "",
        "content_sha256": web_rec.get("content_sha256") or "",
        "fact_summary": fact_summary,
    }

    # 6. Workforce & Hiring Openings [CLM-JOB-01]
    jobs_rec = evidence.get("jobs") or {}
    jobs_val = jobs_rec.get("value") or {}
    jobs_status = jobs_rec.get("status", "not_found")
    if jobs_status == "available" and jobs_val:
        # Fields as jobs.py writes them: postings/posting_count (careers evidence) or
        # workforce_count + statement (a headcount, not a careers page).
        source = jobs_val.get("source")
        page = jobs_val.get("career_url")
        postings = jobs_val.get("postings") or []
        workforce = jobs_val.get("workforce_count")
        if jobs_val.get("has_openings") and source == "verified_careers_page":
            fact_summary = f"Its careers page lists open positions ({page})."
        elif jobs_val.get("has_openings"):
            count = jobs_val.get("posting_count") or len(postings)
            fact_summary = f"{count} open job posting(s) published on its website ({page})."
        elif source == "verified_site_workforce_statement" and workforce is not None:
            statement = jobs_val.get("statement") or f"{workforce} ansatte"
            fact_summary = f'Its website states "{statement}" ({page}); no open job postings found.'
        elif workforce is not None:
            fact_summary = f"{workforce} registered employees in the Brønnøysund register; no open job postings found."
        else:
            fact_summary = "No open job postings found."
    else:
        fact_summary = f"No active recruitment postings or workforce disclosures found (status: not_found)."

    claims["CLM-JOB-01"] = {
        "claim_id": "CLM-JOB-01",
        "family": "workforce_jobs",
        "title": "Workforce & Recruitment Openings",
        "status": jobs_status,
        "source_url": jobs_rec.get("source_url") or "",
        "retrieved_at": jobs_rec.get("retrieved_at") or profile.get("created_at") or "",
        "content_sha256": jobs_rec.get("content_sha256") or "",
        "fact_summary": fact_summary,
    }

    # 7. Recent News & Corporate Activity [CLM-NWS-01]
    news_rec = evidence.get("news") or {}
    news_val = news_rec.get("value") or {}
    news_status = news_rec.get("status", "not_found")
    articles = news_val.get("articles") or []
    if news_status == "available" and articles:
        # news.py writes article_count and articles[] with a headline (JSON-LD) or a title (news page).
        art_count = news_val.get("article_count") or len(articles)
        first_title = str(articles[0].get("headline") or articles[0].get("title") or "Company update")
        fact_summary = f"Published {art_count} recent news article(s) on its website, including: '{_clip(first_title, 80)}'."
    else:
        fact_summary = f"No recent corporate news or press articles detected (status: not_found)."

    claims["CLM-NWS-01"] = {
        "claim_id": "CLM-NWS-01",
        "family": "news_activity",
        "title": "Recent News & Activity",
        "status": news_status,
        "source_url": news_rec.get("source_url") or "",
        "retrieved_at": news_rec.get("retrieved_at") or profile.get("created_at") or "",
        "content_sha256": news_rec.get("content_sha256") or "",
        "fact_summary": fact_summary,
    }

    # 8. Customer Ratings & Directory Reviews [CLM-REV-01]
    rev_rec = evidence.get("reviews") or {}
    rev_val = rev_rec.get("value") or {}
    rev_status = rev_rec.get("status", "not_found")
    rating = rev_val.get("rating")
    score = rev_val.get("score")
    if rev_status == "available" and rating is not None:
        count = rev_val.get("review_count")
        fact_summary = f"Customer rating {rating}/{rev_val.get('scale') or 5} from {count or 0} review(s)."
    elif rev_status == "available" and score is not None:
        # A directory's own profile score, not a customer rating; say so in the claim itself.
        fact_summary = f"Directory profile score {score}/{rev_val.get('scale') or 100} (the directory's own score, not a customer rating); no customer reviews observed."
    else:
        fact_summary = f"No public customer reviews or directory rating observed (status: {rev_status})."

    claims["CLM-REV-01"] = {
        "claim_id": "CLM-REV-01",
        "family": "ratings_reviews",
        "title": "Customer Ratings & Reviews",
        "status": rev_status,
        "source_url": rev_rec.get("source_url") or "",
        "retrieved_at": rev_rec.get("retrieved_at") or profile.get("created_at") or "",
        "content_sha256": rev_rec.get("content_sha256") or "",
        "fact_summary": fact_summary,
    }

    # 9. Changes & Refresh Delta [CLM-CHG-01]
    changes = profile.get("changes") or []
    if changes:
        chg_desc = f"Observed {len(changes)} state change(s) since previous snapshot: {', '.join(str(c) for c in changes[:2])}."
    else:
        chg_desc = "First snapshot; no earlier run to compare against."

    claims["CLM-CHG-01"] = {
        "claim_id": "CLM-CHG-01",
        "family": "refresh_changes",
        "title": "State Changes & Refresh Delta",
        "status": "available",
        "source_url": f"local://runs/{profile.get('run_id', 'baseline')}",
        "retrieved_at": profile.get("created_at") or "",
        "content_sha256": __import__("hashlib").sha256(chg_desc.encode("utf-8")).hexdigest(),
        "fact_summary": chg_desc,
    }

    return claims


def synthesize_company_profile(
    profile: dict[str, Any],
    previous_profile: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Generate structured executive synthesis with sentence-level claim citations."""
    claims = build_claims_index(profile)
    legal_name = profile.get("name", "Unknown Entity")
    org_nr = profile.get("organisation_number", "")

    # Section 1: What It Does
    id_claim = claims["CLM-ID-01"]
    web_claim = claims["CLM-WEB-01"]
    if id_claim["status"] == "available":
        what_text = f"{id_claim['fact_summary'].rstrip('.')} [CLM-ID-01]."
        if web_claim["status"] == "available":
            what_text += f" {web_claim['fact_summary'].rstrip('.')} [CLM-WEB-01]."
    else:
        what_text = f"Official registration details for {legal_name} ({org_nr}) are currently unverified in public registers [CLM-ID-01]."

    # Section 2: Latest Numbers
    fin_claim = claims["CLM-FIN-01"]
    if fin_claim["status"] == "available":
        numbers_text = f"{fin_claim['fact_summary'].rstrip('.')} [CLM-FIN-01]."
    else:
        numbers_text = f"Statutory annual financial figures are not publicly filed or currently unavailable for this entity [CLM-FIN-01]."

    # Section 3: Leadership & Governance
    rol_claim = claims["CLM-ROL-01"]
    if rol_claim["status"] == "available":
        lead_text = f"{rol_claim['fact_summary'].rstrip('.')} [CLM-ROL-01]."
    else:
        lead_text = f"Executive management and board composition are not currently recorded in the registry [CLM-ROL-01]."

    # Section 4: Hiring & Workforce
    job_claim = claims["CLM-JOB-01"]
    if job_claim["status"] == "available":
        hiring_text = f"{job_claim['fact_summary'].rstrip('.')} [CLM-JOB-01]."
    else:
        hiring_text = f"No open job postings found on verified channels [CLM-JOB-01]."

    # Section 5: Changes Since Last Run
    chg_claim = claims["CLM-CHG-01"]
    changes_text = f"{chg_claim['fact_summary'].rstrip('.')} [CLM-CHG-01]."

    # Section 6: Unknowns & Honest Absences
    unknowns_list: list[str] = []
    if web_claim["status"] != "available":
        unknowns_list.append("no website we could verify belongs to this company")
    if fin_claim["status"] != "available":
        unknowns_list.append("no annual accounts in the public register")
    if rol_claim["status"] != "available":
        unknowns_list.append("no registered roles")
    if job_claim["status"] != "available":
        unknowns_list.append("no open job postings found")
    if claims["CLM-NWS-01"]["status"] != "available":
        unknowns_list.append("no recent company news found")
    if claims["CLM-REV-01"]["status"] != "available":
        unknowns_list.append("no public customer reviews found")

    if unknowns_list:
        unknowns_text = f"Unknown: {'; '.join(unknowns_list)}."
    else:
        unknowns_text = "All primary field families possess verified evidence."

    summary_sentences = [
        what_text,
        numbers_text,
        lead_text,
        hiring_text,
        changes_text,
        unknowns_text,
    ]
    summary_text = " ".join(summary_sentences)

    # Citation validation check
    cited_ids = set(re.findall(r"\[(CLM-[A-Z0-9]+-[0-9]+)\]", summary_text))
    valid_citations = cited_ids.issubset(claims.keys())

    return {
        "summary_text": summary_text,
        "sections": {
            "what_it_does": {
                "text": what_text,
                "citations": ["CLM-ID-01"] + (["CLM-WEB-01"] if web_claim["status"] == "available" else []),
            },
            "latest_numbers": {
                "text": numbers_text,
                "citations": ["CLM-FIN-01"],
            },
            "leadership": {
                "text": lead_text,
                "citations": ["CLM-ROL-01"],
            },
            "hiring": {
                "text": hiring_text,
                "citations": ["CLM-JOB-01"],
            },
            "changes": {
                "text": changes_text,
                "citations": ["CLM-CHG-01"],
            },
            "unknowns": {
                "text": unknowns_text,
                "items": unknowns_list,
            },
        },
        "claims": claims,
        "valid_citations": valid_citations,
        "cited_ids": sorted(cited_ids),
    }
