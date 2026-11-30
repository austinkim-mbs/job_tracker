---
name: refresh-preferred-staged
description: Refresh the watchlist with gem's fetch running truly in parallel with everything else (not sequenced after it), notifying separately when the non-gem platforms finish and when gem finishes. Use when the user says "pull new jobs" but wants gem run separately/in parallel, "do gem now", "skip gem", "notify when non-gem is done", or "regen dashboard" as part of a staged refresh.
user-invocable: true
allowed-tools:
  - Bash
---

# /refresh-preferred-staged — Staged Watchlist Refresh (gem parallel, not sequential)

Two management commands, launched as **two separate background Bash
invocations at the same time** -- not one after the other:

```
python manage.py refresh_preferred_nongem_stage   # stage 1/2
python manage.py refresh_preferred_gem_stage       # stage 3/4
```

Launch both with `run_in_background: true` in the same turn (two Bash tool
calls). Each is its own OS process, so the harness sends you a genuine,
separate completion notification for each -- that's what makes "notify me
when non-gem is done" possible instead of one notification at the very end.

## Why two processes instead of one

`refresh_preferred_staged` (the older, single-command version, still in the
repo) runs gem strictly *after* everything else finishes -- correct, but
gem's ~20min fetch gets tacked onto the ~20-30min non-gem fetch instead of
overlapping with it, and you only get one notification at the very end.

The two-process version fixes both: gem's dump subprocess starts
immediately in `refresh_preferred_gem_stage`, at the same moment as the
other platforms' dumps in `refresh_preferred_nongem_stage` -- dump_postings
does zero DB writes, so running it alongside everything else is safe (same
reasoning `fetch_preferred_companies.py`'s docstring gives for fetching all
platforms concurrently). Total wall time becomes roughly
`max(gem, non-gem)` instead of `gem + non-gem`.

The one thing that can't happen concurrently is the *ingest* -- SQLite only
tolerates one writer at a time (see `ingest_postings.py`'s docstring for the
"database is locked" history). So `refresh_preferred_gem_stage` waits on a
barrier marker file (`tmp/refresh_staged_nongem_done.marker`) that the
non-gem stage writes only after its own ingest completes, and only then runs
gem's ingest. Never remove that wait or run both stages' ingests without it
-- that reintroduces the exact concurrent-writer bug this whole split
pipeline exists to avoid.

## Run

```
python manage.py refresh_preferred_nongem_stage
python manage.py refresh_preferred_gem_stage
```

(add `--tier 1` to either/both to scope to one tier)

Launch both via Bash with `run_in_background: true` in the same response.
Do not wait on one before starting the other -- that defeats the point.

## Report back

You'll get two separate task-completion notifications:
- **Non-gem stage**: ends with `non-gem ATSes done -- dashboard
  regenerated`. Report this to the user as soon as it arrives -- don't wait
  for gem too.
- **Gem stage**: prints `[2/4] gem dump done -- waiting for the non-gem
  stage's ingest to finish...` if gem's fetch finished before the non-gem
  ingest did (normal, not an error), then ends with
  `done -- gem: X -> Y (+Z net new postings)`. Report this when it arrives,
  separately from the first notification.

If the user wants the resume-fit scoring step too (not part of either
command), fall back to `pull-new-jobs`'s step 3
(`python score_bay_area_postings.py`) after both stages finish.
