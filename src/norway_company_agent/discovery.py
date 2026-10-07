from __future__ import annotations

import re
import unicodedata
import urllib.parse
from typing import Any

from .website import normalize_homepage


BLOCKED_DISCOVERY_HOSTS = {
    "proff.no", "purehelp.no", "1881.no", "gulesider.no", "firmalisten.no", "companywall.no",
    "firmadatabasen.no", "sokfirma.no", "yra.no", "northdata.com", "nor47business.com",
    "gobb.no", "usbl.no", "obos.no", "vestbo.no", "bonord.no", "bbl.no", "styrerommet.net",
    "styrerommet.no", "nobbl.no", "krogsveen.no", "eiendomsmegler1.no", "dnbeiendom.no",
    "linkedin.com", "facebook.com", "instagram.com", "x.com", "twitter.com", "youtube.com", "tiktok.com",
}
GENERIC_NAME_TOKENS = {
    "as", "asa", "ans", "da", "enk", "sa", "nuf", "sti", "iks", "sam", "ba", "ks",
    "company", "norge", "norway", "gruppen", "group", "holding", "invest", "eiendom",
    "sameiet", "sameie", "borettslag", "brl", "stiftelsen", "stiftelse",
}
FREE_MAIL_DOMAINS = {
    "gmail.com", "hotmail.com", "outlook.com", "live.com", "yahoo.com", "yahoo.no",
    "icloud.com", "online.no", "frisurf.no", "broadpark.no", "lyse.net", "getmail.no",
    "telenor.no", "start.no", "c2i.net", "ntebb.no", "enivest.net", "mail.com",
    "protonmail.com", "proton.me", "me.com", "msn.com", "altibox.no", "vikenfiber.no",
    "haugnett.no", "bluezone.no", "styrerommet.net", "styrerommet.no",
}
PROFESSIONAL_PREFIXES = {
    "arkitektfirma", "advokatfirma", "tannlege", "lege", "regnskap", "malerfirma", "snekkerfirma",
}


PLACE_TOKENS = {
    "oslo", "bergen", "trondheim", "stavanger", "viken", "vestfold", "telemark", "agder", "rogaland",
    "vestland", "innlandet", "nordland", "troms", "finnmark", "trondelag", "more", "romsdal", "ostfold",
    "akershus", "buskerud", "hordaland", "sogn", "fjordane", "hedmark", "oppland", "sor", "nord", "vest", "ost",
}


def _slug_tokens(name: str) -> list[str]:
    """Name tokens with runs of single letters joined as initials ("P.E. GAARUD" -> ["pe", "gaarud"]).

    A lone single letter ("MUSIKK I INNLANDET") is dropped, as it is in hostnames.
    """
    text = str(name or "").translate(str.maketrans({"ø": "o", "å": "a", "æ": "ae", "Ø": "O", "Å": "A", "Æ": "AE"}))
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    tokens: list[str] = []
    initials = ""
    for token in re.findall(r"[a-z0-9]+", text):
        if len(token) == 1:
            initials += token
            continue
        if len(initials) >= 2:
            tokens.append(initials)
        initials = ""
        tokens.append(token)
    if len(initials) >= 2:
        tokens.append(initials)
    return tokens


def generate_slug_candidates(name: str, places: set[str] | None = None) -> list[str]:
    """Guess company domains from the legal name, most likely first.

    Variants: all distinctive tokens (compact and hyphenated), without a professional prefix,
    without trailing place names (registry municipality or county), and the first token alone
    when it is long enough to be a brand. Each slug is tried on .no and then .com.
    Guesses are only crawl candidates; the identity gate decides publication.
    """
    places = {p for p in (places or set())} | PLACE_TOKENS
    distinctive = [t for t in _slug_tokens(name) if t not in GENERIC_NAME_TOKENS]
    if not distinctive:
        return []

    variants: list[list[str]] = [distinctive]
    if len(distinctive) >= 2 and distinctive[0] in PROFESSIONAL_PREFIXES:
        variants.append(distinctive[1:])
    if len(distinctive) >= 2 and distinctive[-1] in {"norge", "gruppen", "group"}:
        variants.append(distinctive[:-1])
    without_places = [t for t in distinctive if t not in places]
    if without_places and without_places != distinctive:
        variants.append(without_places)
    if len(distinctive) >= 2 and len(distinctive[0]) >= 5 and distinctive[0] not in places | PROFESSIONAL_PREFIXES:
        variants.append(distinctive[:1])

    slugs: list[str] = []
    for tokens in variants:
        for slug in ("".join(tokens), "-".join(tokens)):
            if len(slug) >= 3 and slug not in slugs:
                slugs.append(slug)

    domains = [f"https://www.{slug}.no" for slug in slugs]
    domains += [f"https://www.{slug}.com" for slug in slugs]
    return domains


