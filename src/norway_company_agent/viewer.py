"""Self-contained HTML viewer for Signalpost envelopes: find, compare and verify company facts.

`generate_html_viewer(envelopes, path)` writes one offline page (no network, no CDN) for desktop and mobile:
search by name or organisation number, filters, one record per company with its cited summary and every
fact's source, retrieval time and content hash, a side-by-side comparison of 2-3 companies, and the run's
change log. The page embeds a slim view of each company (`company_view`), not the full envelopes, and
shows an absent fact as absent: nothing is filled in with a default.
"""

from __future__ import annotations

import html
import json
import re
from pathlib import Path
from typing import Any

# Synthesis fact texts end in "(status: not_found)"; the page shows the state itself.
STATUS_SUFFIX = re.compile(r"\s*\(status: [a-z_]+\)")

SUMMARY_SECTIONS = (
    ("what_it_does", "What it does"),
    ("latest_numbers", "Latest numbers"),
    ("leadership", "Leadership"),
    ("hiring", "Hiring"),
    ("changes", "What changed"),
    ("unknowns", "Unknowns"),
)


def _value(evidence: dict[str, Any], family: str) -> dict[str, Any]:
    return (evidence.get(family) or {}).get("value") or {}


def _found(evidence: dict[str, Any], family: str) -> bool:
    return (evidence.get(family) or {}).get("status") == "available"


def _year(record: dict[str, Any]) -> str | None:
    period = record.get("period") or {}
    end = period.get("tilDato") or period.get("fraDato")
    return str(record.get("year") or (end[:4] if end else "")) or None


def company_view(item: dict[str, Any]) -> dict[str, Any]:
    """The fields the viewer shows for one envelope (or bare profile); an absent fact stays None."""
    profile = item.get("profile") or item
    evidence = profile.get("evidence") or {}
    synthesis = profile.get("synthesis") or {}
    live = _value(evidence, "registry_live")
    sections = synthesis.get("sections") or {}
    website = _value(evidence, "website")
    reviews = evidence.get("reviews") or {}
    review_value = reviews.get("value") or {}
    run = item.get("run") or {"run_id": item.get("run_id"), "completed_at": item.get("completed_at")}
    return {
        "org": str(profile.get("organisation_number") or item.get("organisation_number") or ""),
        "name": profile.get("name") or live.get("name") or "",
        "legal_form": profile.get("legal_form") or live.get("legal_form"),
        "municipality": profile.get("municipality") or (live.get("business_address") or {}).get("kommune"),
        "industry": profile.get("industry_label"),
        "industry_code": profile.get("industry_code"),
        "employees": profile.get("employees", live.get("employees")),
        "accounts": [
            {
                "year": _year(record),
                "currency": record.get("currency") or "NOK",
                "revenue": record.get("revenue"),
                "operating_result": record.get("operating_result"),
                "equity": record.get("equity"),
            }
            for record in (_value(evidence, "financials").get("records") or [])[:3]
        ] if _found(evidence, "financials") else [],
        "accounts_url": (evidence.get("financials") or {}).get("source_url") if _found(evidence, "financials") else None,
        "roles": [
            {"name": role.get("name"), "role": role.get("role"), "code": role.get("role_code")}
            for role in (_value(evidence, "roles").get("roles") or [])
            if not role.get("inactive")
        ],
        "locations": len(_value(evidence, "locations").get("locations") or []) if _found(evidence, "locations") else None,
        "website": (website.get("final_url") or (evidence.get("website") or {}).get("source_url")) if _found(evidence, "website") else None,
        "social": [
            {"platform": link.get("platform"), "url": link.get("url")}
            for link in (website.get("social_links") or [])
            if link.get("url")
        ] if _found(evidence, "website") else [],
        "workforce": _value(evidence, "jobs").get("workforce_count") if _found(evidence, "jobs") else None,
        # A customer rating (Google, via the directory page) or, failing that, the directory's own
        # profile score, which is not a customer rating and is labelled as such.
        "review": {
            "rating": review_value.get("rating"),
            "count": review_value.get("review_count"),
            "score": review_value.get("score"),
            "scale": review_value.get("scale"),
            "url": reviews.get("source_url"),
        } if reviews.get("status") == "available" and (review_value.get("rating") is not None or review_value.get("score") is not None) else None,
        "found": {
            "web": _found(evidence, "website"),
            "fin": _found(evidence, "financials"),
            "job": _found(evidence, "jobs"),
            "rev": _found(evidence, "reviews"),
            "news": _found(evidence, "news"),
        },
        "summary": [
            {"label": label, "text": (sections.get(key) or {}).get("text")}
            for key, label in SUMMARY_SECTIONS
            if (sections.get(key) or {}).get("text")
        ],
        "facts": [
            {
                "id": claim.get("claim_id"),
                "family": claim.get("family"),
                "title": claim.get("title"),
                "status": claim.get("status"),
                "text": STATUS_SUFFIX.sub("", claim.get("fact_summary") or "") or None,
                "source_url": claim.get("source_url"),
                "retrieved_at": claim.get("retrieved_at"),
                "sha256": claim.get("content_sha256"),
            }
            for claim in (synthesis.get("claims") or {}).values()
        ],
        "changes": item.get("changes") or profile.get("changes") or [],
        "run": {"run_id": run.get("run_id"), "completed_at": run.get("completed_at")},
    }


