# Signalpost — Norwegian Company Intelligence Agent

Entry for the Builderr Signalpost challenge (Norwegian company intelligence and research agent).

Signalpost takes a 9-digit organisation number and builds a sourced company profile: Brønnøysund registry identity, annual accounts and roles, then the company's own website, social profiles, news, jobs and reviews where they can be tied to that exact company. Every claim carries its source URL, retrieval time and content hash; anything unproven is reported as missing rather than guessed. Output follows `OUTPUT_CONTRACT.md`, and a self-contained HTML viewer shows each profile with its evidence.

---

## Measured results (Oct 10, 2026, live network)

These are local measurements. The official recall score compares against the pooled findings of every entrant and Builderr's own crawlers, which we can't see, so **we don't claim an official score**.

- **Builderr's own sample as a partial answer key:** 43 of Builderr's 100 published showcase profiles are in `eval/universe-1000.jsonl`.
  - Company websites: we find **30 of the 42** Builderr found, with **0** wrong companies. Netsolution Viken timed out in this run (found in the same run's shard 7). One domain differs: for Studix we publish studix.no and Builderr studix.com; both are Studix's own site showing its organisation number.
  - Site-linked social profiles: we find **25 of 36**. Most misses are LinkedIn pages Builderr marks "experimental".
- **Verified websites across all 1,000 companies:** 108 (99 on Oct 7). Every new one was checked by hand on the company's own site.
- **Development split (100 companies, `submission/smoke-100/`):**
  - Verified websites: 8. Supermercado's is lost: its organisation number sits only on a deep legal page we no longer crawl.
  - Companies with owned social profiles: 3.
  - Annual accounts and roles: 100 each.
  - Registered employee counts: 10.
  - Jobs, news and reviews: 0.
  - Most dev companies are small holding or property companies with no web presence.
- **Runtime:** 385 s and 1,608 outbound requests for the 100 dev companies with 8 workers (p50 1.2 s, p95 5.1 s per request). No paid APIs, so third-party cost is $0.00.
- **Request budget (Oct 10, 1,000 companies as ten 100-company shards, three at a time):** 1,505–1,816 outbound requests and 401–640 s per shard, against Builderr's limit of 2,000 requests and 45 min. Counts include retries and redirects. No registry rate-limit responses, and no shard hit the request or time budget.
- **Envelopes:** exactly one terminal envelope per input company, including on deadline.

---

## Quickstart

### Prerequisites
- Python 3.12+
- `uv` (modern Python package manager)

### 1. Installation
```bash
git clone <repository-url> signalpost
cd signalpost
uv sync --frozen
```

### 2. Standalone Production Run (Recommended)
Run the pipeline on a batch file of organisation numbers. It writes the envelopes and, next to them, `viewer.html`. Time and request budgets scale with the batch size (per 100 companies: 2,580 s and 1,900 requests):

```bash
uv run python -m signalpost.run --input batch.jsonl --output envelopes.jsonl
```

Options:
- `--input`: Path to input JSON/JSONL batch file
- `--output`: Output envelopes JSONL (default: `envelopes.jsonl`)
- `--deadline-seconds`: Wall-clock deadline in seconds (default: 2,580 per 100 companies)
- `--max-requests`: Outbound request budget (default: 1,900 per 100 companies). Registry calls are reserved; the website crawl, jobs, news and reviews are skipped first when it runs low
- `--bulk`: Brønnøysund bulk registry file (default: `brreg-enheter.csv`, downloaded on first run). Pass Builderr's frozen registry snapshot here, gzip-compressed or plain CSV. Companies missing from it (e.g. deleted since the snapshot), or a failed download, never stop the run: identity then comes from the live registry API the runner already calls for every company
- `--workers`: Number of concurrent worker threads (default: `8`)
- `--viewer`: Path of the self-contained HTML viewer (default: `viewer.html` next to `--output`). It lets you search, filter and compare companies and open every claim's source, retrieval time and content hash, on desktop and mobile

### 3. Evaluation Harness
To run the evaluation harness against evaluation splits and gold labels:

```bash
# 100-company development split
uv run python -m eval.run --set dev

# 100-company holdout split
uv run python -m eval.run --set holdout
```

### 4. Verify Deterministic Refresh Replay
Verify refresh idempotency and typed change detection on evaluator snapshots:
```bash
uv run python scripts/run_refresh_replay.py \
  --manifest tests/fixtures/refresh-snapshots.json \
  --output out/refresh-demo.json
```

### 5. Run Test Suite
```bash
uv run --with pytest pytest -q
```

---

## Committed Submission Artifacts

Tracked submission artifacts are committed in `submission/smoke-100/`:
- `submission/smoke-100/envelopes.jsonl`: 100 validated contract envelopes with complete provenance.
- `submission/smoke-100/report.json`: Machine-readable evaluation report with per-family metrics and operations.
- `submission/smoke-100/viewer.html`: Interactive, self-contained HTML intelligence viewer.

---

## Identity Gate & Parent/Group Rules

To prevent wrong-company publications:
1. **Candidate order:** the registry homepage first, then the registry e-mail domain, then guesses from the legal name (.no, then .com). Every candidate must pass the identity gate on its own. A failed registry homepage (often a property manager's or accountant's site) doesn't stop the search. A `www.` host with no DNS record or a certificate for the bare domain only gets one retry on the bare domain. A slow page (read timeout) gets one retry; a guessed host that never answers does not. Registry homepages are fetched with a lowercased host (the registry has entries like `Www.Example.no`), pages up to 5 MB are read (a page or robots.txt the server gzips without being asked is decompressed), and a page whose main text the extractor misses (often a contact page) is read as its whole visible text.
2. **Holding Company Rule:** Companies with `HOLDING` in legal name or NACE `64.2x` receive no website unless their exact 9-digit organisation number appears directly on the site.
3. **Group sites:** a site showing a different organisation number is rejected. So is a site whose homepage (usually its footer) shows another company's number but not ours, even when ours appears on an inner page: that is the other company's site, as with a foundation named on the history page of the company that runs the building. It is labelled `parent_or_group_site` only when that number is the registry's parent unit. A shared brand name alone proves nothing, so we abstain. A footer listing our number next to a sister company's still proves the site.
4. **Proof per route:**
   - Any candidate passes with the exact organisation number on the site: in the footer or contact block, or anywhere in the visible text when it is labelled ("Org.nr", "Organisasjonsnummer", "MVA"), or in a register badge link (Brønnøysund, DiBK central approval, Norsk Tipping Grasrotandelen). A labelled or linked number of another company counts against the site.
   - Without it, a registry e-mail domain needs the exact legal name plus one independent registry match (address, phone or leader).
   - A name guess needs the exact legal name plus two independent matches.
5. **Truthful Source Provenance:** `source_type` and `source_class` truthfully reflect the discovery route (`registry_declared_website`, `verified_company_email_domain`, `verified_name_slug`).
6. **News is the company's own:** dated articles and posts on the verified site only; standing pages (privacy, history, staff, press index) are not news, and a newspaper's or broadcaster's site (NACE 58.13, 58.14, 60, 63.91) gets no news claims because its articles are about others.

**Registry outages:** if one Brønnøysund API keeps failing (for example the accounts API, down for hours on Oct 25, 2026, while the entity register stayed up), its calls are skipped for two minutes at a time and reported as `source_error`, so the run keeps its normal pace and request budget instead of retrying a dead service for every company. Short blips are still retried.

---

## Documentation Index

- [`OUTPUT_CONTRACT.md`](OUTPUT_CONTRACT.md): Contract envelope schema and availability vocabulary.
- [`AGENT.md`](AGENT.md): Research architecture, identity gates, and honest abstention policies.
- [`LIMITATIONS.md`](LIMITATIONS.md): Source rights, security policy, rate limits, and known gaps.
