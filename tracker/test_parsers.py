"""Tests for the pure parsing/classification helpers the pipeline depends on:
application status transitions, comp extraction, location classification and
slug filtering. No database access."""

from django.test import SimpleTestCase

from comp_parser import parse_comp_range
from slug_filters import is_garbage_slug
from state_machine import StateMachine
from tracker.location_utils import (
    classify_location,
    expand_location_dict,
    split_location_string,
)


class StateMachineTests(SimpleTestCase):
    def setUp(self):
        self.sm = StateMachine()

    def test_first_event_sets_status(self):
        self.assertEqual(self.sm.transition(None, "application_received"), "Applied")
        self.assertEqual(self.sm.transition(None, "phone_screen"), "Screening")

    def test_progresses_forward(self):
        self.assertEqual(
            self.sm.transition("Applied", "interview_scheduled"), "Interviewing"
        )
        self.assertEqual(self.sm.transition("Interviewing", "offer"), "Offer")

    def test_never_downgrades(self):
        self.assertEqual(
            self.sm.transition("Interviewing", "application_received"), "Interviewing"
        )
        self.assertEqual(self.sm.transition("Offer", "phone_screen"), "Offer")

    def test_rejection_overrides_active_stages(self):
        self.assertEqual(self.sm.transition("Interviewing", "rejection"), "Rejected")

    def test_terminal_statuses_are_final(self):
        for terminal in ("Accepted", "Rejected", "Ghosted", "Withdrawn"):
            with self.subTest(terminal=terminal):
                self.assertEqual(
                    self.sm.transition(terminal, "interview_scheduled"), terminal
                )

    def test_unknown_event_keeps_status(self):
        self.assertEqual(self.sm.transition("Screening", "newsletter"), "Screening")
        self.assertEqual(self.sm.transition(None, "newsletter"), "Applied")


class CompParserTests(SimpleTestCase):
    def test_ranges_return_midpoint_and_low(self):
        cases = {
            "$150,000 - $200,000": (175000, 150000),
            "$150k–$210k": (180000, 150000),
            "$180K to $240K per year": (210000, 180000),
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(parse_comp_range(text), expected)

    def test_single_figure(self):
        self.assertEqual(parse_comp_range("Pay: $165,000"), (165000, 165000))

    def test_small_amounts_are_not_salaries(self):
        self.assertEqual(parse_comp_range("$5 - $10 credit"), (None, None))

    def test_no_figures(self):
        self.assertEqual(parse_comp_range("competitive pay"), (None, None))
        self.assertEqual(parse_comp_range(""), (None, None))


class LocationTests(SimpleTestCase):
    def assertRegion(self, location, region, state=""):
        result = classify_location(location)
        self.assertEqual((result.region, result.state), (region, state), location)

    def test_us_locations(self):
        self.assertRegion("San Francisco, CA", "us", "CA")
        self.assertRegion("New York, NY", "us", "NY")
        self.assertRegion("SF Bay Area", "us", "CA")
        self.assertRegion("Remote - US", "us")

    def test_bare_remote(self):
        self.assertRegion("Remote", "remote")

    def test_europe(self):
        self.assertRegion("London, UK", "europe")
        self.assertRegion("Berlin", "europe")

    def test_elsewhere(self):
        self.assertRegion("Bangalore, India", "other")
        self.assertRegion("Toronto, Canada", "other")

    def test_empty_is_unknown_and_not_confident(self):
        result = classify_location("")
        self.assertEqual(result.region, "unknown")
        self.assertFalse(result.is_confident)

    def test_placeholder_is_unknown(self):
        self.assertRegion("TBD", "unknown")

    def test_unplaceable_text_is_other(self):
        result = classify_location("Statistician Network")
        self.assertEqual((result.region, result.country), ("other", "Other"))
        self.assertTrue(result.is_confident)

    def test_us_state_beats_same_named_foreign_city(self):
        self.assertRegion("Albuquerque, New Mexico, United States", "us", "NM")
        self.assertRegion("Melbourne, Florida, United States", "us", "FL")
        self.assertRegion("Vancouver, WA", "us", "WA")

    def test_country_code_is_not_a_state_next_to_a_foreign_city(self):
        self.assertRegion("Bangalore, IN", "other")
        self.assertRegion("Toronto, CA", "other")
        self.assertRegion("San Jose, Costa Rica", "other")
        self.assertRegion("San Jose, CA", "us", "CA")

    def test_accents_and_native_names(self):
        self.assertRegion("Düsseldorf", "europe")
        self.assertRegion("Lisboa", "europe")
        self.assertRegion("Deutschland, remote", "europe")


class LocationSplitTests(SimpleTestCase):
    def places(self, raw):
        return [
            (d["city"], d["region"])
            for d in expand_location_dict({"city": raw, "state": "", "country": ""})
        ]

    def test_pipe_separated_offices(self):
        self.assertEqual(
            self.places("San Francisco, CA | New York City, NY"),
            [("San Francisco, CA", "us"), ("New York City, NY", "us")],
        )

    def test_comma_list_of_city_state_pairs(self):
        self.assertEqual(
            split_location_string("San Francisco, CA, New York, NY, Portland, OR"),
            ["San Francisco, CA", "New York, NY", "Portland, OR"],
        )

    def test_remote_and_a_city(self):
        self.assertEqual(
            self.places("Portland, OR or Remote"),
            [("Portland, OR", "us"), ("Remote", "remote")],
        )

    def test_remote_with_country_list(self):
        self.assertEqual(
            self.places("Remote (United States | Canada)"),
            [("Remote - United States", "us"), ("Remote - Canada", "other")],
        )

    def test_single_places_are_not_split(self):
        for raw in ("Albuquerque, New Mexico, United States", "Portland, OR", "N/A"):
            with self.subTest(raw=raw):
                self.assertEqual(split_location_string(raw), [raw])

    def test_structured_entries_are_never_split(self):
        loc = {"city": "A / B", "state": "", "country": "Germany"}
        self.assertEqual(len(expand_location_dict(loc)), 1)


class SlugFilterTests(SimpleTestCase):
    def test_real_slugs_pass(self):
        for slug in ("stripe", "weights&biases", "s'well"):
            with self.subTest(slug=slug):
                self.assertFalse(is_garbage_slug(slug))

    def test_garbage_slugs_are_rejected(self):
        for slug in (
            "${company}",
            "100vh",
            ".well-known",
            "123",
            "a",
            "$150k",
            "root.6489aa4b_831c_4391_b849_dfc08988b82c",
        ):
            with self.subTest(slug=slug):
                self.assertTrue(is_garbage_slug(slug))
