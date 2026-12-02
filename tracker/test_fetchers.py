"""Fixture tests for the single-request ATS fetchers: each platform's JSON is
mapped to the posting dicts the ingest path expects, and a missing board is
reported as None (not an empty list) where the platform allows telling the
two apart.

The payloads are hand-built in each API's documented shape, trimmed to the
fields the fetchers read. Swap in recorded responses (tracker/fixtures/) to
also catch upstream format drift.
"""

from datetime import datetime, timezone

from django.test import SimpleTestCase

from tracker.management.commands import fetch_postings as fp


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload


class FakeSession:
    """Returns canned responses by URL prefix and records the calls."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(url)
        for prefix, response in self.routes.items():
            if url.startswith(prefix):
                return response
        return FakeResponse(404, {})


class AshbyTests(SimpleTestCase):
    URL = "https://api.ashbyhq.com/posting-api/job-board/acme"

    def test_maps_listed_jobs_with_structured_locations(self):
        payload = {
            "jobs": [
                {
                    "title": "Software Engineer",
                    "location": "San Francisco",
                    "jobUrl": "https://jobs.ashbyhq.com/acme/1",
                    "descriptionPlain": "Build things.",
                    "publishedAt": "2026-11-20T08:00:00.000+00:00",
                    "workplaceType": "Hybrid",
                    "isListed": True,
                    "address": {
                        "postalAddress": {
                            "addressLocality": "San Francisco",
                            "addressRegion": "California",
                            "addressCountry": "United States",
                        }
                    },
                    "secondaryLocations": [
                        {
                            "address": {
                                "postalAddress": {
                                    "addressLocality": "New York",
                                    "addressRegion": "New York",
                                    "addressCountry": "United States",
                                }
                            }
                        }
                    ],
                },
                {"title": "Hidden", "jobUrl": "x", "isListed": False},
            ]
        }
        jobs = fp.fetch_ashby(
            FakeSession({self.URL: FakeResponse(200, payload)}), "acme"
        )
        self.assertEqual(len(jobs), 1)  # unlisted job skipped
        job = jobs[0]
        self.assertEqual(job["title"], "Software Engineer")
        self.assertEqual(job["url"], "https://jobs.ashbyhq.com/acme/1")
        self.assertEqual(job["workplace_type"], "Hybrid")
        self.assertEqual(
            job["posted_at"], datetime(2026, 11, 20, 8, tzinfo=timezone.utc)
        )
        self.assertEqual(
            [(loc["city"], loc["country"]) for loc in job["locations"]],
            [("San Francisco", "United States"), ("New York", "United States")],
        )


class GreenhouseTests(SimpleTestCase):
    URL = "https://boards-api.greenhouse.io/v1/boards/acme/jobs"

    def test_maps_jobs_and_splits_multi_office_location(self):
        payload = {
            "jobs": [
                {
                    "title": "Backend Engineer",
                    "location": {"name": "San Francisco, CA | New York, NY"},
                    "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                    "content": "&lt;p&gt;Ship &amp;amp; scale&lt;/p&gt;",
                    "first_published": "2026-11-21T10:00:00-05:00",
                    "metadata": [{"name": "Workplace Type", "value": "Remote"}],
                }
            ]
        }
        jobs = fp.fetch_greenhouse(
            FakeSession({self.URL: FakeResponse(200, payload)}), "acme"
        )
        job = jobs[0]
        self.assertEqual(job["title"], "Backend Engineer")
        self.assertEqual(job["workplace_type"], "Remote")
        self.assertNotIn("<p>", job["description"])
        self.assertEqual(
            [loc["city"] for loc in job["locations"]],
            ["San Francisco, CA", "New York, NY"],
        )
        self.assertEqual(job["posted_at"].astimezone(timezone.utc).hour, 15)

    def test_missing_board_is_none(self):
        self.assertIsNone(fp.fetch_greenhouse(FakeSession({}), "nope"))

    def test_empty_board_is_empty_list(self):
        session = FakeSession({self.URL: FakeResponse(200, {"jobs": []})})
        self.assertEqual(fp.fetch_greenhouse(session, "acme"), [])


class LeverTests(SimpleTestCase):
    URL = "https://api.lever.co/v0/postings/acme"

    def test_maps_postings(self):
        payload = [
            {
                "text": "Full Stack Engineer",
                "categories": {"location": "Remote - US"},
                "hostedUrl": "https://jobs.lever.co/acme/abc",
                "descriptionPlain": "React and Django.",
                "createdAt": 1764000000000,
                "workplaceType": "remote",
            }
        ]
        jobs = fp.fetch_lever(
            FakeSession({self.URL: FakeResponse(200, payload)}), "acme"
        )
        job = jobs[0]
        self.assertEqual(job["title"], "Full Stack Engineer")
        self.assertEqual(job["description"], "React and Django.")
        self.assertEqual(
            job["posted_at"], datetime.fromtimestamp(1764000000, timezone.utc)
        )
        self.assertEqual([loc["city"] for loc in job["locations"]], ["Remote - US"])

    def test_non_list_payload_is_none(self):
        session = FakeSession({self.URL: FakeResponse(200, {"ok": False})})
        self.assertIsNone(fp.fetch_lever(session, "acme"))


class SmartRecruitersTests(SimpleTestCase):
    URL = "https://api.smartrecruiters.com/v1/companies/Acme/postings"

    def test_builds_description_from_structured_fields(self):
        payload = {
            "content": [
                {
                    "id": "123",
                    "name": "Platform Engineer",
                    "releasedDate": "2026-11-22T00:00:00.000Z",
                    "location": {
                        "city": "Berlin",
                        "country": "de",
                        "fullLocation": "Berlin, Germany",
                        "remote": False,
                        "hybrid": True,
                    },
                    "department": {"label": "Engineering"},
                    "experienceLevel": {"label": "Mid-Senior Level"},
                }
            ]
        }
        jobs = fp.fetch_smartrecruiters(
            FakeSession({self.URL: FakeResponse(200, payload)}), "Acme"
        )
        job = jobs[0]
        self.assertEqual(job["url"], "https://jobs.smartrecruiters.com/Acme/123")
        self.assertEqual(job["description"], "Engineering; Mid-Senior Level")
        self.assertEqual(job["workplace_type"], "Hybrid")
        self.assertEqual(
            job["locations"], [{"city": "Berlin", "state": "", "country": "de"}]
        )

    def test_empty_content_counts_as_missing(self):
        # SmartRecruiters answers 200 + [] for any company id, real or not.
        session = FakeSession({self.URL: FakeResponse(200, {"content": []})})
        self.assertIsNone(fp.fetch_smartrecruiters(session, "Acme"))


class BreezyTests(SimpleTestCase):
    URL = "https://acme.breezy.hr/json"

    def test_maps_jobs_and_accepts_both_place_shapes(self):
        payload = [
            {
                "name": "Frontend Engineer",
                "url": "https://acme.breezy.hr/p/1",
                "published_date": "2026-11-23T12:00:00.000Z",
                "location": {"name": "Austin, TX", "is_remote": True},
                "locations": [
                    {"city": "Austin", "state": {"name": "Texas"}, "country": "US"},
                ],
            }
        ]
        jobs = fp.fetch_breezy(
            FakeSession({self.URL: FakeResponse(200, payload)}), "acme"
        )
        job = jobs[0]
        self.assertEqual(job["workplace_type"], "Remote")
        self.assertEqual(job["description"], "")
        self.assertEqual(
            job["locations"], [{"city": "Austin", "state": "Texas", "country": "US"}]
        )

    def test_non_json_body_is_none(self):
        session = FakeSession({self.URL: FakeResponse(200, ValueError("not json"))})
        self.assertIsNone(fp.fetch_breezy(session, "acme"))