VIEWER_TEMPLATE = r"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<style>
:root {
  --paper: #F4F6F6;
  --sheet: #FFFFFF;
  --ink: #15233B;
  --ink-soft: #4A5A68;
  --rule: #CBD4D7;
  --fjord: #0E6B70;
  --fjord-soft: #E2EFEF;
  --found: #2E6A3E;
  --absent: #66737A;
  --failed: #A13A2B;
  --serif: Charter, "Bitstream Charter", "Sitka Text", "Iowan Old Style", "Noto Serif", "DejaVu Serif", Georgia, serif;
  --sans: system-ui, -apple-system, "Segoe UI", Roboto, "Noto Sans", "Helvetica Neue", Arial, sans-serif;
  --mono: ui-monospace, "SF Mono", Menlo, Consolas, "DejaVu Sans Mono", monospace;
  color-scheme: light dark;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #0F1A1F;
    --sheet: #15232A;
    --ink: #E3EBED;
    --ink-soft: #9FB0B6;
    --rule: #2B3B42;
    --fjord: #5CB8B2;
    --fjord-soft: #17343A;
    --found: #7CC48F;
    --absent: #93A3AA;
    --failed: #E58B7C;
  }
}
* { box-sizing: border-box; }
html, body { margin: 0; }
body {
  font: 15px/1.55 var(--sans);
  background: var(--paper);
  color: var(--ink);
  height: 100vh;
  display: flex;
  flex-direction: column;
}
a { color: var(--fjord); text-underline-offset: 2px; }
button, input, select { font: inherit; color: inherit; }
:focus-visible { outline: 2px solid var(--fjord); outline-offset: 2px; }
.num { font-variant-numeric: tabular-nums; }

/* Top bar */
.topbar {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px 24px;
  padding: 12px 24px;
  background: var(--sheet);
  border-bottom: 1px solid var(--rule);
}
.wordmark { font: 600 20px/1.2 var(--serif); margin: 0; }
.run-summary { margin: 0; color: var(--ink-soft); font-size: 13px; flex: 1 1 260px; }
.views { display: flex; border: 1px solid var(--rule); border-radius: 8px; overflow: hidden; }
.views button {
  border: 0;
  background: transparent;
  padding: 7px 16px;
  cursor: pointer;
  color: var(--ink-soft);
  white-space: nowrap;
}
.views button + button { border-left: 1px solid var(--rule); }
.views button[aria-pressed="true"] { background: var(--ink); color: var(--sheet); }

/* Views */
main { flex: 1; min-height: 0; display: flex; }
.view { display: none; flex: 1; min-height: 0; }
body[data-tab="browse"] #view-browse,
body[data-tab="compare"] #view-compare,
body[data-tab="changes"] #view-changes { display: flex; }

