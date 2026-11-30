import hashlib
import re
from collections import defaultdict
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from django.db import models, transaction
from django.utils import timezone

from tracker.features import description_hash, extract_features, to_plain_text

# Query params known to be pure tracking noise, safe to strip so a
# utm_source=... variant of a URL hashes the same as the bare one. Anything
# NOT in this set is kept -- some ATS embeds (e.g. a company's own branded
# careers page proxying Greenhouse, like mongodb.com/careers/job/?gh_jid=...)
# put the actual per-job identifier in the query string with an identical
# path across every posting. Stripping the whole query string there collapsed
# every one of that company's jobs onto the same canonical URL/hash, so only
# the last-fetched job survived each upsert. See gh_jid incident: MongoDB
# showed 1 stored posting against 406 live ones until this was fixed.
TRACKING_PARAMS = {
    "utm_source",
    "utm_medium",
    "utm_campaign",
    "utm_term",
    "utm_content",
    "gh_src",
    "ref",
    "source",
    "trk",
    "_ga",
    "mc_cid",
    "mc_eid",
}


def canonicalize_url(url: str) -> str:
    """Strip known tracking params and trailing slash so a utm_source=...
    variant of a URL hashes the same as the bare one -- but keep every other
    query param, since some platforms encode the actual job identity there
    (see TRACKING_PARAMS docstring)."""
    parts = urlsplit(url)
    path = parts.path.rstrip("/")
    kept = sorted(
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if k.lower() not in TRACKING_PARAMS
    )
    query = urlencode(kept)
    # Lowercased in full (2026-11-09): on 2026-11-06 Ashby's API started
    # returning board names in their original case (jobs.ashbyhq.com/1st%20Formations/...
    # instead of .../1st%20formations/...), which re-keyed ~8.5k live postings as
    # brand-new duplicates. ATS slugs/paths aren't case-significant, so the hash
    # input ignores case entirely. Only the hash input -- Posting.url keeps the
    # ATS's original casing for display/links.
    return urlunsplit((parts.scheme, parts.netloc, path, query, "")).lower()


def posting_hash(company, url: str) -> str:
    """Posting.id for a (company, url) pair. Single source of truth for both
    upsert paths and the dedupe_postings re-key command -- case-insensitive
    in both the company slug and the URL (see canonicalize_url)."""
    raw = f"{company.ats_platform}:{company.slug}:{canonicalize_url(url)}".lower()
    return hashlib.sha256(raw.encode()).hexdigest()


class Company(models.Model):
    # Crawler discovery only gives us a platform + slug, not a real display
    # name -- name starts as a best-effort derivation from the slug and can be
    # corrected later (e.g. via the admin, or once we scrape the board itself).
    name = models.CharField(max_length=255, blank=True, default="")
    ats_platform = models.CharField(
        max_length=50
    )  # "ashby" | "greenhouse" | "lever" | "smartrecruiters" | "workable" | "gem" | "breezy" | "rippling"
    slug = models.CharField(max_length=255)  # the ATS board slug
    # Set when the ATS API itself rejects this slug (non-200 / malformed
    # response) -- i.e. the slug doesn't correspond to a real board at all.
    # NOT set just because a real company currently has zero postings --
    # those get rechecked on future runs since they might post something later.
    is_invalid = models.BooleanField(default=False)
    # Freeform due-diligence writeup (WLB, leadership sentiment, recurring
    # themes, recent news, etc.) produced by the company_researcher prompt --
    # see interview_funnel/prompts/prep/company_researcher.md and the
    # update_company_gen_info management command. None until researched;
    # left alone (not re-researched) once set.
    gen_info = models.JSONField(null=True, blank=True, default=None)
    # Personal watchlist rank -- null means "not on the list". Lower number =
    # higher priority; ties are fine, this isn't a strict ordering. Set only
    # by a human (admin, management command); nothing in the codebase clears
    # or auto-computes it -- unlike last_us_engineering_posting_at below,
    # this is a manual curation signal, not a derived one.
    preference_rank = models.PositiveSmallIntegerField(
        null=True, blank=True, default=None
    )
    # Stamped by fetch_postings whenever an engineering-titled (broad sense --
    # see location_utils.is_engineering_title) posting classified as US-located
    # is upserted for this company. Deliberately a timestamp, not a boolean:
    # "currently hiring engineers in the US" is evaluated at query time via a
    # rolling window (e.g. within the last 90 days) against this field, so it
    # never needs an explicit recompute pass and just ages out naturally.
    last_us_engineering_posting_at = models.DateTimeField(null=True, blank=True)
    # Manual opt-out from ats_score_prompt.md scoring -- set for companies
    # whose boards repost the same requisition(s) on a near-daily cadence
    # (e.g. via automated ATS re-listing), where scoring each "new" repost
    # produces no new signal and just wastes effort. Doesn't affect crawling
    # or watchlist rank, only whether scoring runs bother with this company.
    ats_scoring_blacklisted = models.BooleanField(default=False)

    class Meta:
        unique_together = ("ats_platform", "slug")

    def __str__(self):
        return f"{self.name} ({self.ats_platform}/{self.slug})"


