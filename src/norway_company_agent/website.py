from __future__ import annotations

import copy
import json
import ipaddress
import re
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass
from typing import Any

from bs4 import BeautifulSoup
import extruct
import tldextract
import trafilatura

from .evidence import evidence
from .http import REQUEST_COUNTER

USER_AGENT = "builderr-signalpost-poc/0.1 (+https://builderr.ai)"
SOCIAL_HOSTS = {
    "linkedin.com": "linkedin",
    "facebook.com": "facebook",
    "instagram.com": "instagram",
    "x.com": "x",
    "twitter.com": "x",
    "youtube.com": "youtube",
    "youtu.be": "youtube",
    "tiktok.com": "tiktok",
}
PRIORITY_TERMS = (
    "om-oss", "om_oss", "omoss", "om_bet", "about", "kontakt", "contact", "kontakt-oss", "kontakt_oss", "kontaktoss",
    "personvern", "privacy", "vilkar", "terms", "legal", "ledelse", "management",
    "team", "people", "locations", "lokasjoner", "avdelinger", "butikker",
    "karriere", "career", "careers", "jobb", "ledige-stillinger", "stillinger", "jobs", "vacancies",
    "nyheter", "news", "aktuelt", "presse", "press", "blog", "artikler", "pressemeldinger",
    "omtale", "omtaler", "anmeldelser", "referanser", "reviews",
)


# Leadership pages name the managers the identity gate matches against the registry roles.
LEADER_PATH_TERMS = ("team", "ledelse", "management", "people", "ansatte")
# Top-level "Om <company>" about pages, e.g. /om-datafunn/ (not deeper pages under it).
ABOUT_PATH_PATTERN = re.compile(r"(?i)^/om-[a-z0-9][^/]*/?$")


def assert_public_url(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"} or not host:
        raise ValueError("Only public HTTP(S) URLs are allowed")
    if host == "localhost" or host.endswith(".localhost") or host.endswith(".local"):
        raise ValueError("Local hosts are blocked")
    try:
        addresses = {item[4][0] for item in socket.getaddrinfo(host, parsed.port or (443 if parsed.scheme == "https" else 80), type=socket.SOCK_STREAM)}
    except socket.gaierror as exc:
        raise ValueError("Hostname did not resolve") from exc
    for address in addresses:
        ip = ipaddress.ip_address(address)
        if not ip.is_global:
            raise ValueError("Private, loopback, link-local, multicast, and reserved addresses are blocked")


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req: Any, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> Any:
        assert_public_url(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


SAFE_OPENER = urllib.request.build_opener(SafeRedirectHandler(), REQUEST_COUNTER)


def normalize_homepage(value: str | None) -> str | None:
    value = str(value or "").strip()
    if not value:
        return None
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path or "/", "", "", ""))


def _registered_domain(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    ext = tldextract.extract(parsed.hostname or "")
    return ext.top_domain_under_public_suffix


# One robots.txt fetch per origin per process; None means "unavailable, allow". Saves one
# outbound request per crawled page against the per-shard request budget.
_ROBOTS_CACHE: dict[str, urllib.robotparser.RobotFileParser | None] = {}


def _robots_allowed(url: str, timeout: float) -> bool:
    assert_public_url(url)
    parsed = urllib.parse.urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}".lower()
    if origin not in _ROBOTS_CACHE:
        robots_url = origin + "/robots.txt"
        parser: urllib.robotparser.RobotFileParser | None = urllib.robotparser.RobotFileParser()
        parser.set_url(robots_url)
        try:
            request = urllib.request.Request(robots_url, headers={"User-Agent": USER_AGENT})
            with SAFE_OPENER.open(request, timeout=min(2.5, timeout)) as response:
                parser.parse(response.read().decode("utf-8", errors="replace").splitlines())
        except Exception:
            # An unavailable robots file is not permission to ignore explicit site terms; callers retain
            # the URL and can route uncertain domains to review. For this bounded homepage POC, allow one
            # ordinary GET when robots.txt is absent rather than crawl deeper.
            parser = None
        _ROBOTS_CACHE[origin] = parser
    cached = _ROBOTS_CACHE[origin]
    return True if cached is None else cached.can_fetch(USER_AGENT, url)



