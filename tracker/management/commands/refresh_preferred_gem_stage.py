"""
Stage 3/4 of the truly-parallel staged refresh -- see
refresh_preferred_nongem_stage.py for stage 1/2.

Meant to be launched as its own OS process at the same moment as
refresh_preferred_nongem_stage, not after it. gem's dump subprocess is
started immediately here (in parallel with the other platforms' dumps
running in the sibling process -- dump_postings does zero DB writes, so
that's safe) instead of waiting ~20-30min for the rest of the watchlist to
finish first, the way the single-command refresh_preferred_staged does.

The one thing that genuinely can't happen concurrently is the *ingest* --
SQLite only tolerates one writer at a time (see fetch_preferred_companies.py
and ingest_postings.py docstrings for the history of "database is locked"
crashes this caused). So after gem's own dump finishes, this command blocks
on a barrier marker file that refresh_preferred_nongem_stage writes once its
ingest is done, and only then runs gem's ingest. In practice gem's dump
(~20min for ~500 companies at its rate limit) and the non-gem dump phase
(dominated by greenhouse, ~20-30min) run almost entirely in parallel, so
total wall time is roughly max(gem, non-gem) instead of gem + non-gem.

Run: python manage.py refresh_preferred_gem_stage
     python manage.py refresh_preferred_gem_stage --tier 1
"""

import os
import subprocess
import sys
import tempfile
import time

from django.conf import settings
from django.core.management.base import BaseCommand

from tracker.management.commands.ingest_postings import ingest_files
from tracker.models import Company, Posting

MARKER_PATH = os.path.join(
    settings.BASE_DIR, "tmp", "refresh_staged_nongem_done.marker"
)
POLL_SECONDS = 5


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

    def _gem_count(self):
        return Posting.objects.filter(company__ats_platform="gem").count()

    def _regen_dashboard(self):
        script = os.path.join(settings.BASE_DIR, "generate_swe_market_dashboard.py")
        subprocess.run([sys.executable, script], cwd=settings.BASE_DIR, check=True)

    def handle(self, *args, **options):
        companies = Company.objects.filter(
            preference_rank__isnull=False,
            is_invalid=False,
            ats_platform="gem",
        )
        if options["tier"] is not None:
            companies = companies.filter(preference_rank=options["tier"])
        ids = list(
            companies.order_by("preference_rank", "slug").values_list("id", flat=True)
        )

        if not ids:
            self.stdout.write("no ranked gem companies to refresh")
            return

        before = self._gem_count()

        with tempfile.TemporaryDirectory(prefix="fetch_gem_") as tmpdir:
            ids_path = os.path.join(tmpdir, "gem_ids.txt")
            with open(ids_path, "w") as f:
                f.write("\n".join(str(i) for i in ids))
            dump_path = os.path.join(tmpdir, "dump_gem.jsonl")

            self.stdout.write(
                f"[1/4] fetching gem ({len(ids)} watchlist companies, baseline {before} postings)..."
            )
            proc = subprocess.run(
                [
                    sys.executable,
                    "manage.py",
                    "dump_postings",
                    "--platform",
                    "gem",
                    "--company-ids-file",
                    ids_path,
                    "--out",
                    dump_path,
                ]
            )
            if proc.returncode != 0:
                self.stderr.write("gem dump subprocess failed -- aborting")
                return

            self.stdout.write(
                "[2/4] gem dump done -- waiting for the non-gem stage's ingest to finish..."
            )
            waited = 0
            while not os.path.exists(MARKER_PATH):
                time.sleep(POLL_SECONDS)
                waited += POLL_SECONDS
                if waited % 60 == 0:
                    self.stdout.write(
                        f"  ...still waiting on non-gem stage ({waited}s so far)"
                    )

            self.stdout.write("[3/4] ingesting gem (single writer, now clear)...")
            ingest_files([dump_path], stdout=self.stdout)
            os.remove(MARKER_PATH)

        self.stdout.write("[4/4] regenerating dashboard...")
        self._regen_dashboard()

        after = self._gem_count()
        self.stdout.write(
            f"done -- gem: {before} -> {after} ({after - before:+d} net new postings)"
        )