class Location(models.Model):
    """A normalized city/state/country. Kept separate from Posting.location
    (the raw ATS-reported string, e.g. "Cambridge" or "Remote") because a
    single posting can list more than one office -- Ashby's
    secondaryLocations, for example -- and the two locations are genuinely
    different postable places (San Francisco != New York), not variants of
    the same one."""

    REGION_CHOICES = [
        ("us", "US"),
        ("europe", "Europe"),
        ("other", "Other"),
        ("remote", "Remote"),
        ("unknown", "Unknown"),
    ]

    city = models.CharField(max_length=255)
    state = models.CharField(max_length=255, blank=True, default="")
    country = models.CharField(max_length=255, blank=True, default="")
    # Coarse bucket for company-level flagging ("has US or Europe postings"),
    # independent of city's granularity -- see tracker/location_utils.py for
    # the classification logic this is derived from.
    region = models.CharField(max_length=10, choices=REGION_CHOICES, default="unknown")

    class Meta:
        unique_together = ("city", "state", "country")

    def __str__(self):
        return ", ".join(p for p in (self.city, self.state, self.country) if p)


class PostingDescription(models.Model):
    """One job-description text, stored once per distinct content.

    Keyed by a sha256 of the normalized plain text, so identical
    descriptions (reposts, the same JD on several location-specific
    postings) share one row, and an unchanged description on re-crawl costs
    one primary-key lookup instead of a rewrite.

    The fact columns are extracted once, when the row is created (see
    tracker/features.py). Scores are not stored: they're computed at run
    time from these facts plus the posting's title.

    Rows are immutable -- a changed description is a new hash and a new
    row. `manage.py prune_descriptions` removes rows no posting points at.
    """

    hash = models.CharField(max_length=64, primary_key=True, editable=False)
    # Bumped when an extraction rule changes; `manage.py refresh_features`
    # re-extracts older rows from `text`.
    features_version = models.PositiveSmallIntegerField()
    # Length of the single-line text the keyword rules match against (the
    # Stage-1 "too short to score" check).
    text_len = models.PositiveIntegerField()
    # Description-level halves of rules that also look at the title -- see
    # features.is_hardware_role / stage1_score and the dashboard's
    # over-level filter.
    hardware_signal = models.BooleanField()
    overleveled_signal = models.BooleanField()
    domain_signal = models.BooleanField()
    # {"categories": [...], "mismatch": [...], "tags": [...], "ai_skills": [...]}
    features = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)
    # Last on purpose: SQLite stores a row's columns in order and spills a
    # long row onto overflow pages, so keeping the text at the end lets
    # queries over the fact columns skip reading it.
    text = models.TextField(blank=True)

    @classmethod
    def build(cls, text: str, text_hash: str | None = None) -> "PostingDescription":
        return cls(
            hash=text_hash or description_hash(text),
            text=text,
            **extract_features(text),
        )

    def __str__(self):
        return f"{self.hash[:12]} ({self.text_len} chars)"


