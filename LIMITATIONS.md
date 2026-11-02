# LIMITATIONS.md — Source Rights, Licences, Security & Gaps

## 1. Compliance with Section 6 Rules & Source Policy

Signalpost strictly abides by Section 6 of the Builderr competition rules and the guidelines in `signalpost-sources.md`:

### Strict Anti-Scraping Compliance
- **Zero Scraping of Prohibited Platforms:** Signalpost does **not** scrape, crawl, query, or automate requests to LinkedIn, Meta (Facebook/Instagram), Glassdoor, Indeed, or Google.
- **No Unofficial Client Wrappers:** The codebase contains zero unofficial scrapers, headless browser hacks, or reverse-engineered API clients for prohibited platforms.
- **Owned Footprint Outbound Pointers:** Social media links (e.g. `https://linkedin.com/company/...`, `https://facebook.com/...`) are harvested exclusively as declared outbound links from the company's verified homepage HTML, strictly formatted as owned entity pointers without making any outbound requests to the social platforms.
- **Directory Restrictions:** `proff.no`, `purehelp.no`, `1881.no`, `gulesider.no`, and property portals (`styrerommet.no`, `obos.no`, etc.) are explicitly blacklisted in `BLOCKED_DISCOVERY_HOSTS` to respect publisher terms of service.
- **Robots.txt & Rate Limiting:** All outbound web requests respect `robots.txt` disallow rules, read as RFC 9309 says: a missing file (404 and other 4xx) allows crawling, while a file that can't be read (5xx, timeout, network or TLS error, or 401/403) blocks the whole site. They carry an identifying user agent (`builderr-signalpost-poc/0.1 (+https://builderr.ai)`), and pace concurrent requests with a minimum 50ms per-domain delay (200ms for the Brønnøysund registry, 500ms for fagfolkguiden). On HTTP 429/503 from a registry API, the client honours `Retry-After` (capped at 30s) and widens that API's delay (up to 5s, keyed by host and first path segment, so a struggling accounts API never slows the entity register), easing it back after successful calls. An API that fails 6 times in a row over at least 30s (503, other 5xx or network errors) is treated as down: its calls are skipped for 120s and reported as `source_error`, then one probe request tests it again. An outage therefore costs neither time nor request budget, and a short blip is still retried. A fagfolkguiden page that times out, is throttled (429) or fails with a server error gets one retry; a 404 means the company isn't listed.
- **fagfolkguiden.no:** its robots.txt allows `/bedrift/` company pages for all agents, and it publishes no terms of use restricting automated access (checked Oct 25, 2026: `/om-oss` has none; `/vilkar`, `/brukervilkar` and `/personvern` return 404). We read only the public rating summary on a company's own page, one page per company.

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
   All web responses are bounded by a strict maximum byte limit (5,000,000 bytes per page; builder sites often inline enough script and images to push a privacy or contact page past 1 MB) to prevent resource exhaustion. A body a server gzips without being asked is decompressed only up to 5,000,000 bytes, so a zip bomb can't expand past the cap.
5. **TLS Verification:**
   Certificates are always verified, against the operating system's trust store plus Mozilla's CA bundle (`certifi`), so a machine with an outdated bundle doesn't reject valid sites (macOS lacked ISRG Root X2, used by Let's Encrypt's newer chain, in October 2026).

---

## 3. Environment Variables & Secrets Management

The submitted run (`signalpost.run`) reads no environment variables and needs no API keys or credentials. Its time and request budgets are CLI flags (`--deadline-seconds`, `--max-requests`).

| Environment Variable | Service / Purpose | Default / Behavior if Unset |
|:---|:---|:---|
| `BRAVE_SEARCH_API_KEY` | Brave Web Search API, read only by the separate `scripts/run_brave_discovery.py` | Not used by `signalpost.run`. The submitted run is credential-free: candidates come from the registry homepage, e-mail domain and legal-name guesses. |

Builderr evaluators never need credentials tied to personal developer accounts.

---

## 4. Models, Licences & Cost Accounting

### Open Source Licences
- Core agent codebase: MIT License.
- External dependencies:
  - `extruct` (BSD 3-Clause)
  - `trafilatura` 2.2.0 (Apache-2.0; only versions before 1.8.0 were GPL-3.0)
  - `beautifulsoup4` (MIT)
  - `certifi` (MPL-2.0; Mozilla's CA bundle, used unmodified)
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
