"""Company news, press releases, and activity discovery module.

This module inspects verified company websites for news articles, press releases,
blog posts, and structured Article metadata with full content provenance.
External scraping of unapproved news aggregators is omitted for policy compliance.
"""

from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

from .evidence import evidence, utc_now

NEWS_PATH_PATTERN = re.compile(
    r"/(?:news|press|aktuelt|nyheter|artikler|blog|blogg|pressemeldinger|presse|aktuelle|siste-nytt)(?:/|$)",
    re.I,
)
# Standing site pages that CMS plugins still mark up as dated Articles.
NAVIGATION_TITLES = {
    "hjem", "forside", "home", "kontakt", "kontakt oss", "contact", "contact us", "om oss", "om", "about",
    "about us", "tjenester", "services", "produkter", "products", "referanser", "references", "prosjekter",
    "projects", "priser", "prices", "personvern", "privacy", "ansatte", "team", "karriere", "jobb",
    "personvernerklæring", "personvernerklaering", "privacy policy", "cookies", "informasjonskapsler",
    "historie", "historia", "vår historie", "medarbeidere", "artikler", "nyheter", "aktuelt", "blogg", "blog", "news",
    "presse", "press", "press & media", "media", "pressemeldinger",
}
# Newspapers, magazines, broadcasters and news agencies (NACE 58.13, 58.14, 60, 63.91): their site
# articles are editorial content about others, not news about the company itself.
MEDIA_NACE_PREFIXES = ("58.13", "58.14", "60.", "63.91")


TITLE_SEPARATOR = re.compile(r"\s+[-|–—]\s+")
YEAR_PATTERN = re.compile(r"\b(20\d{2})\b")


def _is_navigation_title(title: str) -> bool:
    """True for standing pages such as "Personvern - Brand" or "Om oss | Brand"."""
    head = TITLE_SEPARATOR.split(html.unescape(title).strip(), maxsplit=1)[0]
    return head.casefold().strip() in NAVIGATION_TITLES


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

    if str(profile.get("industry_code") or "").startswith(MEDIA_NACE_PREFIXES):
        return evidence(
            "news",
            "not_found",
            "company_site_news_activity",
            homepage_url,
            note="Media publisher: articles on its site are editorial content, not news about the company",
            retrieved_at=retrieved,
        ), metrics

    # Check 1: Structured JSON-LD articles across pages
    all_json_ld: list[Any] = list(web_val.get("json_ld") or [])
    for page in pages:
        all_json_ld.extend(page.get("json_ld") or [])

    # SEO plugins tag ordinary pages as Article; keep items published in the last two years
    # that are not the site's own title or a standing navigation page.
    site_title = str(web_val.get("title") or "").strip().casefold()
    recent_cutoff = (datetime.now(timezone.utc) - timedelta(days=730)).date().isoformat()
    structured_articles = [
        article for article in _extract_structured_articles(all_json_ld)
        if str(article.get("date_published") or "")[:10] >= recent_cutoff
        and article["headline"].casefold() != site_title
        and not _is_navigation_title(article["headline"])
    ]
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
    # Index pages (/aktuelt, /nyheter) are not news; keep only article paths below them.
    # Undated pages are kept unless the title or opening text names a year older than two years.
    oldest_year = datetime.now(timezone.utc).year - 2
    news_pages = [
        page for page in pages
        if (match := NEWS_PATH_PATTERN.search(urlparse(str(page.get("url") or "")).path))
        and urlparse(str(page.get("url") or "")).path[match.end():].strip("/")
        and not _is_navigation_title(str(page.get("title") or ""))
        and not any(
            int(year) < oldest_year
            for year in YEAR_PATTERN.findall(
                f"{page.get('title') or ''} {str(page.get('main_text_excerpt') or '')[:200]}"
            )
        )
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
