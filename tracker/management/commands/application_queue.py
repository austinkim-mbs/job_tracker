"""
Build an application queue from recently-discovered postings using simple
pass/fail filters -- no fit score. Replaces ranking by score_bay_area_postings.py's
keyword score, which proved unreliable (Everlaw 21 and Quantifind 37 both
interviewed; Chai Discovery's tool-free JDs scored ~25; English "go" tripped a
Go/Golang penalty). Volume over precision: if a posting passes, it's in.

Filters (all must pass):
  - first seen within --days (default 7) and still live (seen within 3 days)
  - software-engineering title (same whitelist/disqualifiers as the scorer,
    including the hardware-flavored "Design/Application Engineer" check)
  - not over-leveled: Staff/Principal/Distinguished/Manager/Director/Head/VP
    (Senior and Founding are kept -- stated YOE minimums aren't a hard gate)
  - location: California, New York, or Remote that isn't explicitly
    non-US (e.g. "Remote - El Salvador", "Remote, EMEA")
  - comp: if a range is listed and its top/avg is below --min-comp, drop it
    (unlisted comp always passes)
  - company not invalid or ats_scoring_blacklisted (evergreen reposters)
  - not already applied to (posting has an Application row)

Same title at the same company in several cities is collapsed to one row.

Run: python manage.py application_queue
     python manage.py application_queue --days 3 --min-comp 150000
"""

import csv
import os
import re
from datetime import timedelta

from django.core.management.base import BaseCommand
from django.db.models import Count
from django.utils import timezone

from score_bay_area_postings import (
    DISQUALIFY_RE,
    build_swe_title_q,
    is_hardware_flavored_role,
)
from tracker.location_utils import (
    EUROPE_CITY_RE,
    EUROPE_COUNTRY_RE,
    EUROPE_REGION_WORD_RE,
    OTHER_CITY_RE,
    OTHER_COUNTRY_RE,
    US_STATES,
    classify_location,
    fold,
)
from tracker.models import Application, Posting

OUT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    "..",
    "..",
    "..",
    "scratch",
    "exports",
    "application_queue.csv",
)

TIER1_STATES = {"CA", "NY"}

OVER_LEVELED_RE = re.compile(
    r"(?<!technical )\bstaff\b|principal|distinguished|\bmanager\b|\bdirector\b|\bhead of\b|\bvp\b|vice president",
    re.IGNORECASE,
)

# Region words that make a "Remote" posting non-US. "North America"/"Americas"
# deliberately not here -- those include the US.
NON_US_REMOTE_RE = re.compile(
    r"\b(emea|apac|latam|latin america|central america|asia)\b", re.IGNORECASE
)


def norm_state(state: str) -> str:
    s = (state or "").strip()
    return US_STATES.get(s.lower(), s.upper())


def remote_is_non_us(raw: str) -> bool:
    # location_utils matches on accent-folded text ("Montréal", "São Paulo")
    raw = fold(raw)
    return bool(
        NON_US_REMOTE_RE.search(raw)
        or OTHER_COUNTRY_RE.search(raw)
        or OTHER_CITY_RE.search(raw)
        or EUROPE_COUNTRY_RE.search(raw)
        or EUROPE_REGION_WORD_RE.search(raw)
        or EUROPE_CITY_RE.search(raw)
    )


def location_passes(posting) -> bool:
    raw = posting.location or ""
    locs = list(posting.locations.all())
    if not locs:
        c = classify_location(raw)
        locs = [c]
    for loc in locs:
        if loc.region == "us" and norm_state(loc.state) in TIER1_STATES:
            return True
        if loc.region == "remote" and not remote_is_non_us(raw):
            return True
    # Raw-string fallback for remote postings whose m2m rows didn't classify
    # as "remote" (e.g. "Remote, US" stored as a US region with no state).
    if re.search(r"\bremote\b", raw, re.IGNORECASE) and not remote_is_non_us(raw):
        return True
    return False