/* Company rail */
.rail {
  width: 340px;
  flex: none;
  display: flex;
  flex-direction: column;
  border-right: 1px solid var(--rule);
  background: var(--sheet);
  min-height: 0;
}
.finder { padding: 16px; border-bottom: 1px solid var(--rule); }
.search-input {
  width: 100%;
  padding: 9px 12px;
  border: 1px solid var(--rule);
  border-radius: 6px;
  background: var(--paper);
}
.filters { display: flex; flex-wrap: wrap; gap: 6px; margin-top: 10px; }
.filter-chip {
  border: 1px solid var(--rule);
  border-radius: 999px;
  background: transparent;
  padding: 3px 10px;
  font-size: 13px;
  cursor: pointer;
}
.filter-chip .count { color: var(--ink-soft); font-variant-numeric: tabular-nums; }
.filter-chip[aria-pressed="true"] { border-color: var(--fjord); background: var(--fjord-soft); color: var(--fjord); }
.filter-chip:disabled { opacity: .45; cursor: default; }
.result-count { margin: 10px 0 0; font-size: 13px; color: var(--ink-soft); }
.company-list { list-style: none; margin: 0; padding: 0; overflow-y: auto; flex: 1; }
.company-item {
  display: block;
  width: 100%;
  text-align: left;
  border: 0;
  border-bottom: 1px solid var(--rule);
  border-left: 3px solid transparent;
  background: transparent;
  padding: 10px 16px 10px 13px;
  cursor: pointer;
}
.company-item:hover { background: var(--paper); }
.company-item[aria-current="true"] { border-left-color: var(--fjord); background: var(--fjord-soft); }
.item-name { display: block; font-weight: 600; font-size: 14px; }
.item-sub { display: flex; justify-content: space-between; gap: 12px; color: var(--ink-soft); font-size: 13px; }
.empty { color: var(--ink-soft); padding: 16px; margin: 0; }

/* Record */
.record-pane { flex: 1; overflow-y: auto; min-width: 0; }
.record { max-width: 860px; padding: 28px 40px 64px; }
.button.back { display: none; }
.anchor { margin: 0; color: var(--fjord); line-height: 1; }
.anchor small { font-size: 13px; color: var(--ink-soft); margin-right: 10px; letter-spacing: 0; }
.anchor .digits { font-size: clamp(34px, 6vw, 54px); font-weight: 300; letter-spacing: .04em; font-variant-numeric: tabular-nums; }
.name { font: 600 clamp(22px, 3.2vw, 30px)/1.2 var(--serif); margin: 10px 0 18px; overflow-wrap: anywhere; }
.identity { display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px 20px; margin: 0 0 18px; }
.identity dt { font-size: 13px; color: var(--ink-soft); }
.identity dd { margin: 2px 0 0; }
.actions { display: flex; flex-wrap: wrap; gap: 8px; }
.button {
  display: inline-block;
  border: 1px solid var(--rule);
  border-radius: 6px;
  background: var(--sheet);
  padding: 6px 12px;
  font-size: 14px;
  text-decoration: none;
  color: var(--ink);
  cursor: pointer;
}
.record h3 { font: 600 18px/1.3 var(--serif); margin: 36px 0 10px; }
.summary p { margin: 0 0 10px; max-width: 72ch; }
.summary .label { font-weight: 600; }
.cite {
  border: 1px solid var(--fjord);
  border-radius: 4px;
  background: var(--fjord-soft);
  color: var(--fjord);
  font-size: 12px;
  padding: 0 6px;
  margin-left: 2px;
  cursor: pointer;
  vertical-align: 1px;
}
.nowrap { white-space: nowrap; }
.facts { list-style: none; margin: 0; padding: 0; border-top: 1px solid var(--rule); }
.fact { padding: 14px 0; border-bottom: 1px solid var(--rule); scroll-margin-top: 24px; }
.fact-head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; }
.fact-title { font-weight: 600; }
.state { font-size: 13px; white-space: nowrap; }
.state::before { content: ""; display: inline-block; width: 8px; height: 8px; margin-right: 6px; vertical-align: 1px; background: currentColor; }
.state-found { color: var(--found); }
.state-absent { color: var(--absent); }
.state-failed { color: var(--failed); }
.fact-text { margin: 4px 0; max-width: 72ch; }
.fact-source { margin: 0; font-size: 13px; color: var(--ink-soft); overflow-wrap: anywhere; }
.fact details { font-size: 13px; color: var(--ink-soft); margin-top: 4px; }
.fact summary { cursor: pointer; }
.fact code { font: 12px var(--mono); overflow-wrap: anywhere; }
.fact.flash { animation: flash 1.6s ease-out; }
@keyframes flash { from { background: var(--fjord-soft); } to { background: transparent; } }

