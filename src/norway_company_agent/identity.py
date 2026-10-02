from __future__ import annotations

import re
import unicodedata
import urllib.parse
from typing import Any


LEGAL_AND_GENERIC = {
    "as", "asa", "ans", "da", "enk", "iks", "sa", "sam", "sti", "stiftelsen",
    "nuf", "ab", "b", "v", "limited", "ltd", "inc", "plc", "the", "og", "and",
}


def _tokens(value: Any) -> list[str]:
    text = str(value or "").translate(str.maketrans({"ø": "o", "Ø": "O", "å": "a", "Å": "A", "æ": "ae", "Æ": "AE"}))
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().casefold()
    return [token for token in re.findall(r"[a-z0-9]+", text) if token not in LEGAL_AND_GENERIC and len(token) > 1]


def _structured_names(value: Any) -> list[str]:
    names: list[str] = []
    if isinstance(value, dict):
        for key, child in value.items():
            if key in {"name", "legalName", "alternateName"} and isinstance(child, str):
                names.append(child)
            else:
                names.extend(_structured_names(child))
    elif isinstance(value, list):
        for child in value:
            names.extend(_structured_names(child))
    return names


def _normalize_host(url: str | None) -> str:
    if not url:
        return ""
    s = str(url).strip()
    if not s.startswith(("http://", "https://")):
        s = "https://" + s
    try:
        return (urllib.parse.urlparse(s).hostname or "").casefold().removeprefix("www.")
    except Exception:
        return ""