def format_comp(low, avg) -> str:
    """avg_comp is the range midpoint, so the top is 2*avg - low."""
    if not avg:
        return ""
    low = low or avg
    high = 2 * avg - low
    return f"${low // 1000}k" if high == low else f"${low // 1000}k-{high // 1000}k"


def norm_title(title: str) -> str:
    return re.sub(r"\s+", " ", title or "").strip().lower()


class Command(BaseCommand):
    help = "Export a pass/fail-filtered queue of new SWE postings to apply to (no fit score)."

    def add_arguments(self, parser):
        parser.add_argument(
            "--days", type=int, default=7, help="first_seen window in days (default 7)"
        )
        parser.add_argument(
            "--min-comp",
            type=int,
            default=0,
            help="drop postings whose listed comp is below this (unlisted comp passes)",
        )
        parser.add_argument("--out", default=OUT_PATH)

    def handle(self, *args, days, min_comp, out, **opts):
        now = timezone.now()
        qs = (
            Posting.objects.filter(
                build_swe_title_q(),
                first_seen__gte=now - timedelta(days=days),
                last_seen__gte=now - timedelta(days=3),
            )
            .exclude(title__iregex=DISQUALIFY_RE.pattern)
            .exclude(company__is_invalid=True)
            .exclude(company__ats_scoring_blacklisted=True)
            .exclude(applications__isnull=False)
            .select_related("company", "content")
            .defer("content__text")
            .prefetch_related("locations")
            .distinct()
        )

        prior_apps = dict(
            Application.objects.values("posting__company_id")
            .annotate(n=Count("id"))
            .values_list("posting__company_id", "n")
        )

        dropped = {"over-leveled": 0, "hardware": 0, "location": 0, "comp": 0}
        groups = {}
        for p in qs.iterator(chunk_size=500):
            if OVER_LEVELED_RE.search(p.title):
                dropped["over-leveled"] += 1
                continue
            if is_hardware_flavored_role(p.title, p.content):
                dropped["hardware"] += 1
                continue
            if not location_passes(p):
                dropped["location"] += 1
                continue
            comp = p.avg_comp or p.lowest_comp
            if min_comp and comp and comp < min_comp:
                dropped["comp"] += 1
                continue

            key = (p.company_id, norm_title(p.title))
            g = groups.get(key)
            if g is None:
                groups[key] = {
                    "p": p,
                    "locations": [p.location],
                    "first_seen": p.first_seen,
                }
            else:
                if p.location not in g["locations"]:
                    g["locations"].append(p.location)
                if p.first_seen > g["first_seen"]:
                    g["first_seen"] = p.first_seen
                    g["p"] = p

        rows = []
        for g in groups.values():
            p = g["p"]
            rows.append(
                {
                    "first_seen": timezone.localtime(g["first_seen"]).strftime(
                        "%Y-%m-%d %H:%M"
                    ),
                    "company": p.company.name or p.company.slug,
                    "title": p.title.strip(),
                    "locations": " / ".join(loc for loc in g["locations"] if loc),
                    "comp": format_comp(p.lowest_comp, p.avg_comp),
                    "workplace_type": p.workplace_type,
                    "posted_at": p.posted_at.date().isoformat() if p.posted_at else "",
                    "platform": p.company.ats_platform,
                    "prior_apps_at_company": prior_apps.get(p.company_id, 0),
                    "url": p.public_url,
                }
            )
        rows.sort(key=lambda r: r["first_seen"], reverse=True)

        os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
        with open(out, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f, fieldnames=list(rows[0].keys()) if rows else ["first_seen"]
            )
            writer.writeheader()
            writer.writerows(rows)

        self.stdout.write(
            f"{len(rows)} postings queued ({len({r['company'] for r in rows})} companies) from the last {days} day(s)"
            f" -> {os.path.abspath(out)}\n"
            f"dropped: " + ", ".join(f"{k} {v}" for k, v in dropped.items())
        )