def _social_links(base_url: str, soup: BeautifulSoup) -> list[dict[str, str]]:
    found: dict[tuple[str, str], dict[str, str]] = {}
    candidates = [str(node.get("href") or "") for node in soup.select("a[href]")]
    candidates.extend(str(node.get("data-href") or "") for node in soup.select("[data-href]"))
    candidates.extend(str(node.get("src") or "") for node in soup.select("iframe[src]"))
    # SEO plugins declare the company's own Facebook page here instead of in a visible link.
    candidates.extend(str(node.get("content") or "") for node in soup.select('meta[property="article:publisher"]'))
    for candidate in candidates:
        url = urllib.parse.urljoin(base_url, candidate)
        parsed_candidate = urllib.parse.urlparse(url)
        if (parsed_candidate.hostname or "").casefold().removeprefix("www.") == "facebook.com" and parsed_candidate.path.startswith("/plugins/"):
            embedded = urllib.parse.parse_qs(parsed_candidate.query).get("href", [])
            if embedded:
                url = embedded[0]
        normalized = normalize_social_url(url)
        if not normalized:
            continue
        found[(normalized["platform"], normalized["url"])] = normalized
    return sorted(found.values(), key=lambda item: (item["platform"], item["url"]))


def structured_social_links(value: Any) -> list[dict[str, str]]:
    found: dict[tuple[str, str], dict[str, str]] = {}

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            same_as = node.get("sameAs")
            urls = same_as if isinstance(same_as, list) else [same_as]
            for raw in urls:
                if not isinstance(raw, str):
                    continue
                normalized = normalize_social_url(raw.strip())
                if normalized:
                    found[(normalized["platform"], normalized["url"])] = normalized
            for child in node.values():
                walk(child)
        elif isinstance(node, list):
            for child in node:
                walk(child)

    walk(value)
    return sorted(found.values(), key=lambda item: (item["platform"], item["url"]))


def normalize_social_url(url: str) -> dict[str, str] | None:
    try:
        parsed = urllib.parse.urlparse(url)
    except ValueError:
        return None
    host = (parsed.hostname or "").lower().removeprefix("www.")
    platform = next((label for domain, label in SOCIAL_HOSTS.items() if host == domain or host.endswith("." + domain)), None)
    if not platform:
        return None
    parts = [part.strip() for part in parsed.path.split("/") if part.strip()]
    lowered = [part.casefold() for part in parts]
    rejected_first = {
        "facebook": {"sharer", "sharer.php", "share.php", "dialog", "policy.php", "privacy", "events", "groups", "plugins"},
        "instagram": {"p", "reel", "reels", "stories", "explore"},
        "x": {"intent", "share", "home", "search", "i"},
    }
    if not parts or lowered[0] in rejected_first.get(platform, set()):
        return None
    if platform == "facebook" and lowered[0] == "profile.php":
        return None
    if platform == "linkedin" and (lowered[0] != "company" or len(parts) < 2):
        return None
    if platform == "youtube" and lowered[0] not in {"channel", "user", "c"} and not parts[0].startswith("@"):
        return None
    if host == "youtu.be":
        return None
    if platform == "tiktok" and not parts[0].startswith("@"):
        return None
    if platform == "x" and len(parts) != 1:
        return None
    canonical_host = {
        "linkedin": "linkedin.com",
        "facebook": "facebook.com",
        "instagram": "instagram.com",
        "x": "x.com",
        "youtube": "youtube.com",
        "tiktok": "tiktok.com",
    }[platform]
    if platform == "linkedin":
        parts = parts[:2]
    elif platform == "youtube":
        parts = parts[:1] if parts[0].startswith("@") else parts[:2]
    return {"platform": platform, "url": f"https://{canonical_host}/{'/'.join(parts)}"}


