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
import zlib
from dataclasses import dataclass
from typing import Any

from bs4 import BeautifulSoup
import extruct
import tldextract
import trafilatura

from .evidence import evidence
from .http import REQUEST_COUNTER, TLS_CONTEXT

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


# Homepages above this are blocked. Some small shops inline megabytes of scripts and images, so the
# footer with the organisation number can sit past 2 MB; subpages stay capped at 1 MB.
HOMEPAGE_MAX_BYTES = 5_000_000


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


SAFE_OPENER = urllib.request.build_opener(SafeRedirectHandler(), REQUEST_COUNTER, urllib.request.HTTPSHandler(context=TLS_CONTEXT))


def normalize_homepage(value: str | None) -> str | None:
    value = str(value or "").strip()
    if not value:
        return None
    if not re.match(r"^https?://", value, re.I):
        value = "https://" + value
    parsed = urllib.parse.urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    # Hostnames are case-insensitive but some servers route on the literal Host header, so the
    # registry's "Www.Example.no" must be sent as "www.example.no".
    return urllib.parse.urlunparse((parsed.scheme, parsed.netloc.lower(), parsed.path or "/", "", "", ""))


# Organisation-number-like strings (999 614 973, 999.614.973, NO999614973MVA).
ORG_NUMBER_PATTERN = re.compile(r"(?<!\d)[89]\d{2}[\s\u00a0.\-]?\d{3}[\s\u00a0.\-]?\d{3}(?!\d)")
# A label just before the number (or MVA after it) marks it as an organisation number, not a phone number.
ORG_NUMBER_LABEL = re.compile(r"(?i)(\borg\.?\s*n|\borganisasjonsn|\bforetaks|\bvat\b|\bmva\b|\bbusiness\s*id|(?-i:\bNO)\s?$)")
# Register and badge links that carry the organisation number they describe: the Brønnøysund
# registers, DiBK's central approval badge (sgregister.dibk.no/enterprises/<org>) and Norsk Tipping's
# Grasrotandelen widget (norsk-tipping.no/grasrotandelen/.../<org>).
ORG_NUMBER_LINK = re.compile(r"(?i)^https?://(?:[\w-]+\.)*(?:brreg\.no|sgregister\.dibk\.no|norsk-tipping\.no/grasrotandelen)/\S*?(?<!\d)([89]\d{8})(?!\d)")
# Below this many words the main-text extractor has missed the page (often a contact page whose
# address block it drops as boilerplate), so the page's visible text is used instead.
MIN_MAIN_TEXT_WORDS = 25


def _org_number_snippets(soup: BeautifulSoup, limit: int = 8) -> str:
    """Every labelled organisation number on a page, as "Org.nr <number>" snippets.

    Main-text extraction drops boilerplate and the identity selectors only cover footers and contact
    blocks, so a number in a badge or side panel was invisible to the gate. Appended to the identity
    text, these snippets count both as proof (own number) and as a competing organisation, so only
    labelled numbers ("Org nr", "Organisasjonsnummer", "MVA") and register links (ORG_NUMBER_LINK)
    qualify, and no surrounding text is kept: a foreign phone number has the same shape.
    """
    text = " ".join(soup.get_text(" ", strip=True).split())
    snippets: list[str] = []
    for match in ORG_NUMBER_PATTERN.finditer(text):
        before, after = text[max(0, match.start() - 30): match.start()], text[match.end(): match.end() + 5]
        if not (ORG_NUMBER_LABEL.search(before) or after.strip().upper().startswith("MVA")):
            continue
        snippet = f"Org.nr {match.group(0)}"
        if snippet not in snippets:
            snippets.append(snippet)
        if len(snippets) >= limit:
            return " ".join(snippets)
    for tag in soup.select("a[href], iframe[src]"):
        link = ORG_NUMBER_LINK.match(str(tag.get("href") or tag.get("src") or "").strip())
        snippet = f"Org.nr {link.group(1)}" if link else None
        if snippet and snippet not in snippets:
            snippets.append(snippet)
        if len(snippets) >= limit:
            break
    return " ".join(snippets)


def _main_text(html: str, url: str, soup: BeautifulSoup) -> str:
    """The page's main text, or its whole visible text when the extractor finds almost nothing."""
    text = trafilatura.extract(html, url=url, include_links=False, include_tables=False, favor_precision=True) or ""
    return text if len(text.split()) >= MIN_MAIN_TEXT_WORDS else soup.get_text(" ", strip=True)


