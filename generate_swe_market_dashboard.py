"""
One-off export: build a self-contained HTML dashboard of all US software-
engineering-shaped postings currently on file, grouped by company, with
keyword search/filter chips and a salary distribution view. No LLM calls,
no resume-fit scoring -- this displays whatever ats_score/recruiter_fit_score
already exist on Posting (see ats_score_prompt.md for where those come from);
this script never computes them. Not the personalized ATS scorer (see
score_bay_area_postings.py for that).

Reconstructed from the surviving swe_market_dashboard.html output after the
original script was accidentally deleted -- the filtering rules below (US
inclusion, seniority exclusion, tag vocabulary, CSS/JS) are inferred from
that compiled output's footer text and embedded script, not restored from
the original source. Treat this as a rebuild, not a byte-exact restore.

Run: python generate_swe_market_dashboard.py
"""

import json
import os
import re
from collections import Counter
from datetime import datetime, timedelta, timezone
from statistics import mean, median, quantiles

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dj_config.settings")
django.setup()

from django.db.models import Q  # noqa: E402

from score_bay_area_postings import (  # noqa: E402
    DISQUALIFY_RE,
    SWE_TITLE_PATTERNS,
    is_hardware_flavored_role,
)
from tracker import features  # noqa: E402
from tracker.features import TAG_PATTERNS  # noqa: E402
from tracker.location_utils import classify_location  # noqa: E402
from tracker.models import Posting  # noqa: E402

OUT_PATH = os.path.join(os.path.dirname(__file__), "swe_market_dashboard.html")
WINDOW_DAYS = 120
REFRESH_WINDOW_HOURS = 6

# Excludes Staff(non-technical)/Lead/Principal outright -- market-wide browse
# tool, not scored against one candidate's level, so an over-leveled listing
# is just noise here. Senior and "Member of Technical Staff" are explicitly
# ALLOWED: the negative lookbehind keeps "staff" from matching when preceded
# by "technical " (MTS is a normal IC title, not a seniority signal), and
# "senior" simply isn't in this pattern at all.
SENIORITY_EXCLUDE_RE = re.compile(
    r"principal|tech(nical)?\s+lead|(?<!technical )staff|\blead\b",
    re.IGNORECASE,
)
# Founding Engineer roles excluded outright -- early-stage-startup-flavored,
# not a signal this dashboard wants to surface.
FOUNDING_ENGINEER_RE = re.compile(r"founding engineer", re.IGNORECASE)

# The description-level half of this exclusion (a clean title whose body
# says "Staff/Lead/Principal ... Engineer") and the filter-chip tag
# vocabulary live in tracker/features.py, extracted once per description.

PLATFORM_LABELS = {
    "ashby": "Ashby",
    "greenhouse": "Greenhouse",
    "lever": "Lever",
    "smartrecruiters": "SmartRecruiters",
    "workable": "Workable",
    "gem": "Gem",
    "breezy": "Breezy",
    "rippling": "Rippling",
}

WORKPLACE_PILL = {
    "remote": "pill--remote",
    "hybrid": "pill--hybrid",
    "onsite": "pill--onsite",
}


def build_title_q() -> Q:
    q = Q()
    for pattern in SWE_TITLE_PATTERNS:
        q |= Q(title__iregex=pattern)
    return q


def is_overleveled(title: str, content) -> bool:
    """True for Staff(non-technical)/Lead/Principal -- Senior and Member of
    Technical Staff are allowed through, see SENIORITY_EXCLUDE_RE."""
    if SENIORITY_EXCLUDE_RE.search(title or ""):
        return True
    return bool(content and content.overleveled_signal)


def us_region_state(location: str, locations: list) -> tuple[str, str]:
    """(region, state) for one posting -- the first structured Location row
    if the posting has any (same "pick one" simplification the company-level
    states aggregate already lives with), else classify the raw ATS location
    string directly. Mirrors the pattern rank_preferred_companies.py uses."""
    if locations:
        loc = locations[0]
        return loc.region, loc.state
    result = classify_location(location)
    return result.region, result.state


def fmt_comp(cents) -> str:
    return f"${cents:,.0f}" if cents else "—"


def fmt_comp_k(cents) -> str:
    return f"${round(cents / 1000)}K"


def fmt_date(dt) -> str:
    return f"{dt.strftime('%b')} {dt.day}" if dt else "—"


def epoch_ms(dt) -> int:
    return int(dt.timestamp() * 1000) if dt else 0


def esc(s) -> str:
    return (
        (s or "")
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )


