"""Signalpost standalone production runner.

Executes full Norwegian company intelligence extraction on an arbitrary input batch,
enforces Builderr's per-shard budgets (45 min and 2,000 outbound requests per 100 companies)
without silent drops, and produces valid contract envelopes.

Usage:
    uv run python -m signalpost.run --input batch.jsonl --output envelopes.jsonl
"""

from __future__ import annotations

import argparse
import math
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
from pathlib import Path
import sys
import threading
import time
import traceback
from typing import Any

ROOT = Path(__file__).resolve().parent if (Path(__file__).resolve().parent / "src").exists() else Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))
if str(ROOT) not in sys.path:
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
from norway_company_agent.evidence import evidence, utc_now
from norway_company_agent.http import REQUEST_COUNTER
from norway_company_agent.jobs import fetch_company_jobs
from norway_company_agent.news import fetch_company_news
from norway_company_agent.official import fetch_official_modules
from norway_company_agent.reviews import fetch_company_reviews
from norway_company_agent.synthesis import synthesize_company_profile
from norway_company_agent.viewer import generate_html_viewer
from norway_company_agent.website import fetch_company_website


DEFAULT_MODULES = [
    "registry",
    "accounting_obligation",
    "registry_live",
    "financials",
    "roles",
    "group",
    "locations",
    "website",
    "jobs",
    "news",
    "reviews",
]
OFFICIAL_MODULES = {"registry_live", "financials", "roles", "group", "locations"}

# Builderr's limits per 100-company shard are 45 min and 2,000 outbound requests; keep a margin
# for requests already in flight on other workers and for the final write.
SHARD_SIZE = 100
SHARD_SECONDS = 2580.0
SHARD_REQUESTS = 1900
# Registry calls per company (one per official module), reserved for every company not yet started.
OFFICIAL_REQUESTS = len(OFFICIAL_MODULES)
# Optional modules (website crawl, reviews) stop this long before the deadline so in-flight
# companies finish inside the shard's time limit.
OPTIONAL_TIME_MARGIN = 120.0


