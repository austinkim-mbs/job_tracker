"""
One-time copy of tracker_posting.description into PostingDescription, run
between migrations 0019 and 0020 (see their docstrings).

Reads each posting's description once, in rowid order, normalizes it to
plain text, stores each distinct text once (keyed by hash, facts extracted),
and records posting -> hash in a scratch table that migration 0020 applies
after dropping the old column. It never rewrites tracker_posting rows itself:
on the old wide table every row rewrite means rewriting its description too.

Resumable: progress is the highest rowid already recorded, so re-running
after an interruption continues where it stopped.

Takes logs/pipeline.lock like the scheduled scripts (refuses if a live
pipeline run holds it), unless --assume-locked says the caller already holds
it.

Run: python manage.py backfill_descriptions
"""

import os
import time
from pathlib import Path

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction

from tracker.features import description_hash, to_plain_text
from tracker.models import PostingDescription

BACKFILL_TABLE = "tracker_desc_backfill"
LOCK_PATH = Path(settings.BASE_DIR) / "logs" / "pipeline.lock"


def _pid_alive(pid: int) -> bool:
    try:
        import psutil  # noqa: PLC0415

        return psutil.pid_exists(pid)
    except ImportError:
        import subprocess  # noqa: PLC0415

        out = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True
        ).stdout
        return str(pid) in out


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--batch-size", type=int, default=2000)
        parser.add_argument(
            "--assume-locked",
            action="store_true",
            help="the caller already holds logs/pipeline.lock; don't take or release it",
        )

    def handle(self, *args, batch_size, assume_locked, **opts):
        took_lock = False
        if not assume_locked:
            if LOCK_PATH.exists():
                owner = LOCK_PATH.read_text().strip()
                if owner.isdigit() and _pid_alive(int(owner)):
                    raise CommandError(
                        f"pipeline lock held by pid {owner}; wait for that run to finish"
                    )
            LOCK_PATH.write_text(str(os.getpid()))
            took_lock = True
        try:
            self._run(batch_size)
        finally:
            if took_lock:
                LOCK_PATH.unlink(missing_ok=True)

    def _run(self, batch_size):
        cur = connection.cursor()
        cur.execute(
            f"CREATE TABLE IF NOT EXISTS {BACKFILL_TABLE} ("
            "posting_id varchar(64) PRIMARY KEY, posting_rowid integer NOT NULL, content_id varchar(64) NOT NULL)"
        )
        cur.execute(
            f"SELECT COALESCE(MAX(posting_rowid), 0), COUNT(*) FROM {BACKFILL_TABLE}"
        )
        last_rowid, done = cur.fetchone()
        cur.execute("SELECT COALESCE(MAX(rowid), 0) FROM tracker_posting")
        max_rowid = cur.fetchone()[0]
        known = set(PostingDescription.objects.values_list("hash", flat=True))
        self.stdout.write(
            f"resuming after rowid {last_rowid} ({done} postings already done, "
            f"{len(known)} descriptions stored); table max rowid {max_rowid}"
        )

        started = time.monotonic()
        processed = created = 0
        while True:
            cur.execute(
                "SELECT rowid, id, description FROM tracker_posting WHERE rowid > %s ORDER BY rowid LIMIT %s",
                [last_rowid, batch_size],
            )
            batch = cur.fetchall()
            if not batch:
                break
            links, new_rows = [], {}
            for rowid, posting_id, raw in batch:
                text = to_plain_text(raw or "")
                text_hash = description_hash(text)
                links.append((posting_id, rowid, text_hash))
                if text_hash not in known and text_hash not in new_rows:
                    new_rows[text_hash] = PostingDescription.build(text, text_hash)
            with transaction.atomic():
                if new_rows:
                    PostingDescription.objects.bulk_create(
                        new_rows.values(), ignore_conflicts=True
                    )
                cur.executemany(
                    f"INSERT OR REPLACE INTO {BACKFILL_TABLE} (posting_id, posting_rowid, content_id) VALUES (%s, %s, %s)",
                    links,
                )
            known.update(new_rows)
            created += len(new_rows)
            processed += len(batch)
            last_rowid = batch[-1][0]
            if processed % (batch_size * 25) == 0:
                rate = processed / max(time.monotonic() - started, 1e-9)
                self.stdout.write(
                    f"  rowid {last_rowid}/{max_rowid}: {processed} postings this run, "
                    f"{created} new descriptions, {rate:.0f}/s"
                )
                self.stdout.flush()

        cur.execute(
            f"SELECT COUNT(*), COUNT(DISTINCT content_id) FROM {BACKFILL_TABLE}"
        )
        total, distinct = cur.fetchone()
        self.stdout.write(
            self.style.SUCCESS(
                f"done: {processed} postings this run, {created} new descriptions; "
                f"{total} postings mapped to {distinct} distinct descriptions"
            )
        )
