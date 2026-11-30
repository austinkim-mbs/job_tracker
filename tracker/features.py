"""
Posting-intrinsic facts, computed once per description at ingest.

A job description never changes without its content hash changing, so
everything here that depends only on the description text is computed once
when a new PostingDescription row is created (see PostingManager.bulk_upsert)
and stored on that row. Scores are NOT stored: they're cheap to compute at
run time from these facts plus the posting's title, so tuning a weight never
needs a pass over the multi-GB description text.

This is also the one place the description-level keyword rules live -- the
Stage-1 scorer (score_bay_area_postings.py), the SWE market dashboard and
application_queue all read the same facts instead of re-running their own
copies of the regexes.

Changing any pattern or rule below that feeds extract_features() means
bumping FEATURES_VERSION and running `manage.py refresh_features`, which
re-extracts from the stored text (no refetch needed).
"""

import hashlib
import html
import re
from types import SimpleNamespace

FEATURES_VERSION = 1

# ---------------------------------------------------------------------------
# Text normalization
# ---------------------------------------------------------------------------

# ATS descriptions arrive as plain text (Ashby/Lever descriptionPlain), HTML,
# or HTML that is entity-escaped once or twice ("&amp;lt;li&amp;gt;"). Stored
# as plain text with paragraph/list breaks kept, so it's readable by a human
# or an LLM without another cleaning pass.
_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_END_TAG_RE = re.compile(
    r"<(?:br\s*/?|/(?:p|div|h[1-6]|tr|ul|ol|section|article|table|blockquote)\s*)>",
    re.IGNORECASE,
)
_LIST_ITEM_TAG_RE = re.compile(r"<li\b[^>]*>", re.IGNORECASE)
_INLINE_WS_RE = re.compile(r"[^\S\n]+")
_EXTRA_BLANK_LINES_RE = re.compile(r"\n{3,}")


def _replace_tag(m: re.Match) -> str:
    tag = m.group(0)
    if _LIST_ITEM_TAG_RE.fullmatch(tag):
        return "\n- "
    if _BLOCK_END_TAG_RE.fullmatch(tag):
        return "\n"
    return " "


def to_plain_text(raw: str) -> str:
    text = raw or ""
    if "&" in text:
        # Twice, matching the scorers this replaced: some boards double-escape.
        text = html.unescape(html.unescape(text))
    if "<" in text:
        # One pass with the same tag pattern the old scorers used, so a stray
        # "<" in the text ("<= 5 years") swallows exactly the same span it
        # always did; only the replacement differs (line breaks for block tags).
        text = _TAG_RE.sub(_replace_tag, text)
    lines = (_INLINE_WS_RE.sub(" ", line).strip() for line in text.split("\n"))
    return _EXTRA_BLANK_LINES_RE.sub("\n\n", "\n".join(lines)).strip()


def flatten(text: str) -> str:
    """Single-line form the keyword rules match against."""
    return " ".join((text or "").split())


def description_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Keyword rules (Stage-1 scorer)
# ---------------------------------------------------------------------------

# Subset of the SWE title patterns specific enough that a match is never a
# hardware/civil/chip role wearing an "engineer" title -- short-circuits the
# hardware check. "design engineer" and "application engineer" are
# deliberately excluded: both are used by software product teams (Gumloop,
# Supabase -- "Design Engineer" meaning a UI-focused SWE) and by
# hardware/civil/chip teams (Jane Street ASIC Physical Design Engineer, SpaceX
# avionics Design Engineer, field pre-sales Application Engineer roles) with
# no reliable title-only split.
STRONG_SWE_TITLE_RE = re.compile(
    r"software engineer|\bswe\b|full[- ]?stack|back[- ]?end engineer|front[- ]?end engineer",
    re.IGNORECASE,
)

