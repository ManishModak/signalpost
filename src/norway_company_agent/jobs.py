"""Job postings and workforce career discovery module.

This module inspects verified company websites for career/job pages,
JSON-LD JobPosting structured data, and open vacancies. The NAV job feed was
evaluated and rejected (no per-company lookup within a run budget).
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from .evidence import evidence, utc_now

CAREER_PATH_PATTERN = re.compile(
    r"/(?:karriere|career|careers|jobb|jobber|ledige-stillinger|stillinger|jobs|vacancies|work-with-us)(?:/|$)",
    re.I,
)

RECRUITMENT_TEXT_PATTERN = re.compile(
    r"(?i)\b(?:ledige\s+stillinger|jobb\s+hos\s+oss|bli\s+en\s+av\s+oss|vi\s+søker|"
    r"ledig\s+stilling|open\s+positions|we\s+are\s+hiring|ledig\s+arbeid|bli\s+med\s+på\s+laget|"
    r"karrieremuligheter|join\s+our\s+team)\b"
)

# Wording that only an actual vacancy carries; a careers page saying "send an open application"
# or "we are always looking" is not an opening.
POSTING_SIGNAL_PATTERN = re.compile(
    r"(?i)\b(?:søknadsfrist|tiltredelse|vikariat|fast\s+(?:stilling|ansettelse)|\d{1,3}\s*%\s*(?:stilling|fast|vikariat)|"
    r"application\s+deadline|apply\s+(?:now|by|before))"
)


def _extract_job_postings(json_ld_list: list[Any]) -> list[dict[str, Any]]:
    """Extract structured JobPosting entries from JSON-LD metadata."""
    postings: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            type_val = node.get("@type")
            types = set(type_val if isinstance(type_val, list) else [type_val])
            if "JobPosting" in types:
                title = str(node.get("title") or node.get("name") or "").strip()
                if title:
                    postings.append({
                        "title": title[:200],
                        "description": str(node.get("description") or "")[:500],
                        "employment_type": node.get("employmentType"),
                        "date_posted": node.get("datePosted"),
                        "valid_through": node.get("validThrough"),
                    })
            for val in node.values():
                walk(val)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(json_ld_list)
    return postings


def fetch_company_jobs(
    profile: dict[str, Any],
    website_record: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Discover career pages and job postings for a company with reverse-proof provenance.

    Evaluates:
    1. Structured JSON-LD JobPosting records on the verified website.
    2. Career pages (by path or title) whose text shows an actual vacancy (deadline, start date, position type).
    3. Workforce statements and registry headcount, which batch.py never publishes as job openings.

    Returns:
        (jobs_evidence_dict, run_metrics_dict)
    """
    metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
    org = profile.get("organisation_number", "")
    retrieved = utc_now()

    homepage_url = ""
    pages = []
    web_val = {}
    if website_record and website_record.get("status") == "available":
        web_val = website_record.get("value") or {}
        pages = web_val.get("pages") or []
        homepage_url = web_val.get("final_url") or website_record.get("source_url") or ""

    # Check 1: Structured JSON-LD JobPosting across all captured pages
    all_json_ld: list[Any] = list(web_val.get("json_ld") or [])
    for page in pages:
        all_json_ld.extend(page.get("json_ld") or [])

    structured_postings = _extract_job_postings(all_json_ld)
    if structured_postings:
        first_page = pages[0] if pages else {}
        digest = first_page.get("content_sha256") or website_record.get("content_sha256") or ("0" * 64)
        return evidence(
            "jobs",
            "available",
            "verified_company_careers",
            homepage_url,
            value={
                "strategy": "careers_and_job_postings_v1",
                "source": "json_ld_job_posting",
                "career_url": homepage_url,
                "has_openings": True,
                "posting_count": len(structured_postings),
                "postings": structured_postings[:10],
            },
            content_sha256=digest,
            retrieved_at=website_record.get("retrieved_at") or retrieved,
        ), metrics

    # Check 2: Dedicated career / job pages that show an actual vacancy
    for page in pages:
        if not (CAREER_PATH_PATTERN.search(urlparse(str(page.get("url") or "")).path)
                or RECRUITMENT_TEXT_PATTERN.search(str(page.get("title") or ""))):
            continue
        excerpt = str(page.get("main_text_excerpt") or "").strip()[:800]
        if not POSTING_SIGNAL_PATTERN.search(excerpt):
            continue
        page_url = str(page.get("url") or homepage_url)
        digest = str(page.get("content_sha256") or website_record.get("content_sha256") or ("0" * 64))
        title = str(page.get("title") or "Karriere").strip()
        return evidence(
            "jobs",
            "available",
            "verified_company_careers",
            page_url,
            value={
                "strategy": "careers_and_job_postings_v1",
                "source": "verified_careers_page",
                "career_url": page_url,
                "title": title,
                "has_openings": True,
                "excerpt": excerpt,
                "postings": [{"title": title, "snippet": excerpt[:200], "url": page_url}],
            },
            content_sha256=digest,
            retrieved_at=website_record.get("retrieved_at") or retrieved,
        ), metrics

    # Check 3: Verified website workforce statements (e.g. "12 ansatte")
    workforce_pattern = re.compile(r"(?i)\b(\d+)\s+(?:ansatte|årsverk|aarsverk)\b")
    for page in pages:
        text = str(page.get("main_text_excerpt") or "")
        match = workforce_pattern.search(text)
        if match:
            page_url = str(page.get("url") or homepage_url)
            digest = str(page.get("content_sha256") or website_record.get("content_sha256") or ("0" * 64))
            return evidence(
                "jobs",
                "available",
                "verified_company_careers",
                page_url,
                value={
                    "strategy": "workforce_and_jobs_v1",
                    "source": "verified_site_workforce_statement",
                    "career_url": page_url,
                    "title": str(page.get("title") or ""),
                    "statement": match.group(0),
                    "workforce_count": int(match.group(1)),
                },
                content_sha256=digest,
                retrieved_at=website_record.get("retrieved_at") or retrieved,
            ), metrics

    # Check 4: Official workforce / employee reporting from registry
    reg_rec = (profile.get("evidence") or {}).get("registry_live") or {}
    reg_val = reg_rec.get("value") or {}
    emp_count = reg_val.get("employees")
    if emp_count is not None and emp_count > 0:
        source_url = reg_rec.get("source_url") or f"https://data.brreg.no/enhetsregisteret/api/enheter/{org}"
        digest = reg_rec.get("content_sha256") or __import__("hashlib").sha256(f"{org}|{emp_count}".encode()).hexdigest()
        return evidence(
            "jobs",
            "available",
            "official_workforce_snapshot",
            source_url,
            value={
                "strategy": "workforce_and_jobs_v1",
                "source": "official_registry_workforce",
                "workforce_count": int(emp_count),
                "measure": "employees",
                "scope": "registered_workforce_headcount",
            },
            content_sha256=digest,
            retrieved_at=reg_rec.get("retrieved_at") or retrieved,
        ), metrics

    # If no job postings or active hiring callouts discovered
    return evidence(
        "jobs",
        "not_found",
        "company_career_and_jobs_discovery",
        homepage_url or "https://data.brreg.no/enhetsregisteret/api/enheter",
        note="No active job postings or recruitment notices discovered",
        retrieved_at=retrieved,
    ), metrics