def generate_website_candidates(profile: dict[str, Any], max_candidates: int = 5) -> list[dict[str, str]]:
    """Generate candidate website URLs from registry, email domain, and legal name.

    Strict priority rule:
    - If the registry has a declared homepage, it is the sole candidate domain.
      We generate protocol and www variations for it, but NEVER fall back to email or slugs.
    - If no registry homepage exists, we explore verified company email domains,
      then name-based slug permutations.
    """
    candidates: list[dict[str, str]] = []
    seen_hosts: set[str] = set()

    def add_candidate(url: str, source: str) -> None:
        norm = normalize_homepage(url)
        if not norm:
            return
        parsed = urllib.parse.urlparse(norm)
        host = (parsed.hostname or "").casefold().removeprefix("www.")
        if not host or host in seen_hosts:
            return
        if any(host == b or host.endswith("." + b) for b in BLOCKED_DISCOVERY_HOSTS):
            return
        seen_hosts.add(host)
        candidates.append({"url": norm, "source": source, "host": host})

    # 1. Registry declared website (from bulk, registry_live, or profile)
    reg_bulk = profile.get("evidence", {}).get("registry", {}).get("value") or {}
    reg_live = (profile.get("evidence", {}).get("registry_live", {}).get("value") or {})
    reg_web = profile.get("website") or reg_live.get("website") or reg_bulk.get("hjemmeside")
    if reg_web:
        add_candidate(reg_web, "registry_website")

    # 2. Registry email domain (from registry_live, bulk, or profile)
    email = reg_live.get("email") or profile.get("email") or reg_bulk.get("epost")
    if email and "@" in email:
        email_domain = email.split("@")[-1].strip().lower()
        if email_domain and email_domain not in FREE_MAIL_DOMAINS and "." in email_domain:
            add_candidate(f"https://www.{email_domain}", "registry_email_domain")
            add_candidate(f"https://{email_domain}", "registry_email_domain")

    # 3. Name-based domain permutations
    name = str(profile.get("name") or "")
    places = set(_slug_tokens(profile.get("municipality") or ""))
    for url in generate_slug_candidates(name, places):
        if len(candidates) >= max_candidates:
            break
        add_candidate(url, "name_slug")

    return candidates[:max_candidates]


def build_company_search_query(profile: dict[str, Any]) -> str:
    name = " ".join(str(profile.get("name") or "").split())
    org = re.sub(r"\D", "", str(profile.get("organisation_number") or ""))
    municipality = " ".join(str(profile.get("municipality") or "").split())
    if not name or not org:
        raise ValueError("Company discovery requires a legal name and organisation number")
    location = f" {municipality}" if municipality else ""
    return f'"{name}" {org}{location}'


def parse_brave_web_results(payload: dict[str, Any], *, query: str) -> list[dict[str, Any]]:
    results = (payload.get("web") or {}).get("results") or []
    parsed = []
    for rank, result in enumerate(results, start=1):
        if not isinstance(result, dict) or not result.get("url"):
            continue
        parsed.append({
            "url": result.get("url"),
            "title": result.get("title") or "",
            "snippet": result.get("description") or "",
            "rank": rank,
            "provider": "brave_search_api",
            "query": query,
        })
    return parsed


