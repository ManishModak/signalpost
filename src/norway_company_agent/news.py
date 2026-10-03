"""Company news, press releases, and activity discovery module.

This module inspects verified company websites for news articles, press releases,
blog posts, and structured Article metadata with full content provenance.
External scraping of unapproved news aggregators is omitted for policy compliance.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from .evidence import evidence, utc_now

NEWS_PATH_PATTERN = re.compile(
    r"/(?:news|press|aktuelt|nyheter|artikler|blog|blogg|pressemeldinger|presse|aktuelle|siste-nytt)(?:/|$)",
    re.I,
)


def _extract_structured_articles(json_ld_list: list[Any]) -> list[dict[str, Any]]:
    """Extract structured Article, NewsArticle, and BlogPosting entries."""
    articles: list[dict[str, Any]] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            type_val = node.get("@type")
            types = set(type_val if isinstance(type_val, list) else [type_val])
            if types & {"Article", "NewsArticle", "BlogPosting"}:
                headline = str(node.get("headline") or node.get("name") or "").strip()
                if headline:
                    articles.append({
                        "headline": headline[:300],
                        "date_published": node.get("datePublished"),
                        "date_modified": node.get("dateModified"),
                        "description": str(node.get("description") or "")[:500],
                    })
            for val in node.values():
                walk(val)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(json_ld_list)
    return articles


def fetch_company_news(
    profile: dict[str, Any],
    website_record: dict[str, Any] | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Discover verified company news, press releases, and published activity.

    Evaluates:
    1. Structured Article/NewsArticle/BlogPosting JSON-LD on verified pages.
    2. Dedicated news and press pages matching Norwegian and English news paths.
    3. Preferential ranking for specific articles over archive/index lists.

    Returns:
        (news_evidence_dict, run_metrics_dict)
    """
    metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
    retrieved = utc_now()

    # If no website is available or website failed identity reverse-proof
    if not website_record or website_record.get("status") != "available":
        fallback_url = "https://data.brreg.no/enhetsregisteret/api/enheter"
        return evidence(
            "news",
            "not_found",
            "company_site_news_activity",
            fallback_url,
            note="No verified website available to discover company news and activity",
            retrieved_at=retrieved,
        ), metrics

    web_val = website_record.get("value") or {}
    pages = web_val.get("pages") or []
    homepage_url = web_val.get("final_url") or website_record.get("source_url") or ""

    # Check 1: Structured JSON-LD articles across pages
    all_json_ld: list[Any] = list(web_val.get("json_ld") or [])
    for page in pages:
        all_json_ld.extend(page.get("json_ld") or [])

    structured_articles = _extract_structured_articles(all_json_ld)
    if structured_articles:
        first_page = pages[0] if pages else {}
        digest = first_page.get("content_sha256") or website_record.get("content_sha256") or ("0" * 64)
        return evidence(
            "news",
            "available",
            "verified_company_news_activity",
            homepage_url,
            value={
                "strategy": "company_site_news_and_activity_v1",
                "source": "json_ld_articles",
                "news_url": homepage_url,
                "captured_news_pages": len(pages),
                "article_count": len(structured_articles),
                "articles": structured_articles[:10],
            },
            content_sha256=digest,
            retrieved_at=website_record.get("retrieved_at") or retrieved,
        ), metrics

    # Check 2: Bounded news / press / blog / aktuelt pages
    news_pages = [
        page for page in pages
        if NEWS_PATH_PATTERN.search(urlparse(str(page.get("url") or "")).path)
    ]

    if news_pages:
        # Prefer specific article URLs (longer path segments) over broad index pages
        news_pages.sort(
            key=lambda page: (
                -len([part for part in urlparse(str(page.get("url") or "")).path.split("/") if part]),
                str(page.get("url") or ""),
            )
        )
        best_page = news_pages[0]
        page_url = str(best_page.get("url") or homepage_url)
        digest = str(best_page.get("content_sha256") or website_record.get("content_sha256") or ("0" * 64))
        title = str(best_page.get("title") or "Company news").strip()
        excerpt = str(best_page.get("main_text_excerpt") or "").strip()[:800]

        return evidence(
            "news",
            "available",
            "verified_company_news_activity",
            page_url,
            value={
                "strategy": "company_site_news_and_activity_v1",
                "source": "company_site_news_page",
                "news_url": page_url,
                "title": title,
                "excerpt": excerpt,
                "captured_news_pages": len(news_pages),
                "article_count": 1,
                "articles": [{"title": title, "excerpt": excerpt, "url": page_url}],
            },
            content_sha256=digest,
            retrieved_at=website_record.get("retrieved_at") or retrieved,
        ), metrics

    # If no news or activity pages discovered
    return evidence(
        "news",
        "not_found",
        "company_site_news_activity",
        homepage_url or "https://data.brreg.no/enhetsregisteret/api/enheter",
        note="No published news, blog, or press release pages discovered on verified website",
        retrieved_at=retrieved,
    ), metrics
