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


def _operator_profile(org: str, name: str, homepage_footer: str) -> dict:
    """A site whose own org number sits only on an inner page, with the given homepage footer."""
    return {
        "organisation_number": org,
        "name": name,
        "evidence": {
            "registry_live": {"value": {"business_address": {"postnummer": "4550", "poststed": "FARSUND"}}},
            "roles": {"value": {"roles": []}},
            "website": {
                "status": "available",
                "value": {
                    "final_url": "https://kulturhusetbackes.no/",
                    "title": "Kulturhuset Backes i Farsund",
                    "identity_text_excerpt": homepage_footer,
                    "pages": [{
                        "url": "https://kulturhusetbackes.no/om-kulturhuset/",
                        "title": "Om oss - Kulturhuset Backes",
                        "main_text_excerpt": f"I 1995 ble Backes Bu etablert som egen stiftelse (org.nr. {org}).",
                    }],
                },
            },
        },
    }


def test_site_operated_by_another_org_is_not_published_for_a_company_named_on_an_inner_page() -> None:
    """Homepage footer names the operating company; the foundation appears only in its history page."""
    profile = _operator_profile("975338010", "STIFTELSEN BACKES BU", "Brogaten 4, 4550 Farsund Org. nr: 917 036 500")
    assessment = assess_website_identity(profile)
    assert assessment["publishable"] is False
    assert assessment["status"] == "rejected_competing_org"
    assert any("site operated by another entity" in r for r in assessment["reasons"])


def test_shared_footer_listing_this_company_still_proves_identity() -> None:
    """A footer listing this company's org number next to a sister company's keeps the site publishable."""
    footer = "STIFTELSEN BACKES BU | Org.nr 975 338 010 Kulturhuset Backes Bu AS | Org.nr 917 036 500"
    assessment = assess_website_identity(_operator_profile("975338010", "STIFTELSEN BACKES BU", footer))
    assert assessment["publishable"] is True


def test_gzip_body_sent_without_accept_encoding_is_decoded() -> None:
    import gzip
    from norway_company_agent.website import _decode_html

    html = "<html><title>Valdres Installasjon</title>Org.nr 935 762 286 – ærlig håndverk</html>"
    assert _decode_html(gzip.compress(html.encode("utf-8")), "text/html; charset=utf-8") == html


