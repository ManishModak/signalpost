# LIMITATIONS.md — Source Rights, Licences, Security & Gaps

## 1. Compliance with Section 6 Rules & Source Policy

Signalpost strictly abides by Section 6 of the Builderr competition rules and the guidelines in `signalpost-sources.md`:

### Strict Anti-Scraping Compliance
- **Zero Scraping of Prohibited Platforms:** Signalpost does **not** scrape, crawl, query, or automate requests to LinkedIn, Meta (Facebook/Instagram), Glassdoor, Indeed, or Google.
- **No Unofficial Client Wrappers:** The codebase contains zero unofficial scrapers, headless browser hacks, or reverse-engineered API clients for prohibited platforms.
- **Owned Footprint Outbound Pointers:** Social media links (e.g. `https://linkedin.com/company/...`, `https://facebook.com/...`) are harvested exclusively as declared outbound links from the company's verified homepage HTML, strictly formatted as owned entity pointers without making any outbound requests to the social platforms.
- **Directory Restrictions:** `proff.no`, `purehelp.no`, `1881.no`, `gulesider.no`, and property portals (`styrerommet.no`, `obos.no`, etc.) are explicitly blacklisted in `BLOCKED_DISCOVERY_HOSTS` to respect publisher terms of service.
- **Robots.txt & Rate Limiting:** All outbound web requests respect `robots.txt` disallow rules, carry an identifying user agent (`builderr-signalpost-poc/0.1 (+https://builderr.ai)`), and pace concurrent requests with a minimum 50ms per-domain delay (200ms for the Brønnøysund registry, 500ms for fagfolkguiden). On HTTP 429/503 from a registry API, the client honours `Retry-After` (capped at 30s) and widens that host's delay (up to 5s), easing it back after successful calls.

---

## 2. Outbound URL & SSRF Security Policy

All outbound URLs discovered from registry records or candidate slug generation pass through strict SSRF (Server-Side Request Forgery) and network safety gates:

1. **Scheme Validation:** Only public `http://` and `https://` schemes are permitted. File, gopher, ftp, and data URIs are rejected.
2. **DNS & IP Range Verification (`assert_public_url`):**
   Every hostname is resolved via `socket.getaddrinfo`. The resolved IP address must be a globally routable public IP. The following ranges are strictly rejected:
   - Loopback (`127.0.0.0/8`, `::1`)
   - Private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`)
   - Link-local and cloud metadata endpoints (`169.254.0.0/16`, `fe80::/10`)
   - Multicast and reserved ranges
3. **Redirect Protection:**
   Outbound HTTP requests use `SafeRedirectHandler`, which re-evaluates `assert_public_url` on every redirect step to prevent DNS-rebinding attacks or open redirect abuse.
4. **Payload Size Limits:**
   All web responses are bounded by a strict maximum byte limit (2,000,000 bytes for homepages; 1,000,000 bytes for secondary pages) to prevent resource exhaustion or zip-bomb equivalents.

---

## 3. Environment Variables & Secrets Management

The agent requires **zero proprietary keys** to run and score above the qualification bar. All optional third-party integrations read strictly from documented environment variables:

| Environment Variable | Service / Purpose | Default / Behavior if Unset |
|:---|:---|:---|
| `NAV_API_TOKEN` | NAV Public Job Feed (`arbeidsplassen.nav.no`) | Optional. When unset, degrades cleanly to `status="not_found"` without throwing exceptions. |
| `BRAVE_SEARCH_API_KEY` | Brave Web Search API, read only by the separate `scripts/run_brave_discovery.py` | Not used by `signalpost.run`. The submitted run is credential-free: candidates come from the registry homepage, e-mail domain and legal-name guesses. |
| `SIGNALPOST_DEADLINE_SECONDS` | Global wall-clock evaluation deadline | Optional. When unset, execution runs until all entities complete. |

Builderr evaluators never need credentials tied to personal developer accounts.

---

## 4. Models, Licences & Cost Accounting

### Open Source Licences
- Core agent codebase: MIT License.
- External dependencies:
  - `extruct` (BSD 3-Clause)
  - `trafilatura` (GPL-3.0 / Apache-2.0 compatible)
  - `beautifulsoup4` (MIT)
  - `pydantic` (MIT)
  - `lxml` (BSD)
  - `tldextract` (BSD 3-Clause)
- Public datasets:
  - Brønnøysund Enhetsregisteret & Regnskapsregisteret: Norwegian Licence for Open Government Data (NLOD 2.0).

### Computational Models
- **Synthesis:** Deterministic, template-driven sentence generator with grounded claim citation bindings. Runs locally on CPU in <10ms per company.
- **Sentiment / NLP:** Optional PyTorch sentiment classification defaults to disabled (zero GPU/CUDA dependency; uses Apple Silicon `mps` if activated).

### Cost per Official Run
- **Third-Party API Cost:** **$0.00 USD** per run.
- **Compute Cost:** Minimal local CPU usage on standard commodity hardware.

---

## 5. Known Coverage Gaps & Ecosystem Limitations

1. **Long-Tail Unlisted Small Businesses:**
   Approximately 70–80% of small Norwegian entities (especially single-asset real estate holding companies `AS`, investment vehicles, and holding SPVs) do not operate a standalone commercial website, do not run recruitment advertising, and do not collect public consumer reviews. Signalpost honestly reports `status="not_found"` for these families rather than guessing or fabricating digital touchpoints.
2. **NAV Aa-registeret Workforce Coverage:**
   The Brønnøysund Enhetsregisteret API reports `antallAnsatte` based on employee filings in NAV's Aa-register. Holding companies without employees correctly report 0 or `None`.
3. **Statutory Accounting Scope:**
   Annual accounts filed with Regnskapsregisteret are statutory for all `AS` and `ASA` entities, but certain unincorporated forms (sole proprietorships `ENK` below turnover thresholds) are exempt by law.
4. **Dynamic JavaScript Rendering:**
   Websites that rely entirely on client-side single-page application (SPA) rendering without server-side HTML or JSON-LD metadata may yield limited main text under static GET extraction. Signalpost flags these as `extraction_state: "js_fallback_candidate"`.
