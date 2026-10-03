# Signalpost — Norwegian Company Intelligence Agent

Entry for the Builderr Signalpost challenge (Norwegian company intelligence and research agent).

Signalpost resolves, verifies, and enriches Norwegian commercial entities starting from a 9-digit organisation number (`organisasjonsnummer`). It pairs official Brønnøysund registry anchoring with multi-source digital touchpoint discovery, cryptographic reverse-proof identity gating, contract-compliant envelope generation (`OUTPUT_CONTRACT.md`), deterministic claim citation synthesis, and a zero-dependency responsive HTML viewer.

---

## Measured Benchmark Facts

All metrics are measured facts from audited evaluation runs and a hand-labelled audit sample (`eval/claim_audit.jsonl`):

- **Measured Recall & Coverage:** **16.03 / 50.0** on Dev (Foundation: 14.19 / 15.0, External: 1.84 / 35.0).
  - Official Identity: 100% (100/100)
  - Financials: 100% (100/100)
  - Roles & Governance: 100% (100/100)
  - Locations: 73% (73/100)
  - Verified Official Website: 5.0% on Dev (6.6% across 1,000 universe)
  - Owned Profiles: 2.0% on Dev (5.7% across 1,000 universe)
  - Workforce & Jobs: 10.0% on Dev (13.9% across 1,000 universe)
  - Ratings & Reviews: 10.0% on Dev (13.4% across 1,000 universe)
  - News & Activity: 0.0% on Dev (3.0% across 1,000 universe)
- **Audited Precision:** **100.0% (30.0 / 30.0)** based on an audited sample of 65 randomly drawn published external claims (`eval/claim_audit.jsonl`): 65/65 supported, **0 wrong-company publications**.
- **Evidence Completeness:** **100.0%** across all published claims (every claim carries source URL, source class, ISO timestamp, and content SHA-256 digest).
- **Silent Drops:** **0** (strict $N \to N$ terminal envelope guarantee, verified on 100 and 1,000 companies).
- **Envelope Contract Compliance:** Strictly conforms to `OUTPUT_CONTRACT.md` vocabulary (`available`, `not_available`, `blocked`, `not_applicable`, `ambiguous`, `failed`) and top-level schema (`organisation_number`, `run`, `claims`, `evidence`, `changes`, `errors`, `operations`).
- **Third-Party API Cost:** **$0.00 USD** per run (no paid LLM or search API dependencies required).
- **Runtime & Latency:** 335.6s on 100 companies, 1,348s on 1,000 companies (p50: 1,509ms, p95: 5,262ms).
- **Realistic Competition Proxy Score:** **56.43 / 100.0** (Measured Recall: 16.03, Audited Precision: 30.0, Starter Synthesis Baseline: 7.20, Starter UX Baseline: 3.20). Unqualified against the $\ge 65.0$ bar due to external web footprint sparsity.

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
Run the pipeline on an arbitrary batch file of organisation numbers with wall-clock deadline budget:

```bash
uv run python -m signalpost.run --input batch.jsonl --output envelopes.jsonl --deadline-seconds 3600
```

Options:
- `--input`: Path to input JSON/JSONL batch file
- `--output`: Output envelopes JSONL (default: `envelopes.jsonl`)
- `--deadline-seconds`: Global wall-clock deadline budget in seconds (default: `3600.0`)
- `--workers`: Number of concurrent worker threads (default: `8`)
- `--viewer`: Optional path to emit standalone HTML intelligence viewer (e.g. `--viewer viewer.html`)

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
1. **Registry Homepage Priority:** If Brønnøysund registers a declared homepage, it is strictly primary. It is never overridden by email-domain or slug candidates.
2. **Holding Company Rule:** Companies with `HOLDING` in legal name or NACE `64.2x` receive no website unless their exact 9-digit organisation number appears directly on the site.
3. **Parent / Group Website Rule:** Domains representing a parent entity or group brand (e.g. shared brand stem without subsidiary qualifier, or disclosing a different group org number) are never published as `official_website`. They are recorded as `parent_or_group_site` relations.
4. **Email / Slug Reverse Proof:** Candidates discovered via email domain or name slug strictly require the exact 9-digit org number on the site OR the exact legal name plus at least two independent non-name registry matches (address, phone, or leadership).
5. **Truthful Source Provenance:** `source_type` and `source_class` truthfully reflect the discovery route (`registry_declared_website`, `verified_company_email_domain`, `verified_name_slug`).

---

## Documentation Index

- [`OUTPUT_CONTRACT.md`](OUTPUT_CONTRACT.md): Contract envelope schema and availability vocabulary.
- [`AGENT.md`](AGENT.md): Research architecture, identity gates, and honest abstention policies.
- [`LIMITATIONS.md`](LIMITATIONS.md): Source rights, security policy, rate limits, and known gaps.