def _registered_domain(url: str) -> str:
    parsed = urllib.parse.urlparse(url)
    ext = tldextract.extract(parsed.hostname or "")
    return ext.top_domain_under_public_suffix


# One robots.txt fetch per origin per process. Saves one outbound request per crawled page against
# the per-shard request budget.
_ROBOTS_CACHE: dict[str, urllib.robotparser.RobotFileParser] = {}
# Why robots.txt could not be reached at an origin (DNS, network, TLS, timeout). Not cached as a verdict, so a
# retry fetches it again; fetch_website reports this reason so the www. and timeout retries still see it.
_ROBOTS_UNREACHABLE: dict[str, str] = {}
# A slow robots.txt is not a refusal: it gets at least this long (pages get 4.5 s), once per origin.
ROBOTS_TIMEOUT = 10.0


def _robots_allowed(url: str, timeout: float) -> bool:
    """Whether robots.txt lets USER_AGENT fetch url, read as RFC 9309 says: a missing file (4xx)
    allows everything; a file that can't be read (5xx, timeout, network or TLS error) disallows the
    whole site, as does 401/403 (Python's robotparser rule). An unreachable file, including a host that
    stops resolving between the caller's own check and this one, is recorded in _ROBOTS_UNREACHABLE
    instead of the cache; a verdict clears that record."""
    parsed = urllib.parse.urlparse(url)
    origin = f"{parsed.scheme}://{parsed.netloc}".lower()
    try:
        assert_public_url(url)
    except ValueError as exc:
        _ROBOTS_UNREACHABLE[origin] = f"ValueError: {exc}"
        return False
    if origin not in _ROBOTS_CACHE:
        robots_url = origin + "/robots.txt"
        parser = urllib.robotparser.RobotFileParser(robots_url)
        try:
            request = urllib.request.Request(robots_url, headers={"User-Agent": USER_AGENT})
            with SAFE_OPENER.open(request, timeout=max(timeout, ROBOTS_TIMEOUT)) as response:
                parser.parse(_decode_html(response.read(), "text/plain; charset=utf-8").splitlines())
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403) or exc.code >= 500:
                parser.disallow_all = True
            else:
                parser.allow_all = True
        except Exception as exc:
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            _ROBOTS_UNREACHABLE[origin] = f"{type(exc).__name__}: {str(reason)[:180]}"
            return False
        _ROBOTS_CACHE[origin] = parser
    _ROBOTS_UNREACHABLE.pop(origin, None)
    return _ROBOTS_CACHE[origin].can_fetch(USER_AGENT, url)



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
    # Some servers gzip the body even though we send no Accept-Encoding; urllib leaves it compressed.
    if raw[:2] == b"\x1f\x8b":
        try:
            raw = zlib.decompressobj(16 + zlib.MAX_WBITS).decompress(raw, HOMEPAGE_MAX_BYTES)
        except zlib.error:
            pass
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
        page_text = _main_text(page_html, final_url, page_soup)


        identity_nodes = page_soup.select(
            'footer, address, [itemprop="legalName"], [itemprop="address"], '
            '[itemprop="telephone"], [itemprop="email"], [class*="footer"], [id*="footer"], [class*="contact"], [id*="contact"]'
        )
        identity_text = " ".join(node.get_text(" ", strip=True) for node in identity_nodes)
        identity_text = f'{" ".join(identity_text.split())[:3000]} {_org_number_snippets(page_soup)}'.strip()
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


