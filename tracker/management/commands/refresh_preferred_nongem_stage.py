"""
Stage 1/2 of the truly-parallel staged refresh (see
refresh_preferred_gem_stage.py for stage 3/4 and REFRESH_STAGED_README below
for why this is two commands instead of one).

Meant to be launched as its own OS process at the same moment as
refresh_preferred_gem_stage -- gem's fetch has no dependency on this stage's
dump phase (dump_postings does zero DB writes, so running it alongside
everything else is safe, per fetch_preferred_companies.py's docstring) and
no longer needs to wait for it to finish before starting.

This stage:
  1. fetch_preferred_companies --exclude-platform gem (parallel dump,
     serial ingest, same as always)
  2. regenerate the dashboard
  3. drop a barrier marker file so the gem stage (which fetches concurrently
     but must not ingest concurrently -- SQLite tolerates one writer at a
     time) knows it's safe to run its own ingest

Run: python manage.py refresh_preferred_nongem_stage
     python manage.py refresh_preferred_nongem_stage --tier 1
"""

import os
import subprocess
import sys

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand

MARKER_PATH = os.path.join(
    settings.BASE_DIR, "tmp", "refresh_staged_nongem_done.marker"
)


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--tier",
            type=int,
            choices=[1, 2, 3],
            default=None,
            help="only refresh this preference tier instead of the whole watchlist",
        )

    def handle(self, *args, **options):
        # Clear any stale marker from a previous run before we start, so the
        # gem stage can't mistake it for this run's completion.
        if os.path.exists(MARKER_PATH):
            os.remove(MARKER_PATH)

        tier_kwargs = {"tier": options["tier"]} if options["tier"] is not None else {}

        self.stdout.write("[1/2] fetching every platform except gem...")
        call_command(
            "fetch_preferred_companies", exclude_platform=["gem"], **tier_kwargs
        )

        self.stdout.write("[2/2] regenerating dashboard...")
        script = os.path.join(settings.BASE_DIR, "generate_swe_market_dashboard.py")
        subprocess.run([sys.executable, script], cwd=settings.BASE_DIR, check=True)

        os.makedirs(os.path.dirname(MARKER_PATH), exist_ok=True)
        with open(MARKER_PATH, "w") as f:
            f.write("done")

        self.stdout.write("non-gem ATSes done -- dashboard regenerated")