def _priority_links(base_url: str, soup: BeautifulSoup, limit: int = 8) -> list[str]:
    base = urllib.parse.urlparse(base_url)
    candidates: dict[str, int] = {}
    urls: dict[str, str] = {}  # slash-insensitive key -> first-seen URL, so /about and /about/ count once
    for anchor in soup.select("a[href], area[href]"):
        href = str(anchor.get("href") or "").strip()
        if not href or href.startswith(("mailto:", "tel:", "javascript:")):
            continue
        url = urllib.parse.urljoin(base_url, href)
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or parsed.netloc.lower() != base.netloc.lower():
            continue
        anchor_text = anchor.get_text(" ", strip=True) or str(anchor.get("alt") or "") or str(anchor.get("title") or "")
        # Link text counts only as a short menu label; "Learn more about <product>" is not an about page.
        label = anchor_text if len(anchor_text.split()) <= 4 else ""
        haystack = (parsed.path + " " + label).casefold()
        rank = next((index for index, term in enumerate(PRIORITY_TERMS) if term in haystack), None)
        if rank is None and (ABOUT_PATH_PATTERN.match(parsed.path) or (label.casefold().startswith("om ") and parsed.path.count("/") <= 2)):
            rank = 0
        if rank is None:
            continue
        clean = urllib.parse.urlunparse((parsed.scheme, parsed.netloc, parsed.path or "/", "", "", ""))
        key = clean.rstrip("/")
        if key == base_url.rstrip("/"):
            continue
        urls.setdefault(key, clean)
        candidates[key] = min(rank, candidates.get(key, rank))
    # One link per priority term (plus one leadership page) first, shallowest path winning, so
    # sub-pages of one section cannot crowd out contact, privacy or team pages; the rest follow.
    ordered = [key for key, _ in sorted(candidates.items(), key=lambda item: (item[1], item[0].count("/"), item[0]))]
    first: dict[int | str, str] = {}
    for key in ordered:
        path = urllib.parse.urlparse(key).path.casefold()
        first.setdefault("leader" if any(term in path for term in LEADER_PATH_TERMS) else candidates[key], key)
    head = list(first.values())
    return [urls[key] for key in (head + [key for key in ordered if key not in head])[:limit]]



def _decode_html(raw: bytes, content_type: str = "") -> str:
    if "charset=" in content_type.lower():
        cs = content_type.lower().split("charset=")[-1].split(";")[0].strip().strip('"\'')
        try:
            return raw.decode(cs)
        except Exception:
            pass
    head = raw[:2048].decode("ascii", errors="ignore").lower()
    match = re.search(r'charset=["\']?([a-zA-Z0-9_-]+)', head)
    if match:
        cs = match.group(1).strip()
        try:
            return raw.decode(cs)
        except Exception:
            pass
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        return raw.decode("windows-1252")
    except Exception:
        return raw.decode("utf-8", errors="replace")


def _fetch_secondary_page(url: str, *, homepage_domain: str, timeout: float, max_bytes: int) -> tuple[dict[str, Any] | None, list[dict[str, str]], int, int, int, str | None]:
    if not _robots_allowed(url, timeout):
        return None, [], 1, 0, 0, "robots.txt disallows page"
    started = time.monotonic()
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
    try:
        with SAFE_OPENER.open(request, timeout=timeout) as response:
            raw = response.read(max_bytes + 1)
            elapsed = int((time.monotonic() - started) * 1000)
            final_url = response.geturl()
            if len(raw) > max_bytes or "html" not in response.headers.get("content-type", "").lower():
                return None, [], 2, len(raw), elapsed, "unsupported or oversized page"
            if _registered_domain(final_url) != homepage_domain:
                return None, [], 2, len(raw), elapsed, "redirected outside registered domain"
        page_html = _decode_html(raw, response.headers.get("content-type", ""))
        page_soup = BeautifulSoup(page_html, "lxml")
        page_text = trafilatura.extract(page_html, url=final_url, include_links=False, include_tables=False, favor_precision=True) or page_soup.get_text(" ", strip=True)


        identity_nodes = page_soup.select(
            'footer, address, [itemprop="legalName"], [itemprop="address"], '
            '[itemprop="telephone"], [itemprop="email"], [class*="footer"], [id*="footer"], [class*="contact"], [id*="contact"]'
        )
        identity_text = " ".join(node.get_text(" ", strip=True) for node in identity_nodes)
        identity_text = " ".join(identity_text.split())[:3000]
        json_ld_items: list[dict[str, Any]] = []
        for script_tag in page_soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                parsed_ld = json.loads(script_tag.string or script_tag.get_text() or "{}")
                if isinstance(parsed_ld, list):
                    json_ld_items.extend(item for item in parsed_ld if isinstance(item, dict))
                elif isinstance(parsed_ld, dict):
                    json_ld_items.append(parsed_ld)
            except Exception:
                pass
        page = {
            "url": final_url,
            "title": page_soup.title.get_text(" ", strip=True)[:500] if page_soup.title else "",
            "main_text_excerpt": page_text[:5000],
            "identity_text_excerpt": identity_text,
            "json_ld": json_ld_items,
            "content_sha256": __import__("hashlib").sha256(raw).hexdigest(),
        }
        return page, _social_links(final_url, page_soup), 2, len(raw), elapsed, None
    except Exception as exc:
        return None, [], 2, 0, int((time.monotonic() - started) * 1000), f"{type(exc).__name__}: {str(exc)[:120]}"


