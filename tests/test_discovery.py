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


def test_reverse_proof_rejects_competing_org_number_with_norwegian_spacing() -> None:
    """Verify that reverse proof rejects a site when a different Norwegian org number appears with standard spacing (XXX XXX XXX)."""
    profile = {
        "organisation_number": "987654321",
        "name": "BERGEN ELEKTRO AS",
        "municipality": "BERGEN",
        "evidence": {
            "registry_live": {
                "value": {
                    "business_address": {"postnummer": "5020", "poststed": "BERGEN"},
                }
            },
            "roles": {"value": {"roles": []}},
            "website": {
                "status": "available",
                "value": {
                    "final_url": "https://www.bergenelektro.no/",
                    "title": "Bergen Elektro AS",
                    "main_text_excerpt": "Bergen Elektro AS - Org.nr 912 345 678 MVA. Strandgaten 1, 5020 Bergen.",
                },
            },
        },
    }
    assessment = assess_website_identity(profile)
    assert assessment["publishable"] is False
    assert assessment["status"] == "rejected_competing_org"
    assert assessment["score"] < 0.5
    assert any("different organisation number" in r for r in assessment["reasons"])


def test_reverse_proof_rejects_unverified_no_domain() -> None:
    """Verify that a candidate .no domain matching name tokens is rejected if it lacks reverse proof."""
    profile = {
        "organisation_number": "927210657",
        "name": "OUT OF BOUNDS AS",
        "municipality": "BÆRUM",
        "evidence": {
            "registry_live": {
                "value": {
                    "business_address": {"adresse": ["Bjerkeholtet 12"], "postnummer": "1344", "poststed": "HASLUM"},
                }
            },
            "roles": {
                "value": {
                    "roles": [
                        {"name": "Thomas Håkonsen", "role": "Styrets leder"},
                        {"name": "Marius Alexander Wold", "role": "Styremedlem"},
                    ]
                }
            },
            "website": {
                "status": "available",
                "value": {
                    "final_url": "https://www.out-of-bounds.no/",
                    "title": "Billige Golfballer | Out of Bounds",
                    "main_text_excerpt": "Out of Bounds tilbyr brukte golfballer og golfutstyr online.",
                },
            },
        },
    }
    assessment = assess_website_identity(profile)
    assert assessment["publishable"] is False
    assert assessment["status"] == "review"
    assert assessment["score"] == 0.80
    assert any("lacks independent reverse-proof" in r for r in assessment["reasons"])


def test_reverse_proof_rejects_homonym_domain_with_different_leaders() -> None:
    """Verify that a candidate domain with different leaders and location is rejected."""
    profile = {
        "organisation_number": "933823369",
        "name": "MY SPACE AS",
        "municipality": "TØNSBERG",
        "evidence": {
            "registry_live": {
                "value": {
                    "business_address": {"adresse": ["Rambergveien 1"], "postnummer": "3115", "poststed": "TØNSBERG"},
                }
            },
            "roles": {
                "value": {
                    "roles": [
                        {"name": "Maria Fjeld", "role": "Styrets leder"},
                        {"name": "Andreas Atlas Holmen Reed", "role": "Styremedlem"},
                    ]
                }
            },
            "website": {
                "status": "available",
                "value": {
                    "final_url": "https://my-space.no/",
                    "title": "Home - MY-SPACE",
                    "main_text_excerpt": "My-Space offers custom interiors. Contact Aleksandra Wasyl or Dariusz Bobko.",
                },
            },
        },
    }
    assessment = assess_website_identity(profile)
    assert assessment["publishable"] is False
    assert assessment["status"] == "review"
    assert assessment["score"] == 0.80


def test_reverse_proof_accepts_footer_location() -> None:
    """Verify that reverse proof accepts when footer identity evidence confirms street / postal code."""
    profile = {
        "organisation_number": "924585463",
        "name": "RB PROFF PARTNER AS",
        "municipality": "OSLO",
        "evidence": {
            "registry_live": {
                "value": {
                    "business_address": {"adresse": ["Høydalsveien 8"], "postnummer": "1263", "poststed": "OSLO"},
                    "phone": "92566136",
                }
            },
            "roles": {"value": {"roles": []}},
            "website": {
                "status": "available",
                "value": {
                    "final_url": "https://www.rbproffpartner.no/",
                    "title": "RB Proff Partner AS",
                    "main_text_excerpt": "Din profesjonelle byggepartner.",
                    "identity_text_excerpt": "Høydalsveien 8, 1263 OSLO. Ring oss: 92 56 61 36. © 2020 RB Proff Partner AS",
                },
            },
        },
    }
    assessment = assess_website_identity(profile)
    assert assessment["publishable"] is True
    assert assessment["score"] >= 0.95



def test_slugs_cover_initials_places_and_com() -> None:
    """Initials are kept, place names dropped, and .com tried after .no."""
    assert "https://www.pe-gaarud.no" in generate_slug_candidates("P.E. GAARUD AS")
    assert generate_slug_candidates("MUSIKK I INNLANDET AS")[0] == "https://www.musikkinnlandet.no"
    assert "https://www.netsolution.no" in generate_slug_candidates("NETSOLUTION VIKEN AS")
    assert "https://www.st-olav.no" in generate_slug_candidates("SAMEIET ST OLAV")
    slugs = generate_slug_candidates("TAKSTOLFABRIKKEN AS")
    assert slugs.index("https://www.takstolfabrikken.no") < slugs.index("https://www.takstolfabrikken.com")