def _tokens(value: Any) -> list[str]:
    text = str(value or "").translate(str.maketrans({"ø": "o", "å": "a", "æ": "ae", "Ø": "O", "Å": "A", "Æ": "AE"}))
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return [token for token in re.findall(r"[a-z0-9]+", text) if len(token) > 1]


def score_search_candidate(profile: dict[str, Any], result: dict[str, Any]) -> dict[str, Any]:
    normalized = normalize_homepage(result.get("url"))
    if not normalized:
        return {"status": "rejected", "score": 0.0, "publishable_candidate": False, "reasons": ["invalid HTTP(S) candidate URL"]}
    host = (urllib.parse.urlparse(normalized).hostname or "").casefold().removeprefix("www.")
    if any(host == blocked or host.endswith("." + blocked) for blocked in BLOCKED_DISCOVERY_HOSTS):
        return {"status": "rejected", "score": 0.0, "publishable_candidate": False, "url": normalized, "host": host, "reasons": ["directory, aggregator, or social host is not a company website candidate"]}

    name_tokens = [token for token in _tokens(profile.get("name")) if token not in GENERIC_NAME_TOKENS]
    title_tokens = _tokens(result.get("title"))
    snippet_tokens = _tokens(result.get("snippet"))
    evidence_tokens = set(title_tokens + snippet_tokens + _tokens(host))
    host_compact = "".join(_tokens(host))
    name_compact = "".join(name_tokens)
    org = re.sub(r"\D", "", str(profile.get("organisation_number") or ""))
    evidence_digits = re.sub(r"\D", "", f"{result.get('title', '')} {result.get('snippet', '')}")
    municipality_tokens = set(_tokens(profile.get("municipality")))

    org_match = bool(org and org in evidence_digits)
    all_name_tokens = bool(name_tokens and set(name_tokens).issubset(evidence_tokens))
    all_name_tokens_in_title = bool(name_tokens and set(name_tokens).issubset(set(title_tokens)))
    name_in_host = bool(name_compact and name_compact in host_compact)
    municipality_match = bool(municipality_tokens and municipality_tokens <= set(snippet_tokens))
    score = 0.0
    reasons = []
    if org_match:
        score += 0.75
        reasons.append("exact organisation number appears in result evidence")
    if all_name_tokens_in_title:
        score += 0.45
        reasons.append("all distinctive legal-name tokens appear in the result title")
    elif all_name_tokens:
        score += 0.25
        reasons.append("all distinctive legal-name tokens appear across result evidence")
    if name_in_host:
        score += 0.3
        reasons.append("normalized legal name appears in candidate hostname")
    if municipality_match:
        score += 0.1
        reasons.append("registry municipality appears in result snippet")
    score = min(score, 1.0)
    # Registry/directory pages routinely reproduce both the legal name and org
    # number. A candidate must therefore also have the distinctive company name
    # in its hostname before it is worth crawling as a company-owned website.
    publishable_candidate = score >= 0.75 and name_in_host and (org_match or all_name_tokens_in_title)
    return {
        "status": "accepted_for_crawl" if publishable_candidate else "review" if score >= 0.6 else "rejected",
        "score": score,
        "publishable_candidate": publishable_candidate,
        "url": normalized,
        "host": host,
        "rank": result.get("rank"),
        "provider": result.get("provider"),
        "query": result.get("query"),
        "reasons": reasons or ["insufficient exact-entity evidence"],
        "method": "deterministic_search_candidate_identity_v1",
    }


def choose_search_candidate(profile: dict[str, Any], results: list[dict[str, Any]]) -> dict[str, Any]:
    assessed = [score_search_candidate(profile, result) for result in results]
    assessed.sort(key=lambda item: (-item.get("score", 0.0), item.get("rank") or 10_000, item.get("url") or ""))
    accepted = [item for item in assessed if item.get("publishable_candidate")]
    return {
        "selected": accepted[0] if accepted else None,
        "candidates": assessed,
        "abstained": not accepted,
        "policy": "A search result is only a crawl candidate. Publication still requires fetched-page exact-entity verification.",
    }
