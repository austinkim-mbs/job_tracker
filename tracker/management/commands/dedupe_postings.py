"""
Re-key every Posting to the current posting_hash() and merge rows that
collide -- i.e. the same job stored more than once under different ids.

Two historical causes (both found 2026-11-09):
  * Ashby, 2026-11-06: the API started returning board names in their
    original case (jobs.ashbyhq.com/1st%20Formations/...), re-keying ~8.5k
    live postings as brand-new duplicates.
  * Greenhouse, 2026-08-09: the gh_jid canonicalization fix changed the hash
    of every Greenhouse posting, leaving ~26k stale pre-fix copies behind.
posting_hash() is now fully case-insensitive, so re-running this after any
future hash change folds old rows into the current scheme.

Also merges Company rows that differ only by slug case (e.g. irregular /
Irregular) before re-keying, since the slug is part of the hash.

Merge rules per collision group:
  * the surviving row's id is the new hash; data fields (title, url,
    description, comp, posted_at, ...) come from whichever copy was seen
    most recently
  * first_seen = earliest of the group, last_seen = latest
  * qualitative scores (ats_score, recruiter_fit_score, fit_notes,
    role_type) are kept from any copy that has them
  * locations m2m come from the most-recently-seen copy
  * Applications move to the survivor and are re-keyed (their id hashes
    posting id + date_applied); InterviewStages follow them

Run: python manage.py dedupe_postings --dry-run
     python manage.py dedupe_postings
"""

import hashlib
from collections import defaultdict

from django.core.management.base import BaseCommand
from django.db import connection, transaction

from tracker.models import Company, posting_hash