# Signal that a "Design Engineer" / "Application Engineer" / "Product
# Engineer" / "Platform Engineer" title is actually a hardware, civil, chip,
# or field discipline. Found by auditing 494 live "design engineer" and 123
# "application engineer" postings, ~90% of which were
# electrical/mechanical/civil/chip/field roles.
HARDWARE_ROLE_RE = re.compile(
    r"manufactur|prefabricat|sheet metal|\bCAD\b|SolidWorks|AutoCAD|\bGD&T\b|"
    r"mechanical|electrical|structural|civil engineer|thermal|\bHVAC\b|plumbing|"
    r"\bRF filter|avionics|\bPCB\b|assembly line|tooling design|fixture tooling|fabrication|machining|"
    r"schematic capture|circuit board|automotive|bumper|fascia|aerospace structures|"
    r"power group|piping|welding|hydraulic|pneumatic|"
    r"\bASIC\b|\bFPGA\b|physical design|analog design|digital design|\bPnR\b|"
    r"place.and.route|propulsion|roadway|highway design|water/wastewater|"
    r"wastewater|building design|distribution design|silicon(?!\s+valley)|semiconductor|chip design|"
    r"instructional systems",
    re.IGNORECASE,
)

# The keyword categories only ADD points -- a JD naming a
# different-but-transferable web framework (Rails, FastAPI, Next.js, Vue...)
# is not penalized; only a dominant non-transferable primary language is
# (STACK_MISMATCH_SIGNALS).
CATEGORY_KEYWORDS = {
    "languages": [
        r"\bpython\b",
        r"\btypescript\b",
        r"\bjavascript\b",
        r"\bjava\b(?!script)",
        r"\bmysql\b",
        r"\bsql\b",
        r"\bpostgres(ql)?\b",
    ],
    # Transferable full-stack rule: React <-> Next.js/Vue/Angular/Svelte.
    "frontend": [
        r"\breact\b",
        r"\bredux\b",
        r"\bd3(\.js)?\b",
        r"\bhtml5?\b",
        r"\bcss3?\b",
        r"\bmaterial.?ui\b",
        r"\bnext\.?js\b",
        r"\bvue(\.js)?\b",
        r"\bangular\b",
        r"\bsvelte\b",
        r"\bfront[- ]?end\b",
    ],
    # Transferable full-stack rule: Python/Django <-> Node/TS/Rails/FastAPI/Flask/Express/Spring.
    "backend": [
        r"\bdjango\b",
        r"\bnode\.?js\b",
        r"\brest(ful)?\b",
        r"\bgraphql\b",
        r"\bapis?\b",
        r"api design",
        r"data model",
        r"\bfastapi\b",
        r"\bflask\b",
        r"\brails\b",
        r"\bexpress(\.js)?\b",
        r"\bnest\.?js\b",
        r"\bspring\b",
        r"\bmicroservices?\b",
        r"\bback[- ]?end\b",
    ],
    "infra": [
        r"\bdocker\b",
        r"\bci\s?/\s?cd\b",
        r"\bterraform\b",
        r"\baws\b",
        r"\bgithub actions\b",
        r"\bcloud\b",
        r"\bgcp\b",
    ],
    "data": [r"\bpandas\b", r"\bnumpy\b", r"\bjupyter\b", r"\betl\b", r"data pipeline"],
}
_CATEGORY_RES = {
    cat: [re.compile(p, re.IGNORECASE) for p in pats]
    for cat, pats in CATEGORY_KEYWORDS.items()
}
CATEGORY_POINTS = {
    "languages": 15,
    "frontend": 10,
    "backend": 10,
    "infra": 5,
    "data": 5,
}
BASE_SCORE = 40

# A primary language the resume doesn't have and that isn't a transferable
# web-framework swap. "Go" is matched case-sensitively: lowercase "go" is an
# English verb ("you want to go deep with React") and "GO" shows up in
# headings/acronyms. Golang is unambiguous in any case.
STACK_MISMATCH_SIGNALS = [
    ("Go/Golang", r"(?-i:\bGo\b)|\bgolang\b"),
    ("PHP", r"\bphp\b"),
    ("C++", r"c\+\+"),
    ("C#/.NET", r"c#|\.net\b"),
    ("Rust", r"\brust\b"),
]
_MISMATCH_RES = [
    (label, re.compile(p, re.IGNORECASE)) for label, p in STACK_MISMATCH_SIGNALS
]
_MISMATCH_ORDER = [label for label, _ in STACK_MISMATCH_SIGNALS]