def main():
    cutoff = datetime.now(timezone.utc) - timedelta(days=WINDOW_DAYS)
    qs = (
        Posting.objects.filter(build_title_q(), posted_at__gte=cutoff)
        .exclude(title__iregex=DISQUALIFY_RE.pattern)
        .select_related("company", "content")
        .defer("content__text")
        .prefetch_related("locations")
    )

    companies = {}  # company_id -> {"company": Company, "rows": [...]}
    tag_counts = Counter()
    state_counts = Counter()
    comp_values = []
    latest_first_seen_ms = 0
    platforms_seen = set()

    for p in qs:
        if FOUNDING_ENGINEER_RE.search(p.title or ""):
            continue
        if is_hardware_flavored_role(p.title, p.content):
            continue
        if is_overleveled(p.title, p.content):
            continue

        locs = list(p.locations.all())
        region, state = us_region_state(p.location, locs)
        if region not in ("us", "remote"):
            continue

        tags = features.posting_tags(p.title, p.content)
        for t in tags:
            tag_counts[t] += 1

        row_state = state or ("remote" if region == "remote" else "")
        state_counts[row_state] += 1

        if p.avg_comp:
            comp_values.append(p.avg_comp)

        first_seen_ms = epoch_ms(p.first_seen)
        latest_first_seen_ms = max(latest_first_seen_ms, first_seen_ms)
        platforms_seen.add(p.company.ats_platform)

        entry = companies.setdefault(p.company_id, {"company": p.company, "rows": []})
        entry["rows"].append(
            {
                "posting": p,
                "tags": tags,
                "state": row_state,
                "first_seen_ms": first_seen_ms,
            }
        )

    total_postings = sum(len(e["rows"]) for e in companies.values())
    total_companies = len(companies)

    # ---- render per-company blocks ----
    company_blocks = []
    for entry in companies.values():
        company = entry["company"]
        rows = entry["rows"]
        comp_maxes = [r["posting"].avg_comp for r in rows if r["posting"].avg_comp]
        ats_maxes = [r["posting"].ats_score for r in rows if r["posting"].ats_score]
        fit_maxes = [
            r["posting"].recruiter_fit_score
            for r in rows
            if r["posting"].recruiter_fit_score
        ]
        posted_ats = [
            epoch_ms(r["posting"].posted_at) for r in rows if r["posting"].posted_at
        ]
        states = sorted(
            {r["state"] for r in rows if r["state"] and r["state"] != "remote"}
        )
        rank = company.preference_rank

        name = (company.name or company.slug).capitalize()
        platform_label = PLATFORM_LABELS.get(
            company.ats_platform, company.ats_platform.capitalize()
        )
        rank_pill = (
            f'<span class="pill pill--rank{rank}">Rank {rank}</span>'
            if rank in (1, 2, 3)
            else ""
        )
        comp_meta = (
            f'<span class="company-comp num">{fmt_comp_k(min(comp_maxes))}&ndash;{fmt_comp_k(max(comp_maxes))}</span>'
            if comp_maxes
            else ""
        )

        row_html = []
        for r in sorted(rows, key=lambda r: r["first_seen_ms"], reverse=True):
            p = r["posting"]
            workplace_key = (p.workplace_type or "").lower()
            pill_class = WORKPLACE_PILL.get(workplace_key, "pill--unknown")
            setting_html = (
                f'<span class="pill {pill_class}">{esc(p.workplace_type) or "—"}</span>'
            )
            tag_spans = "".join(
                f'<span class="tag">{esc(label)}</span>'
                for slug, label, _ in TAG_PATTERNS
                if slug in r["tags"]
            )
            search_blob = esc(f"{p.title} {name} {p.location}".lower())
            row_html.append(
                f'<tr class="role-row" data-id="{esc(p.id)}" data-seen="{"1" if p.seen_at else ""}" '
                f'data-tags="{" ".join(r["tags"])}" data-state="{esc(r["state"])}" '
                f'data-first-seen="{r["first_seen_ms"]}" data-ats="{p.ats_score or ""}" '
                f'data-fit="{p.recruiter_fit_score or ""}" data-search="{search_blob}">'
                f'<td class="cell-seen"><button type="button" class="seen-btn" title="Toggle seen" aria-label="Toggle seen">&#10003;</button></td>'
                f'<td class="cell-title"><a href="{esc(p.public_url)}" target="_blank" rel="noopener">{esc(p.title)}</a></td>'
                f'<td class="cell-loc" title="{esc(p.location)}">{esc(p.location) or "—"}</td>'
                f"<td>{setting_html}</td>"
                f'<td class="cell-comp num">{fmt_comp(p.avg_comp)}</td>'
                f'<td class="cell-date num">{fmt_date(p.posted_at)}</td>'
                f'<td class="cell-score num">{p.ats_score or "—"}</td>'
                f'<td class="cell-score num">{p.recruiter_fit_score or "—"}</td>'
                f'<td class="cell-tags">{tag_spans}</td>'
                f"</tr>"
            )

        company_blocks.append(
            (
                len(rows),
                f'<details class="company" data-company-search="{esc(name.lower())}" '
                f'data-comp-max="{max(comp_maxes) if comp_maxes else 0}" '
                f'data-ats-max="{max(ats_maxes) if ats_maxes else 0}" '
                f'data-fit-max="{max(fit_maxes) if fit_maxes else 0}" '
                f'data-latest-posted="{max(posted_ats) if posted_ats else 0}" '
                f'data-rank="{rank if rank is not None else ""}" data-states="{" ".join(states)}">'
                f'<summary><span class="company-name">{esc(name)}'
                f'<span class="pill pill--platform pill--platform-{company.ats_platform}">{esc(platform_label)}</span>'
                f"{rank_pill}</span>"
                f'<span class="company-meta"><span class="company-count">{len(rows)} role{"s" if len(rows) != 1 else ""}</span>'
                f"{comp_meta}</span></summary>"
                f'<table><thead><tr><th class="cell-seen" title="Seen">Seen</th><th>Role</th><th>Location</th><th>Setting</th><th class="num">Comp</th>'
                f'<th class="num">Posted</th><th class="num">ATS</th><th class="num">Fit</th><th>Skills</th></tr></thead>'
                f"<tbody>{''.join(row_html)}</tbody></table></details>",
            )
        )

    company_blocks.sort(key=lambda t: t[0], reverse=True)
    company_html = "\n".join(block for _, block in company_blocks)

    # ---- controls: state filter, chips ----
    remote_count = state_counts.pop("remote", 0) + state_counts.pop("", 0)
    state_options = ['<option value="">All locations</option>']
    for state, count in sorted(
        state_counts.items(), key=lambda kv: kv[1], reverse=True
    ):
        state_options.append(
            f'<option value="{esc(state)}">{esc(state)} ({count})</option>'
        )
    state_options.append(
        f'<option value="remote">Remote / unspecified ({remote_count})</option>'
    )

    chip_html = "".join(
        f'<button type="button" class="chip" data-tag="{slug}">{esc(label)} <span class="chip-count">{tag_counts[slug]}</span></button>'
        for slug, label, count in sorted(
            ((s, lbl, tag_counts[s]) for s, lbl, _ in TAG_PATTERNS),
            key=lambda t: t[2],
            reverse=True,
        )
        if tag_counts[slug]
    )

    # ---- stats panel ----
    disclosed = len(comp_values)
    if disclosed:
        med = median(comp_values)
        avg = mean(comp_values)
        if disclosed >= 4:
            q25, _, q75 = quantiles(comp_values, n=4)
        else:
            q25 = q75 = med
        comp_range = (
            f"{fmt_comp_k(min(comp_values))}&ndash;{fmt_comp_k(max(comp_values))}"
        )
        stats_html = f"""
      <div class="stat"><div class="stat-label">Disclosed comp</div><div class="stat-value num">{disclosed:,} <span style="font-size:12px;color:var(--ink-muted);font-weight:400;">of {total_postings:,}</span></div></div>
      <div class="stat"><div class="stat-label">Median</div><div class="stat-value num">{fmt_comp(med)}</div></div>
      <div class="stat"><div class="stat-label">Mean</div><div class="stat-value num">{fmt_comp(avg)}</div></div>
      <div class="stat"><div class="stat-label">25th pct</div><div class="stat-value num">{fmt_comp(q25)}</div></div>
      <div class="stat"><div class="stat-label">75th pct</div><div class="stat-value num">{fmt_comp(q75)}</div></div>
      <div class="stat"><div class="stat-label">Range</div><div class="stat-value num">{comp_range}</div></div>"""
    else:
        stats_html = '<div class="stat"><div class="stat-label">Disclosed comp</div><div class="stat-value num">0</div></div>'

    platform_list = ", ".join(
        PLATFORM_LABELS.get(p, p.capitalize()) for p in sorted(platforms_seen)
    )
    today = datetime.now().strftime("%Y-%m-%d")

    html_out = TEMPLATE.format(
        total_postings=f"{total_postings:,}",
        total_companies=f"{total_companies:,}",
        window_days=WINDOW_DAYS,
        today=today,
        state_options="".join(state_options),
        chips=chip_html,
        stats=stats_html,
        company_list=company_html,
        comp_data=json.dumps(comp_values),
        latest_first_seen_ms=latest_first_seen_ms,
        refresh_window_ms=REFRESH_WINDOW_HOURS * 60 * 60 * 1000,
        undisclosed=f"{total_postings - disclosed:,}",
        platform_list=platform_list,
    )

    with open(OUT_PATH, "w", encoding="utf-8") as f:
        f.write(html_out)

    print(
        f"wrote {total_postings} postings across {total_companies} companies to {OUT_PATH}"
    )
    print(f"disclosed comp: {disclosed}/{total_postings}")


