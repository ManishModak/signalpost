"""Export Signalpost envelopes as display-ready company records for the public search & provenance site.

Usage:
    uv run python scripts/export_site_data.py ENVELOPES.jsonl OUT_DIR

Writes OUT_DIR/companies.json (one object per company), OUT_DIR/companies.sql (a `companies`
table with a JSONB record, readable by anyone, plus one upsert per company) and OUT_DIR/companies.csv
(the same rows, for the Supabase dashboard's CSV import). Summaries are rebuilt
from each envelope's stored evidence with the current synthesis code, so the export needs no network.
Every value is precomputed for display: the site formats nothing and never fills a gap. A check that
found nothing says where we looked and carries no source link.
"""

from __future__ import annotations

import csv
import json
import re
import sys
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from norway_company_agent.synthesis import synthesize_company_profile  # noqa: E402

CLAIM_TOKEN = re.compile(r"\s*\[(CLM-[A-Z0-9]+-[0-9]+)\]")
STATUS_SUFFIX = re.compile(r"\s*\(status: [a-z_]+\)")

# Claim family -> (chip label shown on the site, order on the page).
FAMILIES = {
    "official_identity": ("Registry", 1),
    "financials": ("Accounts", 2),
    "roles": ("Roles", 3),
    "locations": ("Locations", 4),
    "verified_website": ("Website", 5),
    "workforce_jobs": ("Jobs", 6),
    "news_activity": ("News", 7),
    "ratings_reviews": ("Ratings", 8),
    "refresh_changes": ("Changes", 9),
}

ROLE_NAMES = {
    "DAGL": ("CEO", 1), "LEDE": ("Board chair", 2), "NEST": ("Deputy chair", 3), "MEDL": ("Board member", 4),
    "VARA": ("Deputy board member", 5), "INNH": ("Owner", 6), "DTPR": ("Partner (shared liability)", 6),
    "DTSO": ("Partner (full liability)", 6), "FFØR": ("Business manager", 7), "KONT": ("Contact person", 8),
    "REVI": ("Auditor", 9), "REGN": ("Accountant", 10),
}

SUMMARY_SECTIONS = (("what_it_does", "What it does"), ("latest_numbers", "Latest numbers"), ("leadership", "Leadership"), ("hiring", "Hiring"))


def org_display(org: str) -> str:
    """Format an organisation number as Brønnøysund prints it: 926 685 708."""
    return f"{org[:3]} {org[3:6]} {org[6:]}" if len(org) == 9 else org


def fold(text: str) -> str:
    """Lowercase search key with Norwegian letters folded, so "oppfolging" finds "oppfølging"."""
    text = text.lower()
    for a, b in (("æ", "ae"), ("ø", "o"), ("å", "a"), ("é", "e"), ("ü", "u"), ("ö", "o"), ("ä", "a")):
        text = text.replace(a, b)
    return " ".join(text.split())


def money_short(value: float | None, currency: str = "NOK") -> str | None:
    """Same compact format as the summary text: 2.54 MNOK, 83k NOK, 60.78 MUSD. None stays None."""
    if value is None:
        return None
    sign = "−" if value < 0 else ""
    value = abs(value)
    if value >= 1_000_000:
        return f"{sign}{value / 1_000_000:,.2f} M{currency}"
    if value >= 1_000:
        return f"{sign}{value / 1_000:,.0f}k {currency}"
    return f"{sign}{value:,.0f} {currency}"


def exact(value: float | None) -> str | None:
    """Exact Norwegian-style amount for tables: 2 544 829 (thin spaces as thousands separators)."""
    if value is None:
        return None
    sign = "−" if value < 0 else ""
    return sign + f"{abs(value):,.0f}".replace(",", " ")


def day(timestamp: str | None) -> str | None:
    """3 Nov 2026 from an ISO timestamp; None when there is no timestamp."""
    if not timestamp or len(timestamp) < 10:
        return None
    year, month, dd = timestamp[:10].split("-")
    months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return f"{int(dd)} {months[int(month) - 1]} {year}"