DATA_FIELDS = [
    "company_id",
    "title",
    "location",
    "url",
    "content_id",
    "avg_comp",
    "lowest_comp",
    "posted_at",
    "workplace_type",
]
SCORE_FIELDS = ["ats_score", "recruiter_fit_score", "fit_notes", "role_type"]


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument(
            "--dry-run",
            action="store_true",
            help="report what would change, write nothing",
        )

    def handle(self, *args, **options):
        dry = options["dry_run"]
        with transaction.atomic():
            self.merge_companies(dry)
            self.rekey_postings(dry)
            if dry:
                transaction.set_rollback(True)
                self.stdout.write("dry run -- rolled back, nothing written")

    # ---- companies -------------------------------------------------------

    def merge_companies(self, dry):
        groups = defaultdict(list)
        for c in Company.objects.all():
            groups[(c.ats_platform, c.slug.lower())].append(c)
        dups = [g for g in groups.values() if len(g) > 1]
        for group in dups:
            # keeper: the one with the most postings, then a rank, then oldest
            group.sort(
                key=lambda c: (-c.postings.count(), c.preference_rank is None, c.id)
            )
            keeper, losers = group[0], group[1:]
            ranks = [c.preference_rank for c in group if c.preference_rank is not None]
            self.stdout.write(
                f"company merge: keep {keeper.ats_platform}/{keeper.slug} (id {keeper.id}), "
                f"fold in {[f'{c.slug} (id {c.id})' for c in losers]}"
            )
            for loser in losers:
                loser.postings.update(company=keeper)
            if keeper.preference_rank is None and ranks:
                keeper.preference_rank = min(ranks)
            keeper.is_invalid = all(c.is_invalid for c in group)
            keeper.save()
            for loser in losers:
                loser.delete()
        self.stdout.write(f"{len(dups)} duplicate company groups merged")

    # ---- postings --------------------------------------------------------

    def rekey_postings(self, dry):
        cur = connection.cursor()
        companies = {
            c.id: c for c in Company.objects.only("id", "ats_platform", "slug")
        }
        # Pass 1: light columns only
        cur.execute("SELECT id, company_id, url FROM tracker_posting")
        by_new = defaultdict(list)
        changed_new_ids = set()
        total = 0
        for pid, company_id, url in cur.fetchall():
            total += 1
            new_id = posting_hash(companies[company_id], url)
            by_new[new_id].append(pid)
            if new_id != pid:
                changed_new_ids.add(new_id)

        # Pass 2: full rows for just the postings involved
        cols = ["id", *DATA_FIELDS, "first_seen", "last_seen", *SCORE_FIELDS]
        involved = [pid for n in changed_new_ids for pid in by_new[n]]
        full = {}
        for i in range(0, len(involved), 500):
            chunk = involved[i : i + 500]
            cur.execute(
                f"SELECT {', '.join(cols)} FROM tracker_posting WHERE id IN ({', '.join(['%s'] * len(chunk))})",
                chunk,
            )
            for row in cur.fetchall():
                full[row[0]] = dict(zip(cols, row))
        groups = []
        for n in changed_new_ids:
            g = [full[pid] for pid in by_new[n]]
            for r in g:
                r["new_id"] = n
            groups.append(g)
        merges = sum(1 for g in groups if len(g) > 1)
        removed = sum(len(g) - 1 for g in groups)
        renames_only = sum(1 for g in groups if len(g) == 1)
        self.stdout.write(
            f"{total} postings scanned; {len(groups)} need re-keying: "
            f"{merges} duplicate groups merged ({removed} redundant rows removed), "
            f"{renames_only} single rows just re-keyed"
        )

        cur.execute("SELECT id, posting_id, date_applied FROM tracker_application")
        apps_by_posting = defaultdict(list)
        for app_id, posting_id, date_applied in cur.fetchall():
            apps_by_posting[posting_id].append((app_id, date_applied))

        delete_ids, renames, field_updates, loc_moves, app_moves = [], [], [], [], []
        for g in groups:
            new_id = g[0]["new_id"]
            latest = max(g, key=lambda r: r["last_seen"])
            existing = next((r for r in g if r["id"] == new_id), None)
            target = existing or latest
            others = [r for r in g if r is not target]

            if target["id"] != new_id:
                renames.append((new_id, target["id"]))
            vals = {f: latest[f] for f in DATA_FIELDS}
            vals["first_seen"] = min(r["first_seen"] for r in g)
            vals["last_seen"] = latest["last_seen"]
            for f in SCORE_FIELDS:
                vals[f] = next(
                    (r[f] for r in [target, *others] if r[f] not in (None, "")),
                    target[f],
                )
            field_updates.append((vals, new_id))

            if latest is not target:
                loc_moves.append((latest["id"], new_id))  # latest copy's locations win
            for r in others:
                delete_ids.append(r["id"])
            for r in g:
                for app_id, date_applied in apps_by_posting.get(r["id"], []):
                    app_moves.append((app_id, new_id, date_applied))

        self.stdout.write(
            f"{len(app_moves)} applications to re-point; {len(loc_moves)} location sets replaced"
        )
        if dry:
            for app_id, new_id, d in app_moves:
                self.stdout.write(
                    f"  application {app_id[:10]}… -> posting {new_id[:10]}…"
                )
            return

        # 1. rename targets that don't already hold their new id (children follow;
        #    FKs are DEFERRABLE INITIALLY DEFERRED so order within the txn is fine)
        cur.executemany("UPDATE tracker_posting SET id=%s WHERE id=%s", renames)
        cur.executemany(
            "UPDATE tracker_posting_locations SET posting_id=%s WHERE posting_id=%s",
            renames,
        )
        cur.executemany(
            "UPDATE tracker_application SET posting_id=%s WHERE posting_id=%s", renames
        )

        # 2. merged field values
        set_cols = [*DATA_FIELDS, "first_seen", "last_seen", *SCORE_FIELDS]
        cur.executemany(
            f"UPDATE tracker_posting SET {', '.join(f'{c}=%s' for c in set_cols)} WHERE id=%s",
            [[vals[c] for c in set_cols] + [new_id] for vals, new_id in field_updates],
        )

        # 3. locations: latest copy's set replaces the target's
        for src_id, new_id in loc_moves:
            cur.execute(
                "DELETE FROM tracker_posting_locations WHERE posting_id=%s", [new_id]
            )
            cur.execute(
                "UPDATE tracker_posting_locations SET posting_id=%s WHERE posting_id=%s",
                [new_id, src_id],
            )

        # 4. applications -> survivor, re-keyed (id hashes posting id + date)
        for app_id, new_id, date_applied in app_moves:
            new_app_id = hashlib.sha256(f"{new_id}:{date_applied}".encode()).hexdigest()
            if new_app_id == app_id:
                continue
            cur.execute("SELECT 1 FROM tracker_application WHERE id=%s", [new_app_id])
            if cur.fetchone():
                # same posting+date already has an application -- fold stages into it
                cur.execute(
                    "UPDATE tracker_interviewstage SET application_id=%s WHERE application_id=%s",
                    [new_app_id, app_id],
                )
                cur.execute("DELETE FROM tracker_application WHERE id=%s", [app_id])
            else:
                cur.execute(
                    "UPDATE tracker_application SET id=%s, posting_id=%s WHERE id=%s",
                    [new_app_id, new_id, app_id],
                )
                cur.execute(
                    "UPDATE tracker_interviewstage SET application_id=%s WHERE application_id=%s",
                    [new_app_id, app_id],
                )

        # 5. drop the redundant copies (their remaining location links first)
        for i in range(0, len(delete_ids), 500):
            chunk = delete_ids[i : i + 500]
            ph = ", ".join(["%s"] * len(chunk))
            cur.execute(
                f"DELETE FROM tracker_posting_locations WHERE posting_id IN ({ph})",
                chunk,
            )
            cur.execute(f"DELETE FROM tracker_posting WHERE id IN ({ph})", chunk)
        self.stdout.write(
            f"done: {len(renames)} re-keyed, {len(delete_ids)} duplicates removed"
        )