/* Compare */
.wide { flex: 1; overflow: auto; padding: 24px; }
.wide h2 { font: 600 22px/1.3 var(--serif); margin: 0 0 6px; }
.lede { margin: 0 0 18px; color: var(--ink-soft); max-width: 72ch; }
.compare-controls { display: flex; flex-wrap: wrap; gap: 12px 20px; margin-bottom: 18px; }
.compare-controls label { flex: 1 1 260px; display: flex; flex-direction: column; gap: 4px; font-size: 13px; color: var(--ink-soft); }
.compare-select { width: 100%; padding: 6px 8px; border: 1px solid var(--rule); border-radius: 6px; background: var(--sheet); }
.table-wrap { overflow-x: auto; border: 1px solid var(--rule); border-radius: 8px; background: var(--sheet); }
.compare-table { border-collapse: collapse; width: 100%; font-size: 14px; }
.compare-table th, .compare-table td { text-align: left; vertical-align: top; padding: 10px 14px; border-bottom: 1px solid var(--rule); min-width: 190px; overflow-wrap: break-word; }
.compare-table a { overflow-wrap: anywhere; }
.compare-table thead th { font: 600 15px/1.3 var(--serif); }
.compare-table tbody th { font-weight: 500; color: var(--ink-soft); min-width: 150px; }
.compare-table th:first-child { position: sticky; left: 0; background: var(--sheet); z-index: 1; }
.compare-table tbody tr:last-child > * { border-bottom: 0; }
.absent { color: var(--absent); }

/* Changes */
.change-group { border-top: 1px solid var(--rule); padding: 12px 0; max-width: 860px; }
.change-group h3 { font: 600 16px/1.3 var(--serif); margin: 0 0 6px; }
.change-group ul { margin: 0; padding-left: 18px; }
.link-button { border: 0; background: none; padding: 0; color: var(--fjord); text-decoration: underline; cursor: pointer; font: inherit; }