def _name(role: dict[str, Any]) -> str | None:
    name = role.get("name")
    if isinstance(name, (list, tuple)):
        name = ", ".join(str(part) for part in name if part)
    return str(name).strip() or None if name else None


def _year(record: dict[str, Any]) -> str | None:
    period = record.get("period") or {}
    end = period.get("tilDato") or period.get("fraDato") if isinstance(period, dict) else None
    return str(record.get("year") or (end[:4] if end else "")) or None


def _host(url: str | None) -> str | None:
    return urlparse(url).hostname if url and url.startswith("http") else None


def _source(family: str, claim: dict[str, Any], org: str, website: str | None) -> dict[str, Any]:
    """Plain-language publisher, the page a person can check, the raw source, and where we looked."""
    url = claim.get("source_url") or ""
    host = _host(url)
    found = claim.get("status") == "available"
    brreg_page = f"https://virksomhet.brreg.no/nb/oppslag/enheter/{org}"
    site_host = _host(website)
    if family == "refresh_changes":
        return {"publisher": "Signalpost run", "verify_url": None, "raw_url": None,
                "looked_at": "Compared with earlier Signalpost runs: this is the first snapshot."}
    if host == "data.brreg.no" and found:
        register = "Register of Company Accounts" if "regnskap" in url else "Central Coordinating Register for Legal Entities"
        return {"publisher": f"Brønnøysund Register Centre, {register}", "verify_url": brreg_page, "raw_url": url, "looked_at": None}
    if family == "ratings_reviews" and not (found and host and host == site_host):  # embedded site ratings fall through
        return {"publisher": "Fagfolkguiden.no (business directory)", "verify_url": url if found else None, "raw_url": None,
                "looked_at": None if found else "Searched the Fagfolkguiden.no business directory for this organisation number."}
    if found and host:
        return {"publisher": f"Company website ({host})", "verify_url": url, "raw_url": None, "looked_at": None}
    # Nothing found: say where we looked; a generic registry list URL is not a source.
    looked = {
        "verified_website": "Checked the registry entry and likely domains; none could be proven to belong to this company.",
        "workforce_jobs": f"Checked the company website ({site_host}) for job postings." if site_host else "No verified website to check for job postings.",
        "news_activity": f"Checked the company website ({site_host}) for news from the last 12 months." if site_host else "No verified website to check for news.",
    }.get(family, "Checked the Brønnøysund registers.")
    return {"publisher": None, "verify_url": None, "raw_url": None, "looked_at": looked}


def _recorded(family: str, profile: dict[str, Any], view: dict[str, Any]) -> list[list[str]]:
    """What we read from the source, as label/value pairs for the source panel."""
    live = (profile["evidence"].get("registry_live") or {}).get("value") or {}
    if family == "official_identity":
        address = live.get("business_address") or {}
        pairs = [["Name", view["name"]], ["Organisation number", view["org_display"]], ["Legal form", live.get("legal_form")],
                 ["Founded", live.get("founded")], ["Business address", ", ".join(filter(None, [" ".join(address.get("adresse") or []), address.get("postnummer"), address.get("poststed")]))],
                 ["Municipality", (address.get("kommune") or "").title() or None], ["Industry (NACE)", view["industry"] and f"{view['industry']} ({view['nace']})"],
                 ["Registered activity", live.get("activity")], ["Registered employees", view["employees"]]]
    elif family == "financials":
        pairs = [[f"{a['year']} {label}", a[key]] for a in view["accounts"] for label, key in (("revenue", "revenue_exact"), ("operating result", "operating_result_exact"), ("equity", "equity_exact"))]
    elif family == "roles":
        pairs = [[r["role_en"], r["name"]] for r in view["roles"]]
    elif family == "locations":
        pairs = [["Registered sub-units", str(view["locations"])]] if view["locations"] is not None else []
    elif family == "verified_website":
        pairs = [["Website", view["website"]]] + [[s["platform"].title(), s["url"]] for s in view["social"]]
    elif family == "ratings_reviews" and view["rating"]:
        pairs = [[view["rating"]["label"], view["rating"]["value"]]]
    else:
        pairs = []
    return [[label, str(value)] for label, value in pairs if value not in (None, "")]


