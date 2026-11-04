"""Tests for scripts/export_site_data.py: display-ready company records for the public site."""

from __future__ import annotations

import csv
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.export_site_data import company_record, money_short, tidy, write_csv, write_sql  # noqa: E402
from test_synthesis_and_viewer import _make_sample_profile  # noqa: E402


def _record(full: bool = True) -> dict:
    profile = _make_sample_profile(full=full)
    profile["evidence"]["roles"]["value"]["roles"].append({"role_code": "REGN", "role": "Regnskapsfører", "name": ["BAUTA REGNSKAP AS"]})
    profile["evidence"]["news"]["source_url"] = "https://data.brreg.no/enhetsregisteret/api/enheter"
    return company_record({"profile": profile, "run": {"completed_at": "2026-11-03T08:00:00Z"}})


def test_summary_has_no_claim_tokens_or_name_echo_and_names_its_sources() -> None:
    record = _record()
    assert record["summary"]
    for line in record["summary"]:
        assert "CLM-" not in line["text"] and not line["text"].startswith(record["name"])
        assert line["chips"] and len(line["chips"]) == len(line["claim_ids"])


def test_a_check_that_found_nothing_says_where_we_looked_and_links_nowhere() -> None:
    news = next(c for c in _record()["claims"] if c["family"] == "news_activity")
    assert news["status"] == "not_found"
    assert news["verify_url"] is None and news["raw_url"] is None and news["sha256"] is None
    assert news["looked_at"].startswith("Checked the company website (www.arkjv.no)")


def test_registry_facts_point_people_to_the_readable_brreg_page_and_keep_the_raw_source() -> None:
    accounts = next(c for c in _record()["claims"] if c["family"] == "financials")
    assert accounts["verify_url"] == "https://virksomhet.brreg.no/nb/oppslag/enheter/985589003"
    assert accounts["raw_url"].startswith("https://data.brreg.no/")
    assert accounts["publisher"].startswith("Brønnøysund Register Centre")


def test_role_names_are_strings_and_missing_numbers_stay_missing() -> None:
    record = _record()
    assert {"name": "BAUTA REGNSKAP AS", "role_en": "Accountant"}.items() <= next(r for r in record["roles"] if r["code"] == "REGN").items()
    sparse = _record(full=False)
    assert sparse["website"] is None and sparse["rating"] is None
    for row in sparse["accounts"]:
        assert all((row[k] is None) == (row[f"{k}_short"] is None) for k in ("revenue", "equity"))


def test_sql_escapes_quotes_and_keeps_the_record_as_json(tmp_path) -> None:
    record = _record()
    record["name"] = "O'Brien AS"
    write_sql([record], tmp_path / "c.sql")
    sql = (tmp_path / "c.sql").read_text()
    assert "'O''Brien AS'" in sql
    payload = sql.split(", '", 5)[-1].rsplit("'::jsonb", 1)[0].replace("''", "'")
    assert json.loads(payload)["org"] == "985589003"


def test_accounts_filed_in_another_currency_keep_that_currency() -> None:
    profile = _make_sample_profile(full=True)
    record0 = profile["evidence"]["financials"]["value"]["records"][0]
    record0.update(revenue=60_780_000.0, currency="USD")
    latest = company_record({"profile": profile})["latest"]
    assert latest["currency"] == "USD" and latest["revenue_short"] == "60.78 MUSD"


def test_upsert_refreshes_the_search_columns_and_csv_has_the_same_rows(tmp_path) -> None:
    record = _record()
    write_sql([record], tmp_path / "c.sql")
    assert "search_key = excluded.search_key" in (tmp_path / "c.sql").read_text()
    assert "latest_revenue = excluded.latest_revenue" in (tmp_path / "c.sql").read_text()
    write_csv([record], tmp_path / "c.csv")
    rows = list(csv.DictReader((tmp_path / "c.csv").open(encoding="utf-8")))
    assert rows[0]["org"] == "985589003" and json.loads(rows[0]["record"])["name"] == record["name"]


def test_summary_is_one_cited_sentence_per_found_claim() -> None:
    record = _record()
    sentences = [s for line in record["summary"] for s in line["sentences"]]
    claims = {c["id"]: c for c in record["claims"]}
    assert [s["label"] for s in sentences] == ["Registry", "Website", "Accounts", "Roles", "Workforce & hiring"]
    assert all(claims[s["claim_id"]]["status"] == "available" and claims[s["claim_id"]]["text"] == s["text"] for s in sentences)
    assert claims["CLM-ROL-01"]["text"] == "Jon Vikøren is CEO and board chair."
    assert claims["CLM-WEB-01"]["text"] == "Verified website: arkjv.no, with LinkedIn linked from it."


def test_agent_sentences_read_as_prose() -> None:
    text = "founded 2008-06-11; 1 other board member(s), 14 review(s), revenue 9,470.76 MNOK, equity −1.2 MNOK (-353% of assets) (https://x.no/a)"
    assert tidy(text) == "founded 11 Jun 2008; 1 other board member, 14 reviews, revenue 9.47 BNOK, equity −1.2 MNOK."
    assert money_short(9_470_760_000) == "9.47 BNOK"


def test_website_checks_without_a_verified_website_are_not_checked_rather_than_not_found() -> None:
    claims = {c["family"]: c for c in _record(full=False)["claims"]}
    for family in ("workforce_jobs", "news_activity"):
        assert claims[family]["status"] == "not_checked" and claims[family]["text"] == "Not checked: no verified website."
        assert claims[family]["looked_at"].startswith("No verified website")
    assert claims["verified_website"]["status"] == "not_found"


def test_found_news_and_hiring_record_what_was_read() -> None:
    profile = _make_sample_profile(full=True)
    profile["evidence"]["news"].update(status="available", source_url="https://www.arkjv.no/nyheter",
                                       value={"article_count": 1, "articles": [{"headline": "Ny barnehage i Sogndal"}]})
    claims = {c["family"]: c for c in company_record({"profile": profile})["claims"]}
    assert claims["news_activity"]["text"] == "1 news article on its website: “Ny barnehage i Sogndal”."
    assert ["Headline", "Ny barnehage i Sogndal"] in claims["news_activity"]["recorded"]
    assert claims["workforce_jobs"]["text"] == "1 open job posting on its website."
    assert ["Posting", "Arkitekt"] in claims["workforce_jobs"]["recorded"]


def test_a_careers_page_is_not_counted_as_postings_and_the_chair_is_not_another_member() -> None:
    profile = _make_sample_profile(full=True)
    profile["evidence"]["jobs"]["value"].update(source="verified_careers_page", postings=[{"title": "Karriere"}], posting_count=None)
    profile["evidence"]["roles"]["value"]["roles"] += [{"role_code": "MEDL", "role": "Styremedlem", "name": "Jon Vikøren"},
                                                       {"role_code": "MEDL", "role": "Styremedlem", "name": "Kari Nordmann"}]
    claims = {c["family"]: c for c in company_record({"profile": profile})["claims"]}
    assert claims["workforce_jobs"]["text"] == "Its careers page lists open positions."
    assert ["Open positions", "Listed on its careers page"] in claims["workforce_jobs"]["recorded"]
    assert claims["roles"]["text"] == "Jon Vikøren is CEO and board chair. 1 other board member."
