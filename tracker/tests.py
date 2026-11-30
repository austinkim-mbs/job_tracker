from datetime import datetime, timezone

from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext

from tracker import features
from tracker.models import Company, Posting, PostingDescription


class PlainTextTests(TestCase):
    def test_double_escaped_html_becomes_readable_text(self):
        raw = "&amp;lt;p&amp;gt;Build &amp;amp; ship&amp;lt;/p&amp;gt;&amp;lt;ul&amp;gt;&amp;lt;li&amp;gt;Python&amp;lt;/li&amp;gt;&amp;lt;li&amp;gt;React&amp;lt;/li&amp;gt;&amp;lt;/ul&amp;gt;"
        self.assertEqual(
            features.to_plain_text(raw), "Build & ship\n\n- Python\n- React"
        )

    def test_plain_text_keeps_paragraphs_and_collapses_spaces(self):
        self.assertEqual(
            features.to_plain_text("  a   b \r\n\r\n\r\n\r\n c\t d "), "a b\n\nc d"
        )

    def test_same_text_same_hash(self):
        self.assertEqual(
            features.description_hash(features.to_plain_text("<p>Hi</p>")),
            features.description_hash(features.to_plain_text("Hi")),
        )


class Stage1RuleTests(TestCase):
    def score(self, title, text):
        return features.stage1_score(title, features.facts_from_text(text))[0]

    def test_go_verb_is_not_a_stack_mismatch(self):
        _, notes = features.stage1_score(
            "Software Engineer",
            features.facts_from_text("You want to go deep with React."),
        )
        self.assertNotIn("stack mismatch", notes)

    def test_go_shop_is_a_mismatch(self):
        _, notes = features.stage1_score(
            "Software Engineer", features.facts_from_text("We use Go and Kubernetes.")
        )
        self.assertIn("stack mismatch: Go/Golang", notes)

    def test_alternatives_list_is_not_a_mismatch(self):
        _, notes = features.stage1_score(
            "Software Engineer",
            features.facts_from_text("Languages such as Java, Go or Python."),
        )
        self.assertNotIn("stack mismatch", notes)

    def test_title_keywords_count_toward_categories(self):
        # "Full Stack" in the title alone shouldn't be needed, but a title
        # keyword ("Backend") must still credit its category.
        with_title = self.score("Backend Engineer", "python")
        without = self.score("Engineer", "python")
        self.assertEqual(with_title - without, features.CATEGORY_POINTS["backend"])

    def test_over_leveled_title_fails_gate(self):
        facts = features.facts_from_text("python react " * 40)
        self.assertFalse(features.stage1_gate("Staff Software Engineer", facts)[0])
        self.assertTrue(features.stage1_gate("Member of Technical Staff", facts)[0])

    def test_short_description_passes_to_stage2(self):
        passed, reason = features.stage1_gate(
            "Backend Engineer", features.facts_from_text("short")
        )
        self.assertTrue(passed)
        self.assertIn("too short", reason)

    def test_hardware_signal_needs_ambiguous_title(self):
        facts = features.facts_from_text(
            "SolidWorks and CAD for sheet metal fabrication"
        )
        self.assertTrue(features.is_hardware_role("Design Engineer", facts))
        self.assertFalse(features.is_hardware_role("Software Engineer", facts))

    def test_none_content_is_treated_as_empty(self):
        self.assertEqual(features.stage1_gate("Backend Engineer", None)[0], True)
        self.assertEqual(features.posting_tags("Python Engineer", None), ["python"])


