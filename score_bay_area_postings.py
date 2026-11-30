"""
Stage 1 gatekeeper: score Bay Area + remote-US SWE/Fullstack postings (last
3 months) against the candidate's resume. Deterministic keyword/seniority
scoring -- no LLM calls, so it's fast and free to re-run. Postings marked
stage1_pass=yes are the ones `manage.py score_postings` (Stage 2,
resume_scorer.py) spends API calls on.

The description-level keyword rules (categories, stack mismatch, hardware
signal, domain bonus) live in tracker/features.py and are extracted once per
description at ingest; this script only combines them with the title. The
title/location query rules stay here.

Candidate profile (from Resume v12.pdf):
  ~4.75 YOE combined
  languages: Python, TypeScript, Java, MySQL
  backend:   Django, Node.js, REST APIs, GraphQL, API design, data modeling
  frontend:  React, Redux, D3, Material-UI, HTML5, CSS3
  infra:     Docker, Docker Compose, CI/CD, Prefect, Terraform, AWS, GitHub Actions
  data:      Pandas, Numpy, Jupyter
  domain:    Life sciences / biotech / R&D data platforms

Run: python score_bay_area_postings.py
"""

import csv
import os
import re
from datetime import datetime, timedelta, timezone

import django

os.environ.setdefault("DJANGO_SETTINGS_MODULE", "dj_config.settings")
django.setup()

from django.db.models import Q  # noqa: E402

from tracker import features  # noqa: E402
from tracker.features import (  # noqa: E402,F401  (re-exported for older importers)
    CATEGORY_KEYWORDS,
    MIN_DESCRIPTION_CHARS,
    STAGE1_PASS_THRESHOLD,
    classify_seniority,
)
from tracker.models import Posting  # noqa: E402

OUT_PATH = os.path.join(
    os.path.dirname(__file__), "..", "bay_area_fullstack_postings_scored.csv"
)

BAY_AREA_CITIES = [
    "san francisco",
    r"\bsf\b",
    "oakland",
    "berkeley",
    "san jose",
    "palo alto",
    "mountain view",
    "redwood city",
    "san mateo",
    "sunnyvale",
    "menlo park",
    "santa clara",
    "fremont",
    "cupertino",
    "south san francisco",
    "burlingame",
    "foster city",
    "emeryville",
    "daly city",
    "walnut creek",
    "san rafael",
    "novato",
    "pleasanton",
    "bay area",
]

# Whitelist of qualifier+"engineer" phrases that denote a general software
# engineering IC role, as opposed to an adjacent discipline that also happens
# to use the word "engineer" (QA, DevOps/SRE, Data, ML, Security, Sales,
# Solutions, Support, Hardware/Firmware, Network...). Inclusion is by phrase
# match, not a bare "engineer" catch-all, so those adjacent disciplines are
# excluded by construction rather than needing to be named individually --
# except where a whitelisted phrase can still legitimately appear inside one
# of them (e.g. "Software Engineer in Test", "Founding Engineer, DevOps"),
# which DISQUALIFY_RE below catches as a second pass.
SWE_TITLE_PATTERNS = [
    r"software engineer",
    r"\bswe\b",
    r"full[- ]?stack",
    r"member of technical staff",
    r"design engineer",
    r"founding engineer",
    r"back[- ]?end engineer",
    r"front[- ]?end engineer",
    r"application engineer",
    r"platform engineer",
    r"product engineer",
]

DISQUALIFY_RE = re.compile(
    r"\bqa\b|quality assurance|\bsdet\b|in test\b|devops|site reliability|\bsre\b|"
    r"machine learning|\bml\b|data engineer|security engineer|network engineer|"
    r"hardware engineer|firmware engineer|sales engineer|solutions engineer|"
    r"support engineer|field engineer|release engineer|systems engineer|test engineer|"
    r"\bintern(ship)?\b",
    re.IGNORECASE,
)


def build_swe_title_q() -> Q:
    q = Q()
    for pattern in SWE_TITLE_PATTERNS:
        q |= Q(title__iregex=pattern)
    return q


def build_bay_area_loc_q() -> Q:
    """Matches Bay Area either from the raw ATS location string (works for
    every platform) or the normalized Location m2m city (catches Ashby
    secondary locations that don't show up in the primary location string,
    e.g. a posting listed as "Remote" whose secondary office is SF)."""
    q = Q()
    for city in BAY_AREA_CITIES:
        q |= Q(location__iregex=city) | Q(locations__city__iregex=city)
    return q


