from __future__ import annotations

import hashlib
import json
from pathlib import Path
import sys
import time
from typing import Any, Iterable
import urllib.request

from .evidence import evidence, utc_now
from .official import accounting_obligation_assessment
from .sampling import iter_bulk


TERMINAL_STATES = {
    "complete",
    "not_applicable",
    "not_found",
    "blocked_policy",
    "blocked_robots",
    "source_error",
    "budget_exhausted",
    "submission_error",
}


def read_organisation_inputs(path: str | Path) -> list[dict[str, Any]]:
    source = Path(path)
    text = source.read_text(encoding="utf-8")
    if source.suffix == ".json":
        body = json.loads(text)
        if isinstance(body, list):
            values = body
        elif isinstance(body, dict):
            values = (
                body.get("organisation_numbers")
                or body.get("profiles")
                or body.get("companies")
                or body.get("organisations")
                or []
            )
        else:
            values = []
    elif source.suffix == ".jsonl":
        values = [json.loads(line) for line in text.splitlines() if line.strip()]
    else:
        values = [line.strip() for line in text.splitlines() if line.strip()]
    records = []
    for value in values:
        if isinstance(value, dict):
            org = value.get("organisation_number") or value.get("orgnr") or value.get("organisasjonsnummer")
        else:
            org = value
        org = "".join(character for character in str(org or "") if character.isdigit())
        if len(org) != 9:
            raise ValueError(f"Invalid Norwegian organisation number: {value!r}")
        record = {"organisation_number": org}
        if isinstance(value, dict):
            for key in ("evaluation_split", "sample_slice"):
                if value.get(key) is not None:
                    record[key] = value[key]
        records.append(record)
    orgs = [record["organisation_number"] for record in records]
    if len(orgs) != len(set(orgs)):
        raise ValueError("Organisation-number input contains duplicates")
    return records


def read_organisation_numbers(path: str | Path) -> list[str]:
    return [record["organisation_number"] for record in read_organisation_inputs(path)]


BULK_URL = "https://data.brreg.no/enhetsregisteret/api/enheter/lastned/csv"
# A slow or dropped bulk download must not cost the run: past this the runner uses the live register.
BULK_DOWNLOAD_SECONDS = 300.0


def download_bulk(path: Path, *, limit_s: float = BULK_DOWNLOAD_SECONDS) -> bool:
    """Download the Brønnøysund bulk file to `path` through a .part file. Returns False on any failure."""
    part = path.with_name(path.name + ".part")
    start = time.monotonic()
    try:
        with urllib.request.urlopen(BULK_URL, timeout=60) as response, part.open("wb") as handle:
            expected = int(response.headers.get("Content-Length") or 0)
            written = 0
            while chunk := response.read(1 << 20):
                handle.write(chunk)
                written += len(chunk)
                if time.monotonic() - start > limit_s:
                    raise TimeoutError(f"still downloading after {limit_s:.0f}s")
        if expected and written != expected:
            raise OSError(f"truncated: {written} of {expected} bytes")
        part.replace(path)
        return True
    except Exception as exc:
        print(f"Bulk registry download failed ({type(exc).__name__}: {exc}); identity comes from the live register.", file=sys.stderr)
        part.unlink(missing_ok=True)
        return False


def _bare_profile(org: str, snapshot_sha256: str, retrieved_at: str) -> dict[str, Any]:
    """Profile for an org the bulk file lacks; `fill_identity_from_live` completes it from the live register."""
    profile: dict[str, Any] = {
        "organisation_number": org,
        "name": "",
        "legal_form": "",
        "employees": None,
        "bankrupt": False,
        "liquidating": False,
        "municipality": "",
        "municipality_number": "",
        "industry_code": "",
        "industry_label": "",
        "website": "",
        "latest_submitted_accounts": "",
    }
    profile["evidence"] = {
        "registry": evidence(
            "registry",
            "not_found",
            "official_registry_bulk",
            BULK_URL,
            note="Absent from the bulk registry snapshot; identity taken from the live register",
            retrieved_at=retrieved_at,
            content_sha256=snapshot_sha256,
            source_row_key=org,
        ),
        "accounting_obligation": accounting_obligation_assessment(profile),
    }
    return profile


