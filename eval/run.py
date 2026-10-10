"""Signalpost evaluation runner and competition scorer.

Usage:
    uv run python -m eval.run --set dev
    uv run python -m eval.run --set holdout
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT))

from norway_company_agent.batch import (
    fill_identity_from_live,
    mark_budget_exhausted,
    profile_complete_for_modules,
    profiles_from_bulk,
    read_organisation_inputs,
    terminal_envelope,
    validate_envelopes,
)
from norway_company_agent.evidence import utc_now

from norway_company_agent.identity import apply_website_identity_gate
from norway_company_agent.jobs import fetch_company_jobs
from norway_company_agent.news import fetch_company_news
from norway_company_agent.official import fetch_official_modules
from norway_company_agent.reviews import fetch_company_reviews
from norway_company_agent.synthesis import synthesize_company_profile
from norway_company_agent.viewer import generate_html_viewer
from norway_company_agent.website import fetch_company_website, fetch_website

from eval.scorer import (
    calculate_per_family_coverage,
    compute_competition_proxy_score,
    evaluate_synthesis,
    evaluate_ux,
)


def write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".tmp")
    with temp.open("w", encoding="utf-8") as handle:
        for row in rows:
            handle.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    temp.replace(path)


def run_eval(
    set_name: str = "dev",
    bulk_path: str = "brreg-enheter.csv",
    output_dir: str = "out/eval",
    gold_path: str = "eval/gold.jsonl",
    workers: int = 8,
    modules: str = "registry,accounting_obligation,registry_live,financials,roles,group,locations,website,jobs,news,reviews",
    deadline_seconds: float | None = None,
    checkpoint_file: str | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    if (ROOT / "eval" / f"{set_name}.jsonl").exists():
        set_file = ROOT / "eval" / f"{set_name}.jsonl"
        set_key = set_name
    elif Path(set_name).exists():
        set_file = Path(set_name)
        set_key = set_file.stem
    else:
        set_file = ROOT / "eval" / f"{set_name}.jsonl"
        set_key = set_name

    if not set_file.exists():
        raise FileNotFoundError(f"Evaluation set file not found: {set_file}")


    organisation_inputs = read_organisation_inputs(set_file)
    orgs = [item["organisation_number"] for item in organisation_inputs]
    expected_count = len(orgs)

    started_at = utc_now()
    start_time = time.monotonic()

    profiles, registry_metadata = profiles_from_bulk(bulk_path, orgs)
    annotations = {item["organisation_number"]: item for item in organisation_inputs}
    for profile in profiles:
        for key in ("evaluation_split", "sample_slice"):
            if key in annotations.get(profile["organisation_number"], {}):
                profile[key] = annotations[profile["organisation_number"]][key]

    requested_modules = [m.strip() for m in modules.split(",") if m.strip()]
    fetch_modules = set(requested_modules) - {"registry", "accounting_obligation", "website", "jobs", "news", "reviews"}

    operations: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
    fagfolk_cache = out.parent / "cache" / "fagfolkguiden"

    def enrich(profile: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        records, metrics = fetch_official_modules(profile["organisation_number"], fetch_modules)
        profile["evidence"].update(records)
        fill_identity_from_live(profile)

        website_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
        jobs_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
        news_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
        reviews_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}

        website_record = None
        if "website" in requested_modules:
            website_record, website_metrics = fetch_company_website(profile)
            profile["evidence"]["website"] = website_record

        if "jobs" in requested_modules:
            jobs_record, jobs_metrics = fetch_company_jobs(profile, website_record)
            profile["evidence"]["jobs"] = jobs_record

        if "news" in requested_modules:
            news_record, news_metrics = fetch_company_news(profile, website_record)
            profile["evidence"]["news"] = news_record

        if "reviews" in requested_modules:
            reviews_record, reviews_metrics = fetch_company_reviews(profile, website_record, cache_dir=fagfolk_cache)
            profile["evidence"]["reviews"] = reviews_record

        # Generate structured executive synthesis with sentence citations
        profile["synthesis"] = synthesize_company_profile(profile)

        metric = {
            "requests": len(metrics) + website_metrics["requests"] + jobs_metrics["requests"] + news_metrics["requests"] + reviews_metrics["requests"],
            "bytes": sum(m.bytes_received for m in metrics) + website_metrics["bytes"] + jobs_metrics["bytes"] + news_metrics["bytes"] + reviews_metrics["bytes"],
            "latencies_ms": [m.elapsed_ms for m in metrics] + website_metrics["latencies_ms"] + jobs_metrics["latencies_ms"] + news_metrics["latencies_ms"] + reviews_metrics["latencies_ms"],
        }
        profile["run_metrics"] = metric
        return profile, metric

    checkpoint_path = Path(checkpoint_file) if checkpoint_file else (out / f"{set_key}-checkpoint.jsonl")
    checkpoint_lock = threading.Lock()

    def save_checkpoint(prof: dict[str, Any]) -> None:
        with checkpoint_lock:
            with checkpoint_path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(prof, ensure_ascii=False, separators=(",", ":")) + "\n")

    state: dict[str, dict[str, Any]] = {}
    if resume and checkpoint_path.exists():
        prior_rows = [json.loads(line) for line in checkpoint_path.read_text(encoding="utf-8").splitlines() if line.strip()]
        for item in prior_rows:
            org = item.get("organisation_number")
            if org in orgs and profile_complete_for_modules(item, requested_modules):
                state[org] = item
        print(f"Resumed {len(state)}/{expected_count} completed profiles from {checkpoint_path}")

    deadline_time = (start_time + deadline_seconds) if deadline_seconds is not None else None

    def handle_budget_exhausted(profile: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        mark_budget_exhausted(profile, requested_modules)
        profile["synthesis"] = synthesize_company_profile(profile)
        metric = {"requests": 0, "bytes": 0, "latencies_ms": []}
        profile["run_metrics"] = metric
        return profile, metric

    pending = [p for p in profiles if p["organisation_number"] not in state]
    if pending:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {}
            for profile in pending:
                if deadline_time and time.monotonic() >= deadline_time:
                    prof, met = handle_budget_exhausted(profile)
                    state[prof["organisation_number"]] = prof
                    save_checkpoint(prof)
                else:
                    fut = pool.submit(enrich, profile)
                    futures[fut] = profile

            for future in as_completed(futures):
                profile = futures[future]
                try:
                    prof, metric = future.result()
                except Exception:
                    prof, metric = handle_budget_exhausted(profile)
                state[prof["organisation_number"]] = prof
                operations["requests"] += metric["requests"]
                operations["bytes"] += metric["bytes"]
                operations["latencies_ms"].extend(metric["latencies_ms"])
                save_checkpoint(prof)


    completed_at = utc_now()
    total_elapsed_s = time.monotonic() - start_time

    ordered_profiles = [state[org] for org in orgs]
    run_id = f"eval-{set_key}-{int(time.time())}"
    envelopes = [
        terminal_envelope(
            profile,
            run_id=run_id,
            modules=requested_modules,
            started_at=started_at,
            completed_at=completed_at,
            operations_metrics=operations,
        )
        for profile in ordered_profiles
    ]

    validation = validate_envelopes(envelopes, expected_count)

    profiles_output = out / f"{set_key}-profiles.jsonl"
    envelopes_output = out / f"{set_key}-envelopes.jsonl"
    write_jsonl(profiles_output, ordered_profiles)
    write_jsonl(envelopes_output, envelopes)
    write_jsonl(out / "profiles.jsonl", ordered_profiles)
    write_jsonl(out / "envelopes.jsonl", envelopes)

    # Generate self-contained responsive HTML viewer
    viewer_output = out / f"{set_key}-viewer.html"
    generate_html_viewer(envelopes, viewer_output, title=f"Signalpost Intelligence Viewer — {set_key.upper()}")
    generate_html_viewer(envelopes, out / "viewer.html", title="Signalpost Intelligence Viewer")

    latencies = sorted(operations.pop("latencies_ms"))
    p50_ms = latencies[len(latencies) // 2] if latencies else 0.0
    p95_ms = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0
    operations["p50_ms"] = p50_ms
    operations["p95_ms"] = p95_ms
    operations["total_runtime_s"] = round(total_elapsed_s, 2)
    operations["third_party_cost_usd"] = 0.0

    coverage = calculate_per_family_coverage(ordered_profiles, envelopes=envelopes)

    # Gold label check if gold file exists
    gold_file = Path(gold_path)
    wrong_company_count = 0
    if gold_file.exists():
        gold_rows = [json.loads(line) for line in gold_file.read_text(encoding="utf-8").splitlines() if line.strip()]
        gold_map = {item["organisation_number"]: item for item in gold_rows}
        for profile in ordered_profiles:
            org = profile["organisation_number"]
            if org in gold_map:
                gold_item = gold_map[org]
                gold_web = gold_item.get("expected_website")
                rejected_webs = gold_item.get("rejected_websites", [])
                web_rec = profile.get("evidence", {}).get("website", {})
                is_available = web_rec.get("status") == "available"
                ev_web = (web_rec.get("value") or {}).get("final_url")
                if is_available and ev_web:
                    canon_ev = re.sub(r"^www\.", "", re.sub(r"^https?://", "", ev_web.strip().lower())).rstrip("/")
                    canon_rejections = [
                        re.sub(r"^www\.", "", re.sub(r"^https?://", "", u.strip().lower())).rstrip("/")
                        for u in rejected_webs
                    ]
                    if any(canon_ev == rej or canon_ev.startswith(rej) or rej.startswith(canon_ev) for rej in canon_rejections):
                        wrong_company_count += 1
                    elif gold_web is not None:
                        canon_gold = re.sub(r"^www\.", "", re.sub(r"^https?://", "", gold_web.strip().lower())).rstrip("/")
                        if canon_ev != canon_gold:
                            wrong_company_count += 1
                    elif gold_web is None:
                        wrong_company_count += 1

    synthesis_eval = evaluate_synthesis(ordered_profiles)
    ux_eval = evaluate_ux(out, envelopes)

    proxy_score = compute_competition_proxy_score(
        coverage=coverage,
        operations=operations,
        validation=validation,
        gold_wrong_count=wrong_company_count,
        synthesis_eval=synthesis_eval,
        ux_eval=ux_eval,
        use_board_baselines=True,
        profiles=ordered_profiles,
    )

    report = {
        "run_id": run_id,
        "set": set_key,
        "expected_count": expected_count,
        "emitted_envelopes": len(envelopes),
        "validation": validation,
        "operations": operations,
        "coverage": coverage,
        "synthesis": synthesis_eval,
        "ux": ux_eval,
        "wrong_company_count": wrong_company_count,
        "proxy_score": proxy_score,
    }

    report_path = out / f"{set_key}-report.json"
    report_json_text = json.dumps(report, indent=2) + "\n"
    report_path.write_text(report_json_text, encoding="utf-8")
    (out / "report.json").write_text(report_json_text, encoding="utf-8")

    # Print summary table
    print("\n" + "=" * 60)
    print(f"SIGNALPOST EVALUATION SUMMARY: set={set_name.upper()} (N={expected_count})")
    print("=" * 60)
    print(f"Validation: {'PASSED' if validation['passed'] else 'FAILED'}")
    print(f"Runtime: {operations['total_runtime_s']}s (p50: {p50_ms}ms, p95: {p95_ms}ms)")
    print(f"Requests: {operations['requests']}, Cost: ${operations['third_party_cost_usd']}")
    print("-" * 60)
    print("Coverage Per Field Family:")
    print(f"  Official Identity:   {coverage.get('official_identity', {}).get('covered')}/{expected_count} ({coverage.get('official_identity', {}).get('rate')*100:.1f}%)")
    print(f"  Financials:          {coverage.get('financials', {}).get('covered')}/{expected_count} ({coverage.get('financials', {}).get('rate')*100:.1f}%)")
    print(f"  Roles:               {coverage.get('roles', {}).get('covered')}/{expected_count} ({coverage.get('roles', {}).get('rate')*100:.1f}%)")
    print(f"  Locations:           {coverage.get('locations', {}).get('covered')}/{expected_count} ({coverage.get('locations', {}).get('rate')*100:.1f}%)")
    print(f"  Verified Website:    {coverage.get('verified_website', {}).get('covered')}/{expected_count} ({coverage.get('verified_website', {}).get('rate')*100:.1f}%)")
    print(f"  Owned Profiles:      {coverage.get('owned_profiles', {}).get('covered')}/{expected_count} ({coverage.get('owned_profiles', {}).get('rate')*100:.1f}%)")
    print(f"  Workforce & Jobs:    {coverage.get('workforce_jobs', {}).get('covered')}/{expected_count} ({coverage.get('workforce_jobs', {}).get('rate')*100:.1f}%)")
    print(f"  News & Activity:     {coverage.get('news_activity', {}).get('covered')}/{expected_count} ({coverage.get('news_activity', {}).get('rate')*100:.1f}%)")
    print(f"  Ratings & Reviews:   {coverage.get('ratings_reviews', {}).get('covered')}/{expected_count} ({coverage.get('ratings_reviews', {}).get('rate')*100:.1f}%)")
    print("-" * 60)
    print(f"Evidence Completeness Rate: {coverage.get('evidence_completeness_rate', 0.0)*100:.1f}%")
    print(f"Wrong Company Publications: {wrong_company_count}")
    print(f"Synthesis Score:            {synthesis_eval['score']:.2f} / 12.00 (Coverage: {synthesis_eval.get('coverage_rate', 0.0)*100:.1f}%)")
    print(f"UX & Viewer Score:          {ux_eval['score']:.2f} / 8.00 (Viewer: {viewer_output.name})")
    print("-" * 60)
    print(f"COMPETITION PROXY SCORE: {proxy_score['total_score']} / 100.0")
    print(f"  Measured Recall (max 50):       {proxy_score['measured_recall']}")
    print(f"  Audited Precision (max 30):     {proxy_score['audited_precision']} (Audited: {proxy_score['breakdown']['precision_and_evidence']['audited_claims']} claims, wrong: {proxy_score['breakdown']['precision_and_evidence']['wrong_company_count']})")
    print(f"  Baseline Synthesis (ref 12):    {proxy_score['baseline_synthesis']}")
    print(f"  Baseline UX (ref 8):            {proxy_score['baseline_ux']}")
    print(f"Qualified: {'YES (>=65.0)' if proxy_score['qualified'] else 'NO (<65.0)'}")
    print("=" * 60 + "\n")

    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Signalpost Evaluation Runner")
    parser.add_argument("--set", default="dev", help="'dev', 'holdout', or path to JSONL")
    parser.add_argument("--bulk", default="brreg-enheter.csv", help="Path to Brreg bulk file")
    parser.add_argument("--output-dir", default="out/eval", help="Directory for output files")
    parser.add_argument("--gold", default="eval/gold.jsonl", help="Path to gold labels JSONL")
    parser.add_argument("--workers", type=int, default=8, help="Number of worker threads")
    parser.add_argument(
        "--modules",
        default="registry,accounting_obligation,registry_live,financials,roles,group,locations,website,jobs,news,reviews",
        help="Comma-separated list of modules to evaluate",
    )
    parser.add_argument("--deadline-seconds", type=float, default=None, help="Global wall-clock deadline budget in seconds")
    parser.add_argument("--checkpoint-file", default=None, help="Path to checkpoint JSONL file")
    parser.add_argument("--resume", action="store_true", help="Resume from checkpoint file if present")
    args = parser.parse_args()

    report = run_eval(
        set_name=args.set,
        bulk_path=args.bulk,
        output_dir=args.output_dir,
        gold_path=args.gold,
        workers=args.workers,
        modules=args.modules,
        deadline_seconds=args.deadline_seconds,
        checkpoint_file=args.checkpoint_file,
        resume=args.resume,
    )
    if not report["validation"]["passed"]:
        sys.exit(1)



if __name__ == "__main__":
    main()
