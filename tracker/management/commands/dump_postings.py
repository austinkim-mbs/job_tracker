"""
Fetch phase of the split ingestion pipeline -- pure network I/O, zero DB
writes (not even is_invalid). Safe to run several of these concurrently
(different platforms, or sharded --company-ids-file slices of the same
platform) since there's no writer to contend over during this phase; pair
with ingest_postings.py, the single serial writer that reads the JSONL this
produces.

Run: python manage.py dump_postings --platform ashby --out dump_ashby.jsonl
"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime

import requests
from django.core.management.base import BaseCommand

from job_crawler import RateLimiter
from tracker.management.commands.fetch_postings import (
    FETCHERS,
    PLATFORM_RPS,
    USER_AGENT,
)
from tracker.models import Company

# Concurrent companies per platform. Only platforms whose fetcher makes exactly
# ONE request per company get >1: the shared limiter paces companies, so for
# those the real request rate stays <= PLATFORM_RPS. Gem and Rippling are N+1
# (a detail call per posting, paced by a limiter local to each fetch call) and
# Ashby can fall back to N+1 scraping -- parallelizing those would multiply
# their actual request rate, so they stay sequential.
#   - lever: latency-bound at ~1-1.7 companies/s vs a 10 req/s documented cap.
#     2026-11-24 test: 6 workers -> ~240/min, 0 errors; 12 workers -> 177/min
#     with 20s read timeouts (Lever slows down under more concurrency). Keep 6.
#   - greenhouse/breezy: already ~90% of their cap; 2 just absorbs slow responses
PLATFORM_WORKERS = {
    "lever": 6,
    "greenhouse": 2,
    "breezy": 2,
}


def _json_default(obj):
    if isinstance(obj, datetime):
        return {"__datetime__": obj.isoformat()}
    raise TypeError(f"not JSON serializable: {type(obj)}")


class Command(BaseCommand):
    help = __doc__

    def add_arguments(self, parser):
        parser.add_argument("--platform", required=True, choices=list(FETCHERS.keys()))
        parser.add_argument("--rps", type=float, default=None)
        parser.add_argument("--limit", type=int, default=None)
        parser.add_argument(
            "--workers",
            type=int,
            default=None,
            help="companies fetched concurrently (default: PLATFORM_WORKERS, else 1); "
            "the --rps cap still applies in aggregate",
        )
        parser.add_argument(
            "--company-ids-file",
            default=None,
            help="newline-separated Company ids -- restricts to just those (for sharding)",
        )
        parser.add_argument(
            "--out",
            default=None,
            help="output JSONL path (default: dump_<platform>_<ts>.jsonl)",
        )

    def handle(self, *args, **options):
        platform = options["platform"]
        fetch = FETCHERS[platform]
        rps = options["rps"] or PLATFORM_RPS[platform]
        limiter = RateLimiter(rps)
        workers = max(1, options["workers"] or PLATFORM_WORKERS.get(platform, 1))

        companies = Company.objects.filter(
            ats_platform=platform, is_invalid=False
        ).order_by("slug")
        if options["company_ids_file"]:
            with open(options["company_ids_file"]) as f:
                ids = [int(line) for line in f if line.strip()]
            companies = companies.filter(id__in=ids)
        if options["limit"]:
            companies = companies[: options["limit"]]
        companies = list(companies.values("id", "slug", "ats_platform"))

        out_path = options["out"] or f"dump_{platform}_{int(time.time())}.jsonl"
        self.stdout.write(
            f"[{platform}] {len(companies)} companies, rate limit {rps} req/s, "
            f"{workers} worker(s) -> {out_path}"
        )

        # requests.Session isn't documented as thread-safe -- one per worker thread.
        local = threading.local()

        def get_session():
            if not hasattr(local, "session"):
                local.session = requests.Session()
                local.session.headers["User-Agent"] = USER_AGENT
            return local.session

        def fetch_one(company):
            # Shared limiter caps companies started per second across all
            # workers (same cap as the old sequential loop); the workers just
            # let slow responses overlap so latency-bound platforms (Lever,
            # Gem) actually reach that cap instead of ~10-20% of it.
            limiter.wait()
            try:
                postings = fetch(get_session(), company["slug"])
                status = (
                    "ok" if postings else ("empty" if postings == [] else "invalid")
                )
                return {
                    "company_id": company["id"],
                    "status": status,
                    "postings": postings or [],
                }
            except requests.RequestException as e:
                return {
                    "company_id": company["id"],
                    "status": "error",
                    "error": str(e),
                    "postings": [],
                }

        start_time = time.monotonic()
        last_progress = start_time
        total_postings = 0

        # Records are per-company and independent, so ingest_postings doesn't
        # care that completion order differs from slug order. Only the main
        # thread writes to the file.
        with (
            open(out_path, "w", encoding="utf-8") as out,
            ThreadPoolExecutor(
                max_workers=workers, thread_name_prefix=f"dump-{platform}"
            ) as pool,
        ):
            futures = [pool.submit(fetch_one, c) for c in companies]
            for i, future in enumerate(as_completed(futures), 1):
                record = future.result()
                out.write(json.dumps(record, default=_json_default) + "\n")
                total_postings += len(record["postings"])

                now = time.monotonic()
                if now - last_progress >= 30:
                    last_progress = now
                    elapsed = now - start_time
                    rate = i / elapsed * 60 if elapsed else 0
                    eta = (len(companies) - i) / rate if rate else 0
                    self.stdout.write(
                        f"[{platform}] {i}/{len(companies)} ({elapsed / 60:.1f}m elapsed, {rate:.0f}/min, "
                        f"~{eta:.0f}m left), {total_postings} postings dumped so far"
                    )
                    self.stdout.flush()

        self.stdout.write(
            f"[{platform}] done: {len(companies)} companies, {total_postings} postings -> {out_path}"
        )