def company_record(envelope: dict[str, Any]) -> dict[str, Any]:
    """One display-ready company record from a Signalpost envelope."""
    profile = envelope.get("profile") or envelope
    profile = {**profile, "synthesis": synthesize_company_profile(profile)}
    evidence = profile.get("evidence") or {}
    live = (evidence.get("registry_live") or {}).get("value") or {}
    org = str(profile.get("organisation_number"))
    name = profile.get("name") or live.get("name") or ""

    def value(family: str) -> dict[str, Any]:
        record = evidence.get(family) or {}
        return (record.get("value") or {}) if record.get("status") == "available" else {}

    accounts = []
    for record in (value("financials").get("records") or [])[:3]:
        currency = record.get("currency") or "NOK"  # a few companies file in USD or EUR
        row = {"year": _year(record), "currency": currency}
        for key in ("revenue", "operating_result", "annual_result", "equity"):
            row[key] = record.get(key)
            row[f"{key}_short"] = money_short(record.get(key), currency)
            row[f"{key}_exact"] = exact(record.get(key))
        accounts.append(row)

    roles = []
    for role in value("roles").get("roles") or []:
        if role.get("inactive") or not _name(role):
            continue
        code = str(role.get("role_code") or "")
        role_en, order = ROLE_NAMES.get(code, (role.get("role") or code, 20))
        roles.append({"name": _name(role), "role_en": role_en, "role_no": role.get("role"), "code": code, "order": order})
    roles.sort(key=lambda r: r["order"])

    web = value("website")
    website = web.get("final_url") or (evidence.get("website") or {}).get("source_url") if web else None
    review = value("reviews")
    rating = None
    if review.get("rating") is not None:
        rating = {"label": "Customer rating", "value": f"{review['rating']}/{review.get('scale') or 5} ({review.get('review_count') or 0} reviews)"}
    elif review.get("score") is not None:
        rating = {"label": "Directory profile score (not a customer rating)", "value": f"{review['score']}/{review.get('scale') or 100}"}

    view: dict[str, Any] = {
        "org": org,
        "org_display": org_display(org),
        "name": name,
        "search_key": fold(f"{name} {org} {live.get('activity') or ''} {(profile.get('municipality') or '')}"),
        "legal_form": profile.get("legal_form"),
        "municipality": (profile.get("municipality") or "").title() or None,
        "industry": profile.get("industry_label"),
        "nace": profile.get("industry_code"),
        "founded": live.get("founded"),
        "employees": profile.get("employees"),
        "website": website,
        "social": [{"platform": s.get("platform"), "url": s.get("url")} for s in (web.get("social_links") or []) if s.get("url") and s.get("platform")],
        "rating": rating,
        "locations": len(value("locations").get("locations") or []) if value("locations") else None,
        "accounts": accounts,
        "latest": accounts[0] if accounts else None,
        "roles": roles,
        "brreg_url": f"https://virksomhet.brreg.no/nb/oppslag/enheter/{org}",
    }

    claims = []
    for claim in (profile["synthesis"].get("claims") or {}).values():
        family = claim.get("family")
        label, order = FAMILIES.get(family, (family, 99))
        status = claim.get("status")
        claims.append({
            "id": claim.get("claim_id"),
            "family": family,
            "label": label,
            "order": order,
            "status": status,
            "text": STATUS_SUFFIX.sub("", claim.get("fact_summary") or "").strip() or None,
            "retrieved": day(claim.get("retrieved_at")),
            "retrieved_at": claim.get("retrieved_at") or None,
            "sha256": claim.get("content_sha256") or None if status == "available" else None,
            "recorded": _recorded(family, profile, view) if status == "available" else [],
            **_source(family, claim, org, website),
        })
    claims.sort(key=lambda c: c["order"])
    view["claims"] = claims
    view["checks_found"] = sum(c["status"] == "available" for c in claims if c["family"] != "refresh_changes")
    view["checks_total"] = sum(c["family"] != "refresh_changes" for c in claims)

    labels = {c["id"]: c["label"] for c in claims}
    sections = profile["synthesis"].get("sections") or {}
    summary = []
    for key, heading in SUMMARY_SECTIONS:
        text = (sections.get(key) or {}).get("text")
        if not text:
            continue
        ids = list(dict.fromkeys(CLAIM_TOKEN.findall(text)))
        text = CLAIM_TOKEN.sub("", text).strip()
        echo = f"{name} ({org}) is a "  # the header already shows name and number
        if text.startswith(echo):
            text = "A " + text[len(echo):]
        summary.append({"heading": heading, "text": text, "claim_ids": ids, "chips": [labels.get(i, i) for i in ids]})
    view["summary"] = summary
    view["snapshot"] = day((envelope.get("run") or {}).get("completed_at") or envelope.get("completed_at"))
    return view


