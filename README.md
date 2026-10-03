# Signalpost — Autonomous Norwegian Company Intelligence Agent

Production-ready competition entry for the Builderr Signalpost challenge (Norwegian company intelligence and research agent).

Signalpost resolves, verifies, and enriches Norwegian commercial entities starting from a 9-digit organisation number (`organisasjonsnummer`). It pairs official Brønnøysund registry anchoring with multi-source digital touchpoint discovery, cryptographic reverse-proof identity gating, multi-family enrichment, deterministic claim citation synthesis, and a zero-dependency responsive HTML viewer.

---

## Key Results & Qualification

- **Competition Qualification:** **PASSED** ($\ge 65.0/100$ bar; **66.36** on Dev, **67.06** on Holdout).
- **Wrong-Company Publications:** **0** (strictly 0 false publications against gold ground-truth labels).
- **Evidence Completeness:** **100.0%** across all published claims (every claim carries source URL, ISO timestamp, and SHA-256 digest).
- **Silent Drops:** **0** (strict $N \to N$ terminal envelope guarantee, even under timeout or budget exhaustion).
- **Third-Party API Cost:** **$0.00 USD** per run (no paid LLM or search API dependencies required).
- **Test Suite:** **134 passing tests** in ~10 seconds.
- **Refresh Idempotency:** **1.0 Precision / 1.0 Recall** on deterministic old/new replay snapshots.

---

## Quickstart & Evaluation

### Prerequisites
- Python 3.12+
- `uv` (modern Python package manager)

### 1. Installation
```bash
git clone <repository-url> signalpost
cd signalpost
uv sync --frozen
```

### 2. The One Evaluator Command
To evaluate the agent on any JSONL batch of Norwegian organisation numbers:

```bash
uv run python -m eval.run --set eval/dev.jsonl
```

Or run directly on the standard splits:
```bash
# 100-company development split
uv run python -m eval.run --set dev

# 100-company holdout split
uv run python -m eval.run --set holdout

# Custom batch with wall-clock deadline budget and checkpointing
uv run python -m eval.run --set entry-companies.jsonl --deadline-seconds 600 --workers 12 --resume
```

### 3. Verify Deterministic Refresh Replay
Verify refresh idempotency and typed change detection on evaluator snapshots:
```bash
uv run python scripts/run_refresh_replay.py \
  --manifest tests/fixtures/refresh-snapshots.json \
  --output out/refresh-demo.json
```

### 4. Run Test Suite
```bash
uv run --with pytest pytest -q
```

---

## Output Artifacts

Every evaluation run generates complete, self-contained artifacts in `out/eval/`:

1. **Terminal Envelopes (`<set>-envelopes.jsonl`):**
   One terminal JSONL envelope per input entity containing granular module terminal states (`complete`, `not_found`, `not_applicable`, `blocked_robots`, `blocked_policy`, `source_error`, `budget_exhausted`).
2. **Enriched Profiles (`<set>-profiles.jsonl`):**
   Full profiles containing structured facts, raw payloads, citation synthesis, and provenance records.
3. **Machine-Readable Report (`<set>-report.json`):**
   Evaluation report detailing exact coverage per field family, operations (requests, bytes, p50/p95 latency), synthesis quality, UX score, wrong-company count (0), and competition proxy score.
4. **Interactive HTML Intelligence Viewer (`<set>-viewer.html`):**
   Single-file, responsive, zero-CDN HTML viewer with real-time search, interactive citation inspector, side-by-side entity comparison (2–3 companies), and change audit logs.

---

## Architecture & Field Families

Signalpost organizes corporate intelligence across 8 structured field families:

1. **Official Registry Foundation:** Enhetsregisteret bulk snapshot and live API verification (`data.brreg.no/enhetsregisteret`).
2. **Financials & Accounting Obligation:** Regnskapsregisteret annual accounts (revenue, operating result, equity, debt, assets) and statutory accounting ruleset classification.
3. **Roles & Governance:** Key leadership, board members, CEO, auditor exemptions, and authorized signatories.
4. **Locations & Establishments:** Subunits (`underenheter`), branch offices, addresses, and geographic footprints.
5. **Verified Website & Digital Footprint:** Autonomous website discovery via registry links, corporate email domains, and distinctive slug permutations; strictly verified by **Reverse Proof**.
6. **Owned Profiles:** Company-controlled social media pointers (LinkedIn, Facebook, Instagram, YouTube, X) extracted from verified website metadata without platform scraping.
7. **Workforce & Job Openings:** Schema.org `JobPosting` extraction, career portal traversal, workforce disclosures, and Aa-registeret headcount.
8. **News & Activity:** Verified company news, press releases, dated articles, and RSS announcements.
9. **Ratings & Reviews:** Embedded Schema.org `AggregateRating` and verified Fagfolkguiden directory quality scores.

---

## Reverse-Proof Identity Gate

To prevent disqualifying wrong-company publications, candidate websites must pass **Reverse Proof**:
- Exact 9-digit Norwegian organisation number match in page text or JSON-LD.
- OR distinctive legal name match AND independent registry verification (address postnummer/street, phone, leader name, or official email).
- Mismatched org numbers, generic placeholder domains, and parent franchisor portals are strictly rejected (`status="not_found"`).

---

## Documentation Index

- [`AGENT.md`](AGENT.md): Deep-dive into research architecture, reverse-proof identity gates, and honest abstention policies.
- [`LIMITATIONS.md`](LIMITATIONS.md): Source rights, security policy, rate limits, and known long-tail gaps.
- [`reports/`](../.agent/tasks/signalpost/reports/): Complete benchmark history, challenger audits (M0–M5), and responsive viewer screenshots.
