import csv
import os

from django.conf import settings
from django.core.management.base import BaseCommand
from django.db import connection, transaction

from tracker.location_utils import (
    classify_location,
    country_to_region,
    expand_location_dict,
    split_location_string,
)
from tracker.models import Location

LINKS = "tracker_posting_locations"


def repoint(old_id: int, new_ids: list[int]) -> None:
    """Move every posting linked to Location old_id onto each of new_ids,
    then drop the old links. INSERT OR IGNORE keeps the (posting, location)
    pair unique when a posting already links to a target."""
    with connection.cursor() as cur:
        for new_id in new_ids:
            cur.execute(
                f"INSERT OR IGNORE INTO {LINKS} (posting_id, location_id) "
                f"SELECT posting_id, %s FROM {LINKS} WHERE location_id = %s",
                [new_id, old_id],
            )
        cur.execute(f"DELETE FROM {LINKS} WHERE location_id = %s", [old_id])


class Command(BaseCommand):
    help = (
        "Normalization pass over existing Location rows: splits rows whose city "
        "lists several places into one Location each (postings link to all of "
        "them), canonicalizes city names and fills in region, merging into an "
        "existing canonical row where one already exists. Only empty rows can't "
        "be placed; they go to --confusing-file. Run while no pipeline job is "
        "running (it rewrites posting/location links)."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="report what would change without writing",
        )
        parser.add_argument(
            "--confusing-file",
            default=os.path.join(
                settings.BASE_DIR, "scratch", "exports", "confusing_locations.csv"
            ),
        )

    def handle(self, *args, **options):
        dry_run = options["dry_run"]
        confusing = []
        split = merged = region_only_update = renamed = unchanged = 0

        # Snapshot ids up front -- merges delete rows as we go, so re-querying
        # mid-loop could skip or double-visit rows still in the queryset.
        location_ids = list(Location.objects.values_list("id", flat=True))
        self.stdout.write(f"{len(location_ids)} Location rows to review")

        for loc_id in location_ids:
            try:
                loc = Location.objects.get(id=loc_id)
            except Location.DoesNotExist:
                continue  # already merged away by an earlier iteration this run

            if (
                not loc.country
                and not loc.state
                and len(split_location_string(loc.city)) > 1
            ):
                split += 1
                if not dry_run:
                    with transaction.atomic():
                        targets = []
                        for d in expand_location_dict({"city": loc.city}):
                            target, _ = Location.objects.get_or_create(
                                city=d.get("city", ""),
                                state=d.get("state", ""),
                                country=d.get("country", ""),
                                defaults={"region": d.get("region", "unknown")},
                            )
                            targets.append(target.id)
                        repoint(loc.id, targets)
                        loc.delete()
                continue

            if loc.country:
                # Structured country (from the ATS, or already resolved) is
                # trusted as-is, the same as at ingest -- only region is derived.
                canonical_region = country_to_region(loc.country)
                if loc.region != canonical_region:
                    region_only_update += 1
                    if not dry_run:
                        loc.region = canonical_region
                        loc.save(update_fields=["region"])
                else:
                    unchanged += 1
                continue

            search_str = (
                ", ".join(p for p in (loc.city, loc.state, loc.country) if p)
                or loc.city
            )
            result = classify_location(search_str)

            if not result.is_confident:
                confusing.append(
                    {
                        "location_id": loc.id,
                        "city": loc.city,
                        "state": loc.state,
                        "country": loc.country,
                        "postings_count": loc.postings.count(),
                    }
                )
                continue

            canonical_city = result.city or loc.city
            canonical_state = result.state or loc.state
            canonical_country = result.country or loc.country
            canonical_region = result.region

            if (canonical_city, canonical_state, canonical_country) == (
                loc.city,
                loc.state,
                loc.country,
            ):
                if loc.region != canonical_region:
                    region_only_update += 1
                    if not dry_run:
                        loc.region = canonical_region
                        loc.save(update_fields=["region"])
                else:
                    unchanged += 1
                continue

            target = (
                Location.objects.filter(
                    city=canonical_city,
                    state=canonical_state,
                    country=canonical_country,
                )
                .exclude(id=loc.id)
                .first()
            )

            if target:
                merged += 1
                if not dry_run:
                    with transaction.atomic():
                        if target.region != canonical_region:
                            target.region = canonical_region
                            target.save(update_fields=["region"])
                        repoint(loc.id, [target.id])
                        loc.delete()
            else:
                renamed += 1
                if not dry_run:
                    loc.city, loc.state, loc.country, loc.region = (
                        canonical_city,
                        canonical_state,
                        canonical_country,
                        canonical_region,
                    )
                    loc.save(update_fields=["city", "state", "country", "region"])

        os.makedirs(
            os.path.dirname(os.path.abspath(options["confusing_file"])), exist_ok=True
        )
        with open(options["confusing_file"], "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(
                f,
                fieldnames=[
                    "location_id",
                    "city",
                    "state",
                    "country",
                    "postings_count",
                ],
            )
            writer.writeheader()
            writer.writerows(confusing)

        prefix = "[DRY RUN] would have " if dry_run else ""
        self.stdout.write(
            f"{prefix}split {split} multi-place rows, renamed {renamed}, "
            f"merged {merged} into existing rows, updated region only on "
            f"{region_only_update}, left {unchanged} unchanged"
        )
        self.stdout.write(
            f"{len(confusing)} rows could not be placed -- written to "
            f"{options['confusing_file']}"
        )