# A mismatch language listed as one option among languages the resume DOES
# have ("a compiled language (C++, Java, etc)", "Java, Go or Python") is an
# alternatives list, not a primary-stack requirement. Each mention is checked
# against a window of text around it.
RESUME_LANGUAGE_RE = re.compile(
    r"\bpython\b|\btypescript\b|\bjavascript\b|\bjava\b(?!script)", re.IGNORECASE
)
ALTERNATIVES_WINDOW = 60

# "staff" alone means over-leveled (Staff Engineer), but "Member of Technical
# Staff" is a normal IC title at a lot of AI/research orgs -- the negative
# lookbehind keeps "Staff Engineer"/"Senior Staff" flagged while leaving MTS
# titles alone.
SENIORITY_PATTERNS = [
    ("over", r"principal|founding|tech(nical)?\s+lead|\blead\b|(?<!technical )staff"),
    ("senior", r"senior|\bsr\.?\b"),
    ("junior", r"junior|\bjr\.?\b|entry.?level|new grad"),
]

DOMAIN_BONUS_RE = re.compile(
    r"biotech|therapeutics|biosciences|genomics|life sciences|pharmaceutical",
    re.IGNORECASE,
)

# Stage-1 gate: postings at/above this keyword score (and not over-leveled)
# go on to Stage 2. 55 lets through any posting that names one of the
# resume's languages plus some web stack, even with a -15
# non-transferable-language hit, while dropping e.g. pure Go/Rust shops.
STAGE1_PASS_THRESHOLD = 55
# A description this short is a scrape/render failure, not a real JD -- let
# Stage 2 (or a human) look rather than rejecting on missing keywords.
MIN_DESCRIPTION_CHARS = 300

# ---------------------------------------------------------------------------
# Keyword rules (SWE market dashboard)
# ---------------------------------------------------------------------------

# Description-level tell for a clean title ("Backend Engineer") whose body
# states an excluded level ("we're looking for a Staff/Lead/Principal Backend
# Engineer..."). Senior deliberately omitted.
SENIORITY_IN_DESC_RE = re.compile(
    r"(staff|lead|principal)\s+(software|backend|back[- ]end|frontend|front[- ]end|"
    r"full[- ]?stack|platform|application|product)?\s*engineer",
    re.IGNORECASE,
)

# Fixed tag vocabulary for the dashboard's filter chips -- (slug, label, regex).
TAGS = [
    ("python", "Python", r"\bpython\b"),
    ("go", "Go", r"\bgo(lang)?\b"),
    ("typescript", "TypeScript", r"\btypescript\b"),
    ("aws", "AWS", r"\baws\b"),
    ("react", "React", r"\breact\b"),
    ("llm-agents", "LLM/Agents", r"\bllm\b|\bagents?\b|\bagentic\b"),
    ("kubernetes", "Kubernetes", r"\bkubernetes\b|\bk8s\b"),
    ("cpp", "C++", r"c\+\+"),
    ("java", "Java", r"\bjava\b(?!script)"),
    ("postgresql", "PostgreSQL", r"\bpostgres(ql)?\b"),
    ("docker", "Docker", r"\bdocker\b"),
    ("javascript", "JavaScript", r"\bjavascript\b"),
    ("terraform", "Terraform", r"\bterraform\b"),
    ("gcp", "GCP", r"\bgcp\b|\bgoogle cloud\b"),
    ("rust", "Rust", r"\brust\b"),
    ("azure", "Azure", r"\bazure\b"),
    ("nodejs", "Node.js", r"\bnode\.?js\b"),
    ("kafka", "Kafka", r"\bkafka\b"),
    ("rest", "REST", r"\brest(ful)?\s*api\b"),
    ("graphql", "GraphQL", r"\bgraphql\b"),
    ("redis", "Redis", r"\bredis\b"),
    ("nextjs", "Next.js", r"\bnext\.?js\b"),
    ("mysql", "MySQL", r"\bmysql\b"),
    ("mongodb", "MongoDB", r"\bmongodb\b"),
    ("rag", "RAG", r"\brag\b"),
    ("fastapi", "FastAPI", r"\bfastapi\b"),
    ("django", "Django", r"\bdjango\b"),
    ("flask", "Flask", r"\bflask\b"),
]
TAG_PATTERNS = [
    (slug, label, re.compile(pattern, re.IGNORECASE)) for slug, label, pattern in TAGS
]
_TAG_ORDER = [slug for slug, _, _ in TAGS]