def run_batch(
    input_path: str | Path,
    output_path: str | Path,
    *,
    bulk_path: str | Path = "brreg-enheter.csv",
    deadline_seconds: float | None = None,
    max_requests: int | None = None,
    workers: int = 8,
    modules: list[str] | None = None,
    checkpoint_file: str | Path | None = None,
    resume: bool = False,
    viewer_path: str | Path | None = None,
) -> dict[str, Any]:
    start_time = time.monotonic()
    started_at = utc_now()
    requested_modules = modules or DEFAULT_MODULES

    inp = Path(input_path)
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)

    inputs = read_organisation_inputs(inp)
    orgs = [r["organisation_number"] for r in inputs]
    expected_count = len(orgs)

    profiles, bulk_meta = profiles_from_bulk(bulk_path, orgs)
    shards = max(1, math.ceil(expected_count / SHARD_SIZE))
    if deadline_seconds is None:
        deadline_seconds = SHARD_SECONDS * shards
    if max_requests is None:
        max_requests = SHARD_REQUESTS * shards
    request_base = REQUEST_COUNTER.total
    deadline_time = (start_time + deadline_seconds) if deadline_seconds is not None else None
    not_started = [0]

    operations: dict[str, Any] = {
        "requests": 0,
        "bytes": 0,
        "latencies_ms": [],
    }
    ops_lock = threading.Lock()
    fetch_modules = [m for m in requested_modules if m in OFFICIAL_MODULES]
    fagfolk_cache = out.parent / "cache" / "fagfolkguiden"

    def optional_budget_left() -> bool:
        """True while optional modules fit: before the time margin, and with every unstarted company's registry calls reserved."""
        if deadline_time and time.monotonic() >= deadline_time - OPTIONAL_TIME_MARGIN:
            return False
        used = REQUEST_COUNTER.total - request_base
        return used + OFFICIAL_REQUESTS * not_started[0] < max_requests

    def enrich(profile: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        requests_before = REQUEST_COUNTER.thread_count()
        with ops_lock:
            not_started[0] -= 1
        if deadline_time and time.monotonic() >= deadline_time:
            return handle_budget_exhausted(profile)
        records, metrics = fetch_official_modules(profile["organisation_number"], fetch_modules)
        profile["evidence"].update(records)
        fill_identity_from_live(profile)
        optional = optional_budget_left()

        website_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
        jobs_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
        news_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}
        reviews_metrics: dict[str, Any] = {"requests": 0, "bytes": 0, "latencies_ms": []}

        website_record = None
        if optional and "website" in requested_modules:
            website_record, website_metrics = fetch_company_website(profile)
            profile["evidence"]["website"] = website_record

        if optional and "jobs" in requested_modules:
            jobs_record, jobs_metrics = fetch_company_jobs(profile, website_record)
            profile["evidence"]["jobs"] = jobs_record

        if optional and "news" in requested_modules:
            news_record, news_metrics = fetch_company_news(profile, website_record)
            profile["evidence"]["news"] = news_record

        if optional and optional_budget_left() and "reviews" in requested_modules:
            reviews_record, reviews_metrics = fetch_company_reviews(profile, website_record, cache_dir=fagfolk_cache)
            profile["evidence"]["reviews"] = reviews_record

        mark_budget_exhausted(profile, requested_modules)
        profile["synthesis"] = synthesize_company_profile(profile)

        total_reqs = REQUEST_COUNTER.thread_count() - requests_before
        total_bytes = sum(m.bytes_received for m in metrics) + website_metrics["bytes"] + jobs_metrics["bytes"] + news_metrics["bytes"] + reviews_metrics["bytes"]
        latencies = [m.elapsed_ms for m in metrics] + website_metrics["latencies_ms"] + jobs_metrics["latencies_ms"] + news_metrics["latencies_ms"] + reviews_metrics["latencies_ms"]

        metric = {
            "requests": total_reqs,
            "bytes": total_bytes,
            "latencies_ms": latencies,
        }
        profile["requests_count"] = total_reqs
        profile["runtime_ms"] = sum(latencies) if latencies else 0
        return profile, metric

    checkpoint_path = Path(checkpoint_file) if checkpoint_file else out.with_suffix(".checkpoint.jsonl")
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

    def handle_budget_exhausted(profile: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
        mark_budget_exhausted(profile, requested_modules)
        profile["synthesis"] = synthesize_company_profile(profile)
        metric = {"requests": 0, "bytes": 0, "latencies_ms": []}
        profile["requests_count"] = 0
        profile["runtime_ms"] = 0
        return profile, metric

    def handle_module_crash(profile: dict[str, Any], exc: Exception) -> tuple[dict[str, Any], dict[str, Any]]:
        """Mark modules a crashed company never finished as source_error, so a bug is not reported as a budget cut."""
        evidence_dict = profile.setdefault("evidence", {})
        for mod in requested_modules:
            if mod not in evidence_dict or evidence_dict[mod].get("status") == "not_fetched":
                evidence_dict[mod] = evidence(
                    mod,
                    "source_error",
                    "signalpost_runner",
                    f"signalpost://module-error/{mod}",
                    note=f"Module crashed: {type(exc).__name__}: {exc}",
                    retrieved_at=utc_now(),
                    content_sha256="",
                )
        return handle_budget_exhausted(profile)

    pending = [p for p in profiles if p["organisation_number"] not in state]
    not_started[0] = len(pending)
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
                except Exception as exc:
                    print(f"Module crash for {profile['organisation_number']}:", file=sys.stderr)
                    traceback.print_exception(exc, file=sys.stderr)
                    prof, metric = handle_module_crash(profile, exc)
                state[prof["organisation_number"]] = prof
                with ops_lock:
                    operations["requests"] += metric["requests"]
                    operations["bytes"] += metric["bytes"]
                    operations["latencies_ms"].extend(metric["latencies_ms"])
                save_checkpoint(prof)

    # The counter sees every urllib request in the run, including retries and redirects.
    operations["requests"] = REQUEST_COUNTER.total - request_base
    completed_at = utc_now()
    total_elapsed_s = time.monotonic() - start_time

    ordered_profiles = [state[org] for org in orgs]
    run_id = f"run-{int(time.time())}"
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
    if not validation["passed"]:
        print(f"WARNING: Envelope validation reported issues: {validation}")

    with out.open("w", encoding="utf-8") as f:
        for env in envelopes:
            f.write(json.dumps(env, ensure_ascii=False) + "\n")

    if viewer_path:
        generate_html_viewer(envelopes, Path(viewer_path), title="Signalpost Intelligence Viewer")

    latencies = sorted(operations.get("latencies_ms", []))
    p50_ms = latencies[len(latencies) // 2] if latencies else 0.0
    p95_ms = latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))] if latencies else 0.0

    print("\n" + "=" * 60)
    print(f"SIGNALPOST PRODUCTION RUN COMPLETE: N={expected_count}")
    print("=" * 60)
    print(f"Envelopes written: {len(envelopes)} -> {out}")
    print(f"Validation:        {'PASSED (zero silent drops)' if validation['passed'] else 'FAILED'}")
    print(f"Total runtime:     {total_elapsed_s:.2f}s (p50: {p50_ms}ms, p95: {p95_ms}ms)")
    print(f"HTTP requests:     {operations['requests']} (budget {max_requests})")
    print(f"Third-party cost:  $0.00")
    print("=" * 60 + "\n")

    return {
        "run_id": run_id,
        "expected_count": expected_count,
        "emitted_envelopes": len(envelopes),
        "validation": validation,
        "total_runtime_s": round(total_elapsed_s, 2),
        "requests": operations["requests"],
        "third_party_cost_usd": 0.0,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Signalpost Production Runner")
    parser.add_argument("--input", required=True, help="Path to input JSON/JSONL batch file")
    parser.add_argument("--output", default="envelopes.jsonl", help="Path to output envelopes JSONL file")
    parser.add_argument("--bulk", default="brreg-enheter.csv", help="Path to Brreg bulk file")
    parser.add_argument("--deadline-seconds", type=float, default=None, help="Wall-clock deadline in seconds (default: 2580 per 100 companies)")
    parser.add_argument("--max-requests", type=int, default=None, help="Outbound request budget (default: 1900 per 100 companies)")
    parser.add_argument("--workers", type=int, default=8, help="Number of worker threads (default: 8)")
    parser.add_argument("--checkpoint-file", default=None, help="Path to checkpoint file")
    parser.add_argument("--resume", action="store_true", help="Resume from checkpoint if present")
    parser.add_argument("--viewer", default=None, help="Path of the HTML viewer (default: viewer.html next to --output)")
    parser.add_argument("--modules", default=None, help="Comma-separated module list")
    args = parser.parse_args()

    mods = args.modules.split(",") if args.modules else None
    run_batch(
        input_path=args.input,
        output_path=args.output,
        bulk_path=args.bulk,
        deadline_seconds=args.deadline_seconds,
        max_requests=args.max_requests,
        workers=args.workers,
        modules=mods,
        checkpoint_file=args.checkpoint_file,
        resume=args.resume,
        viewer_path=args.viewer or Path(args.output).with_name("viewer.html"),
    )


if __name__ == "__main__":
    main()