class BulkUpsertTests(TestCase):
    def setUp(self):
        self.company = Company.objects.create(
            name="Acme", ats_platform="ashby", slug="acme"
        )
        self.posted = datetime(2026, 11, 1, tzinfo=timezone.utc)

    def row(self, **over):
        row = {
            "company": self.company,
            "title": "Software Engineer",
            "url": "https://jobs.ashbyhq.com/acme/1",
            "location": "San Francisco",
            "description": "<p>Python and React</p>",
            "avg_comp": 150000,
            "lowest_comp": 140000,
            "posted_at": self.posted,
            "workplace_type": "Hybrid",
            "locations": [
                {
                    "city": "San Francisco",
                    "state": "CA",
                    "country": "US",
                    "region": "us",
                }
            ],
        }
        row.update(over)
        return row

    def test_new_posting_stores_plain_text_once(self):
        Posting.objects.bulk_upsert([self.row()])
        p = Posting.objects.get()
        self.assertEqual(p.description_text, "Python and React")
        self.assertEqual(p.content.features_version, features.FEATURES_VERSION)
        self.assertEqual(PostingDescription.objects.count(), 1)
        self.assertEqual([loc.city for loc in p.locations.all()], ["San Francisco"])

    def test_identical_descriptions_share_a_row(self):
        Posting.objects.bulk_upsert(
            [
                self.row(),
                self.row(
                    url="https://jobs.ashbyhq.com/acme/2",
                    description="Python and React",
                ),
            ]
        )
        self.assertEqual(Posting.objects.count(), 2)
        self.assertEqual(PostingDescription.objects.count(), 1)

    def test_unchanged_reupsert_only_bumps_last_seen(self):
        Posting.objects.bulk_upsert([self.row()])
        before = Posting.objects.get()
        link_ids = list(Posting.locations.through.objects.values_list("id", flat=True))
        Posting.objects.bulk_upsert([self.row()])
        after = Posting.objects.get()
        self.assertGreater(after.last_seen, before.last_seen)
        self.assertEqual(after.first_seen, before.first_seen)
        self.assertEqual(PostingDescription.objects.count(), 1)
        # location links untouched (same through-row ids, not deleted and re-added)
        self.assertEqual(
            list(Posting.locations.through.objects.values_list("id", flat=True)),
            link_ids,
        )

    def _posting_inserts(self, rows):
        with CaptureQueriesContext(connection) as ctx:
            Posting.objects.bulk_upsert(rows)
        return [
            q["sql"]
            for q in ctx.captured_queries
            if q["sql"].startswith('INSERT INTO "tracker_posting"')
        ]

    def test_unchanged_reupsert_skips_the_row_rewrite(self):
        Posting.objects.bulk_upsert([self.row()])
        self.assertEqual(self._posting_inserts([self.row()]), [])
        self.assertEqual(len(self._posting_inserts([self.row(title="Changed")])), 1)

    def test_naive_posted_at_counts_as_unchanged(self):
        naive = datetime(2026, 11, 1, 9, 30)
        Posting.objects.bulk_upsert([self.row(posted_at=naive)])
        self.assertEqual(self._posting_inserts([self.row(posted_at=naive)]), [])

    def test_changed_description_relinks_to_new_hash(self):
        Posting.objects.bulk_upsert([self.row()])
        old_hash = Posting.objects.get().content_id
        Posting.objects.bulk_upsert([self.row(description="Go and Rust")])
        p = Posting.objects.get()
        self.assertNotEqual(p.content_id, old_hash)
        self.assertEqual(p.description_text, "Go and Rust")

    def test_changed_field_is_written(self):
        Posting.objects.bulk_upsert([self.row()])
        Posting.objects.bulk_upsert(
            [self.row(title="Senior Software Engineer", avg_comp=180000)]
        )
        p = Posting.objects.get()
        self.assertEqual((p.title, p.avg_comp), ("Senior Software Engineer", 180000))

    def test_changed_locations_are_replaced(self):
        Posting.objects.bulk_upsert([self.row()])
        Posting.objects.bulk_upsert(
            [
                self.row(
                    locations=[
                        {
                            "city": "New York",
                            "state": "NY",
                            "country": "US",
                            "region": "us",
                        }
                    ]
                )
            ]
        )
        self.assertEqual(
            [loc.city for loc in Posting.objects.get().locations.all()], ["New York"]
        )

    def test_none_locations_leaves_links_alone(self):
        Posting.objects.bulk_upsert([self.row()])
        Posting.objects.bulk_upsert([self.row(locations=None)])
        self.assertEqual(Posting.objects.get().locations.count(), 1)

    def test_duplicate_rows_in_one_batch_last_wins(self):
        Posting.objects.bulk_upsert([self.row(title="First"), self.row(title="Second")])
        self.assertEqual(Posting.objects.get().title, "Second")

    def test_single_upsert_uses_same_path(self):
        kwargs = self.row()
        p = Posting.objects.upsert(**kwargs)
        self.assertEqual(p.description_text, "Python and React")
        self.assertEqual(p.locations.count(), 1)