# ---------------------------------------------------------------------------
# Keyword rules (applied-AI market stats -- the pivot report's skill list)
# ---------------------------------------------------------------------------

# Generic "observability" / "latency" are left out on purpose: they match
# non-LLM postings and overstate LLM demand.
AI_SKILLS = {
    "llm_any": r"\bllms?\b|large language model|gen(erative)?[\s-]?ai|\bgpt|claude|anthropic|openai|gemini|foundation model",
    "rag_retrieval": r"\brag\b|retrieval[\s-]augmented|retrieval",
    "embeddings_vectordb": r"vector (db|database|store|search)|embedding|pgvector|pinecone|weaviate|chroma\b|qdrant|semantic search",
    "evals": r"\bevals?\b|evaluation (framework|harness|pipeline|infra)|llm[\s-]as[\s-]a[\s-]judge|evaluat(e|ing|ion) (model|llm|ai) (output|quality|performance)",
    "agents_tooluse": r"\bagent(s|ic)?\b|tool[\s-](use|calling)|function[\s-]calling|\bmcp\b|model context protocol",
    "prompt_eng": r"prompt(ing| engineering| design)?\b",
    "llm_frameworks": r"langchain|llamaindex|langgraph|dspy|vercel ai sdk|crewai|autogen|semantic kernel",
    "fine_tuning": r"fine[\s-]?tun",
    "ai_coding_tools": r"cursor|copilot|claude code|ai[\s-](assisted|native) (development|coding|engineering)|coding agents?|ai tools",
    "ml_fundamentals": r"pytorch|tensorflow|neural network|deep learning|transformer",
}
_AI_SKILL_RES = {k: re.compile(v, re.IGNORECASE) for k, v in AI_SKILLS.items()}

# ---------------------------------------------------------------------------
# Extraction (once per description)
# ---------------------------------------------------------------------------


def _categories(flat: str) -> list[str]:
    return [
        cat for cat, res in _CATEGORY_RES.items() if any(r.search(flat) for r in res)
    ]


def _mismatch_labels(flat: str) -> list[str]:
    """Every non-transferable primary language with at least one mention
    OUTSIDE an alternatives list with one of the resume's own languages."""
    labels = []
    for label, regex in _MISMATCH_RES:
        for m in regex.finditer(flat):
            window = flat[
                max(0, m.start() - ALTERNATIVES_WINDOW) : m.end() + ALTERNATIVES_WINDOW
            ]
            if not RESUME_LANGUAGE_RE.search(window):
                labels.append(label)
                break
    return labels


def _tags(flat: str) -> list[str]:
    return [slug for slug, _, regex in TAG_PATTERNS if regex.search(flat)]


def extract_features(text: str) -> dict:
    """Field values for a PostingDescription row, from its plain text."""
    flat = flatten(text)
    return {
        "features_version": FEATURES_VERSION,
        "text_len": len(flat),
        "hardware_signal": bool(HARDWARE_ROLE_RE.search(flat)),
        "overleveled_signal": bool(SENIORITY_IN_DESC_RE.search(flat)),
        "domain_signal": bool(DOMAIN_BONUS_RE.search(flat)),
        "features": {
            "categories": _categories(flat),
            "mismatch": _mismatch_labels(flat),
            "tags": _tags(flat),
            "ai_skills": [k for k, r in _AI_SKILL_RES.items() if r.search(flat)],
        },
    }


def facts_from_text(text: str) -> SimpleNamespace:
    """A PostingDescription-shaped object for text that isn't stored (ad-hoc
    scoring of a pasted JD, tests). Accepts raw HTML too."""
    return SimpleNamespace(**extract_features(to_plain_text(text)))