def assess_website_identity(profile: dict[str, Any]) -> dict[str, Any]:
    website = profile.get("evidence", {}).get("website", {})
    value = website.get("value") or {}
    core = _tokens(profile.get("name"))
    hostname = urllib.parse.urlparse(value.get("final_url") or website.get("source_url") or "").hostname or ""
    structured_names = _structured_names(value.get("structured_organisations") or [])
    rendered = value.get("js_fallback") or {}
    homepage_identity_parts = [
        value.get("title"), value.get("description"), value.get("identity_text_excerpt"), hostname, *structured_names,
        rendered.get("title"),
    ]
    candidate_parts = [
        *homepage_identity_parts, value.get("main_text_excerpt"),
        *[page.get("title") for page in value.get("pages", [])],
        *[page.get("main_text_excerpt") for page in value.get("pages", [])],
        *[page.get("identity_text_excerpt") for page in value.get("pages", [])],
    ]
    candidate_parts.append(rendered.get("main_text_excerpt"))
    candidate_text = " ".join(str(part or "") for part in candidate_parts)
    homepage_candidate_text = " ".join(str(part or "") for part in [*homepage_identity_parts, value.get("main_text_excerpt"), rendered.get("main_text_excerpt")])
    normalized_candidate_text = " ".join(_tokens(candidate_text))
    candidate_tokens = set(_tokens(candidate_text))
    org_digits = re.sub(r"\D", "", str(profile.get("organisation_number") or ""))
    compact_candidate = re.sub(r"\D", "", candidate_text)
    compact_homepage_candidate = re.sub(r"\D", "", homepage_candidate_text)
    overlap = sorted(set(core) & candidate_tokens)
    ratio = len(overlap) / len(set(core)) if core else 0.0
    reasons = []
    parked_markers = (
        "domain is for sale", "domain for sale", "hugedomains", "parked at", "miss hosting",
        "her flytter snart en ny gjest", "has been informing visitors",
        "find the best information and most relevant links on all topics related to",
    )
    normalized_raw = unicodedata.normalize("NFKD", candidate_text).encode("ascii", "ignore").decode().casefold()
    homepage_token_sets = [set(_tokens(part)) for part in homepage_identity_parts if part]
    exact_homepage_name = bool(core and any(set(core).issubset(tokens) for tokens in homepage_token_sets))
    substantive_homepage = len(str(value.get("main_text_excerpt") or "").strip()) >= 100
    is_business_sports_club = bool(re.search(r"(?:^|\s)B\.?\s*I\.?\s*L\.?(?:\s|$)", str(profile.get("name") or ""), re.I))

    # Official facts for Reverse Proof:
    reg_val = profile.get("evidence", {}).get("registry_live", {}).get("value") or {}
    roles_val = profile.get("evidence", {}).get("roles", {}).get("value") or {}
    bus_addr = reg_val.get("business_address") or profile.get("business_address") or {}

    postnummer = str(bus_addr.get("postnummer") or "")
    poststed = str(bus_addr.get("poststed") or "")
    municipality = str(profile.get("municipality") or bus_addr.get("kommune") or "")
    phone_digits = re.sub(r"\D", "", str(reg_val.get("phone") or profile.get("phone") or ""))
    email = str(reg_val.get("email") or profile.get("email") or "").lower()

    has_postnummer = bool(postnummer and len(postnummer) == 4 and re.search(r"\b" + re.escape(postnummer) + r"\b", candidate_text))
    has_poststed = bool(poststed and len(poststed) >= 3 and set(_tokens(poststed)) <= candidate_tokens)
    has_municipality = bool(municipality and len(municipality) >= 3 and set(_tokens(municipality)) <= candidate_tokens)
    has_location = has_postnummer or has_poststed or has_municipality
    has_phone = bool(len(phone_digits) >= 8 and phone_digits in compact_candidate)
    has_email = bool(email and "@" in email and email in candidate_text.lower())

    leader_roles = roles_val.get("roles", [])
    has_leader = False
    for r in leader_roles:
        r_name = r.get("name")
        if isinstance(r_name, str):
            ltok = _tokens(r_name)
            if len(ltok) >= 2 and set(ltok) <= candidate_tokens:
                has_leader = True
                break

    detected_orgs = set(re.findall(r"\b[89]\d{8}\b", candidate_text))
    competing_org = bool(detected_orgs and org_digits and org_digits not in detected_orgs)

    reg_declared_url = profile.get("website") or (
        (profile.get("evidence", {}).get("registry_live", {}).get("value") or {}).get("website")
    )
    declared_host = _normalize_host(reg_declared_url)
    current_host = _normalize_host(value.get("final_url") or website.get("source_url"))
    is_registry_declared = bool(declared_host and current_host and declared_host == current_host)
    is_no_domain = not current_host or current_host.endswith(".no")

    has_location = bool(has_postnummer or (has_poststed and len(poststed) >= 4))

    distinctive_core = [t for t in core if t not in {"norge", "norway", "gruppen", "group"}] or core
    has_distinctive_name = bool(distinctive_core and set(distinctive_core).issubset(candidate_tokens))

    if any(marker in normalized_raw for marker in parked_markers):
        score = 0.1
        reasons.append("captured page is a parked, for-sale, or generic hosting placeholder")
    elif competing_org:
        score = 0.2
        reasons.append(f"different organisation number found on candidate domain ({list(detected_orgs)[:2]})")
    elif is_business_sports_club and "bedriftsidrett" not in normalized_candidate_text and "b i l" not in normalized_candidate_text:
        score = 0.3
        reasons.append("business sports-club entity points to the operating company's site without club evidence")
    elif org_digits and org_digits in compact_homepage_candidate:
        score = 1.0
        reasons.append("exact organisation number appears in homepage identity evidence")
    elif org_digits and org_digits in compact_candidate and exact_homepage_name:
        score = 0.95
        reasons.append("exact organisation number on contact page confirms homepage identity")
    elif org_digits and org_digits in compact_candidate:
        score = 0.85
        reasons.append("organisation number appears on secondary page, but homepage represents group or parent entity")
    elif has_distinctive_name and (has_location or has_phone or has_leader or has_email) and substantive_homepage:
        score = 0.95
        reasons.append(f"distinctive legal-name tokens verified with independent reverse-proof signals (location={has_location}, phone={has_phone}, leader={has_leader}, email={has_email})")
    elif (is_registry_declared or is_no_domain) and len(core) >= 2 and exact_homepage_name:
        score = 0.95
        reasons.append(f"all normalized legal-name tokens appear together on homepage ({'registry-declared' if is_registry_declared else '.no domain'})")
    elif (is_registry_declared or (has_location or has_phone or has_leader or has_email)) and len(core) == 1 and exact_homepage_name and substantive_homepage:
        score = 0.95
        reasons.append("single distinctive legal-name token verified on homepage with substantive content")
    elif exact_homepage_name:
        score = 0.80
        reasons.append("legal name appears on candidate domain but lacks independent reverse-proof verification")
    elif ratio >= 0.75 and len(overlap) >= 2:
        score = 0.85
        reasons.append("most legal-name tokens appear, but exact identity is incomplete")
    elif ratio >= 0.5 and len(overlap) >= 2:
        score = 0.65
        reasons.append("partial legal-name overlap only")
    else:
        score = 0.3
        reasons.append("candidate website lacks strong exact-entity identity evidence")
    status = "exact" if score >= 0.9 else "review" if score >= 0.8 else "related_or_uncertain"
    return {
        "status": status,
        "score": score,
        "publishable": status == "exact",
        "legal_name_tokens": core,
        "matched_tokens": overlap,
        "reasons": reasons,
        "method": "deterministic_name_org_evidence_v2",
    }