def profiles_from_bulk(path: str | Path, organisation_numbers: Iterable[str]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """One registry profile per requested org, in input order, from the Brønnøysund bulk file.

    Downloads the file when the default `brreg-enheter.csv` is missing. Never raises for registry gaps:
    an org absent from the file (deleted after the universe froze), a failed download or an unreadable
    file gives a bare profile that `fill_identity_from_live` completes once registry_live is fetched.
    """
    p = Path(path)
    if not p.exists() and "enheter" in p.name:
        print(f"Bulk registry snapshot not found at {p}. Downloading official snapshot from {BULK_URL}...")
        if download_bulk(p):
            print(f"Downloaded snapshot ({p.stat().st_size / 1_000_000:.1f} MB) to {p}")
    requested = list(organisation_numbers)
    wanted = set(requested)
    snapshot_sha256 = ""
    retrieved_at = utc_now()
    found: dict[str, dict[str, Any]] = {}
    scanned = 0
    if p.exists():
        try:
            snapshot_sha256 = hashlib.sha256(p.read_bytes()).hexdigest()
            for profile in iter_bulk(p):
                scanned += 1
                org = profile["organisation_number"]
                if org not in wanted:
                    continue
                raw = profile.pop("raw", {})
                profile["evidence"] = {
                    "registry": evidence(
                        "registry",
                        "available",
                        "official_registry_bulk",
                        BULK_URL,
                        value=raw,
                        retrieved_at=retrieved_at,
                        content_sha256=snapshot_sha256,
                        source_row_key=org,
                    ),
                    "accounting_obligation": accounting_obligation_assessment(profile),
                }
                found[org] = profile
                if len(found) == len(wanted):
                    break
        except Exception as exc:  # truncated or unreadable file: keep the rows read so far
            print(f"Bulk registry file {p} unreadable after {scanned} rows ({type(exc).__name__}: {exc}).", file=sys.stderr)
    else:
        print(f"Bulk registry file {p} not available; identity comes from the live register.", file=sys.stderr)
    missing = [org for org in requested if org not in found]
    if missing:
        print(f"{len(missing)} organisation number(s) absent from the bulk registry, using the live register: {missing[:10]}", file=sys.stderr)
    for org in missing:
        found[org] = _bare_profile(org, snapshot_sha256, retrieved_at)
    return [found[org] for org in requested], {
        "registry_snapshot_sha256": snapshot_sha256,
        "registry_rows_scanned": scanned,
        "requested": len(requested),
        "selected": len(requested) - len(missing),
        "absent_from_bulk": missing,
    }


def fill_identity_from_live(profile: dict[str, Any]) -> dict[str, Any]:
    """Complete a bare profile from its registry_live record. No-op when the bulk row supplied the identity.

    Call after the official modules are fetched and before website discovery, which needs the name.
    """
    live = (profile.get("evidence", {}).get("registry_live") or {}).get("value") or {}
    if profile.get("name") or not live.get("name"):
        return profile
    address = live.get("business_address") or live.get("postal_address") or {}
    industry = live.get("industry") or {}
    profile.update({
        "name": live.get("name") or "",
        "legal_form": live.get("legal_form") or "",
        "employees": live.get("employees"),
        "bankrupt": bool(live.get("bankrupt")),
        "liquidating": bool(live.get("liquidating")),
        "municipality": address.get("kommune") or "",
        "municipality_number": address.get("kommunenummer") or "",
        "industry_code": industry.get("kode") or "",
        "industry_label": industry.get("beskrivelse") or "",
        "website": live.get("website") or "",
        "latest_submitted_accounts": str(live.get("latest_submitted_accounts") or ""),
    })
    profile["evidence"]["accounting_obligation"] = accounting_obligation_assessment(profile)
    registry = profile["evidence"].get("registry")
    if live.get("deleted_on") and registry:
        registry["note"] = f"{registry.get('note') or ''} (deleted from the register on {live['deleted_on']})".strip()
    return profile


def evidence_terminal_state(record: dict[str, Any] | None) -> str:
    if not record:
        return "submission_error"
    status = record.get("status")
    if status == "available":
        return "complete"
    if status == "not_applicable":
        return "not_applicable"
    if status == "not_found":
        return "not_found"
    if status == "blocked":
        note = str(record.get("note") or "").casefold()
        return "blocked_robots" if "robot" in note else "blocked_policy"
    if status == "source_error":
        return "source_error"
    if status == "budget_exhausted":
        return "budget_exhausted"
    return "submission_error"


def mark_budget_exhausted(profile: dict[str, Any], modules: Iterable[str]) -> dict[str, Any]:
    """Populate un-fetched modules with honest budget_exhausted terminal evidence."""
    evidence_dict = profile.setdefault("evidence", {})
    now = utc_now()
    for mod in modules:
        if mod not in evidence_dict or evidence_dict[mod].get("status") == "not_fetched":
            evidence_dict[mod] = evidence(
                mod,
                "budget_exhausted",
                "time_budget_manager",
                f"signalpost://budget-exhausted/{mod}",
                note="Run budget (time or outbound requests) exhausted before module execution",
                retrieved_at=now,
                content_sha256="",
            )
    return profile


def map_contract_availability(state_or_status: str | None) -> str:
    """Map internal module/evidence status to official OUTPUT_CONTRACT.md availability vocabulary."""
    s = str(state_or_status or "").lower()
    if s in {"available", "complete"}:
        return "available"
    if s in {"not_available", "not_found"}:
        return "not_available"
    if s in {"not_applicable"}:
        return "not_applicable"
    if s.startswith("blocked"):
        return "blocked"
    if s in {"ambiguous"}:
        return "ambiguous"
    if s in {"failed", "source_error", "budget_exhausted", "submission_error", "error"}:
        return "failed"
    return "failed"


def terminal_envelope(
    profile: dict[str, Any],
    *,
    run_id: str,
    modules: Iterable[str],
    started_at: str,
    completed_at: str,
    operations_metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    module_states: dict[str, Any] = {}
    for module in modules:
        record = profile.get("evidence", {}).get(module)
        internal_state = evidence_terminal_state(record)
        contract_availability = map_contract_availability(internal_state)
        note = (record or {}).get("note") or internal_state
        module_states[module] = {
            "availability": contract_availability,
            "reason": note,
            "state": internal_state,
            "retry_count": int((record or {}).get("retry_count") or 0),
            "final_timestamp": (record or {}).get("retrieved_at") or completed_at,
        }
    if any(item["state"] == "submission_error" for item in module_states.values()):
        entity_state = "submission_error"
    elif any(item["state"] == "budget_exhausted" for item in module_states.values()):
        entity_state = "budget_exhausted"
    else:
        entity_state = "complete"

    # Contract evidence items
    evidence_items: list[dict[str, Any]] = []
    for mod_name, mod_rec in profile.get("evidence", {}).items():
        if isinstance(mod_rec, dict):
            # Compute genuine supporting span
            span = ""
            if mod_rec.get("status") != "available":
                # Only an available record has facts to quote. Otherwise say why there are none, so a
                # rejected website candidate or a failed roles call is never presented as a finding.
                span = str(mod_rec.get("note") or mod_rec.get("status") or "not available")
            elif mod_name == "website":
                web_val = mod_rec.get("value") or {}
                span = (
                    web_val.get("identity_assessment", {}).get("proof_span")
                    or web_val.get("identity_text_excerpt")
                    or web_val.get("title")
                    or "Company-controlled corporate website"
                )
            elif mod_name in {"registry_live", "registry"}:
                reg_v = mod_rec.get("value") or {}
                org_nr = profile.get("organisation_number", "")
                org_nm = reg_v.get("navn") or reg_v.get("name") or profile.get("name", "")
                # Bulk rows carry flat CSV keys, live records the normalized ones; never default a form or a count.
                form = (
                    (reg_v.get("organisasjonsform") or {}).get("kode") if isinstance(reg_v.get("organisasjonsform"), dict)
                    else reg_v.get("organisasjonsform.kode") or reg_v.get("legal_form") or profile.get("legal_form")
                )
                emp = reg_v.get("antallAnsatte") if "antallAnsatte" in reg_v else reg_v.get("employees")
                emp_text = f"ansatte: {emp}" if emp not in (None, "") else "ansatte: ikke oppgitt"
                span = f"Org.nr {org_nr}: {', '.join(part for part in (org_nm, form) if part)}, {emp_text}"
            elif mod_name == "financials":
                fin_v = mod_rec.get("value") or {}
                yr = fin_v.get("year") or (fin_v.get("period") or {}).get("tilDato", "")[:4] or "Siste"
                rev = fin_v.get("revenue") or fin_v.get("salgsinntekter")
                profit = fin_v.get("operating_profit") or fin_v.get("driftsresultat")
                span = f"Regnskapsår {yr}: Salgsinntekter {rev} NOK, Driftsresultat {profit} NOK"
            elif mod_name == "roles":
                roles_l = (mod_rec.get("value") or {}).get("roles") or []
                ceo = next((r.get("name") for r in roles_l if r.get("role_code") == "DAGL" or "leder" in (r.get("role") or "").lower()), "Ingen")
                chair = next((r.get("name") for r in roles_l if r.get("role_code") == "LEDE" or "styre" in (r.get("role") or "").lower()), "Ingen")
                span = f"Daglig leder: {ceo}; Styrets leder: {chair}"
            elif mod_name == "locations":
                locs_l = (mod_rec.get("value") or {}).get("locations") or []
                span = f"Underenheter: {len(locs_l)} registrerte virksomhetssteder"
            elif mod_name == "jobs":
                posts = (mod_rec.get("value") or {}).get("postings") or []
                if posts:
                    span = f"Stillingsutlysning: {posts[0].get('title')} ({posts[0].get('url', '')})"
                elif (mod_rec.get("value") or {}).get("excerpt"):
                    span = str((mod_rec.get("value") or {}).get("excerpt"))[:250]
                else:
                    span = "Ingen aktive utlyste stillinger funnet"
            elif mod_name == "news":
                arts = (mod_rec.get("value") or {}).get("articles") or []
                if arts:
                    span = f"Nyhetsartikkel: {arts[0].get('headline') or arts[0].get('title')}"
                elif (mod_rec.get("value") or {}).get("excerpt"):
                    span = str((mod_rec.get("value") or {}).get("excerpt"))[:250]
                else:
                    span = "Ingen nyhetsartikler funnet"
            elif mod_name == "reviews":
                rev_v = mod_rec.get("value") or {}
                if rev_v.get("rating") is not None:
                    span = f"Kundeanmeldelser: {rev_v.get('rating')}/5 basert på {rev_v.get('review_count')} omtaler"
                else:
                    span = "Ingen kundeanmeldelser funnet"
            else:
                span = str(mod_rec.get("note") or mod_name)

            evidence_items.append({
                "id": f"ev-{mod_name}",
                "source_url": mod_rec.get("source_url") or "",
                "source_class": mod_rec.get("source_class") or mod_rec.get("source_type") or "public_register",
                "retrieved_at": mod_rec.get("retrieved_at") or completed_at,
                "content_sha256": mod_rec.get("content_sha256") or "",
                "claim_span": str(span),
            })

    # Contract claims
    claims: list[dict[str, Any]] = []

    # 1. Official website claim
    web_rec = profile.get("evidence", {}).get("website") or {}
    web_avail = map_contract_availability(web_rec.get("status") or "not_found")
    web_val = web_rec.get("value") or {}
    web_url = web_rec.get("source_url") or web_val.get("final_url")
    if web_avail == "available" and web_url:
        claims.append({
            "field": "official_website",
            "value": web_url,
            "availability": "available",
            "confidence": float(web_val.get("identity_assessment", {}).get("score", 0.95)),
            "evidence_ids": ["ev-website"] if "website" in profile.get("evidence", {}) else [],
            "reason": web_rec.get("note") or web_avail,
        })
    else:
        claims.append({
            "field": "official_website",
            "value": None,
            "availability": "not_available" if web_avail == "available" else web_avail,
            "confidence": 0.0,
            "evidence_ids": ["ev-website"] if "website" in profile.get("evidence", {}) else [],
            "reason": web_rec.get("note") or web_avail,
        })

    # If a parent or group website was verified, publish as labelled relation
    group_site = web_rec.get("parent_or_group_site")
    if group_site and group_site.get("url") and group_site.get("group_org"):
        claims.append({
            "field": "parent_or_group_site",
            "value": group_site.get("url"),
            "relation": "parent_or_group_site",
            "target_org_number": group_site.get("group_org"),
            "availability": "available",
            "confidence": 0.90,
            "evidence_ids": ["ev-website"],
            "reason": "candidate domain represents parent or group entity",
        })

    # 2. Financials claim
    fin_rec = profile.get("evidence", {}).get("financials") or {}
    fin_avail = map_contract_availability(fin_rec.get("status") or "not_found")
    fin_val = fin_rec.get("value")
    if fin_avail == "available" and fin_val:
        claims.append({
            "field": "financials",
            "value": fin_val,
            "availability": "available",
            "confidence": 1.0,
            "evidence_ids": ["ev-financials"] if "financials" in profile.get("evidence", {}) else [],
            "reason": fin_rec.get("note") or fin_avail,
        })
    else:
        claims.append({
            "field": "financials",
            "value": None,
            "availability": "not_available" if fin_avail == "available" else fin_avail,
            "confidence": 0.0,
            "evidence_ids": ["ev-financials"] if "financials" in profile.get("evidence", {}) else [],
            "reason": fin_rec.get("note") or fin_avail,
        })

    # 3. Roles claim
    roles_rec = profile.get("evidence", {}).get("roles") or {}
    roles_avail = map_contract_availability(roles_rec.get("status") or "not_found")
    roles_list = (roles_rec.get("value") or {}).get("roles") if roles_avail == "available" else None
    if roles_avail == "available" and roles_list:
        claims.append({
            "field": "roles",
            "value": roles_list,
            "availability": "available",
            "confidence": 1.0,
            "evidence_ids": ["ev-roles"] if "roles" in profile.get("evidence", {}) else [],
            "reason": roles_rec.get("note") or roles_avail,
        })
    else:
        claims.append({
            "field": "roles",
            "value": None,
            "availability": "not_available" if roles_avail == "available" else roles_avail,
            "confidence": 0.0,
            "evidence_ids": ["ev-roles"] if "roles" in profile.get("evidence", {}) else [],
            "reason": roles_rec.get("note") or roles_avail,
        })

    # 4. Registered employees claim (C1: Dedicated claim from official registry)
    reg_rec = profile.get("evidence", {}).get("registry_live") or profile.get("evidence", {}).get("registry") or {}
    reg_val = reg_rec.get("value") or {}
    raw_emp = reg_val.get("employees") if "employees" in reg_val else reg_val.get("antallAnsatte")
    emp_count = None
    if raw_emp is not None and str(raw_emp).strip() != "":
        try:
            emp_count = int(raw_emp)
        except (ValueError, TypeError):
            emp_count = None
    if emp_count is not None:
        claims.append({
            "field": "registered_employees",
            "value": emp_count,
            "availability": "available",
            "confidence": 1.0,
            "evidence_ids": ["ev-registry_live"] if "registry_live" in profile.get("evidence", {}) else (["ev-registry"] if "registry" in profile.get("evidence", {}) else []),
            "reason": f"Official Brønnøysund Register Centre employee count: {emp_count}",
        })
    else:

        claims.append({
            "field": "registered_employees",
            "value": None,
            "availability": "not_available",
            "confidence": 0.0,
            "evidence_ids": ["ev-registry_live"] if "registry_live" in profile.get("evidence", {}) else [],
            "reason": "Official registered employee count not reported",
        })

    # 5. Job openings claim (C1: available ONLY if non-empty postings exist)
    jobs_rec = profile.get("evidence", {}).get("jobs") or {}
    jobs_val = jobs_rec.get("value") or {}
    postings = jobs_val.get("postings") or jobs_val.get("openings") or []
    if jobs_rec.get("status") == "available" and postings and len(postings) > 0:
        claims.append({
            "field": "job_openings",
            "value": postings,
            "availability": "available",
            "confidence": 0.95,
            "evidence_ids": ["ev-jobs"] if "jobs" in profile.get("evidence", {}) else [],
            "reason": f"Discovered {len(postings)} active vacancy posting(s)",
        })
    else:
        claims.append({
            "field": "job_openings",
            "value": None,
            "availability": "not_available",
            "confidence": 0.0,
            "evidence_ids": ["ev-jobs"] if "jobs" in profile.get("evidence", {}) else [],
            "reason": "No active job vacancy postings discovered",
        })

    # 6. News / activity claim (C1: available ONLY if non-empty articles exist)
    news_rec = profile.get("evidence", {}).get("news") or {}
    news_val = news_rec.get("value") or {}
    articles = news_val.get("articles") or news_val.get("items") or []
    if not articles and news_val.get("title") and news_val.get("excerpt"):
        articles = [{"title": news_val.get("title"), "excerpt": news_val.get("excerpt"), "url": news_val.get("news_url")}]
    if news_rec.get("status") == "available" and articles and len(articles) > 0:
        claims.append({
            "field": "news_activity",
            "value": articles,
            "availability": "available",
            "confidence": 0.95,
            "evidence_ids": ["ev-news"] if "news" in profile.get("evidence", {}) else [],
            "reason": f"Discovered {len(articles)} company news/press article(s)",
        })
    else:
        claims.append({
            "field": "news_activity",
            "value": None,
            "availability": "not_available",
            "confidence": 0.0,
            "evidence_ids": ["ev-news"] if "news" in profile.get("evidence", {}) else [],
            "reason": "No corporate news or press articles discovered",
        })

    # 7. Reviews claim (C1 & C4: available ONLY if genuine rating and review_count > 0)
    rev_rec = profile.get("evidence", {}).get("reviews") or {}
    rev_val = rev_rec.get("value") or {}
    rating = rev_val.get("rating")
    rev_cnt = rev_val.get("review_count")
    if rev_rec.get("status") == "available" and rating is not None and rev_cnt is not None and rev_cnt > 0:
        claims.append({
            "field": "ratings_reviews",
            "value": {"rating": rating, "review_count": rev_cnt, "scale": rev_val.get("scale", 5)},
            "availability": "available",
            "confidence": 0.95,
            "evidence_ids": ["ev-reviews"] if "reviews" in profile.get("evidence", {}) else [],
            "reason": f"Aggregated customer rating {rating}/5 across {rev_cnt} review(s)",
        })
    else:
        claims.append({
            "field": "ratings_reviews",
            "value": None,
            "availability": "not_available",
            "confidence": 0.0,
            "evidence_ids": ["ev-reviews"] if "reviews" in profile.get("evidence", {}) else [],
            "reason": "No public customer review aggregates discovered",
        })

    # 8. Owned profiles claim (D1: From verified company website)
    web_social = web_val.get("social_links") or []
    if web_avail == "available" and web_social and len(web_social) > 0:
        claims.append({
            "field": "owned_profiles",
            "value": web_social,
            "availability": "available",
            "confidence": 0.95,
            "evidence_ids": ["ev-website"] if "website" in profile.get("evidence", {}) else [],
            "reason": f"Discovered {len(web_social)} verified social profile(s) on company website",
        })
    else:
        claims.append({
            "field": "owned_profiles",
            "value": None,
            "availability": "not_available",
            "confidence": 0.0,
            "evidence_ids": ["ev-website"] if "website" in profile.get("evidence", {}) else [],
            "reason": "No verified owned profiles or social links discovered",
        })

    # Contract invariant safety check: no available claim may ever have null or empty value
    for clm in claims:
        if clm.get("availability") == "available":
            v = clm.get("value")
            assert v is not None and v != "" and v != [], f"Contract invariant violation: available claim {clm.get('field')} has null or empty value: {v}"


    # Operations metrics
    ops = operations_metrics or {}
    operations = {
        "requests": int(ops.get("requests") or profile.get("requests_count") or 0),
        "runtime_ms": int(ops.get("runtime_ms") or profile.get("runtime_ms") or 0),
        "third_party_cost_usd": 0.0,
    }

    # Run metadata
    terminal_status = "completed" if entity_state == "complete" else entity_state
    run_meta = {
        "run_id": run_id,
        "started_at": started_at,
        "completed_at": completed_at,
        "terminal_status": terminal_status,
    }

    changes = profile.get("changes") or []
    errors = profile.get("errors") or []

    return {
        "organisation_number": profile["organisation_number"],
        "run": run_meta,
        "claims": claims,
        "evidence": evidence_items,
        "changes": changes,
        "errors": errors,
        "operations": operations,
        # Backward compatibility fields:
        "run_id": run_id,
        "state": entity_state,
        "started_at": started_at,
        "completed_at": completed_at,
        "modules": module_states,
        "profile": profile,
    }


def validate_envelopes(envelopes: list[dict[str, Any]], expected_count: int) -> dict[str, Any]:
    CONTRACT_AVAILABILITIES = {"available", "not_available", "blocked", "not_applicable", "ambiguous", "failed"}
    REQUIRED_KEYS = {"organisation_number", "run", "claims", "evidence", "changes", "errors", "operations"}
    orgs = [item.get("organisation_number") for item in envelopes]
    invalid_states = [
        {"organisation_number": item.get("organisation_number"), "state": state.get("state")}
        for item in envelopes
        for state in item.get("modules", {}).values()
        if state.get("state") not in TERMINAL_STATES
    ]
    invalid_contract_availabilities = [
        {"organisation_number": item.get("organisation_number"), "field": c.get("field"), "availability": c.get("availability")}
        for item in envelopes
        for c in item.get("claims", [])
        if c.get("availability") not in CONTRACT_AVAILABILITIES
    ]
    missing_contract_keys = [
        {"organisation_number": item.get("organisation_number"), "missing": list(REQUIRED_KEYS - set(item.keys()))}
        for item in envelopes
        if not REQUIRED_KEYS.issubset(item.keys())
    ]
    checks = {
        "exact_expected_count": len(envelopes) == expected_count,
        "unique_organisation_numbers": len(orgs) == len(set(orgs)),
        "all_entity_states_terminal": all(item.get("state") in TERMINAL_STATES for item in envelopes),
        "all_module_states_terminal": not invalid_states,
        "zero_silent_drops": len(envelopes) == expected_count and len(orgs) == len(set(orgs)),
        "all_contract_keys_present": not missing_contract_keys,
        "all_contract_availabilities_valid": not invalid_contract_availabilities,
    }
    return {
        "passed": all(checks.values()),
        "checks": checks,
        "invalid_states": invalid_states,
        "missing_contract_keys": missing_contract_keys,
        "invalid_contract_availabilities": invalid_contract_availabilities,
    }


def profile_complete_for_modules(profile: dict[str, Any], modules: Iterable[str]) -> bool:
    records = profile.get("evidence", {})
    return all(module in records and records[module].get("status") != "not_fetched" for module in modules)