def _has_location(loc: dict) -> bool:
    # Empty city is meaningful for "remote"/"other"/bare-country entries
    # (region-only classification, no specific city) -- only skip a dict
    # that's entirely empty (nothing to record).
    return bool(
        loc.get("city") or loc.get("state") or loc.get("country") or loc.get("region")
    )


def _location_key(loc: dict) -> tuple[str, str, str]:
    return loc.get("city", ""), loc.get("state", ""), loc.get("country", "")


class PostingManager(models.Manager):
    def upsert(
        self,
        *,
        company: Company,
        title: str,
        url: str,
        location: str = "",
        description: str = "",
        avg_comp: int | None = None,
        lowest_comp: int | None = None,
        posted_at=None,
        workplace_type: str = "",
        locations: list[dict] | None = None,
    ):
        """Create or update one posting keyed by a hash of (platform, company
        slug, canonicalized url). Re-discovering the same posting through a
        different tracking-param variant of the URL resolves to the same row.

        `description` is the raw ATS text (plain, HTML or entity-escaped HTML);
        it's normalized and stored in PostingDescription.

        `locations` is an optional list of {"city", "state", "country",
        "region"} dicts (state/country may be blank) -- each is resolved to a
        Location row and the posting's locations m2m is set to match. Passing
        None leaves the existing m2m links untouched, since not every ATS
        fetcher has structured location data to offer.

        Same code path as bulk_upsert(), one row at a time."""
        self.bulk_upsert(
            [
                {
                    "company": company,
                    "title": title,
                    "url": url,
                    "location": location,
                    "description": description,
                    "avg_comp": avg_comp,
                    "lowest_comp": lowest_comp,
                    "posted_at": posted_at,
                    "workplace_type": workplace_type,
                    "locations": locations,
                }
            ]
        )
        return self.get(id=posting_hash(company, url))

    def bulk_upsert(self, rows: list[dict], location_cache: dict | None = None) -> int:
        """Batch upsert for the ingest_postings pipeline -- dump_postings
        fetches with no DB access at all (safe to run several platforms
        concurrently), then this does the one-writer-only SQLite work in
        large batches.

        Each row is the same shape as upsert()'s kwargs: company, title, url,
        location, description (raw ATS text), avg_comp, lowest_comp,
        posted_at, workplace_type, locations (list of
        {"city","state","country","region"} dicts or None).

        Most of a routine ingest is postings that haven't changed since the
        last crawl, so this only writes what did:
          * a description is normalized and hashed; only a hash not already
            stored gets a new PostingDescription row (with its facts
            extracted once)
          * a posting whose stored fields all match gets a single
            `UPDATE ... SET last_seen` instead of a full row rewrite
          * location links are only rewritten for postings whose set of
            locations actually changed

        Returns the number of postings in `rows`. Location resolution is
        cached -- a handful of cities (San Francisco, Remote, ...) recur
        across thousands of postings, so this turns thousands of individual
        get_or_create() round-trips into one lookup query plus one
        bulk_create() for whatever's actually missing.

        `location_cache`, if passed, is mutated in place and reused --
        callers doing many sequential bulk_upsert() calls (ingest_postings,
        batching thousands of postings at a time) should pass the same dict
        across every call so common locations get resolved once for the
        whole run instead of once per batch. Defaults to a fresh, batch-only
        cache if not given.
        """
        if not rows:
            return 0
        if location_cache is None:
            location_cache = {}
        with transaction.atomic():
            self._bulk_upsert(rows, location_cache)
        return len(rows)

    def _bulk_upsert(self, rows: list[dict], location_cache: dict) -> None:
        # Pass 1: figure out every distinct location tuple this batch needs
        # that isn't already in the cache, resolve those in one query + one
        # bulk_create for whatever's still missing after that.
        needed = {}  # (city, state, country) -> region (last one wins if they disagree)
        for row in rows:
            for loc in row.get("locations") or []:
                if not _has_location(loc):
                    continue
                needed[_location_key(loc)] = loc.get("region", "unknown")

        uncached = {
            key: region for key, region in needed.items() if key not in location_cache
        }
        if uncached:
            # Chunked rather than one Q() OR-chain over every uncached tuple --
            # a single batch can need enough distinct locations that the combined
            # expression tree exceeds SQLite's default max depth (1000), which a
            # large first-time full-sweep batch (e.g. Breezy's ~9k companies) hit
            # in practice. 200 tuples/chunk (~600 leaf comparisons) stays well clear.
            CHUNK_SIZE = 200
            uncached_keys = list(uncached)
            for i in range(0, len(uncached_keys), CHUNK_SIZE):
                chunk = uncached_keys[i : i + CHUNK_SIZE]
                existing_q = models.Q()
                for city, state, country in chunk:
                    existing_q |= models.Q(city=city, state=state, country=country)
                for loc in Location.objects.filter(existing_q):
                    location_cache[(loc.city, loc.state, loc.country)] = loc

            missing = [key for key in uncached if key not in location_cache]
            if missing:
                created = Location.objects.bulk_create(
                    [
                        Location(
                            city=city,
                            state=state,
                            country=country,
                            region=uncached[(city, state, country)],
                        )
                        for city, state, country in missing
                    ]
                )
                for loc in created:
                    location_cache[(loc.city, loc.state, loc.country)] = loc

            # Region may have been learned since a location row was first
            # created (e.g. classifier improvements) -- keep it current.
            stale = [
                loc
                for key, loc in location_cache.items()
                if needed.get(key) not in (None, "unknown")
                and loc.region != needed[key]
            ]
            for loc in stale:
                loc.region = needed[(loc.city, loc.state, loc.country)]
            if stale:
                Location.objects.bulk_update(stale, ["region"])

        # Pass 2: descriptions. Normalize + hash every row's text, then store
        # (and extract facts for) only the hashes not already on file.
        # A posting id can appear more than once in one batch (same job
        # listed twice on a board); the last occurrence wins, as it did when
        # every row was written in order.
        latest = {}  # posting_id -> (row, description hash)
        new_descriptions = {}
        for row in rows:
            text = to_plain_text(row.get("description", ""))
            text_hash = description_hash(text)
            latest[posting_hash(row["company"], row["url"])] = (row, text_hash)
            new_descriptions.setdefault(text_hash, text)
        stored = set(
            PostingDescription.objects.filter(
                hash__in=list(new_descriptions)
            ).values_list("hash", flat=True)
        )
        to_create = [
            PostingDescription.build(text, h)
            for h, text in new_descriptions.items()
            if h not in stored
        ]
        if to_create:
            PostingDescription.objects.bulk_create(to_create, ignore_conflicts=True)

        # Pass 3: postings. Compare each against what's stored; unchanged
        # ones only get last_seen bumped, new/changed ones are upserted.
        # last_seen (auto_now) is in mutable_fields deliberately --
        # bulk_create's ON CONFLICT DO UPDATE clause only touches columns
        # named in update_fields, so omitting it silently stopped last_seen
        # from ever advancing on re-upserted postings (caught via a
        # before/after staleness check showing 0 "confirmed still live"
        # postings after a real ingest run).
        compared = [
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
        mutable_fields = [
            "company",
            "title",
            "location",
            "url",
            "content",
            "avg_comp",
            "lowest_comp",
            "posted_at",
            "workplace_type",
            "last_seen",
        ]
        ids = list(latest)
        existing = {}
        for i in range(0, len(ids), 500):
            for r in self.filter(id__in=ids[i : i + 500]).values("id", *compared):
                existing[r["id"]] = r

        changed, unchanged_ids = [], []
        for posting_id, (row, text_hash) in latest.items():
            posted_at = row.get("posted_at")
            if posted_at is not None and timezone.is_naive(posted_at):
                # Some boards omit the offset. Saving would interpret it in
                # the default timezone anyway; doing it here keeps the
                # comparison against the stored (aware) value meaningful.
                posted_at = timezone.make_aware(posted_at)
            wanted = {
                "company_id": row["company"].id,
                "title": row["title"],
                "location": row.get("location", ""),
                "url": row["url"],
                "content_id": text_hash,
                "avg_comp": row.get("avg_comp"),
                "lowest_comp": row.get("lowest_comp"),
                "posted_at": posted_at,
                "workplace_type": row.get("workplace_type", ""),
            }
            current = existing.get(posting_id)
            if current is not None and all(current[k] == wanted[k] for k in compared):
                unchanged_ids.append(posting_id)
            else:
                changed.append(Posting(id=posting_id, **wanted))

        if changed:
            self.bulk_create(
                changed,
                update_conflicts=True,
                unique_fields=["id"],
                update_fields=mutable_fields,
            )
        if unchanged_ids:
            # .update() skips auto_now, so last_seen is set explicitly.
            now = timezone.now()
            for i in range(0, len(unchanged_ids), 500):
                self.filter(id__in=unchanged_ids[i : i + 500]).update(last_seen=now)

        # Pass 4: location links, rewritten only where the set changed. Every
        # Location lookup is a cache hit from pass 1.
        with_locations = {
            pid: row
            for pid, (row, _) in latest.items()
            if row.get("locations") is not None
        }
        if not with_locations:
            return
        through = Posting.locations.through
        current_links = defaultdict(set)
        loc_ids = list(with_locations)
        for i in range(0, len(loc_ids), 500):
            for posting_id, location_id in through.objects.filter(
                posting_id__in=loc_ids[i : i + 500]
            ).values_list("posting_id", "location_id"):
                current_links[posting_id].add(location_id)

        relink, new_links = [], []
        for posting_id, row in with_locations.items():
            wanted = {
                location_cache[_location_key(loc)].id
                for loc in row["locations"]
                if _has_location(loc)
            }
            if wanted != current_links.get(posting_id, set()):
                relink.append(posting_id)
                new_links += [
                    through(posting_id=posting_id, location_id=lid) for lid in wanted
                ]
        for i in range(0, len(relink), 500):
            through.objects.filter(posting_id__in=relink[i : i + 500]).delete()
        if new_links:
            through.objects.bulk_create(new_links)


class Posting(models.Model):
    id = models.CharField(max_length=64, primary_key=True, editable=False)
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="postings"
    )
    title = models.CharField(max_length=500)
    location = models.CharField(max_length=255, blank=True)
    url = models.URLField(max_length=1000)
    # The description lives in its own table (see PostingDescription) so this
    # table stays narrow: when the text was inline here, every date-filtered
    # query read every description off disk. Indexed via Meta.indexes, not
    # db_index, so the migration could add the column without an index build
    # over the old wide table.
    content = models.ForeignKey(
        PostingDescription,
        on_delete=models.PROTECT,
        related_name="postings",
        null=True,
        blank=True,
        db_index=False,
    )
    # Comp as advertised on the listing itself (parsed from a stated range, e.g.
    # "$140k - $180k" -> avg_comp=160000, lowest_comp=140000).
    avg_comp = models.PositiveIntegerField(null=True, blank=True)
    lowest_comp = models.PositiveIntegerField(null=True, blank=True)
    # When the ATS itself says the job was published (Ashby publishedAt,
    # Greenhouse first_published, Lever createdAt) -- distinct from
    # first_seen/last_seen below, which track when *we* crawled it.
    posted_at = models.DateTimeField(null=True, blank=True)
    # "Remote" | "Hybrid" | "Onsite" as reported by the platform, when available.
    workplace_type = models.CharField(max_length=20, blank=True)
    # Structured locations this posting is based in -- a posting can list more
    # than one (e.g. "San Francisco or New York"). `location` above stays as
    # the raw ATS string for display/back-compat; this is the queryable form.
    locations = models.ManyToManyField(Location, related_name="postings", blank=True)
    first_seen = models.DateTimeField(auto_now_add=True)
    last_seen = models.DateTimeField(auto_now=True)
    # Both scored per interview_funnel/prompts/prep/ats_score_prompt.md, which
    # deliberately produces two divergent numbers -- a literal keyword-parser
    # score and a qualitative recruiter-read score -- rather than one blended
    # score, since the gap between them is itself signal (e.g. a resume that
    # clears keywords but is a weak substantive match, or vice versa). Null
    # until scored; nothing recomputes these automatically.
    ats_score = models.PositiveSmallIntegerField(null=True, blank=True, default=None)
    recruiter_fit_score = models.PositiveSmallIntegerField(
        null=True, blank=True, default=None
    )
    # Stage-2 (resume_scorer.py) only: how appealing the role is -- comp,
    # scope, product, career direction -- scored separately so it never
    # pulls recruiter_fit_score ("can I get an interview?") off its bands.
    desirability_score = models.PositiveSmallIntegerField(
        null=True, blank=True, default=None
    )
    # Which scorer wrote the fields above, e.g. "stage2-v1:claude-sonnet-4-6".
    # Null for scores from earlier manual /score-job sessions, which use a
    # different rubric and aren't directly comparable. Nullable (not blank-string)
    # so SQLite adds it with a plain ALTER TABLE ADD COLUMN instead of rebuilding
    # the whole multi-GB posting table.
    fit_scorer_version = models.CharField(
        max_length=64, null=True, blank=True, default=None
    )
    # Full prompt output (stack/keyword table, requirements walk, real gaps,
    # bottom line) -- the two scores above are just the headline numbers.
    fit_notes = models.TextField(blank=True, default="")
    # Set during the same qualitative scoring pass as ats_score/recruiter_fit_score
    # -- a human/LLM read of whether this is actually a software engineering role,
    # not the keyword-title-matching heuristic in score_bay_area_postings.py.
    # Exists because titles like "Design Engineer" or "Application Engineer" are
    # used by both software product teams (Gumloop, Supabase) and hardware/civil/
    # chip teams (Jane Street ASIC, SpaceX avionics) with no reliable regex split --
    # this field is the judgment call, made once, at scoring time. Blank/unset
    # until scored; nothing recomputes it automatically.
    ROLE_TYPE_CHOICES = [
        ("software", "Software"),
        ("hardware", "Hardware/Physical"),
        ("hybrid", "Hybrid"),
        ("other", "Other/Non-Engineering"),
    ]
    role_type = models.CharField(
        max_length=20, blank=True, default="", choices=ROLE_TYPE_CHOICES
    )
    # When the user marked this posting as reviewed on the SWE market dashboard
    # (row checkmark, or bulk on expanding a company). Null = not seen. Written
    # via queryset .update() so it never bumps last_seen's auto_now.
    # Indexed: the dashboard fetches all seen ids on every load.
    seen_at = models.DateTimeField(null=True, blank=True, default=None, db_index=True)

    objects = PostingManager()

    class Meta:
        indexes = [
            models.Index(fields=["content"], name="posting_content_idx"),
            # Every scorer/dashboard query filters on a posted_at window.
            models.Index(fields=["posted_at"], name="posting_posted_at_idx"),
        ]

    def __str__(self):
        return f"{self.title} @ {self.company.name}"

    @property
    def description_text(self) -> str:
        """Plain-text job description ("" if none was stored). Loads the
        PostingDescription row unless the queryset select_related it."""
        return self.content.text if self.content_id else ""

    @property
    def public_url(self) -> str:
        """The link to show a human -- usually just `url`, but some companies
        list on an ATS board whose per-job pages don't work for candidates.
        `url` itself must stay the ATS link: it's what Posting.id hashes, so
        rewriting it would re-key (and duplicate) every posting."""
        if self.company.ats_platform == "ashby" and self.company.slug == "openai":
            # OpenAI's Ashby job pages no longer work; their own careers site
            # keys each job by slugified "title location", e.g. "Applied AI
            # Engineer, Startups" / "Tokyo, Japan" ->
            # openai.com/careers/applied-ai-engineer-startups-tokyo-japan/
            slug = re.sub(
                r"[^a-z0-9]+", "-", f"{self.title} {self.location}".lower()
            ).strip("-")
            return f"https://openai.com/careers/{slug}/"
        return self.url