def _fallback_record(url: str, *, timeout: float, max_bytes: int, source_type: str, max_pages: int, primary_requests: int, primary_ms: int) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The first available record among url's http and www./bare variants, after url itself failed to
    connect (homepage or robots.txt); None if none is available. Metrics include the failed primary."""
    for fallback_url in _generate_url_fallbacks(url):
        try:
            record, fb_metrics = fetch_website(fallback_url, timeout=timeout, max_bytes=max_bytes, source_type=source_type, max_pages=max_pages, _is_fallback=True)
            if record.get("status") == "available":
                fb_metrics["requests"] += primary_requests
                fb_metrics["latencies_ms"].insert(0, primary_ms)
                return record, fb_metrics
        except Exception:
            pass
    return None


def crawl_pages(value: dict[str, Any], links: list[str], *, timeout: float, max_bytes: int) -> dict[str, Any]:
    """Fetch same-domain subpages into a website value, appending pages, social links and errors."""
    metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
    for page_url in links:
        # The homepage already answered, so a timed-out subpage is a slow server: one retry.
        for attempt in range(2):
            page, page_social, page_requests, page_bytes, page_elapsed, page_error = _fetch_secondary_page(
                page_url,
                homepage_domain=value["registered_domain"],
                timeout=timeout,
                max_bytes=max_bytes,
            )
            metrics["requests"] += page_requests
            metrics["bytes"] += page_bytes
            if page_elapsed:
                metrics["latencies_ms"].append(page_elapsed)
            if page or "timed out" not in str(page_error):
                break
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
    max_bytes: int = HOMEPAGE_MAX_BYTES,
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
        parsed = urllib.parse.urlparse(normalized)
        unreachable = _ROBOTS_UNREACHABLE.pop(f"{parsed.scheme}://{parsed.netloc}".lower(), None)
        if unreachable:
            if not _is_fallback and (found := _fallback_record(normalized, timeout=timeout, max_bytes=max_bytes, source_type=source_type, max_pages=max_pages, primary_requests=1, primary_ms=0)):
                return found
            return evidence("website", "source_error", source_type, normalized, note=f"robots.txt unreachable: {unreachable}"), {"requests": 1, "bytes": 0, "latencies_ms": []}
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
        text = _main_text(html, final_url, soup)


        title = soup.title.get_text(" ", strip=True) if soup.title else ""
        description_tag = soup.select_one('meta[name="description"], meta[property="og:description"]')
        description = str(description_tag.get("content") or "").strip() if description_tag else ""
        identity_nodes = soup.select(
            'footer, address, [itemprop="legalName"], [itemprop="address"], '
            '[itemprop="telephone"], [itemprop="email"], [class*="footer"], [id*="footer"], [class*="contact"], [id*="contact"]'
        )
        identity_text = " ".join(node.get_text(" ", strip=True) for node in identity_nodes)
        identity_text = f'{" ".join(identity_text.split())[:3000]} {_org_number_snippets(soup)}'.strip()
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
        elapsed = int((time.monotonic() - started) * 1000)
        if not _is_fallback and (found := _fallback_record(normalized, timeout=timeout, max_bytes=max_bytes, source_type=source_type, max_pages=max_pages, primary_requests=2, primary_ms=elapsed)):
            return found
        return evidence("website", "source_error", source_type, normalized, note=f"URLError: {str(exc.reason)[:180]}"), {"requests": 2, "bytes": 0, "latencies_ms": [elapsed]}
    except Exception as exc:
        elapsed = int((time.monotonic() - started) * 1000)
        return evidence("website", "source_error", source_type, normalized, note=f"{type(exc).__name__}: {str(exc)[:180]}"), {"requests": 2, "bytes": 0, "latencies_ms": [elapsed]}



# Failures that say the www. host itself is missing or misconfigured (no DNS record, or a TLS
# certificate or SNI setup that only covers the bare domain), so the bare domain deserves one try.
WWW_HOST_FAILURES = ("did not resolve", "hostname mismatch", "unrecognized_name", "alert_internal_error", "handshake_failure")


def _www_host_failed(url: str, record: dict[str, Any]) -> bool:
    """True when a www. candidate failed in a way the bare domain might not (see WWW_HOST_FAILURES)."""
    note = str(record.get("note") or "").lower()
    return "://www." in url and record.get("status") != "available" and any(marker in note for marker in WWW_HOST_FAILURES)


def _timeout_worth_retrying(record: dict[str, Any], source: str) -> bool:
    """True for a homepage timeout that one retry may fix.

    A read timeout means the server answered the connection, so the site is alive but slow. A connect
    timeout on a guessed name is usually a dead host and is not retried; on a registry-linked
    candidate (registry homepage or e-mail domain) it is, since the registry vouches the site exists.
    """
    note = str(record.get("note") or "").lower()
    if record.get("status") == "available" or "timed out" not in note:
        return False
    return "read operation timed out" in note or source in {"registry_website", "registry_email_domain"}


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
    max_bytes: int = HOMEPAGE_MAX_BYTES,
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
        if _www_host_failed(candidate_url, record):
            candidate_url = candidate_url.replace("://www.", "://", 1)
            record, metrics = fetch_website(candidate_url, timeout=timeout, max_bytes=max_bytes, source_type=truthful_source, max_pages=IDENTITY_PAGES)
            _add_metrics(total_metrics, metrics)
        if _timeout_worth_retrying(record, source_tag):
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
