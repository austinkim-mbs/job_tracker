"""Step 2 of moving descriptions out of tracker_posting (see 0019).

Order matters for cost on the multi-GB table:
  1. drop the old description column first -- SQLite's ALTER TABLE DROP
     COLUMN rewrites each row once, and every row is narrow afterwards
  2. only then set content_id from the backfill table (a rewrite of narrow
     rows, not of the old wide ones)
  3. build the indexes last, over the narrow table

Refuses to run if backfill_descriptions hasn't finished, since dropping the
column would otherwise lose descriptions. Run VACUUM afterwards to give the
freed space back to the filesystem.
"""

from django.db import migrations, models

BACKFILL_TABLE = "tracker_desc_backfill"


def _table_exists(cursor, name):
    cursor.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=%s", [name])
    return cursor.fetchone() is not None


def check_backfill_complete(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        cursor.execute("SELECT COUNT(*) FROM tracker_posting")
        postings = cursor.fetchone()[0]
        if postings == 0:
            return  # fresh/empty database: nothing to carry over
        if not _table_exists(cursor, BACKFILL_TABLE):
            raise RuntimeError("run `python manage.py backfill_descriptions` before this migration")
        cursor.execute(
            f"SELECT COUNT(*) FROM tracker_posting p LEFT JOIN {BACKFILL_TABLE} b ON b.posting_id = p.id "
            "WHERE b.posting_id IS NULL"
        )
        missing = cursor.fetchone()[0]
        if missing:
            raise RuntimeError(
                f"{missing} postings have no backfilled description yet -- "
                "re-run `python manage.py backfill_descriptions` (it resumes) before migrating"
            )


def link_contents(apps, schema_editor):
    with schema_editor.connection.cursor() as cursor:
        if not _table_exists(cursor, BACKFILL_TABLE):
            return
        cursor.execute(
            f"UPDATE tracker_posting SET content_id = "
            f"(SELECT b.content_id FROM {BACKFILL_TABLE} b WHERE b.posting_id = tracker_posting.id)"
        )
        cursor.execute(f"DROP TABLE {BACKFILL_TABLE}")


class Migration(migrations.Migration):

    dependencies = [
        ("tracker", "0019_postingdescription_posting_content"),
    ]

    operations = [
        migrations.RunPython(check_backfill_complete, migrations.RunPython.noop),
        migrations.RemoveField(
            model_name="posting",
            name="description",
        ),
        migrations.RunPython(link_contents, migrations.RunPython.noop),
        migrations.AddIndex(
            model_name="posting",
            index=models.Index(fields=["content"], name="posting_content_idx"),
        ),
        migrations.AddIndex(
            model_name="posting",
            index=models.Index(fields=["posted_at"], name="posting_posted_at_idx"),
        ),
    ]
