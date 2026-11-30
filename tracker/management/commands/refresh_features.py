"""
Re-extract description facts after a rule change in tracker/features.py.

Bump features.FEATURES_VERSION when you change a pattern or rule that feeds
extract_features(), then run this. It reads the stored plain text (no
refetching) and rewrites only rows extracted under an older version.

Run: python manage.py refresh_features
     python manage.py refresh_features --all     # every row, any version
"""

from django.core.management.base import BaseCommand
from django.db import transaction

from tracker.features import FEATURES_VERSION, extract_features
from tracker.models import PostingDescription

FIELDS = [
    "features_version",
    "text_len",
    "hardware_signal",
    "overleveled_signal",
    "domain_signal",
    "features",
]


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--all",
            action="store_true",
            help="re-extract every row, not just stale ones",
        )
        parser.add_argument("--batch-size", type=int, default=2000)

    def handle(self, *args, **opts):
        qs = PostingDescription.objects.all()
        if not opts["all"]:
            qs = qs.exclude(features_version=FEATURES_VERSION)
        hashes = list(qs.values_list("hash", flat=True))
        self.stdout.write(
            f"{len(hashes)} descriptions to re-extract (features v{FEATURES_VERSION})"
        )
        size = opts["batch_size"]
        for i in range(0, len(hashes), size):
            rows = list(
                PostingDescription.objects.filter(hash__in=hashes[i : i + size]).only(
                    "hash", "text"
                )
            )
            for row in rows:
                for field, value in extract_features(row.text).items():
                    setattr(row, field, value)
            with transaction.atomic():
                PostingDescription.objects.bulk_update(rows, FIELDS)
            self.stdout.write(f"  {min(i + size, len(hashes))}/{len(hashes)}")
        self.stdout.write(self.style.SUCCESS("done"))