class ApplicationManager(models.Manager):
    def upsert(
        self,
        *,
        posting: Posting,
        date_applied,
        status: str = "Applied",
        avg_comp: int | None = None,
        lowest_comp: int | None = None,
        ats_score=None,
        notes: str = "",
    ):
        """Create or update an application keyed by a hash of (posting id, date
        applied). Reprocessing the same application event twice — e.g. the Gmail
        poller and the crawler both seeing it — collapses to one row instead of
        duplicating."""
        raw = f"{posting.id}:{date_applied.isoformat()}"
        application_id = hashlib.sha256(raw.encode()).hexdigest()
        obj, _ = self.update_or_create(
            id=application_id,
            defaults={
                "posting": posting,
                "date_applied": date_applied,
                "status": status,
                "avg_comp": avg_comp,
                "lowest_comp": lowest_comp,
                "ats_score": ats_score,
                "notes": notes,
            },
        )
        return obj


class Application(models.Model):
    id = models.CharField(max_length=64, primary_key=True, editable=False)
    posting = models.ForeignKey(
        Posting, on_delete=models.CASCADE, related_name="applications"
    )
    date_applied = models.DateField()
    status = models.CharField(max_length=20, default="Applied")
    # What was actually discussed/offered for this specific application -- can
    # differ from Posting.avg_comp/lowest_comp (the range as originally advertised).
    avg_comp = models.PositiveIntegerField(null=True, blank=True)
    lowest_comp = models.PositiveIntegerField(null=True, blank=True)
    ats_score = models.IntegerField(null=True, blank=True)
    notes = models.TextField(blank=True)
    # Which resume was submitted -- optional; defaults to the main one.
    resume = models.CharField(max_length=255, blank=True, default="fullstack_product")
    # Whether that resume was tailored/optimized for this posting. Null = not recorded.
    optimized = models.BooleanField(null=True, blank=True, default=None)
    date_updated = models.DateTimeField(auto_now=True)

    objects = ApplicationManager()

    def __str__(self):
        return (
            f"{self.posting.title} @ {self.posting.company.name} ({self.date_applied})"
        )


class InterviewStage(models.Model):
    STAGE_CHOICES = [
        ("recruiter", "Recruiter"),
        ("hiring_manager", "Hiring Manager"),
        ("technical", "Technical"),
        ("system_design", "System Design"),
        ("onsite", "Onsite"),
    ]

    application = models.ForeignKey(
        Application, on_delete=models.CASCADE, related_name="interview_stages"
    )
    stage = models.CharField(max_length=20, choices=STAGE_CHOICES)
    date_updated = models.DateTimeField()
    date_ended = models.DateTimeField(null=True, blank=True)
    outcome = models.CharField(max_length=255, blank=True, default="")

    def __str__(self):
        return f"{self.get_stage_display()} @ {self.application}"
