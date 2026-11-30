"""
Delete PostingDescription rows no posting points at any more -- left behind
when a posting's description changes (new text = new hash) or a posting is
removed (e.g. by dedupe_postings).

Run: python manage.py prune_descriptions --dry-run
     python manage.py prune_descriptions
"""

from django.core.management.base import BaseCommand
from django.db import connection


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--dry-run", action="store_true")

    def handle(self, *args, dry_run, **opts):
        orphan_sql = (
            "FROM tracker_postingdescription d WHERE NOT EXISTS "
            "(SELECT 1 FROM tracker_posting p WHERE p.content_id = d.hash)"
        )
        with connection.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) {orphan_sql}")
            n = cur.fetchone()[0]
            if dry_run:
                self.stdout.write(
                    f"{n} unreferenced descriptions (dry run, nothing deleted)"
                )
                return
            cur.execute(f"DELETE {orphan_sql}")
        self.stdout.write(self.style.SUCCESS(f"deleted {n} unreferenced descriptions"))
