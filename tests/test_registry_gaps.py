"""Registry gaps must never stop a run: every input still gets one terminal envelope."""

from __future__ import annotations

import gzip
import importlib.util
import json
from pathlib import Path
from typing import Any

from norway_company_agent import batch
from norway_company_agent.evidence import evidence


def _load_runner() -> Any:
    # Load the real runner by path: a root-level signalpost/ shim can shadow the src package.
    spec = importlib.util.spec_from_file_location("signalpost_runner", Path(__file__).parents[1] / "src" / "signalpost" / "run.py")
    run = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run)
    return run


def test_company_deleted_after_the_snapshot_gets_identity_from_the_live_register(monkeypatch, tmp_path) -> None:
    run = _load_runner()
    bulk = tmp_path / "brreg-enheter.csv"
    with gzip.open(bulk, "wt", encoding="utf-8") as handle:
        handle.write('"organisasjonsnummer","navn","organisasjonsform.kode"\n"111111111","KEPT AS","AS"\n')
    deleted = evidence(
        "registry_live", "available", "official_registry_live", "https://data.brreg.no/enhetsregisteret/api/enheter/222222222",
        value={"name": "SLETTET AS", "legal_form": "AS", "deleted_on": "2026-10-01"},
    )
    monkeypatch.setattr(run, "fetch_official_modules", lambda org, modules: ({"registry_live": deleted} if org == "222222222" else {}, []))
    source = tmp_path / "in.jsonl"
    source.write_text("".join(json.dumps({"organisation_number": org}) + "\n" for org in ("111111111", "222222222")))

    run.run_batch(source, tmp_path / "out.jsonl", bulk_path=bulk, modules=["registry", "registry_live"], checkpoint_file=tmp_path / "cp.jsonl")

    envelopes = [json.loads(line) for line in (tmp_path / "out.jsonl").read_text().splitlines()]
    assert [item["organisation_number"] for item in envelopes] == ["111111111", "222222222"]
    rows = {row["organisation_number"]: row for row in map(json.loads, (tmp_path / "cp.jsonl").read_text().splitlines())}
    assert rows["222222222"]["name"] == "SLETTET AS"
    assert rows["222222222"]["evidence"]["registry"]["status"] == "not_found"
    assert "2026-10-01" in rows["222222222"]["evidence"]["registry"]["note"]
    assert envelopes[1]["modules"]["registry"]["availability"] == "not_available"


def test_an_uncompressed_snapshot_is_read_like_the_gzip_download(tmp_path) -> None:
    bulk = tmp_path / "snapshot.csv"
    bulk.write_text('"organisasjonsnummer","navn","organisasjonsform.kode"\n"111111111","KEPT AS","AS"\n', encoding="utf-8")

    profiles, meta = batch.profiles_from_bulk(bulk, ["111111111"])

    assert profiles[0]["name"] == "KEPT AS"
    assert meta["absent_from_bulk"] == []


def test_failed_bulk_download_leaves_no_partial_file_and_falls_back_to_the_live_register(monkeypatch, tmp_path) -> None:
    def dropped(*args: Any, **kwargs: Any) -> Any:
        raise OSError("connection reset")

    monkeypatch.setattr(batch.urllib.request, "urlopen", dropped)
    target = tmp_path / "brreg-enheter.csv"

    profiles, meta = batch.profiles_from_bulk(target, ["123456789"])

    assert profiles[0]["organisation_number"] == "123456789"
    assert profiles[0]["evidence"]["registry"]["status"] == "not_found"
    assert meta["absent_from_bulk"] == ["123456789"]
    assert list(tmp_path.iterdir()) == []