# Thin wrappers kept under their old names. `desc` is a PostingDescription
# (posting.content), None, or raw description text.


def is_hardware_flavored_role(title: str, desc) -> bool:
    return features.is_hardware_role(title, desc)


def score_posting(title: str, desc) -> tuple[int, str]:
    return features.stage1_score(title, desc)


def stage1_gate(title: str, desc, score: int | None = None) -> tuple[bool, str]:
    return features.stage1_gate(title, desc, score)


def build_remote_us_q() -> Q:
    """US-remote postings: a bare "Remote" / "Remote - US" location string,
    or the platform's own remote flag on a posting whose normalized location
    is in the US. Global/EU-only remote is left out."""
    return (
        Q(location__iregex=r"^\s*remote\s*$")
        | Q(location__iregex=r"remote.{0,20}\b(us|usa|u\.s\.|united states)\b")
        | Q(location__iregex=r"\b(us|usa|united states)\b.{0,5}remote")
        | (Q(workplace_type__iexact="remote") & Q(locations__region="us"))
    )


def build_stage1_queryset(days: int = 90):
    """Recent SWE-titled postings in the Bay Area or remote-US, minus
    Staff-level and adjacent-discipline titles. Shared with
    `manage.py score_postings` so Stage 2 only sees what Stage 1 sees.
    Description facts come along via select_related; the text itself is
    deferred (it's only needed for the few postings Stage 2 reads)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=days)
    # "technical staff" carve-out: see features.SENIORITY_PATTERNS. Senior is
    # not excluded here; it's scored without penalty.
    exclude_filter = Q(title__iregex=r"(?<!technical )staff")
    return (
        Posting.objects.filter(
            build_swe_title_q(),
            build_bay_area_loc_q() | build_remote_us_q(),
            posted_at__gte=cutoff,
        )
        .exclude(exclude_filter)
        .exclude(title__iregex=DISQUALIFY_RE.pattern)
        .select_related("company", "content")
        .defer("content__text")
        .distinct()
    )


def main():
    qs = build_stage1_queryset()
    print(f"scoring {qs.count()} postings...")

    rows = []
    for p in qs:
        if is_hardware_flavored_role(p.title, p.content):
            continue
        score, notes = score_posting(p.title, p.content)
        passed, reason = stage1_gate(p.title, p.content, score)
        rows.append(
            {
                "company": p.company.name or p.company.slug,
                "title": p.title,
                "location": p.location,
                "avg_comp": p.avg_comp or "",
                "lowest_comp": p.lowest_comp or "",
                "workplace_type": p.workplace_type,
                "posted_at": p.posted_at.date().isoformat() if p.posted_at else "",
                "ats_fit_score": score,
                "stage1_pass": "yes" if passed else "no",
                "stage1_reason": reason,
                "recruiter_fit_score": p.recruiter_fit_score
                if p.recruiter_fit_score is not None
                else "",
                "desirability_score": p.desirability_score
                if p.desirability_score is not None
                else "",
                "ats_notes": notes,
                "url": p.public_url,
            }
        )

    rows.sort(
        key=lambda r: (r["stage1_pass"] == "yes", r["ats_fit_score"]), reverse=True
    )

    fieldnames = [
        "company",
        "title",
        "location",
        "avg_comp",
        "lowest_comp",
        "workplace_type",
        "posted_at",
        "ats_fit_score",
        "stage1_pass",
        "stage1_reason",
        "recruiter_fit_score",
        "desirability_score",
        "ats_notes",
        "url",
    ]
    with open(OUT_PATH, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)

    n_pass = sum(r["stage1_pass"] == "yes" for r in rows)
    print(f"wrote {len(rows)} rows to {os.path.abspath(OUT_PATH)}")
    print(f"stage 1: {n_pass} pass / {len(rows) - n_pass} gated out")
    if rows:
        scores = [r["ats_fit_score"] for r in rows]
        print(
            f"score distribution: min={min(scores)}, max={max(scores)}, avg={sum(scores) / len(scores):.1f}"
        )


if __name__ == "__main__":
    main()
