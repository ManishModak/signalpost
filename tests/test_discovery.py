"""Tests for website candidate discovery and reverse-proof identity verification."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from norway_company_agent.discovery import (
    FREE_MAIL_DOMAINS,
    generate_slug_candidates,
    generate_website_candidates,
)
from norway_company_agent.identity import assess_website_identity


def test_free_mail_domains_excluded() -> None:
    """Verify that common free email providers are not treated as company websites."""
    for domain in ["gmail.com", "online.no", "hotmail.com", "outlook.com", "telenor.no"]:
        assert domain in FREE_MAIL_DOMAINS


def test_slug_generation_from_legal_name() -> None:
    """Verify legal name permutations strip generic suffixes and create clean slugs."""
    slugs = generate_slug_candidates("GANGSTAD BYGG AS")
    urls = [s.lower() for s in slugs]
    assert any("gangstadbygg" in u for u in urls)
    assert any("gangstad-bygg" in u for u in urls)

    slugs_prefix = generate_slug_candidates("ARKITEKTFIRMA JON VIKØREN AS")
    urls_prefix = [s.lower() for s in slugs_prefix]
    assert any("jonvikoren" in u for u in urls_prefix)

    slugs_norge = generate_slug_candidates("WYSSEN NORGE AS")
    urls_norge = [s.lower() for s in slugs_norge]
    assert any("wyssen" in u for u in urls_norge)


def test_candidate_generation_prioritization() -> None:
    """Verify that candidate generation prioritizes registry web, then email domain, then slugs."""
    profile = {
        "organisation_number": "985589003",
        "name": "ARKITEKTFIRMA JON VIKØREN AS",
        "municipality": "VIK",
        "website": "www.jonvikoren.no",
        "evidence": {
            "registry_live": {
                "value": {
                    "email": "post@arkjv.no",
                    "phone": "57 69 89 50",
                }
            }
        },
    }
    candidates = generate_website_candidates(profile, max_candidates=5)
    assert len(candidates) >= 2
    # First is registry website
    assert candidates[0]["source"] == "registry_website"
    assert "jonvikoren" in candidates[0]["url"]

    # Second is official email domain
    assert candidates[1]["source"] == "registry_email_domain"
    assert "arkjv.no" in candidates[1]["url"]


def test_reverse_proof_accepts_name_and_location() -> None:
    """Verify that reverse proof accepts when distinctive legal name and postal code match."""
    profile = {
        "organisation_number": "916340257",
        "name": "WYSSEN NORGE AS",
        "municipality": "SOGNDAL",
        "evidence": {
            "registry_live": {
                "value": {
                    "business_address": {"postnummer": "6856", "poststed": "SOGNDAL"},
                }
            },
            "roles": {"value": {"roles": []}},
            "website": {
                "status": "available",
                "value": {
                    "final_url": "https://www.wyssenavalanche.com/nb/",
                    "title": "Wyssen Avalanche Control",
                    "main_text_excerpt": "Wyssen Avalanche Control Sogndal 6856 avalanche mitigation systems and prevention solutions across Norway.",
                },
            },
        },
    }
    assessment = assess_website_identity(profile)
    assert assessment["publishable"] is True
    assert assessment["score"] >= 0.9


def test_reverse_proof_rejects_competing_org_number() -> None:
    """Verify that reverse proof rejects a site when a different Norwegian org number appears."""
    profile = {
        "organisation_number": "914968283",
        "name": "ATG SERVICES AS",
        "municipality": "FREDRIKSTAD",
        "evidence": {
            "registry_live": {
                "value": {
                    "business_address": {"postnummer": "1622", "poststed": "GRESSVIK"},
                }
            },
            "roles": {"value": {"roles": []}},
            "website": {
                "status": "available",
                "value": {
                    "final_url": "https://www.atg.no/",
                    "title": "ATG AS",
                    "main_text_excerpt": "ATG AS Org.nr 993874116 1473 Lørenskog.",
                },
            },
        },
    }
    assessment = assess_website_identity(profile)
    assert assessment["publishable"] is False
    assert assessment["score"] < 0.5
    assert any("different organisation number" in r for r in assessment["reasons"])
