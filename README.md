# Job Tracker

A personal job-search pipeline that finds software engineering postings across
company career boards, scores them against a resume, and tracks applications
automatically from Gmail.

- **~920k postings from 16.8k companies** crawled across 8 ATS platforms
  (Ashby, Greenhouse, Lever, Gem, Breezy, SmartRecruiters, Workable, Rippling)
  plus custom career pages
- **Two-stage fit scoring**: a free deterministic keyword filter, then an LLM
  scorer with structured output on the postings that pass it
- **Gmail application tracking**: an LLM email classifier that handled 98% of
  497 test emails with no human review, and had zero silent errors among the
  79 low-confidence cases checked by hand

<!-- Screenshot: dashboard -->

## How it works

```
Company discovery (Wayback CDX, VC portfolio boards)
        │
        ▼
ATS adapters (one fetcher per platform) ──► SQLite (Django ORM)
        │                                        │
        ▼                                        ▼
Location + feature extraction            Stage 1: keyword/seniority score (no LLM)
                                                 │  pass
                                                 ▼
                                         Stage 2: LLM fit score (Pydantic-validated)
                                                 │
                                                 ▼
                                         HTML dashboard / application queue

Gmail poller ──► email classifier ──► application state machine
```

- **Crawling** (`tracker/management/commands/fetch_postings.py`): one fetcher
  per ATS public API, upserting into SQLite. Locations are normalized
  (`tracker/location_utils.py`) so remote/hybrid/multi-city postings can be
  filtered reliably.
- **Scoring**: Stage 1 (`score_bay_area_postings.py`, `tracker/features.py`)
  is deterministic and free to re-run. Stage 2 (`resume_scorer.py`,
  `tracker/prompts/fit_scorer_prompt.md`) spends API calls only on postings
  that pass Stage 1, and validates the model's output against a Pydantic
  schema.
- **Application tracking** (`poll_applications.py`, `email_classifier.py`,
  `state_machine.py`): polls Gmail, classifies each email (received, screen,
  interview, assessment, offer, rejection), and moves the application forward.
  Status never downgrades (an interview email won't revert to "Applied"), and
  state is committed after every email so a crash never reprocesses mail.

## Evals

**Email classifier.** Evaluated on 497 anonymized job-application emails. 98%
were classified above the 0.85 confidence threshold and handled without review.
All 79 cases below the threshold were checked by hand, and none were silent
errors. The model writes its reasoning before committing to a label and confidence.
The eval data isn't committed because part of it is real email.

**Fit scorer.** Compared against real outcomes, the Stage 1 keyword score turned
out to be a weak predictor: postings scored in the 20s and 30s led to
interviews. It overweights missing tool names. Stage 1 is now used only as a
cheap recall filter, and the ranking comes from Stage 2.

## Design decisions and limitations

- **SQLite, not Postgres.** Zero-ops for a single-user tool. At ~920k postings
  the database is ~4.6 GB; Postgres would be the next step for concurrent
  writers or a hosted version.
- **Deterministic Stage 1.** Keeps LLM cost proportional to the postings worth
  reading rather than the whole crawl.
- **Human-in-the-loop email classification.** Below 0.85 confidence, emails go
  to a review queue instead of guessing, which trades a little manual review for
  no silent status errors.
- **Local model support.** The classifier can run on Ollama
  (`CLASSIFIER_BACKEND=ollama`) instead of the Claude API.
- **Windows-first scheduling.** Recurring jobs run under Windows Task
  Scheduler; moving them to cron or a container is on the roadmap.
- **Supported ATS platforms.** Workday, iCIMS and Jobvite aren't supported yet.
- **Dashboard size.** The generated HTML dashboard has grown with the dataset,
  so tighter date filters are a planned improvement.

## Setup

```powershell
setup.bat                      # installs requirements, creates .env from .env.example
python manage.py migrate
python manage.py fetch_postings
python manage.py score_postings
python poll_applications.py --once
```

Fill in `.env` first: an Anthropic API key, Google OAuth credentials for Gmail,
and `RESUME_PATH`.

CI runs `ruff`, `manage.py check` and the tracker test suite on every push.

## Claude Code skills

Project-local Claude Code skills (`.claude/skills/`) wrap the pipeline. Run
them from Claude Code inside this directory:

- **`/init`**: first-time setup. Points `RESUME_PATH` at a real file,
  optionally walks through Gmail API credentials, and asks about target
  locations, titles, stack, seniority and domain to shape scoring. The scoring
  rules are hand-tuned regex, not a config file, so expect to keep adjusting
  them.
- **`/onboard-companies`**: discovers new companies via the Wayback Machine
  CDX index and VC-portfolio Consider boards, then pulls their postings.
  Ashby, Lever, Greenhouse, Gem and Breezy are auto-discovered;
  SmartRecruiters, Workable and Rippling can be onboarded but aren't
  auto-discovered.
- **`/pull-new-jobs`**: refreshes postings for companies on the watchlist and
  re-scores them with the Stage 1 keyword scorer. It doesn't discover new
  companies; run `/onboard-companies` for that.
- **`/score-job`**: scores one pasted job description or posting URL against
  the resume, with Claude applying the fit rubric in the conversation. Its
  rubric prompts live in the `interview_funnel` app, which isn't published yet.

## Roadmap

- `interview_funnel`: a second Django app for interview prep (company research,
  practice interviews, feedback loops) built on the tracked postings. It's in
  progress and not included in this repo yet.
- Fully local pipeline on Ollama.
