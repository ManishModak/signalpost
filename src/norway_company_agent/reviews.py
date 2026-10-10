"""Customer ratings, reviews, and directory quality scores module.

This module inspects verified company websites for embedded Schema.org
AggregateRating metadata, and queries exact company profiles on the
Fagfolkguiden directory under strict reverse-proof verification.
"""

from __future__ import annotations

import hashlib
import json
import re
import time
import unicodedata
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from bs4 import BeautifulSoup

from .evidence import evidence, utc_now
from .http import polite_domain_delay

UA = "SignalpostResearchPOC/1.0 (https://builderr.ai; bounded qualification run)"


def _transient(exc: Exception) -> bool:
    """True for a directory fetch failure one retry may fix: a timeout, throttling (429) or a server error."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code == 429 or exc.code >= 500
    return isinstance(getattr(exc, "reason", exc), TimeoutError) or "timed out" in str(exc)


def _slug(value: object) -> str:
    """Generate normalized URL slug for Norwegian company names."""
    text = str(value or "").translate(str.maketrans({"ø": "o", "å": "a", "æ": "ae", "Ø": "O", "Å": "A", "Æ": "AE"}))
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return "-".join(re.findall(r"[a-z0-9]+", text))


def _extract_embedded_aggregate_rating(json_ld_list: list[Any]) -> dict[str, Any] | None:
    """Extract embedded AggregateRating from Schema.org JSON-LD."""
    result: dict[str, Any] | None = None

    def walk(node: Any) -> None:
        nonlocal result
        if result is not None:
            return
        if isinstance(node, dict):
            # Check @type: AggregateRating or dict with aggregateRating key
            rating_obj = node.get("aggregateRating") if "aggregateRating" in node else (node if node.get("@type") == "AggregateRating" else None)
            if isinstance(rating_obj, dict):
                raw_val = rating_obj.get("ratingValue")
                raw_cnt = rating_obj.get("ratingCount") or rating_obj.get("reviewCount")
                try:
                    if raw_val is not None:
                        val = float(str(raw_val).replace(",", "."))
                        cnt = int(raw_cnt) if raw_cnt is not None else 1
                        if 0 < val <= 5 and cnt > 0:
                            result = {
                                "rating": val,
                                "review_count": cnt,
                                "best_rating": float(rating_obj.get("bestRating") or 5),
                                "worst_rating": float(rating_obj.get("worstRating") or 1),
                            }
                            return
                except (ValueError, TypeError):
                    pass
            for val in node.values():
                walk(val)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(json_ld_list)
    return result


def _extract_fagfolkguiden_rating(raw: bytes) -> tuple[float, int, str | None] | None:
    """Extract embedded Google aggregate rating from Fagfolkguiden page HTML."""
    try:
        soup = BeautifulSoup(raw, "html.parser")
        for node in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                data = json.loads(node.string or node.get_text() or "{}")
            except Exception:
                continue
            candidates = data if isinstance(data, list) else [data]
            for item in candidates:
                rating = (item or {}).get("aggregateRating") if isinstance(item, dict) else None
                if not isinstance(rating, dict):
                    continue
                value = rating.get("ratingValue")
                count = rating.get("ratingCount") or rating.get("reviewCount")
                if value is not None and count is not None:
                    review_link = soup.find("a", href=re.compile(r"search\.google\.com/local/reviews"))
                    return float(value), int(count), review_link.get("href") if review_link else None
    except Exception:
        pass
    return None


def fetch_company_reviews(
    profile: dict[str, Any],
    website_record: dict[str, Any] | None,
    cache_dir: Path | str | None = None,
    *,
    timeout: float = 6.0,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Discover customer ratings, reviews, and directory quality scores with reverse proof.

    Evaluates:
    1. Embedded Schema.org AggregateRating on verified company website pages.
    2. Exact company profile on Fagfolkguiden (verified by exact name + org number in page text).
       - Extracts embedded Google Reviews AggregateRating if linked.
       - Extracts directory profile quality score (Totalscore X / 100).

    Returns:
        (reviews_evidence_dict, run_metrics_dict)
    """
    metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
    org = str(profile.get("organisation_number") or "")
    name = str(profile.get("name") or "")
    retrieved = utc_now()

    # Check 1: Embedded AggregateRating on verified company website
    if website_record and website_record.get("status") == "available":
        web_val = website_record.get("value") or {}
        pages = web_val.get("pages") or []
        homepage_url = web_val.get("final_url") or website_record.get("source_url") or ""

        all_json_ld: list[Any] = list(web_val.get("json_ld") or [])
        for page in pages:
            all_json_ld.extend(page.get("json_ld") or [])

        embedded_rating = _extract_embedded_aggregate_rating(all_json_ld)
        if embedded_rating:
            digest = website_record.get("content_sha256") or ("0" * 64)
            return evidence(
                "reviews",
                "available",
                "verified_site_embedded_rating",
                homepage_url,
                value={
                    "strategy": "customer_ratings_and_reviews_v1",
                    "source": "embedded_aggregate_rating",
                    "rating": embedded_rating["rating"],
                    "review_count": embedded_rating["review_count"],
                    "scale": 5,
                    "best_rating": embedded_rating["best_rating"],
                },
                content_sha256=digest,
                retrieved_at=website_record.get("retrieved_at") or retrieved,
            ), metrics

    # Check 2: Exact Fagfolkguiden company directory page
    cache_path: Path | None = None
    if cache_dir:
        cache_path = Path(cache_dir) / f"{org}.html"

    url = f"https://www.fagfolkguiden.no/bedrift/{_slug(name)}-{org}"
    raw: bytes | None = None

    if cache_path and cache_path.exists():
        raw = cache_path.read_bytes()
    else:
        # One retry for a transient failure; a 404 (company not listed) is final. Only final answers
        # are cached, so a resumed run tries a transient failure again instead of reading it as absent.
        for attempt in range(2):
            started = time.monotonic()
            try:
                polite_domain_delay("www.fagfolkguiden.no", min_interval=0.5)
                req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
                with urllib.request.urlopen(req, timeout=timeout) as response:
                    raw = response.read(2_000_000) if response.status == 200 else b""
                metrics["bytes"] += len(raw)
            except Exception as exc:
                raw = None if _transient(exc) else b""
            metrics["requests"] += 1
            metrics["latencies_ms"].append(int((time.monotonic() - started) * 1000))
            if raw is not None:
                break
        if cache_path and raw is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_bytes(raw)

    if raw and len(raw) > 0:
        soup = BeautifulSoup(raw, "html.parser")
        text = soup.get_text(" ", strip=True)

        # Strict Reverse Proof: exact legal name AND exact 9-digit org number in page text
        exact_entity = name.casefold() in text.casefold() and org in re.sub(r"\D", "", text)
        if exact_entity:
            digest = hashlib.sha256(raw).hexdigest()

            # Sub-check A: Embedded Google AggregateRating
            google_rating = _extract_fagfolkguiden_rating(raw)
            if google_rating and google_rating[0] > 0 and google_rating[1] > 0:
                rating_val, review_cnt, google_link = google_rating
                return evidence(
                    "reviews",
                    "available",
                    "directory_aggregate_rating",
                    url,
                    value={
                        "strategy": "customer_ratings_and_reviews_v1",
                        "source": "fagfolkguiden_google_reviews",
                        "rating": rating_val,
                        "review_count": review_cnt,
                        "scale": 5,
                        "google_review_url": google_link,
                    },
                    content_sha256=digest,
                    retrieved_at=retrieved,
                ), metrics

            # Sub-check B: Directory profile score (Totalscore X / 100)
            score_match = re.search(r"Totalscore\s+(\d+)\s*/\s*100", text)
            if score_match:
                score_val = int(score_match.group(1))
                has_google_section = "Google Reviews" in text or "Google-anmeldelser" in text
                return evidence(
                    "reviews",
                    "available",
                    "directory_quality_score",
                    url,
                    value={
                        "strategy": "customer_ratings_and_reviews_v1",
                        "source": "fagfolkguiden_profile_score",
                        "score": score_val,
                        "scale": 100,
                        "has_google_reviews_section": has_google_section,
                    },
                    content_sha256=digest,
                    retrieved_at=retrieved,
                ), metrics



    # If neither embedded ratings nor verified directory ratings found
    return evidence(
        "reviews",
        "not_found",
        "customer_reviews_discovery",
        "https://www.fagfolkguiden.no",
        note="No verified customer ratings or directory review summaries found",
        retrieved_at=retrieved,
    ), metrics