EMPTY_FACTS = facts_from_text("")


def _facts(desc):
    """Accept a PostingDescription, None (no description stored), or raw text."""
    if desc is None:
        return EMPTY_FACTS
    if isinstance(desc, str):
        return facts_from_text(desc)
    return desc


# ---------------------------------------------------------------------------
# Run-time rules (title + stored facts)
# ---------------------------------------------------------------------------


def classify_seniority(title: str) -> str:
    for label, pattern in SENIORITY_PATTERNS:
        if re.search(pattern, title or "", re.IGNORECASE):
            return label
    return "mid"


def is_hardware_role(title: str, desc) -> bool:
    """True if an ambiguous SWE-title match (Design/Application/Product/
    Platform Engineer) is actually a hardware, civil, chip, or field role.
    Titles matching STRONG_SWE_TITLE_RE are never flagged."""
    if STRONG_SWE_TITLE_RE.search(title or ""):
        return False
    return bool(HARDWARE_ROLE_RE.search(title or "")) or _facts(desc).hardware_signal


def posting_tags(title: str, desc) -> list[str]:
    found = set(_tags(title or "")) | set(_facts(desc).features.get("tags", []))
    return [slug for slug in _TAG_ORDER if slug in found]


def stage1_score(title: str, desc) -> tuple[int, str]:
    """Deterministic keyword score of a posting against the resume, plus a
    human-readable notes string. Same rules and output as the scorer in
    score_bay_area_postings.py used to compute from the full text."""
    facts = _facts(desc)
    title = title or ""
    cats = set(_categories(title)) | set(facts.features.get("categories", []))
    matched = [c for c in CATEGORY_KEYWORDS if c in cats]
    gaps = [c for c in CATEGORY_KEYWORDS if c not in cats]

    mismatch_found = set(_mismatch_labels(title)) | set(
        facts.features.get("mismatch", [])
    )
    mismatch = next(
        (label for label in _MISMATCH_ORDER if label in mismatch_found), None
    )

    seniority = classify_seniority(title)
    domain_bonus = bool(DOMAIN_BONUS_RE.search(title)) or facts.domain_signal

    score = BASE_SCORE + sum(CATEGORY_POINTS[c] for c in matched)
    if mismatch:
        score -= 15
    if seniority == "over":
        score -= 25
    if domain_bonus:
        score += 5
    score = max(0, min(100, score))

    notes_parts = [
        f"skills matched: {', '.join(matched) if matched else 'none'}",
        f"gaps: {', '.join(gaps) if gaps else 'none'}",
    ]
    if mismatch:
        notes_parts.append(f"stack mismatch: {mismatch}")
    if seniority == "over":
        notes_parts.append(
            "over-leveled (Staff/Principal/Founding/Tech Lead-type role vs ~4-5 YOE)"
        )
    elif seniority == "senior":
        notes_parts.append("senior-leaning, included (no seniority penalty)")
    elif seniority == "junior":
        notes_parts.append("junior/entry-level, included (no seniority penalty)")
    else:
        notes_parts.append("good seniority match (mid-level IC)")
    if domain_bonus:
        notes_parts.append(
            "domain bonus: biotech/life-sciences overlap with candidate background"
        )

    return score, "; ".join(notes_parts)


def stage1_gate(title: str, desc, score: int | None = None) -> tuple[bool, str]:
    """(passes, reason) for the free Stage-1 gatekeeper. Title/location/
    disqualifier filtering happens in the query (build_stage1_queryset);
    this is the per-posting content check."""
    if score is None:
        score, _ = stage1_score(title, desc)
    if classify_seniority(title) == "over":
        return False, "over-leveled title"
    if _facts(desc).text_len < MIN_DESCRIPTION_CHARS:
        return True, "description too short to keyword-score; needs a Stage-2 read"
    if score < STAGE1_PASS_THRESHOLD:
        return False, f"keyword score {score} < {STAGE1_PASS_THRESHOLD}"
    return True, f"keyword score {score} >= {STAGE1_PASS_THRESHOLD}"