def test_site_fetches_trust_mozilla_roots_beyond_the_os_store() -> None:
    """Let's Encrypt's newer chain (ISRG Root X2) verifies even where the OS bundle lacks that root (macOS, Oct 2026)."""
    import urllib.request
    from norway_company_agent.http import TLS_CONTEXT
    from norway_company_agent.website import SAFE_OPENER

    roots = {dict(field[0] for field in cert["subject"]).get("commonName") for cert in TLS_CONTEXT.get_ca_certs()}
    assert "ISRG Root X2" in roots
    https_handlers = [h for h in SAFE_OPENER.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    assert [h._context for h in https_handlers] == [TLS_CONTEXT]


def test_site_fetches_offer_alpn_like_urllibs_default_context() -> None:
    """Some site firewalls answer 403 to a TLS hello without ALPN, so ours must offer http/1.1."""
    import ssl
    from norway_company_agent.http import TLS_CONTEXT

    outgoing = ssl.MemoryBIO()
    tls = TLS_CONTEXT.wrap_bio(ssl.MemoryBIO(), outgoing, server_hostname="example.no")
    try:
        tls.do_handshake()
    except ssl.SSLWantReadError:
        pass
    assert b"http/1.1" in outgoing.read()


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


def test_org_number_outside_footer_reaches_the_identity_text() -> None:
    from bs4 import BeautifulSoup

    from norway_company_agent import website

    html = (
        "<html><head><script>var pixel = 912345678;</script></head><body>"
        "<main><p>Welcome</p></main><div class='badges'><h4>Org nr 999 614 973</h4></div>"
        "<p>Warsaw office + 48 882781102</p><p>NO988943037MVA</p></body></html>"
    )
    snippets = website._org_number_snippets(BeautifulSoup(html, "lxml"))
    assert "999 614 973" in snippets
    assert "Org.nr 988943037" in snippets
    assert "912345678" not in snippets  # script content
    assert "882781102" not in snippets  # phone number with the same shape


def test_register_badge_links_carry_the_org_number_but_other_links_do_not() -> None:
    from bs4 import BeautifulSoup

    from norway_company_agent import website

    html = (
        "<a href='https://sgregister.dibk.no/enterprises/932865211'><img alt='Sentral godkjenning'></a>"
        "<iframe src='https://www.norsk-tipping.no/grasrotandelen/statistikk/iframe/934429605'></iframe>"
        "<a href='https://shop.example.no/products/912345678'>Produkt</a>"
    )
    snippets = website._org_number_snippets(BeautifulSoup(html, "lxml"))
    assert snippets == "Org.nr 932865211 Org.nr 934429605"


def test_registry_homepage_host_is_lowercased() -> None:
    from norway_company_agent import website

    assert website.normalize_homepage("Www.Focustrafikkskole.no") == "https://www.focustrafikkskole.no/"


def test_contact_page_the_extractor_misses_falls_back_to_visible_text() -> None:
    from bs4 import BeautifulSoup

    from norway_company_agent import website

    html = (
        "<html><body><nav>Hjem Om Kontakt</nav><main><p>Ta kontakt for et tilbud!</p></main>"
        "<div>Neergård Regnskap Strandgaten 9 5013 Bergen</div></body></html>"
    )
    assert "Strandgaten 9 5013 Bergen" in website._main_text(html, "https://example.no/kontakt", BeautifulSoup(html, "lxml"))


def test_failed_www_host_falls_back_to_the_bare_domain_once(monkeypatch) -> None:
    from norway_company_agent import discovery, website

    calls: list[str] = []

    def fake_fetch_website(url: str, **kwargs):
        calls.append(url)
        if "://www." in url:
            return {"field": "website", "status": "blocked", "note": "Hostname did not resolve"}, {"requests": 0, "bytes": 0, "latencies_ms": []}
        return {"field": "website", "status": "source_error", "note": "HTTP 500"}, {"requests": 1, "bytes": 0, "latencies_ms": []}

    monkeypatch.setattr(discovery, "generate_website_candidates", lambda profile, max_candidates: [{"url": "https://www.example.no/", "source": "name_slug"}])
    monkeypatch.setattr(website, "fetch_website", fake_fetch_website)

    record, _ = website.fetch_company_website({"organisation_number": "123456789", "name": "Example AS", "evidence": {}})

    assert calls == ["https://www.example.no/", "https://example.no/"]
    assert record["attempts"][0]["url"] == "https://example.no/"


def test_read_timeout_is_retried_once_but_a_dead_guessed_host_is_not(monkeypatch) -> None:
    from norway_company_agent import discovery, website

    calls: list[str] = []
    notes = {
        "https://slow.no/": "TimeoutError: The read operation timed out",
        "https://dead.no/": "URLError: timed out",
    }

    def fake_fetch_website(url: str, **kwargs):
        calls.append(url)
        return {"field": "website", "status": "source_error", "note": notes[url]}, {"requests": 1, "bytes": 0, "latencies_ms": []}

    candidates = [{"url": "https://slow.no/", "source": "name_slug"}, {"url": "https://dead.no/", "source": "name_slug"}]
    monkeypatch.setattr(discovery, "generate_website_candidates", lambda profile, max_candidates: candidates)
    monkeypatch.setattr(website, "fetch_website", fake_fetch_website)

    website.fetch_company_website({"organisation_number": "123456789", "name": "Example AS", "evidence": {}})

    assert calls == ["https://slow.no/", "https://slow.no/", "https://dead.no/"]