@media (max-width: 899px) {
  body { height: auto; display: block; }
  .topbar { padding: 12px 16px; }
  .views { width: 100%; }
  .views button { flex: 1; padding: 8px 6px; }
  main { display: block; }
  body[data-tab="browse"] #view-browse,
  body[data-tab="compare"] #view-compare,
  body[data-tab="changes"] #view-changes { display: block; }
  .rail { width: auto; border-right: 0; }
  body[data-screen="record"] .rail { display: none; }
  body[data-screen="list"] .record-pane { display: none; }
  .record { padding: 16px 16px 48px; }
  .button.back { display: inline-block; margin-bottom: 16px; }
  .identity { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .wide { padding: 16px; }
  .compare-controls label { flex: 1 1 100%; }
  .compare-table th, .compare-table td { min-width: 150px; padding: 8px 10px; }
  .compare-table tbody th { min-width: 118px; }
}
@media (prefers-reduced-motion: reduce) {
  .fact.flash { animation: none; outline: 2px solid var(--fjord); }
}
</style>
</head>
<body data-tab="browse" data-screen="list">

<header class="topbar">
  <h1 class="wordmark">Signalpost</h1>
  <p class="run-summary" id="runSummary"></p>
  <nav class="views" aria-label="Views">
    <button type="button" data-tab="browse" aria-pressed="true">Companies</button>
    <button type="button" data-tab="compare" aria-pressed="false">Compare</button>
    <button type="button" data-tab="changes" aria-pressed="false">Changes</button>
  </nav>
</header>

<main>
  <div id="view-browse" class="view">
    <aside class="rail" aria-label="Companies">
      <div class="finder">
        <input type="search" id="searchInput" class="search-input" placeholder="Name or organisation number" aria-label="Search by company name or organisation number" autocomplete="off">
        <div class="filters" id="filters"></div>
        <p class="result-count" id="resultCount" aria-live="polite"></p>
      </div>
      <ul class="company-list" id="companyList"></ul>
    </aside>
    <div class="record-pane">
      <article class="record" id="companyContent"></article>
    </div>
  </div>

  <div id="view-compare" class="view">
    <div class="wide">
      <h2>Compare companies</h2>
      <p class="lede">Pick two or three companies. Each value comes from the same sources as the company's record; an empty cell means we found nothing we could verify.</p>
      <div class="compare-controls">
        <label>First company<select id="compareSelectA" class="compare-select"></select></label>
        <label>Second company<select id="compareSelectB" class="compare-select"></select></label>
        <label>Third company (optional)<select id="compareSelectC" class="compare-select"></select></label>
      </div>
      <div class="table-wrap"><table class="compare-table" id="compareTable"></table></div>
    </div>
  </div>

  <div id="view-changes" class="view">
    <div class="wide">
      <h2>Changes since the last run</h2>
      <div id="changesList"></div>
    </div>
  </div>
</main>

<script>
const DATA = __DATA_JSON__;
const byOrg = new Map(DATA.map(c => [c.org, c]));
const FAMILY = {
  official_identity: 'Registry record', financials: 'Annual accounts', roles: 'Roles',
  locations: 'Registered workplaces', verified_website: 'Website', workforce_jobs: 'Workforce and jobs',
  news_activity: 'News', ratings_reviews: 'Reviews', refresh_changes: 'Changes since last run'
};
const STATE = {
  available: ['Found', 'found'], not_found: ['Not found', 'absent'], not_available: ['Not found', 'absent'],
  not_applicable: ['Not applicable', 'absent'], blocked: ['Blocked', 'failed'], ambiguous: ['Ambiguous', 'failed'],
  source_error: ['Source failed', 'failed'], failed: ['Source failed', 'failed']
};
const CHANGE_LABELS = {
  'registry.name': 'Registered name', 'registry.legal_form': 'Legal form', 'registry.employees': 'Registered employees',
  'registry.municipality': 'Municipality', 'registry.website': 'Registered website',
  'registry.latest_submitted_accounts': 'Latest submitted accounts', 'financials.records': 'Annual accounts',
  'financial_history.years': 'Accounts history', 'roles.roles': 'Roles', 'locations.locations': 'Registered workplaces',
  'website.title': 'Website title', 'website.description': 'Website description', 'website.social_links': 'Social profiles'
};
const FILTERS = [
  ['all', 'All', () => true], ['web', 'Website', c => c.found.web], ['fin', 'Accounts', c => c.found.fin],
  ['job', 'Workforce', c => c.found.job], ['rev', 'Reviews', c => c.found.rev], ['news', 'News', c => c.found.news]
];
let selectedOrg = null;
let currentFilter = 'all';
const narrow = window.matchMedia('(max-width: 899px)');
const $ = id => document.getElementById(id);

function escapeHtml(value) {
  if (value === null || value === undefined) return '';
  return String(value).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}
const groupOrg = org => String(org || '').replace(/(\d{3})(?=\d)/g, '$1 ');
const fold = s => String(s || '').toLowerCase().replace(/æ/g, 'ae').replace(/ø/g, 'o').replace(/å/g, 'a')
  .normalize('NFD').replace(/[̀-ͯ]/g, '');
const SMALL_WORDS = new Set(['i', 'og', 'på', 'ved']);
const place = s => String(s || '').toLowerCase().split(/(\s+|-)/)
  .map((w, i) => i > 0 && SMALL_WORDS.has(w) ? w : w.charAt(0).toUpperCase() + w.slice(1)).join('');
const day = ts => ts ? String(ts).slice(0, 10) : '';
const shortUrl = url => { try { const u = new URL(url); return u.host + (u.pathname.length > 1 ? u.pathname : '') + u.search; } catch (e) { return url; } };
const absent = (text = 'Not found') => `<span class="absent">${text}</span>`;
const link = (url, text) => `<a href="${escapeHtml(url)}" target="_blank" rel="noopener">${escapeHtml(text || shortUrl(url))}</a>`;
function money(n, currency) {
  if (n === null || n === undefined) return null;
  const a = Math.abs(n);
  return a >= 1e6 ? `${(n / 1e6).toFixed(2)} M${currency}` : a >= 1e3 ? `${Math.round(n / 1e3)}k ${currency}` : `${n} ${currency}`;
}

/* Find */
function renderFilters() {
  $('filters').innerHTML = FILTERS.map(([key, label, test]) => {
    const n = DATA.filter(test).length;
    return `<button type="button" class="filter-chip" data-filter="${key}" aria-pressed="${key === currentFilter}" ${n === 0 ? 'disabled' : ''}>${label} <span class="count">${n}</span></button>`;
  }).join('');
}
function matches(c, query) {
  if (!query) return true;
  const digits = query.replace(/\s/g, '');
  if (/^\d+$/.test(digits)) return c.org.includes(digits);
  return fold(c.name).includes(fold(query));
}
function handleSearch() {
  const query = $('searchInput').value.trim();
  const test = FILTERS.find(f => f[0] === currentFilter)[2];
  const rows = DATA.filter(c => test(c) && matches(c, query));
  $('resultCount').textContent = rows.length === DATA.length ? `${rows.length} companies` : `${rows.length} of ${DATA.length} companies`;
  $('companyList').innerHTML = rows.length ? rows.map(c => `
    <li><button type="button" class="company-item" data-org="${c.org}" aria-current="${c.org === selectedOrg}">
      <span class="item-name">${escapeHtml(c.name)}</span>
      <span class="item-sub"><span class="num">${groupOrg(c.org)}</span><span>${escapeHtml(place(c.municipality))}</span></span>
    </button></li>`).join('')
    : `<li class="empty">No company matches. Search by name or the 9-digit organisation number.</li>`;
}
function selectCompany(org, { show = true } = {}) {
  if (!byOrg.has(org)) return;
  selectedOrg = org;
  history.replaceState(null, '', '#' + org);
  document.querySelectorAll('.company-item').forEach(b => b.setAttribute('aria-current', String(b.dataset.org === org)));
  renderCompanyDetails();
  if (show) {
    document.body.dataset.screen = 'record';
    document.querySelector('.record-pane').scrollTop = 0;
    if (narrow.matches) window.scrollTo(0, 0);
  }
}

/* Record */
function scrollToClaim(claimId) {
  const card = $('card-' + claimId);
  if (!card) return;
  const smooth = !window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  card.scrollIntoView({ behavior: smooth ? 'smooth' : 'auto', block: 'center' });
  card.classList.remove('flash');
  void card.offsetWidth;
  card.classList.add('flash');
}
function renderCompanyDetails() {
  const c = byOrg.get(selectedOrg);
  const box = $('companyContent');
  if (!c) { box.innerHTML = '<p class="empty">Pick a company from the list to see its record.</p>'; return; }
  const facts = new Map(c.facts.map(f => [f.id, f]));
  const cite = text => escapeHtml(text).replace(/\[(CLM-[A-Z0-9]+-[0-9]+)\]([.,;:]?)/g, (m, id, punct) =>
    `<span class="nowrap"><button type="button" class="cite" data-claim="${id}" title="Show the source">${escapeHtml(FAMILY[facts.get(id)?.family] || id)}</button>${punct}</span>`);
  const identity = [
    ['Legal form', c.legal_form],
    ['Municipality', c.municipality && place(c.municipality)],
    ['Industry', c.industry && (c.industry_code ? `${c.industry} (${c.industry_code})` : c.industry)],
    ['Registered employees', c.employees],
  ];
  box.innerHTML = `
    <button type="button" class="button back" id="backToList">All companies</button>
    <p class="anchor"><small>Org. nr.</small><span class="digits">${groupOrg(c.org)}</span></p>
    <h2 class="name">${escapeHtml(c.name)}</h2>
    <dl class="identity">${identity.map(([k, v]) => `<div><dt>${k}</dt><dd>${v === null || v === undefined || v === '' ? absent('Not registered') : escapeHtml(v)}</dd></div>`).join('')}</dl>
    <div class="actions">
      <a class="button" href="https://virksomhet.brreg.no/oppslag/enheter/${c.org}" target="_blank" rel="noopener">Open in Brønnøysund</a>
      <button type="button" class="button" id="copyOrg">Copy organisation number</button>
    </div>
    ${c.summary.length ? `<h3>Summary</h3><div class="summary">${c.summary.map(s => `<p><span class="label">${escapeHtml(s.label)}.</span> ${cite(s.text)}</p>`).join('')}</div>` : ''}
    <h3>Facts and sources</h3>
    <ol class="facts">${c.facts.map(f => {
      const [stateText, stateKind] = STATE[f.status] || [f.status || 'Unknown', 'absent'];
      return `<li class="fact" id="card-${escapeHtml(f.id)}">
        <div class="fact-head"><span class="fact-title">${escapeHtml(FAMILY[f.family] || f.title)}</span><span class="state state-${stateKind}">${escapeHtml(stateText)}</span></div>
        ${f.text ? `<p class="fact-text">${escapeHtml(f.text)}</p>` : ''}
        <p class="fact-source">${f.source_url ? `Source ${link(f.source_url)}` : 'No source page'}${f.retrieved_at ? `, retrieved ${escapeHtml(day(f.retrieved_at))}` : ''}</p>
        ${f.sha256 ? `<details><summary>Content hash</summary><code>sha256 ${escapeHtml(f.sha256)}</code></details>` : ''}
      </li>`;
    }).join('')}</ol>`;
}

/* Compare */
function initCompareSelectors() {
  const a = $('compareSelectA');
  if (a.options.length) return;
  const options = DATA.map(c => `<option value="${c.org}">${escapeHtml(c.name)} (${groupOrg(c.org)})</option>`).join('');
  a.innerHTML = options;
  $('compareSelectB').innerHTML = options;
  $('compareSelectC').innerHTML = '<option value="">None</option>' + options;
  const first = selectedOrg || (DATA[0] && DATA[0].org);
  a.value = first;
  const second = DATA.find(c => c.org !== first);
  if (second) $('compareSelectB').value = second.org;
}
function renderCompare() {
  const picks = ['compareSelectA', 'compareSelectB', 'compareSelectC'].map(id => byOrg.get($(id).value)).filter(Boolean);
  const latest = c => c.accounts[0] || null;
  const amount = (c, key) => { const r = latest(c); return r && money(r[key], r.currency); };
  const person = (c, code) => (c.roles.find(r => r.code === code) || {}).name;
  const rows = [
    ['Organisation number', c => `<span class="num">${groupOrg(c.org)}</span>`],
    ['Legal form', c => escapeHtml(c.legal_form)],
    ['Municipality', c => escapeHtml(c.municipality && place(c.municipality))],
    ['Industry', c => escapeHtml(c.industry)],
    ['Registered employees', c => escapeHtml(c.employees)],
    ['Accounts year', c => latest(c) && (c.accounts_url ? link(c.accounts_url, latest(c).year) : escapeHtml(latest(c).year))],
    ['Revenue', c => escapeHtml(amount(c, 'revenue'))],
    ['Operating result', c => escapeHtml(amount(c, 'operating_result'))],
    ['Equity', c => escapeHtml(amount(c, 'equity'))],
    ['General manager', c => escapeHtml(person(c, 'DAGL'))],
    ['Board chair', c => escapeHtml(person(c, 'LEDE'))],
    ['Registered workplaces', c => c.locations === null ? '' : escapeHtml(c.locations)],
    ['Website', c => c.website && link(c.website)],
    ['Social profiles', c => c.social.map(s => link(s.url, s.platform)).join(', ')],
    ['Customer rating', c => c.review && c.review.rating != null ? link(c.review.url, `${c.review.rating}/${c.review.scale}` + (c.review.count != null ? ` (${c.review.count} reviews)` : '')) : null],
    ['Directory profile score', c => c.review && c.review.rating == null ? link(c.review.url, `${c.review.score}/${c.review.scale}`) : null],
  ];
  $('compareTable').innerHTML =
    `<thead><tr><th scope="col">Field</th>${picks.map(c => `<th scope="col">${escapeHtml(c.name)}</th>`).join('')}</tr></thead><tbody>` +
    rows.map(([label, get]) => `<tr><th scope="row">${label}</th>${picks.map(c => { const v = get(c); return `<td>${v === null || v === undefined || v === '' ? absent() : v}</td>`; }).join('')}</tr>`).join('') +
    '</tbody>';
}

/* Changes */
function renderChanges() {
  const run = (DATA[0] && DATA[0].run) || {};
  const changed = DATA.filter(c => c.changes.length);
  const value = v => {
    if (v === null || v === undefined || v === '') return 'empty';
    const text = typeof v === 'object' ? JSON.stringify(v) : String(v);
    return escapeHtml(text.length > 200 ? text.slice(0, 200) + '…' : text);
  };
  const head = run.run_id ? `<p class="lede">Run ${escapeHtml(run.run_id)}, completed ${escapeHtml(day(run.completed_at))}.</p>` : '';
  $('changesList').innerHTML = head + (changed.length ? changed.map(c => `
    <section class="change-group">
      <h3><button type="button" class="link-button" data-org="${c.org}">${escapeHtml(c.name)}</button> <span class="num">${groupOrg(c.org)}</span></h3>
      <ul>${c.changes.map(ch => typeof ch !== 'object' ? `<li>${escapeHtml(ch)}</li>` :
        `<li>${escapeHtml(CHANGE_LABELS[ch.field] || ch.field)} changed from ${value(ch.old_value)} to ${value(ch.new_value)}${ch.source_url ? ` (source ${link(ch.source_url)}${ch.retrieved_at ? `, retrieved ${escapeHtml(day(ch.retrieved_at))}` : ''})` : ''}</li>`).join('')}</ul>
    </section>`).join('')
    : '<p class="empty">No changes recorded in this run. A first run has no earlier snapshot to compare against.</p>');
}

/* Navigation */
function switchTab(tab) {
  document.body.dataset.tab = tab;
  document.querySelectorAll('.views button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.tab === tab)));
  if (tab === 'compare') { initCompareSelectors(); renderCompare(); }
  if (tab === 'changes') renderChanges();
  if (narrow.matches) window.scrollTo(0, 0);
}

document.addEventListener('click', event => {
  const target = event.target.closest('button, a');
  if (!target) return;
  if (target.dataset.tab) switchTab(target.dataset.tab);
  else if (target.dataset.filter) { currentFilter = target.dataset.filter; renderFilters(); handleSearch(); }
  else if (target.dataset.claim) scrollToClaim(target.dataset.claim);
  else if (target.dataset.org) { switchTab('browse'); selectCompany(target.dataset.org); }
  else if (target.id === 'backToList') { document.body.dataset.screen = 'list'; $('searchInput').focus(); }
  else if (target.id === 'copyOrg') {
    const done = text => { target.textContent = text; setTimeout(() => { target.textContent = 'Copy organisation number'; }, 1500); };
    (navigator.clipboard ? navigator.clipboard.writeText(selectedOrg) : Promise.reject())
      .then(() => done('Copied'), () => done('Copy failed: select the number above'));
  }
});
$('searchInput').addEventListener('input', handleSearch);
window.addEventListener('hashchange', () => {
  const org = location.hash.slice(1);
  if (byOrg.has(org) && org !== selectedOrg) { switchTab('browse'); selectCompany(org); }
});
['compareSelectA', 'compareSelectB', 'compareSelectC'].forEach(id => $(id).addEventListener('change', renderCompare));
document.addEventListener('keydown', event => {
  if (event.key === '/' && !['INPUT', 'SELECT', 'TEXTAREA'].includes(document.activeElement.tagName)) {
    event.preventDefault();
    switchTab('browse');
    document.body.dataset.screen = 'list';
    $('searchInput').focus();
  }
});

const count = test => DATA.filter(test).length;
$('runSummary').textContent = `${DATA.length} companies: ${count(c => c.found.web)} with a verified website, ${count(c => c.found.fin)} with annual accounts.`;
renderFilters();
const linked = location.hash.slice(1);
selectedOrg = byOrg.has(linked) ? linked : (DATA[0] && DATA[0].org);
handleSearch();
renderCompanyDetails();
const current = document.querySelector('.company-item[aria-current="true"]');
if (current) current.scrollIntoView({ block: 'nearest' });
if (byOrg.has(linked)) document.body.dataset.screen = 'record';
</script>
</body>
</html>
"""


def generate_html_viewer(
    envelopes_or_profiles: list[dict[str, Any]],
    output_path: Path,
    title: str = "Signalpost company viewer",
) -> Path:
    """Write the self-contained viewer for these envelopes (or bare profiles) to output_path."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    views = [company_view(item) for item in envelopes_or_profiles]
    # "<" is escaped so no page text (e.g. "</script>" in a website excerpt) can end the script early.
    data_json = json.dumps(views, ensure_ascii=False).replace("<", "\\u003c")
    html_content = VIEWER_TEMPLATE.replace("__TITLE__", html.escape(title)).replace("__DATA_JSON__", data_json)
    output_path.write_text(html_content, encoding="utf-8")
    return output_path
