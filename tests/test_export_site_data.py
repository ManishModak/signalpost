"""Tests for scripts/export_site_data.py: display-ready company records for the public site."""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

from scripts.export_site_data import company_record, write_sql  # noqa: E402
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