def _sql_text(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _columns(r: dict[str, Any]) -> dict[str, Any]:
    """The table's columns for one record: search fields beside the full JSONB record."""
    return {"org": r["org"], "name": r["name"], "search_key": r["search_key"], "municipality": r["municipality"],
            "latest_revenue": (r["latest"] or {}).get("revenue"), "record": json.dumps(r, ensure_ascii=False)}


def write_csv(records: list[dict[str, Any]], path: Path) -> None:
    """Rows for the Supabase dashboard's CSV import; an empty cell is NULL."""
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=["org", "name", "search_key", "municipality", "latest_revenue", "record"])
        writer.writeheader()
        for r in records:
            writer.writerow({k: "" if v is None else v for k, v in _columns(r).items()})


def write_sql(records: list[dict[str, Any]], path: Path) -> None:
    """A read-only-for-everyone `companies` table: org primary key, search columns, full record as JSONB."""
    lines = [
        "create table if not exists public.companies (",
        "  org text primary key,",
        "  name text not null,",
        "  search_key text not null,",
        "  municipality text,",
        "  latest_revenue numeric,",
        "  record jsonb not null",
        ");",
        "alter table public.companies enable row level security;",
        "drop policy if exists \"companies are public\" on public.companies;",
        "create policy \"companies are public\" on public.companies for select using (true);",
    ]
    for r in records:
        c = _columns(r)
        lines.append(
            "insert into public.companies (org, name, search_key, municipality, latest_revenue, record) values ("
            f"{_sql_text(c['org'])}, {_sql_text(c['name'])}, {_sql_text(c['search_key'])}, "
            f"{_sql_text(c['municipality']) if c['municipality'] else 'null'}, {c['latest_revenue'] if c['latest_revenue'] is not None else 'null'}, "
            f"{_sql_text(c['record'])}::jsonb) on conflict (org) do update set name = excluded.name, search_key = excluded.search_key, "
            "municipality = excluded.municipality, latest_revenue = excluded.latest_revenue, record = excluded.record;"
        )
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__, file=sys.stderr)
        return 2
    source, out_dir = Path(argv[1]), Path(argv[2])
    out_dir.mkdir(parents=True, exist_ok=True)
    records = [company_record(json.loads(line)) for line in source.open(encoding="utf-8") if line.strip()]
    records.sort(key=lambda r: r["name"])
    (out_dir / "companies.json").write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
    write_sql(records, out_dir / "companies.sql")
    write_csv(records, out_dir / "companies.csv")
    print(f"{len(records)} companies -> {out_dir}/companies.json, companies.sql, companies.csv")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
