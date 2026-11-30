"""
Staged watchlist refresh: fetch_preferred_companies is fast for every ATS
except gem, whose per-request rate limit makes it the long pole (~20min on
its own). Running it in the same invocation as everything else means one
slow platform blocks reporting on the rest. This runs the refresh in two
separate fetch_preferred_companies invocations instead, with a dashboard
regen after each, so a "what changed" answer is available as soon as the
fast platforms finish instead of waiting on gem too:

  1. fetch_preferred_companies --exclude-platform gem
  2. generate_swe_market_dashboard.py
  3. fetch_preferred_companies --platform gem
  4. generate_swe_market_dashboard.py

Each step is exactly what fetch_preferred_companies / the dashboard script
already do on their own (see those files for the actual fetch/ingest/render
logic) -- this command only sequences them and reports the gem-specific
before/after posting count, since that's the number that's easy to lose
track of when gem runs on its own.

Run: python manage.py refresh_preferred_staged
     python manage.py refresh_preferred_staged --tier 1
"""

import os
import subprocess
import sys

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand

from tracker.models import Posting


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

    def _regen_dashboard(self):
        script = os.path.join(settings.BASE_DIR, "generate_swe_market_dashboard.py")
        subprocess.run([sys.executable, script], cwd=settings.BASE_DIR, check=True)

    def _gem_count(self):
        return Posting.objects.filter(company__ats_platform="gem").count()

    def handle(self, *args, **options):
        tier_kwargs = {"tier": options["tier"]} if options["tier"] is not None else {}

        self.stdout.write("[1/4] fetching every platform except gem...")
        call_command(
            "fetch_preferred_companies", exclude_platform=["gem"], **tier_kwargs
        )

        self.stdout.write("[2/4] regenerating dashboard...")
        self._regen_dashboard()

        before = self._gem_count()
        self.stdout.write(f"[3/4] fetching gem (baseline: {before} postings)...")
        call_command("fetch_preferred_companies", platform="gem", **tier_kwargs)
        after = self._gem_count()

        self.stdout.write("[4/4] regenerating dashboard...")
        self._regen_dashboard()

        self.stdout.write(
            f"done -- gem: {before} -> {after} ({after - before:+d} net new postings)"
        )