TEMPLATE = """<title>SWE Market Ledger</title>
<style>
:root {{
  --bg: #f4f5f2; --surface: #ffffff; --surface-alt: #eceee9;
  --ink: #1b2320; --ink-muted: #5b665f; --border: #d8dcd4;
  --accent: #a56425; --accent-ink: #2a1b08; --accent-soft: #f1e2cd;
  --teal: #2e6e62; --teal-soft: #e1efeb;
  --danger: #b3441f; --danger-ink: #2a0f08; --danger-soft: #f5ddd3;
  --platform-ashby: #c0392b; --platform-ashby-soft: #f8ddd7;
  --platform-greenhouse: #2f8f4e; --platform-greenhouse-soft: #dcf0e2;
  --platform-gem: #3568c9; --platform-gem-soft: #dde6f8;
  --shadow: 0 1px 2px rgba(27,35,32,0.06), 0 4px 16px rgba(27,35,32,0.05);
  --radius: 8px;
}}
@media (prefers-color-scheme: dark) {{
  :root {{
    --bg: #14171a; --surface: #1b1f23; --surface-alt: #20252a;
    --ink: #e7e9e4; --ink-muted: #9aa39c; --border: #2c3237;
    --accent: #d89a4e; --accent-ink: #1a1206; --accent-soft: #3a2d18;
    --teal: #59b39f; --teal-soft: #1b3530;
    --danger: #d9704a; --danger-ink: #200b06; --danger-soft: #3a1f16;
    --platform-ashby: #e08070; --platform-ashby-soft: #3d211c;
    --platform-greenhouse: #6cc98d; --platform-greenhouse-soft: #1c3324;
    --platform-gem: #7ea6f0; --platform-gem-soft: #1c2a44;
    --shadow: 0 1px 2px rgba(0,0,0,0.3), 0 4px 20px rgba(0,0,0,0.35);
  }}
}}
* {{ box-sizing: border-box; }}
body {{
  margin: 0; background: var(--bg); color: var(--ink);
  font-family: -apple-system, "Segoe UI", "Helvetica Neue", Arial, sans-serif;
  font-size: 14px; line-height: 1.5;
}}
.num {{ font-variant-numeric: tabular-nums; font-family: ui-monospace, "SFMono-Regular", "Cascadia Mono", "Roboto Mono", Menlo, Consolas, monospace; }}
.wrap {{ max-width: 1180px; margin: 0 auto; padding: 28px 20px 80px; }}
header.top {{ margin-bottom: 22px; }}
h1 {{ font-size: 26px; margin: 0 0 4px; letter-spacing: -0.01em; text-wrap: balance; }}
.subtitle {{ color: var(--ink-muted); font-size: 13.5px; margin: 0 0 20px; }}
.subtitle .num {{ color: var(--ink); }}
.controls {{
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  box-shadow: var(--shadow); padding: 14px 16px; margin-bottom: 16px;
}}
.search-row {{ display: flex; gap: 10px; align-items: center; margin-bottom: 12px; }}
#search {{
  flex: 1; padding: 9px 12px; border: 1px solid var(--border); border-radius: 6px;
  background: var(--bg); color: var(--ink); font-size: 14px; font-family: inherit;
}}
#search:focus {{ outline: 2px solid var(--accent); outline-offset: 1px; }}
#result-count {{ color: var(--ink-muted); font-size: 12.5px; white-space: nowrap; }}
#result-count .num {{ color: var(--ink); }}
.sort-select {{
  padding: 8px 10px; border: 1px solid var(--border); border-radius: 6px;
  background: var(--bg); color: var(--ink); font-size: 13px; font-family: inherit;
}}
.checkbox-label {{
  display: inline-flex; align-items: center; gap: 6px; font-size: 13px; color: var(--ink);
  white-space: nowrap; cursor: pointer; user-select: none;
}}
.checkbox-label input {{ accent-color: var(--accent); width: 15px; height: 15px; cursor: pointer; }}
.chip-row {{ display: flex; flex-wrap: wrap; gap: 6px; }}
.chip {{
  border: 1px solid var(--border); background: var(--surface-alt); color: var(--ink);
  border-radius: 999px; padding: 5px 11px; font-size: 12px; cursor: pointer;
  font-family: inherit; display: inline-flex; align-items: center; gap: 6px;
  transition: background 0.12s, border-color 0.12s;
}}
.chip:hover {{ border-color: var(--accent); }}
.chip.active {{ background: var(--accent); color: var(--accent-ink); border-color: var(--accent); font-weight: 600; }}
.chip.excluded {{ background: var(--danger); color: var(--danger-ink); border-color: var(--danger); font-weight: 600; }}
.chip-count {{ opacity: 0.65; font-variant-numeric: tabular-nums; }}
.chip.active .chip-count, .chip.excluded .chip-count {{ opacity: 0.85; }}
.stats-panel {{
  background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius);
  box-shadow: var(--shadow); padding: 16px; margin-bottom: 20px;
  display: grid; grid-template-columns: minmax(240px, 340px) 1fr; gap: 20px; align-items: center;
}}
@media (max-width: 720px) {{ .stats-panel {{ grid-template-columns: 1fr; }} }}
.stat-grid {{ display: grid; grid-template-columns: repeat(3, 1fr); gap: 12px 18px; }}
.stat-label {{ font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--ink-muted); margin-bottom: 3px; }}
.stat-value {{ font-size: 19px; font-weight: 600; }}
#hist {{ width: 100%; height: 96px; display: block; }}
.hist-caption {{ font-size: 11px; color: var(--ink-muted); margin-top: 4px; text-align: center; }}
.company-list {{ display: flex; flex-direction: column; gap: 8px; }}
details.company {{ background: var(--surface); border: 1px solid var(--border); border-radius: var(--radius); overflow: hidden; }}
details.company[data-hidden="true"] {{ display: none; }}
summary {{ list-style: none; cursor: pointer; padding: 12px 16px; display: flex; align-items: center; justify-content: space-between; gap: 12px; }}
summary::-webkit-details-marker {{ display: none; }}
summary:hover {{ background: var(--surface-alt); }}
summary::before {{ content: "\\25B8"; display: inline-block; margin-right: 10px; color: var(--ink-muted); transition: transform 0.15s; font-size: 11px; }}
details[open] > summary::before {{ transform: rotate(90deg); }}
.company-name {{ font-weight: 600; display: flex; align-items: center; }}
.company-meta {{ display: flex; align-items: center; gap: 14px; font-size: 12.5px; color: var(--ink-muted); }}
.company-comp {{ color: var(--accent); font-weight: 600; }}
table {{ width: 100%; border-collapse: collapse; }}
thead th {{
  text-align: left; font-size: 10.5px; text-transform: uppercase; letter-spacing: 0.05em;
  color: var(--ink-muted); font-weight: 600; padding: 6px 16px; border-top: 1px solid var(--border);
  background: var(--surface-alt);
}}
tbody td {{ padding: 9px 16px; border-top: 1px solid var(--border); vertical-align: top; font-size: 13px; }}
tbody tr.role-row[data-hidden="true"] {{ display: none; }}
.cell-seen {{ width: 1%; padding-right: 4px; text-align: center; }}
.seen-btn {{
  width: 22px; height: 22px; border-radius: 50%; border: 1.5px solid var(--border); background: transparent;
  color: transparent; cursor: pointer; font-size: 12px; line-height: 1; padding: 0;
}}
.seen-btn:hover {{ border-color: var(--accent); color: var(--ink-muted); }}
tr.role-row[data-seen="1"] .seen-btn {{ background: var(--accent); border-color: var(--accent); color: #fff; }}
tr.role-row[data-seen="1"] .cell-title a {{ color: var(--ink-muted); font-weight: 400; }}
tr.role-row.seen-pending .seen-btn {{ opacity: 0.5; }}
#seen-status {{ font-size: 12px; color: var(--ink-muted); }}
#seen-status.offline {{ color: #c0392b; }}
.cell-title a {{ color: var(--ink); text-decoration: none; font-weight: 500; }}
.cell-title a:hover {{ color: var(--accent); text-decoration: underline; }}
.cell-loc {{ color: var(--ink-muted); max-width: 220px; }}
.cell-comp {{ white-space: nowrap; }}
.cell-date {{ white-space: nowrap; color: var(--ink-muted); }}
.cell-score {{ white-space: nowrap; color: var(--ink-muted); }}
.cell-tags {{ display: flex; flex-wrap: wrap; gap: 4px; max-width: 260px; }}
.tag {{
  font-family: ui-monospace, "SFMono-Regular", "Cascadia Mono", "Roboto Mono", Menlo, Consolas, monospace;
  font-size: 10.5px; background: var(--teal-soft); color: var(--teal); border-radius: 4px; padding: 2px 6px;
}}
.pill {{ display: inline-block; padding: 2px 8px; border-radius: 999px; font-size: 11px; border: 1px solid var(--border); color: var(--ink-muted); }}
.pill--remote {{ background: var(--teal-soft); color: var(--teal); border-color: transparent; }}
.pill--hybrid {{ background: var(--accent-soft); color: var(--accent); border-color: transparent; }}
.pill--onsite {{ background: var(--surface-alt); color: var(--ink-muted); }}
.pill--rank1 {{ background: var(--accent); color: var(--accent-ink); border-color: transparent; font-weight: 700; margin-left: 8px; }}
.pill--rank2 {{ background: var(--accent-soft); color: var(--accent); border-color: transparent; font-weight: 600; margin-left: 8px; }}
.pill--rank3 {{ background: var(--surface-alt); color: var(--ink-muted); margin-left: 8px; }}
.pill--platform {{ background: var(--surface-alt); color: var(--ink-muted); border-color: transparent; margin-left: 8px; font-family: ui-monospace, "SFMono-Regular", "Cascadia Mono", "Roboto Mono", Menlo, Consolas, monospace; font-size: 10px; text-transform: uppercase; letter-spacing: 0.03em; }}
.pill--platform-ashby {{ background: var(--platform-ashby-soft); color: var(--platform-ashby); }}
.pill--platform-greenhouse {{ background: var(--platform-greenhouse-soft); color: var(--platform-greenhouse); }}
.pill--platform-gem {{ background: var(--platform-gem-soft); color: var(--platform-gem); }}
footer {{ margin-top: 28px; color: var(--ink-muted); font-size: 11.5px; line-height: 1.6; }}
.empty-state {{ text-align: center; padding: 40px 20px; color: var(--ink-muted); display: none; }}
@media (prefers-reduced-motion: reduce) {{ * {{ transition: none !important; }} }}
</style>

<div class="wrap">
  <header class="top">
    <h1>Software Engineering Market Ledger</h1>
    <p class="subtitle">
      <span class="num">{total_postings}</span> US postings across <span class="num">{total_companies}</span> companies &middot;
      Software Engineer / Full-stack / MTS / Platform / Design titles &middot;
      last {window_days} days &middot; generated {today}
    </p>
  </header>

  <div class="controls">
    <div class="search-row">
      <input id="search" type="text" placeholder="Search company, title, or location&hellip;" autocomplete="off" />
      <select id="state-filter" class="sort-select">{state_options}</select>
      <select id="rank-filter" class="sort-select">
        <option value="">All ranks</option>
        <option value="1">Rank 1 only</option>
        <option value="2">Rank 2 only</option>
        <option value="3">Rank 3 only</option>
        <option value="any">Ranked (1&ndash;3)</option>
        <option value="none">Unranked</option>
      </select>
      <select id="sort" class="sort-select">
        <option value="count">Sort: most roles</option>
        <option value="name">Sort: company A&ndash;Z</option>
        <option value="comp">Sort: highest comp</option>
        <option value="rank">Sort: rank</option>
        <option value="posted" selected>Sort: most recently posted</option>
        <option value="ats">Sort: highest ATS score</option>
        <option value="fit">Sort: highest fit score</option>
      </select>
      <select id="day-filter" class="sort-select" title="Filter to postings first discovered by the tracker on a given day (your local time)">
        <option value="">Found: any day</option>
      </select>
      <select id="seen-filter" class="sort-select">
        <option value="">Seen &amp; unseen</option>
        <option value="unseen">Not seen</option>
        <option value="seen">Seen</option>
      </select>
      <label class="checkbox-label" title="When you expand a company, mark its currently visible roles as seen">
        <input type="checkbox" id="seen-on-expand" checked />
        Mark seen on expand
      </label>
      <span id="seen-status"></span>
      <label class="checkbox-label" title="Postings first discovered within the last 6h of the most recent crawl -- brand new to the tracker, not just reconfirmed still live">
        <input type="checkbox" id="recency-filter" />
        New since last refresh
      </label>
      <span id="result-count"></span>
    </div>
    <div class="chip-row" id="chips">{chips}</div>
  </div>

  <div class="stats-panel">
    <div class="stat-grid">{stats}
    </div>
    <div>
      <canvas id="hist"></canvas>
      <div class="hist-caption">Distribution of disclosed base comp</div>
    </div>
  </div>

  <div class="company-list" id="company-list">
{company_list}
  </div>
  <div class="empty-state" id="empty-state">No roles match that filter.</div>

  <footer>
US inclusion requires a positive signal in the location string (a state, "United States"/"USA", or "Remote") &mdash; postings naming a recognized non-US country/city are excluded even if they also match a positive signal, and postings with no signal at all are excluded rather than guessed. Titles containing Senior/Sr/Staff/Lead/Principal are excluded, as are postings whose description states a seniority level even when the title is clean (e.g. "we're looking for a Senior/Lead Backend Engineer"). Comp reflects each platform's disclosed range where available &mdash; {undisclosed} postings don't disclose one. Data pulled from {platform_list} public job-board APIs, {window_days}-day rolling window from {today}.
  </footer>
</div>

<script>
const compData = {comp_data};
const latestFirstSeenMs = {latest_first_seen_ms};
const refreshWindowMs = {refresh_window_ms};

function drawHist() {{
  const canvas = document.getElementById('hist');
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  canvas.width = w * dpr; canvas.height = h * dpr;
  const ctx = canvas.getContext('2d');
  ctx.scale(dpr, dpr);
  ctx.clearRect(0, 0, w, h);
  if (!compData.length) return;

  const bucketSize = 20000;
  const maxV = Math.min(Math.max(...compData), 400000);
  const buckets = {{}};
  for (const v of compData) {{
    const b = Math.min(Math.floor(v / bucketSize) * bucketSize, Math.floor(maxV / bucketSize) * bucketSize);
    buckets[b] = (buckets[b] || 0) + 1;
  }}
  const keys = Object.keys(buckets).map(Number).sort((a, b) => a - b);
  const maxCount = Math.max(...keys.map(k => buckets[k]));
  const barW = w / keys.length;
  const styles = getComputedStyle(document.documentElement);
  const accent = styles.getPropertyValue('--accent').trim();
  const muted = styles.getPropertyValue('--ink-muted').trim();

  keys.forEach((k, i) => {{
    const count = buckets[k];
    const barH = (count / maxCount) * (h - 16);
    const x = i * barW;
    ctx.fillStyle = accent;
    ctx.globalAlpha = 0.85;
    ctx.fillRect(x + 1, h - barH, barW - 2, barH);
    ctx.globalAlpha = 1;
  }});
  ctx.fillStyle = muted;
  ctx.font = '10px ui-monospace, monospace';
  ctx.fillText('$' + Math.round(keys[0]/1000) + 'K', 2, h - 2);
  ctx.textAlign = 'right';
  ctx.fillText('$' + Math.round((keys[keys.length-1]+bucketSize)/1000) + 'K+', w - 2, h - 2);
  ctx.textAlign = 'left';
}}
drawHist();
window.addEventListener('resize', () => requestAnimationFrame(drawHist));

const searchInput = document.getElementById('search');
const chipsEl = document.getElementById('chips');
const resultCount = document.getElementById('result-count');
const companyList = document.getElementById('company-list');
const emptyState = document.getElementById('empty-state');
const sortSelect = document.getElementById('sort');
const stateFilter = document.getElementById('state-filter');
const rankFilter = document.getElementById('rank-filter');
const recencyFilter = document.getElementById('recency-filter');
const dayFilter = document.getElementById('day-filter');
const seenFilter = document.getElementById('seen-filter');
const seenOnExpand = document.getElementById('seen-on-expand');
const seenStatus = document.getElementById('seen-status');
const chipState = new Map();

// ---- seen tracking (backed by Django: python manage.py runserver, then /swe/) ----
const SEEN_API = location.protocol === 'file:' ? null : '/swe/api/seen/';
let seenOnline = false;

function setSeenStatus(text, offline) {{
  seenStatus.textContent = text;
  seenStatus.classList.toggle('offline', !!offline);
}}

try {{
  const saved = localStorage.getItem('seenOnExpand');
  if (saved !== null) seenOnExpand.checked = saved === '1';
}} catch (e) {{}}
seenOnExpand.addEventListener('change', () => {{
  try {{ localStorage.setItem('seenOnExpand', seenOnExpand.checked ? '1' : '0'); }} catch (e) {{}}
}});

async function loadSeen() {{
  if (!SEEN_API) {{
    setSeenStatus('Seen read-only: open http://127.0.0.1:8000/swe/ to edit', true);
    return;
  }}
  try {{
    const res = await fetch(SEEN_API);
    if (!res.ok) throw new Error(res.status);
    const seen = new Set((await res.json()).seen);
    companyList.querySelectorAll('tr.role-row').forEach(row => {{
      row.setAttribute('data-seen', seen.has(row.getAttribute('data-id')) ? '1' : '');
    }});
    seenOnline = true;
    setSeenStatus('');
    applyFilter();
  }} catch (e) {{
    setSeenStatus('Seen sync offline (is runserver up?)', true);
  }}
}}

async function setSeen(rows, seen) {{
  rows = rows.filter(r => (r.getAttribute('data-seen') === '1') !== seen);
  if (!rows.length) return;
  if (!seenOnline) {{ setSeenStatus('Seen sync offline: change not saved', true); return; }}
  const prev = rows.map(r => r.getAttribute('data-seen'));
  rows.forEach(r => {{ r.setAttribute('data-seen', seen ? '1' : ''); r.classList.add('seen-pending'); }});
  try {{
    const res = await fetch(SEEN_API, {{
      method: 'POST',
      headers: {{ 'Content-Type': 'application/json' }},
      body: JSON.stringify({{ ids: rows.map(r => r.getAttribute('data-id')), seen }}),
    }});
    if (!res.ok) throw new Error(res.status);
    setSeenStatus('');
  }} catch (e) {{
    rows.forEach((r, i) => r.setAttribute('data-seen', prev[i]));
    setSeenStatus('Save failed: seen change reverted', true);
  }} finally {{
    rows.forEach(r => r.classList.remove('seen-pending'));
  }}
}}

companyList.addEventListener('click', e => {{
  const btn = e.target.closest('.seen-btn');
  if (btn) {{
    const row = btn.closest('tr.role-row');
    setSeen([row], row.getAttribute('data-seen') !== '1');
    return;
  }}
  // Only a user click on the header counts as "expanding" -- filters also
  // auto-open companies, and those must not mass-mark anything.
  const summary = e.target.closest('summary');
  if (summary && seenOnExpand.checked) {{
    const company = summary.parentElement;
    if (!company.open) {{
      setSeen([...company.querySelectorAll('tr.role-row:not([data-hidden="true"])')], true);
    }}
  }}
}});

function localDayKey(ms) {{
  const d = new Date(ms);
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') + '-' + String(d.getDate()).padStart(2, '0');
}}

(function populateDayFilter() {{
  const counts = new Map();
  companyList.querySelectorAll('tr.role-row').forEach(row => {{
    const ms = parseInt(row.getAttribute('data-first-seen'), 10);
    if (!ms) return;
    const key = localDayKey(ms);
    row.setAttribute('data-first-seen-day', key);
    counts.set(key, (counts.get(key) || 0) + 1);
  }});
  const todayKey = localDayKey(Date.now());
  const yesterdayKey = localDayKey(Date.now() - 86400000);
  [...counts.keys()].sort().reverse().slice(0, 30).forEach(key => {{
    const [y, m, d] = key.split('-').map(Number);
    const label = key === todayKey ? 'Today'
      : key === yesterdayKey ? 'Yesterday'
      : new Date(y, m - 1, d).toLocaleDateString(undefined, {{ weekday: 'short', month: 'short', day: 'numeric' }});
    const opt = document.createElement('option');
    opt.value = key;
    opt.textContent = `Found: ${{label}} (${{counts.get(key).toLocaleString()}})`;
    dayFilter.appendChild(opt);
  }});
}})();

function applyFilter() {{
  const q = searchInput.value.trim().toLowerCase();
  const stateVal = stateFilter.value;
  const rankVal = rankFilter.value;
  const recencyOn = recencyFilter.checked;
  const dayVal = dayFilter.value;
  const seenVal = seenFilter.value;
  const recencyCutoffMs = latestFirstSeenMs - refreshWindowMs;
  const includeTags = [...chipState.entries()].filter(([, s]) => s === 'include').map(([t]) => t);
  const excludeTags = [...chipState.entries()].filter(([, s]) => s === 'exclude').map(([t]) => t);
  let visibleRoles = 0, visibleCompanies = 0;

  companyList.querySelectorAll('details.company').forEach(company => {{
    const companyRank = company.getAttribute('data-rank') || '';
    const matchesRank = !rankVal
      || (rankVal === 'any' ? companyRank !== '' : rankVal === 'none' ? companyRank === '' : companyRank === rankVal);

    let companyHasVisible = false;
    company.querySelectorAll('tr.role-row').forEach(row => {{
      const text = row.getAttribute('data-search') || '';
      const tags = (row.getAttribute('data-tags') || '').split(' ');
      const state = row.getAttribute('data-state') || '';
      const firstSeenMs = parseInt(row.getAttribute('data-first-seen'), 10) || 0;
      const matchesText = !q || text.includes(q);
      const matchesTags = includeTags.every(t => tags.includes(t)) && excludeTags.every(t => !tags.includes(t));
      const matchesState = !stateVal || (stateVal === 'remote' ? (state === 'remote' || state === '') : state === stateVal);
      const matchesRecency = !recencyOn || firstSeenMs >= recencyCutoffMs;
      const matchesDay = !dayVal || row.getAttribute('data-first-seen-day') === dayVal;
      const isSeen = row.getAttribute('data-seen') === '1';
      const matchesSeen = !seenVal || (seenVal === 'seen' ? isSeen : !isSeen);
      const visible = matchesRank && matchesText && matchesTags && matchesState && matchesRecency && matchesDay && matchesSeen;
      row.setAttribute('data-hidden', visible ? 'false' : 'true');
      if (visible) {{ companyHasVisible = true; visibleRoles++; }}
    }});
    company.setAttribute('data-hidden', companyHasVisible ? 'false' : 'true');
    if (companyHasVisible) visibleCompanies++;
  }});

  const filterActive = !!(q || chipState.size > 0 || stateVal || rankVal || recencyOn || dayVal || seenVal);
  companyList.querySelectorAll('details.company').forEach(company => {{
    if (!filterActive) {{ company.open = false; return; }}
    const isVisible = company.getAttribute('data-hidden') === 'false';
    company.open = isVisible && visibleCompanies <= 40;
  }});

  resultCount.innerHTML = `<span class="num">${{visibleRoles.toLocaleString()}}</span> roles &middot; <span class="num">${{visibleCompanies.toLocaleString()}}</span> companies`;
  emptyState.style.display = visibleRoles === 0 ? 'block' : 'none';
}}

function applySort() {{
  const mode = sortSelect.value;
  const items = [...companyList.querySelectorAll('details.company')];
  items.sort((a, b) => {{
    if (mode === 'name') {{
      return a.getAttribute('data-company-search').localeCompare(b.getAttribute('data-company-search'));
    }}
    if (mode === 'comp') {{
      const ca = parseInt(a.getAttribute('data-comp-max')) || 0;
      const cb = parseInt(b.getAttribute('data-comp-max')) || 0;
      return cb - ca;
    }}
    if (mode === 'ats') {{
      const aa = parseInt(a.getAttribute('data-ats-max')) || 0;
      const ab = parseInt(b.getAttribute('data-ats-max')) || 0;
      return ab - aa;
    }}
    if (mode === 'fit') {{
      const fa = parseInt(a.getAttribute('data-fit-max')) || 0;
      const fb = parseInt(b.getAttribute('data-fit-max')) || 0;
      return fb - fa;
    }}
    if (mode === 'rank') {{
      const ra = a.getAttribute('data-rank');
      const rb = b.getAttribute('data-rank');
      const na2 = ra === '' ? Infinity : parseInt(ra);
      const nb2 = rb === '' ? Infinity : parseInt(rb);
      return na2 - nb2;
    }}
    if (mode === 'posted') {{
      const pa = parseInt(a.getAttribute('data-latest-posted'), 10) || 0;
      const pb = parseInt(b.getAttribute('data-latest-posted'), 10) || 0;
      return pb - pa;
    }}
    const na = parseInt(a.querySelector('.company-count').textContent) || 0;
    const nb = parseInt(b.querySelector('.company-count').textContent) || 0;
    return nb - na;
  }});
  items.forEach(el => companyList.appendChild(el));

  if (mode === 'ats' || mode === 'fit') {{
    const attr = mode === 'ats' ? 'data-ats' : 'data-fit';
    items.forEach(company => {{
      const tbody = company.querySelector('tbody');
      if (!tbody) return;
      const rows = [...tbody.querySelectorAll('tr.role-row')];
      rows.sort((a, b) => {{
        const va = a.getAttribute(attr);
        const vb = b.getAttribute(attr);
        if (va === '' && vb === '') return 0;
        if (va === '') return 1;
        if (vb === '') return -1;
        return parseInt(vb, 10) - parseInt(va, 10);
      }});
      rows.forEach(r => tbody.appendChild(r));
    }});
  }}
}}
sortSelect.addEventListener('change', applySort);

searchInput.addEventListener('input', applyFilter);
stateFilter.addEventListener('change', applyFilter);
rankFilter.addEventListener('change', applyFilter);
recencyFilter.addEventListener('change', applyFilter);
dayFilter.addEventListener('change', applyFilter);
seenFilter.addEventListener('change', applyFilter);

chipsEl.querySelectorAll('.chip').forEach(chip => {{
  chip.addEventListener('click', () => {{
    const tag = chip.getAttribute('data-tag');
    const current = chipState.get(tag);
    const next = current === 'include' ? 'exclude' : current === 'exclude' ? undefined : 'include';
    if (next) {{ chipState.set(tag, next); }} else {{ chipState.delete(tag); }}
    chip.classList.toggle('active', next === 'include');
    chip.classList.toggle('excluded', next === 'exclude');
    applyFilter();
  }});
}});

applySort();
applyFilter();
loadSeen();
</script>
"""


if __name__ == "__main__":
    main()