def _jsonld_organisations(metadata: dict[str, Any]) -> list[dict[str, Any]]:
    values: list[dict[str, Any]] = []

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            kind = value.get("@type")
            kinds = set(kind if isinstance(kind, list) else [kind])
            if kinds & {"Organization", "Corporation", "LocalBusiness", "Store", "Restaurant"}:
                values.append(value)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(metadata.get("json-ld", []))
    return values[:20]


def _extraction_state(text: str, soup: BeautifulSoup) -> str:
    return "js_fallback_candidate" if len(text.strip()) < 100 and len(soup.select("script[src]")) >= 2 else "static_complete"


def _generate_url_fallbacks(url: str) -> list[str]:
    parsed = urllib.parse.urlparse(url)
    host = (parsed.hostname or "").lower()
    path = parsed.path or "/"
    if parsed.query:
        path = f"{path}?{parsed.query}"
    fallbacks = []
    alt_host = host[4:] if host.startswith("www.") else f"www.{host}"
    fallbacks.append(f"http://{host}{path}")
    fallbacks.append(f"https://{alt_host}{path}")
    fallbacks.append(f"http://{alt_host}{path}")
    res = []
    for fb in fallbacks:
        if fb != url and fb not in res:
            res.append(fb)
    return res


def crawl_pages(value: dict[str, Any], links: list[str], *, timeout: float, max_bytes: int) -> dict[str, Any]:
    """Fetch same-domain subpages into a website value, appending pages, social links and errors."""
    metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
    for page_url in links:
        page, page_social, page_requests, page_bytes, page_elapsed, page_error = _fetch_secondary_page(
            page_url,
            homepage_domain=value["registered_domain"],
            timeout=timeout,
            max_bytes=min(max_bytes, 1_000_000),
        )
        metrics["requests"] += page_requests
        metrics["bytes"] += page_bytes
        if page_elapsed:
            metrics["latencies_ms"].append(page_elapsed)
        if page:
            value["pages"].append(page)
            value["social_links"].extend(page_social)
        elif page_error:
            value["crawl_errors"].append({"url": page_url, "error": page_error})
    value["social_links"] = list({(item["platform"], item["url"]): item for item in value["social_links"]}.values())
    return metrics


