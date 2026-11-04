"""Export Signalpost envelopes as display-ready company records for the public search & provenance site.

Usage:
    uv run python scripts/export_site_data.py ENVELOPES.jsonl OUT_DIR

Writes OUT_DIR/companies.json (one object per company), OUT_DIR/companies.sql (a `companies`
table with a JSONB record, readable by anyone, plus one upsert per company) and OUT_DIR/companies.csv
(the same rows, for the Supabase dashboard's CSV import). Claims (status, source, hash) are rebuilt
from each envelope's stored evidence with the current synthesis code, so the export needs no network.
Each claim's text is a plain-language sentence written from the same structured values, and the summary
is those sentences, each with its own source. Every value is precomputed for display: the site formats
nothing and never fills a gap. A check that found nothing says where we looked and carries no source
link; a website check on a company with no verified website is "not_checked", not "not_found".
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

STATUS_SUFFIX = re.compile(r"\s*\(status: [a-z_]+\)")

# Claim family -> (chip label shown on the site, order on the page).
FAMILIES = {
    "official_identity": ("Registry", 1),
    "financials": ("Accounts", 2),
    "roles": ("Roles", 3),
    "locations": ("Locations", 4),
    "verified_website": ("Website", 5),
    "workforce_jobs": ("Workforce & hiring", 6),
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

# Summary heading -> the claim families whose sentences it shows (found claims only).
SUMMARY_SECTIONS = (("What it does", ("official_identity", "verified_website")), ("Latest numbers", ("financials",)),
                    ("Leadership", ("roles",)), ("Workforce & hiring", ("workforce_jobs",)))

LEGAL_FORMS = {
    "AS": "A private limited company (AS)", "ASA": "A public limited company (ASA)", "ENK": "A sole proprietorship (ENK)",
    "NUF": "A Norwegian branch of a foreign company (NUF)", "ANS": "A general partnership (ANS)",
    "DA": "A partnership with shared liability (DA)", "SA": "A cooperative (SA)", "STI": "A foundation (STI)",
    "FLI": "An association (FLI)", "BRL": "A housing cooperative (BRL)", "ESEK": "A condominium (ESEK)",
    "SAM": "A co-ownership (SAM)", "VPFO": "A securities fund (VPFO)",
}
PLATFORMS = {"facebook": "Facebook", "instagram": "Instagram", "linkedin": "LinkedIn", "youtube": "YouTube", "x": "X", "twitter": "X", "tiktok": "TikTok"}
ISO_DATE = re.compile(r"\b\d{4}-\d{2}-\d{2}\b")
PLURAL = re.compile(r"\b(\d[\d,]*)([^\d()]*?)\(s\)")
BILLIONS = re.compile(r"(\d{1,3}(?:,\d{3})+\.\d{2}) M([A-Z]{3})")
NEGATIVE_SHARE = re.compile(r" \([−-]\d+% of assets\)")
URL_IN_BRACKETS = re.compile(r" \(https?://[^)\s]+\)")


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
    if value >= 1_000_000_000:
        return f"{sign}{value / 1_000_000_000:,.2f} B{currency}"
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
        "news_activity": f"Checked the company website ({site_host}) for news articles and press releases." if site_host else "No verified website to check for news.",
    }.get(family, "Checked the Brønnøysund registers.")
    return {"publisher": None, "verify_url": None, "raw_url": None, "looked_at": looked}


def _recorded(family: str, profile: dict[str, Any], view: dict[str, Any]) -> list[list[str]]:
    """What we read from the source, as label/value pairs for the source panel."""
    live = (profile["evidence"].get("registry_live") or {}).get("value") or {}
    if family == "official_identity":
        address = live.get("business_address") or {}
        pairs = [["Name", view["name"]], ["Organisation number", view["org_display"]], ["Legal form", live.get("legal_form")],
                 ["Founded", view["founded"]], ["Business address", ", ".join(filter(None, [" ".join(address.get("adresse") or []), address.get("postnummer"), address.get("poststed")]))],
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
    elif family == "workforce_jobs":
        jobs = _value(profile, "jobs")
        if jobs.get("has_openings") and jobs.get("source") == "verified_careers_page":  # one page, no vacancy count
            pairs = [["Open positions", "Listed on its careers page"], ["Careers page", jobs.get("career_url")]]
        elif jobs.get("has_openings"):
            count = jobs.get("posting_count") or len(jobs.get("postings") or [])
            pairs = [["Open job postings", count or "Listed"], ["Careers page", jobs.get("career_url")]]
            pairs += [["Posting", p.get("title")] for p in (jobs.get("postings") or [])[:3]]
        elif jobs.get("source") == "verified_site_workforce_statement" and jobs.get("statement"):
            pairs = [["Website says", f"“{jobs['statement']}”"], ["Open job postings", "None found"]]
        else:
            pairs = [["Registered employees", jobs.get("workforce_count")]]
    elif family == "news_activity":
        news = _value(profile, "news")
        articles = news.get("articles") or []
        pairs = [["Articles found", news.get("article_count") or len(articles)]]
        pairs += [["Headline", a.get("headline") or a.get("title")] for a in articles[:3]]
    else:
        pairs = []
    return [[label, str(value)] for label, value in pairs if value not in (None, "")]


def _value(profile: dict[str, Any], key: str) -> dict[str, Any]:
    record = profile["evidence"].get(key) or {}
    return (record.get("value") or {}) if record.get("status") == "available" else {}


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else f"{', '.join(items[:-1])} and {items[-1]}"


def tidy(text: str) -> str:
    """Readable form of an agent sentence: 11 Jun 2008, "2 members", 9.47 BNOK, no bracketed URLs."""
    text = ISO_DATE.sub(lambda m: day(m[0]) or m[0], text)
    text = PLURAL.sub(lambda m: m[1] + m[2] + ("" if m[1] == "1" else "s"), text)
    text = BILLIONS.sub(lambda m: f"{float(m[1].replace(',', '')) / 1000:,.2f} B{m[2]}", text)
    text = URL_IN_BRACKETS.sub("", NEGATIVE_SHARE.sub("", text))
    return text if text.endswith((".", "”", "'")) else text + "."


def _sentence(family: str, status: str, agent_text: str, profile: dict[str, Any], view: dict[str, Any]) -> tuple[str, str]:
    """(status, one plain sentence) for a claim, written from the same values the agent read."""
    site = _host(view["website"])
    if family in ("workforce_jobs", "news_activity") and status != "available" and not site:
        return "not_checked", "Not checked: no verified website."
    if status != "available":
        return status, {
            "verified_website": "No website could be confirmed as this company's.",
            "workforce_jobs": "No job postings or headcount found on its website.",
            "news_activity": "No news articles found on its website.",
            "ratings_reviews": "No customer reviews or directory rating found.",
        }.get(family) or tidy(agent_text)
    if family == "official_identity":
        form = view["legal_form"]
        lead = LEGAL_FORMS.get(form or "", f"A Norwegian {form}" if form else "A Norwegian organisation")
        lead += "".join(filter(None, [view["municipality"] and f" in {view['municipality']}", view["founded"] and f", founded {view['founded']}"])) + "."
        activity = (((profile["evidence"].get("registry_live") or {}).get("value") or {}).get("activity") or "").strip().rstrip(".")
        if len(activity) > 140:  # the full text is in the source panel's recorded values
            activity = activity[:140].rsplit(" ", 1)[0].rstrip(",;") + "…"
        extra = [activity and f"Registered activity: “{activity}”.", view["industry"] and f"Industry: {view['industry']} (NACE {view['nace']})."]
        return status, " ".join([lead, *filter(None, extra)])
    if family == "financials":
        text = tidy(agent_text).replace("; revenue ", ". Revenue ", 1).replace("; ", " and ")
        return status, text
    if family == "roles":
        first = lambda code: next((r["name"] for r in view["roles"] if r["code"] == code), None)  # noqa: E731
        ceo, chair, owner = first("DAGL"), first("LEDE"), first("INNH")
        members = len({r["name"] for r in view["roles"] if r["code"] == "MEDL"} - {chair})
        parts = [f"{ceo} is CEO and board chair." if ceo and ceo == chair else None,
                 f"CEO: {ceo}." if ceo and ceo != chair else None, f"Board chair: {chair}." if chair and ceo != chair else None,
                 f"Owner: {owner}." if owner and not (ceo or chair) else None,
                 members and f"{_plural(members, 'other board member' if chair else 'board member')}."]
        return status, " ".join(filter(None, parts)) or tidy(agent_text)
    if family == "locations":
        n = view["locations"] or 0
        return status, f"{_plural(n, 'registered business location')} ({'sub-unit' if n == 1 else 'sub-units'})." if n else "No separate business locations (sub-units) registered."
    if family == "verified_website":
        names = list(dict.fromkeys(PLATFORMS.get(s["platform"], s["platform"].title()) for s in view["social"]))
        host = (site or "").removeprefix("www.")
        return status, f"Verified website: {host}" + (f", with {_and(names)} linked from it." if names else ".")
    if family == "workforce_jobs":
        jobs = _value(profile, "jobs")
        count = jobs.get("posting_count") or len(jobs.get("postings") or [])
        if jobs.get("has_openings") and jobs.get("source") == "verified_careers_page":
            return status, "Its careers page lists open positions."
        if jobs.get("has_openings"):
            return status, f"{_plural(count, 'open job posting')} on its website." if count else "Its careers page lists open positions."
        if jobs.get("source") == "verified_site_workforce_statement" and jobs.get("statement"):
            return status, f"Its website says “{jobs['statement']}”; no open job postings found."
        if jobs.get("workforce_count") is not None:
            tail = "; no open job postings found on its website." if site else "; job postings not checked (no verified website)."
            return status, f"{_plural(jobs['workforce_count'], 'registered employee')} in the Brønnøysund register{tail}"
    if family == "news_activity":
        news = _value(profile, "news")
        articles = news.get("articles") or []
        if articles:
            n = news.get("article_count") or len(articles)
            title = str(articles[0].get("headline") or articles[0].get("title") or "Company update")
            return status, (f"1 news article on its website: “{title}”." if n == 1  # often undated: no "recent"
                            else f"{n} news articles on its website, including “{title}”.")
    return status, tidy(agent_text)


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
        "founded": day(live.get("founded")),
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
        status, text = _sentence(family, claim.get("status"), STATUS_SUFFIX.sub("", claim.get("fact_summary") or "").strip(), profile, view)
        claims.append({
            "id": claim.get("claim_id"),
            "family": family,
            "label": label,
            "order": order,
            "status": status,
            "text": text or None,
            "retrieved": day(claim.get("retrieved_at")),
            "retrieved_at": claim.get("retrieved_at") or None,
            "sha256": claim.get("content_sha256") or None if status == "available" else None,
            "recorded": _recorded(family, profile, view) if status == "available" else [],
            **_source(family, {**claim, "status": status}, org, website),
        })
    claims.sort(key=lambda c: c["order"])
    view["claims"] = claims
    view["checks_found"] = sum(c["status"] == "available" for c in claims if c["family"] != "refresh_changes")
    view["checks_total"] = sum(c["family"] != "refresh_changes" for c in claims)

    summary = []
    for heading, families in SUMMARY_SECTIONS:
        sentences = [{"text": c["text"], "claim_id": c["id"], "label": c["label"]}
                     for c in claims if c["family"] in families and c["status"] == "available" and c["text"]]
        if sentences:  # text/claim_ids/chips repeat the sentences for pages that render a section as one paragraph
            summary.append({"heading": heading, "sentences": sentences, "text": " ".join(s["text"] for s in sentences),
                            "claim_ids": [s["claim_id"] for s in sentences], "chips": [s["label"] for s in sentences]})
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