def assess_social_identity(profile: dict[str, Any], link: dict[str, str]) -> dict[str, Any]:
    core = _tokens(profile.get("name"))
    parsed = urllib.parse.urlparse(link.get("url") or "")
    handle_text = urllib.parse.unquote(parsed.path)
    handle_compact = "".join(_tokens(handle_text))
    matched = [token for token in core if token in handle_compact]
    core_compact = "".join(core)
    ratio = len(set(matched)) / len(set(core)) if core else 0.0
    if core_compact and core_compact in handle_compact:
        score = 0.98
        reason = "normalized legal-name sequence appears in the social handle"
    elif len(core) == 1 and matched:
        score = 0.95
        reason = "single distinctive legal-name token appears in the social handle"
    elif ratio >= 0.75 and len(set(matched)) >= 2:
        score = 0.9
        reason = "most legal-name tokens appear in the social handle"
    else:
        score = 0.3
        reason = "social handle lacks strong exact-entity name evidence"
    return {
        **link,
        "identity_score": score,
        "publishable": score >= 0.9,
        "matched_tokens": matched,
        "reason": reason,
        "method": "deterministic_social_handle_identity_v1",
    }


def apply_website_identity_gate(profile: dict[str, Any], website: dict[str, Any]) -> dict[str, Any]:
    if website.get("status") != "available":
        return {"website": website, "assessment": None, "quarantined_social_links": 0}
    temporary_profile = {**profile, "evidence": {**profile.get("evidence", {}), "website": website}}
    value = website.get("value") or {}
    assessment = assess_website_identity(temporary_profile)
    value["identity_assessment"] = assessment
    original = list(value.get("discovered_social_links") or value.get("social_links") or [])
    value["discovered_social_links"] = original
    social_assessments = [assess_social_identity(profile, link) for link in original]
    value["social_link_assessments"] = social_assessments
    value["social_links"] = [
        {"platform": item["platform"], "url": item["url"]}
        for item in social_assessments
        if assessment["publishable"] and item["publishable"]
    ]
    if not assessment["publishable"]:
        website["status"] = "not_found"
        website["note"] = f"identity_gate_rejected: {assessment.get('status', 'unpublishable')}"
    website["value"] = value
    return {
        "website": website,
        "assessment": assessment,
        "quarantined_social_links": len(original) - len(value["social_links"]),
    }