def fetch_website(
    url: str | None,
    *,
    timeout: float = 15.0,
    max_bytes: int = 2_000_000,
    source_type: str = "registry_declared_website",
    max_pages: int = 8,
    _is_fallback: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Fetch a homepage and up to `max_pages` ranked subpages (about/contact/privacy first).

    Links beyond `max_pages` are kept in value["_uncrawled_links"] so the caller can crawl
    them with `crawl_pages` once the site has passed the identity gate.
    """
    supplied_url = str(url or "").strip()
    supplied_scheme = bool(re.match(r"^https?://", supplied_url, re.I))
    normalized = normalize_homepage(url)
    if not normalized:
        return evidence("website", "not_found", source_type, "https://data.brreg.no/enhetsregisteret/api/enheter", note="No valid registry website URL"), {"requests": 0, "bytes": 0, "latencies_ms": []}
    try:
        assert_public_url(normalized)
    except ValueError as exc:
        return evidence("website", "blocked", source_type, normalized, note=str(exc)), {"requests": 0, "bytes": 0, "latencies_ms": []}
    if not _robots_allowed(normalized, timeout):
        return evidence("website", "blocked", source_type, normalized, note="robots.txt disallows this user agent"), {"requests": 1, "bytes": 0, "latencies_ms": []}
    started = time.monotonic()
    request = urllib.request.Request(normalized, headers={"User-Agent": USER_AGENT, "Accept": "text/html,application/xhtml+xml"})
    try:
        with SAFE_OPENER.open(request, timeout=timeout) as response:
            content_type = response.headers.get("content-type", "")
            raw = response.read(max_bytes + 1)
            elapsed = int((time.monotonic() - started) * 1000)
            if len(raw) > max_bytes:
                return evidence("website", "blocked", source_type, normalized, note="Homepage exceeds byte limit"), {"requests": 2, "bytes": len(raw), "latencies_ms": [elapsed]}
            if "html" not in content_type.lower():
                return evidence("website", "source_error", source_type, normalized, note=f"Unsupported content type: {content_type}"), {"requests": 2, "bytes": len(raw), "latencies_ms": [elapsed]}
            final_url = response.geturl()
            assert_public_url(final_url)
        html = _decode_html(raw, content_type)

        soup = BeautifulSoup(html, "lxml")
        structured = extruct.extract(html, base_url=final_url, syntaxes=["json-ld", "microdata", "opengraph"])
        text = trafilatura.extract(html, url=final_url, include_links=False, include_tables=False, favor_precision=True) or soup.get_text(" ", strip=True)


        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        description_tag = soup.select_one('meta[name="description"], meta[property="og:description"]')
        description = str(description_tag.get("content") or "").strip() if description_tag else ""
        identity_nodes = soup.select(
            'footer, address, [itemprop="legalName"], [itemprop="address"], '
            '[itemprop="telephone"], [itemprop="email"], [class*="footer"], [id*="footer"], [class*="contact"], [id*="contact"]'
        )
        identity_text = " ".join(node.get_text(" ", strip=True) for node in identity_nodes)
        identity_text = " ".join(identity_text.split())[:3000]
        json_ld_items: list[dict[str, Any]] = []
        for script_tag in soup.find_all("script", attrs={"type": "application/ld+json"}):
            try:
                parsed_ld = json.loads(script_tag.string or script_tag.get_text() or "{}")
                if isinstance(parsed_ld, list):
                    json_ld_items.extend(item for item in parsed_ld if isinstance(item, dict))
                elif isinstance(parsed_ld, dict):
                    json_ld_items.append(parsed_ld)
            except Exception:
                pass
        value = {
            "requested_url": normalized,
            "final_url": final_url,
            "registered_domain": _registered_domain(final_url),
            "title": title[:500],
            "description": description[:2000],
            "main_text_excerpt": text[:5000],
            "identity_text_excerpt": identity_text,
            "json_ld": json_ld_items,
            "social_links": _social_links(final_url, soup),
            "structured_organisations": _jsonld_organisations(structured),
            "content_sha256": __import__("hashlib").sha256(raw).hexdigest(),
            "extraction_state": _extraction_state(text, soup),
        }
        pages = [{"url": final_url, "title": title[:500], "main_text_excerpt": text[:5000], "identity_text_excerpt": identity_text, "json_ld": json_ld_items, "content_sha256": value["content_sha256"]}]
        priority_links = _priority_links(final_url, soup)
        # S4 / D1: check common subpages directly if not already in priority links
        base_clean = final_url.rstrip("/")
        for fallback_sub in ("/kontakt", "/om-oss", "/personvern", "/om", "/about", "/contact", "/kontakt-oss"):
            sub_url = base_clean + fallback_sub
            if sub_url not in {link.rstrip("/") for link in priority_links} and len(priority_links) < 8:
                priority_links.append(sub_url)

        value["pages"] = pages
        value["crawl_errors"] = []
        value["_uncrawled_links"] = priority_links[max_pages:]
        page_metrics = crawl_pages(value, priority_links[:max_pages], timeout=timeout, max_bytes=max_bytes)
        page_metrics["requests"] += 2  # robots.txt + homepage
        page_metrics["bytes"] += len(raw)
        page_metrics["latencies_ms"].insert(0, elapsed)
        return evidence("website", "available", source_type, final_url, value=value, note="Company-controlled claim layer; not an official registry fact", content_sha256=value["content_sha256"]), page_metrics
    except urllib.error.HTTPError as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        status = "not_found" if exc.code in {404, 410} else "source_error"
        return evidence("website", status, source_type, normalized, note=f"HTTP {exc.code}"), {"requests": 2, "bytes": 0, "latencies_ms": [elapsed]}
    except urllib.error.URLError as exc:
        if not _is_fallback:
            for fallback_url in _generate_url_fallbacks(normalized):
                try:
                    record, fb_metrics = fetch_website(
                        fallback_url,
                        timeout=timeout,
                        max_bytes=max_bytes,
                        source_type=source_type,
                        max_pages=max_pages,
                        _is_fallback=True,
                    )
                    if record.get("status") == "available":
                        fb_metrics["requests"] += 2
                        fb_metrics["latencies_ms"].insert(0, int((time.monotonic() - started) * 1000))
                        return record, fb_metrics
                except Exception:
                    pass
        elapsed = int((time.monotonic() - started) * 1000)
        return evidence("website", "source_error", source_type, normalized, note=f"URLError: {str(exc.reason)[:180]}"), {"requests": 2, "bytes": 0, "latencies_ms": [elapsed]}
    except Exception as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return evidence("website", "source_error", source_type, normalized, note=f"{type(exc).__name__}: {str(exc)[:180]}"), {"requests": 2, "bytes": 0, "latencies_ms": [elapsed]}



# Subpages crawled before the identity gate; the rest are crawled only for candidates that pass.
IDENTITY_PAGES = 3


def _near_miss(record: dict[str, Any]) -> bool:
    """True when a rejected candidate shows the full legal name plus one independent registry match.

    One more match (often a leader on a team page) would publish it, so it earns the full crawl.
    """
    assessment = (record.get("value") or {}).get("identity_assessment") or {}
    return (
        assessment.get("status") in {"related_or_uncertain", "review"}
        and set(assessment.get("legal_name_tokens") or []) <= set(assessment.get("matched_tokens") or [])
        and int(assessment.get("independent_matches_count") or 0) >= 1
    )


def _add_metrics(total: dict[str, Any], metrics: dict[str, Any]) -> None:
    total["requests"] += metrics["requests"]
    total["bytes"] += metrics["bytes"]
    total["latencies_ms"].extend(metrics["latencies_ms"])


def fetch_company_website(
    profile: dict[str, Any],
    *,
    timeout: float = 4.5,
    max_bytes: int = 2_000_000,
    max_candidates: int = 8,
) -> tuple[dict[str, Any], dict[str, Any]]:

    """Discover and verify company website through prioritized candidate probing and reverse proof.

    Candidates are evaluated in priority order:
    1. Registry declared website (tried first)
    2. Registry official email domain (filtered for free/aggregator hosts)
    3. Legal-name slug permutations (.no, .com)

    Publication is gated strictly by reverse proof: exact org number or legal name
    verified with independent registry address/phone/leader/email evidence.
    """
    from .discovery import generate_website_candidates
    from .identity import apply_website_identity_gate

    candidates = generate_website_candidates(profile, max_candidates=max_candidates)
    if not candidates:
        return evidence(
            "website",
            "not_found",
            "company_website_discovery",
            "https://data.brreg.no/enhetsregisteret/api/enheter",
            note="No valid candidate websites generated from registry or legal name",
        ), {"requests": 0, "bytes": 0, "latencies_ms": []}

    # The registry homepage is tried first. If it fails the identity gate (often a property
    # manager's or accountant's site), the e-mail domain and name guesses still get a turn;
    # each must pass the same gate on its own.

    total_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
    last_record: dict[str, Any] | None = None
    attempts: list[dict[str, str]] = []

    for candidate in candidates:
        candidate_url = candidate["url"]
        source_tag = candidate["source"]
        if source_tag == "registry_website":
            truthful_source = "registry_declared_website"
        elif source_tag == "registry_email_domain":
            truthful_source = "verified_company_email_domain"
        else:
            truthful_source = "verified_name_slug"

        record, metrics = fetch_website(candidate_url, timeout=timeout, max_bytes=max_bytes, source_type=truthful_source, max_pages=IDENTITY_PAGES)
        _add_metrics(total_metrics, metrics)

        if record.get("status") == "available":
            record["candidate_source"] = source_tag
            record["source_type"] = truthful_source
            record["source_class"] = truthful_source
            # Staged crawl: gate on the homepage plus the top identity pages first, and only spend
            # requests on the remaining subpages once the candidate passes or is a near miss. The
            # final gate sees every page, so those candidates get the same decision as a full crawl.
            remaining = record["value"].pop("_uncrawled_links", [])
            web_record = apply_website_identity_gate(profile, copy.deepcopy(record) if remaining else record)["website"]
            if remaining and (web_record.get("status") == "available" or _near_miss(web_record)):
                _add_metrics(total_metrics, crawl_pages(record["value"], remaining, timeout=timeout, max_bytes=max_bytes))
                web_record = apply_website_identity_gate(profile, record)["website"]
            if web_record.get("status") == "available":
                # Successfully passed reverse proof!
                web_record["source_class"] = truthful_source
                web_record["source_type"] = truthful_source
                return web_record, total_metrics
            else:
                last_record = web_record
        else:
            last_record = record
        attempts.append({"url": candidate_url, "source": source_tag, "outcome": str(last_record.get("note") or last_record.get("status"))[:160]})

    # None of the candidates passed reverse proof
    note = "No candidates verified by reverse proof"
    if last_record and last_record.get("note"):
        note = f"Reverse proof rejected candidate: {last_record['note']}"
    res = evidence(
        "website",
        "not_found",
        "company_website_discovery",
        candidates[0]["url"],
        note=note,
    )
    res["attempts"] = attempts
    if last_record and "parent_or_group_site" in last_record:
        res["parent_or_group_site"] = last_record["parent_or_group_site"]
    return res, total_metrics
