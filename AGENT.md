# AGENT.md — Signalpost Autonomous Norwegian Company Intelligence Agent

## 1. Overview & Research Architecture

Signalpost is an autonomous, evidence-grounded company intelligence agent designed for the Norwegian commercial registry and corporate ecosystem.

The system resolves companies starting from a 9-digit Norwegian organisation number (`organisasjonsnummer`), anchors identity in the official Brønnøysund Register Centre (`data.brreg.no`), discovers company-controlled digital touchpoints through multi-source candidate generation, verifies provenance via cryptographic reverse-proof identity gates, enriches across 8 distinct official and external field families, synthesizes executive intelligence with strict inline claim citations, and packages the results into auditable, zero-drop terminal envelopes and a self-contained responsive HTML viewer.

```
+-----------------------------------------------------------------------------------+
|                            Input: 9-Digit Orgnr Batch                             |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                  1. Official Foundation & Registry Anchoring                      |
|  - Enhetsregisteret bulk snapshot & live API (data.brreg.no/enhetsregisteret)     |
|  - Regnskapsregisteret annual accounts & financial history                        |
|  - Official roles, management, boards, and authorized signatories                 |
|  - Registered subunits, branch establishments, and locations                      |
|  - Statutory accounting obligation classification ruleset                         |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                  2. Multi-Source Digital Touchpoint Discovery                     |
|  - Official declared homepage in Brønnøysund                                     |
|  - Registry-filed company email domain (excluding generic & aggregator hosts)     |
|  - Legal name tokenization & distinctive slug permutations (.no, .com)            |
|  - Lawful directory discovery (Fagfolkguiden) with reverse-proof name match        |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                  3. Strict Reverse-Proof Identity Gate (M2)                       |
|  - Exact 9-digit Norwegian organisation number on domain (100% confidence)        |
|  - OR Distinctive legal name AND independent registry confirmation:               |
|      * Postal code / municipality / street address match                          |
|      * Registered telephone number match                                          |
|      * Registered CEO or Board Chair name match                                   |
|      * Registered official contact email match                                    |
|  - Automatic REJECTION of:                                                        |
|      * Generic landing pages, parked domains, error placeholders                  |
|      * Competing/mismatched organisation numbers                                  |
|      * Unverified single-token .no shortcuts                                      |
|      * Franchisors, landlords, holding companies, or related affiliates           |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                  4. Multi-Family Intelligence Enrichment (M3)                     |
|  - Verified Website & Owned Social Footprint (LinkedIn, FB, IG, X, YT pointers)   |
|  - Workforce & Job Openings: Schema.org JobPosting, career paths, headcount facts|
|  - Company News & Activity: Schema.org Articles, press releases, dated items      |
|  - Ratings & Reviews: Embedded AggregateRating & verified Fagfolkguiden directory|
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                  5. Grounded Citation Synthesis & UX Viewer (M4)                  |
|  - Deterministic synthesis template citing active claim IDs [CLM-ID-01, etc.]     |
|  - Every factual sentence bound to source URL, retrieval timestamp & SHA-256     |
|  - Self-contained static HTML Intelligence Viewer with search, filters & compare |
+-----------------------------------------------------------------------------------+
                                          |
                                          v
+-----------------------------------------------------------------------------------+
|                  6. Hardened Batch Execution & Envelopes (M5)                     |
|  - Global wall-clock deadline budget enforcement                                  |
|  - Checkpoint and resume support                                                  |
|  - Per-domain polite spacing (0.05s) and exponential backoff retry                |
|  - Zero silent drops: N input organisations -> exactly N terminal envelopes       |
+-----------------------------------------------------------------------------------+
```

---

## 2. Reverse-Proof Identity Policy

To completely eliminate the risk of wrong-company publications (`wrong_company_count == 0`), Signalpost enforces a strict reverse-proof verification protocol. A website or external data source is **never** accepted on similarity alone.

### Qualification Hierarchy
1. **Primary Proof (Definitive):**
   The retrieved page HTML, text, or structured JSON-LD contains the exact 9-digit Norwegian organisation number matching the target company.
2. **Secondary Proof (Corroborated):**
   The domain name matches the distinctive tokens of the legal company name AND the retrieved page contains at least one independent official attribute from the Brønnøysund register:
   - Registered postal code (`postnummer`) or street address
   - Registered municipality name (`kommune`)
   - Registered primary telephone number
   - Registered CEO (`daglig leder`) or Board Chair (`styreleder`)
   - Registered official corporate email address
3. **Competing Identity Rejection:**
   If a website displays an organisation number that differs from the target company's organisation number, it is immediately rejected as `wrong_company` and discarded.
4. **Franchise & Portal Rejection:**
   Websites belonging to parent franchisors, real estate listing portals, trade associations, or holding companies that merely mention the subsidiary or member are flagged as `related_or_uncertain` and rejected.

---

## 3. Honest Abstention Policy

Signalpost never fabricates data, never hallucinates facts, and **never substitutes silent zeroes (`0`) for missing information**.

When information for a field family cannot be confirmed with cryptographic provenance, the agent emits an explicit, typed terminal availability state:

| Status Code | Description | Example Condition |
|:---|:---|:---|
| `available` | Claim verified with cryptographic source hash and provenance. | Official Brønnøysund record or verified company homepage. |
| `not_found` | Target attribute was searched across all valid candidate sources and confirmed absent. | Company has no filed website or no active job postings. |
| `not_applicable` | Attribute does not apply to this entity category. | Sole proprietorship without statutory accounting obligation. |
| `blocked` | Crawling disallowance or network policy barrier encountered. | `robots.txt` disallows user agent or site terms prohibit crawling. |
| `source_error` | External upstream HTTP error or connection failure. | Upstream server returned HTTP 500, 502, or SSL handshake failure. |
| `budget_exhausted` | Global wall-clock deadline expired before module execution. | Evaluation deadline reached; row preserved with zero drops. |

In the synthesis narrative and the HTML viewer, missing fields are honestly declared as:
- `"No verified website discovered"`
- `"No annual accounts filed / Not applicable"`
- `"No active job openings or workforce disclosures identified"`
- `"No public ratings or directory reviews filed"`

---

## 4. Cryptographic Provenance Contract

Every published claim across all field families adheres to the Signalpost evidence schema:
- `source_url`: Exact HTTP(S) endpoint or canonical registry URL.
- `source_type` / `source_class`: Granular classification of the evidence origin.
- `retrieved_at`: ISO 8601 UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`).
- `effective_at` / `as_of`: Fiscal period end date or official register publication date.
- `content_sha256`: 64-character lowercase SHA-256 cryptographic digest of the raw response payload.
- `value`: Structured, normalized payload extracted from the source.

---

## 5. Synthesis Grounding & Citation Rules

The synthesis engine (`norway_company_agent/synthesis.py`) operates under strict deterministic constraints:
1. Every factual statement is backed by an accepted evidence claim.
2. Inline citation tokens `[CLM-FAMILY-NN]` reference verified claims.
3. Every cited claim maps to an explicit record containing source URL, retrieval timestamp, and SHA-256 hash.
4. If an external LLM is configured via environment variable, it operates strictly over the accepted claim bundle as an extractor/summarizer; it is prohibited from answering out of parametric memory or introducing unverified facts.
