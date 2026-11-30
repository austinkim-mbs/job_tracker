"""Step 1 of moving descriptions out of tracker_posting.

Adds the PostingDescription table and a nullable, unindexed Posting.content
column -- both cheap on SQLite (CREATE TABLE + ALTER TABLE ADD COLUMN, no
table rebuild, no index build over the old wide table).

Then, before 0020: `python manage.py backfill_descriptions` copies every
posting's description into PostingDescription (normalized, deduped by hash,
facts extracted) and records which hash each posting gets. 0020 drops the old
column and applies those links.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("tracker", "0018_posting_desirability_score"),
    ]

    operations = [
        migrations.CreateModel(
            name="PostingDescription",
            fields=[
                ("hash", models.CharField(editable=False, max_length=64, primary_key=True, serialize=False)),
                ("features_version", models.PositiveSmallIntegerField()),
                ("text_len", models.PositiveIntegerField()),
                ("hardware_signal", models.BooleanField()),
                ("overleveled_signal", models.BooleanField()),
                ("domain_signal", models.BooleanField()),
                ("features", models.JSONField(default=dict)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("text", models.TextField(blank=True)),
            ],
        ),
        migrations.AddField(
            model_name="posting",
            name="content",
            field=models.ForeignKey(
                blank=True, db_index=False, null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="postings", to="tracker.postingdescription",
            ),
        ),
    ]
