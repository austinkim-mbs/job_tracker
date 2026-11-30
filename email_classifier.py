import json
import re
from typing import Literal, Optional

import anthropic
import requests
from pydantic import BaseModel, Field, ValidationError

from config import (
    ANTHROPIC_API_KEY,
    ATS_PLATFORMS,
    CLASSIFIER_BACKEND,
    CLASSIFIER_MODEL,
    OLLAMA_BASE_URL,
    OLLAMA_MODEL,
)

_anthropic_client = anthropic.Anthropic(api_key=ANTHROPIC_API_KEY)

# Below this, a person decides: the email is routed to NEEDS_REVIEW instead of
# changing an application's status automatically.
CONFIDENCE_THRESHOLD = 0.85

EventType = Literal[
    "application_received",
    "recruiter_outreach",
    "phone_screen",
    "interview_scheduled",
    "technical_assessment",
    "offer",
    "rejection",
    "unknown",  # job-related, but which event it is can't be determined
    "irrelevant",  # not about one of the candidate's own job applications
]


class EmailClassification(BaseModel):
    # Declared first on purpose: the model writes its reasoning before it
    # commits to a label and a confidence.
    reasoning: str = Field(
        description="2-4 sentences quoting the exact phrase(s) from the email that support the "
        "chosen event_type, and any phrase that points to a different one."
    )
    event_type: EventType
    platform: Literal["Ashby", "Greenhouse", "Lever", "Workday", "iCIMS", "Other"]
    company: Optional[str]
    job_title: Optional[str]
    location: Optional[str]
    comp: Optional[str]
    job_description: Optional[str]
    notes: str = Field(description="1-2 sentence summary of the email.")
    confidence: float = Field(
        description="0.0-1.0: probability that event_type is correct."
    )


SYSTEM_PROMPT = """\
You classify emails from a job seeker's inbox for an application tracker. Each email gets exactly one event_type.

EVENT TYPES
- application_received: an automated or human confirmation that the candidate's application was received. Confirmations often describe the hiring process ("if selected, we'll schedule an interview", "qualified candidates will get an online assessment", "we may not respond to everyone") -- describing future steps does NOT make it that step. Still application_received.
- recruiter_outreach: a recruiter or hiring manager contacting the candidate first, about a role they did not apply to (or before applying).
- phone_screen: an invitation to, request for availability for, or confirmation of an initial intro/recruiter screen (typically 15-30 min) with a recruiter, talent partner, or sourcer.
- interview_scheduled: an invitation to, request for availability for, or confirmation of an interview with an engineer, engineering manager, hiring manager, or onsite panel. A "technical phone screen" with an engineer is interview_scheduled, not phone_screen. Decide by who the call is with and what it is for, not by its length.

SCHEDULING LOGISTICS ARE IRRELEVANT
These emails never change where an application stands, so label them irrelevant even though they mention a real interview:
- reminders ("Reminder: upcoming interview in 1 hour", "your interview is tomorrow")
- availability-received receipts ("Thanks for submitting your availability"), and reminders to submit availability you were already asked for
- recording or privacy notices ("BrightHire will record this call")
- shared prep documents, interview guides, links or updated Zoom/Meet links
- reschedules of any kind: rescheduled or canceled invite notices, "no problem, I'll get us rescheduled", "we'll keep your interview on Wednesday"
- day-of and pre-interview logistics: directions, building access, lunch orders, "running late" replies, reminders to send slides or materials
- post-interview candidate-experience surveys
- outcome check-ins that do not state a decision: "how did the onsite go?", "we're meeting as a team to debrief", "do you have time tomorrow to connect?", "are you free to chat at 2pm?"
Exceptions: an email that actually states the decision ("we'd like to extend an offer", "we've decided not to move forward") is offer or rejection; a cancellation that says the role is closed or the process is ending is a rejection; a first-time request for availability for a new round is phone_screen or interview_scheduled.
- technical_assessment: an invitation to complete a specific coding test, online assessment, or take-home now.
- offer: a job offer, verbal or written.
- rejection: the candidate will not proceed. Includes "the position has been filled", "we've decided to move forward with other candidates", and withdrawals of the role. Watch for polite phrasing that mentions a later stage: "we won't be moving you forward to the interview stage" is a rejection, not interview_scheduled.
- unknown: clearly about one of the candidate's applications, but the email does not show which event (e.g. a status-update email whose body is truncated or empty).
- irrelevant: not about one of the candidate's own applications -- job-board alert digests and "jobs you may like" recommendations (LinkedIn, Indeed, Wellfound), newsletters, marketing, account verification codes, social-network notifications, receipts, personal mail.

CONFIDENCE
Report the probability that event_type is correct. Use 0.95+ only when the email states the event unambiguously. Use below 0.85 whenever the text is truncated, mixes signals, or you are choosing between two types -- those emails go to a person for review, which is the safe outcome.

FIELDS
- company / job_title / location: as stated in the email, else null.
- comp: only if explicitly stated (e.g. "$150k-180k", "$80/hr"), else null.
- job_description: only if the email contains an actual job description with responsibilities or requirements, else null.
- platform: the applicant-tracking system the email came from if identifiable, else Other.
"""

# Models whose refusals can be rescued server-side by a fallback model.
_FALLBACK_MODELS = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2")


def detect_platform_from_sender(sender: str) -> str | None:
    sender_lower = sender.lower()
    for domain, platform in ATS_PLATFORMS.items():
        if domain in sender_lower:
            return platform
    return None


def _classify_claude(user_content: str, model: str) -> EmailClassification | None:
    """Structured-output call; returns None on a refusal or unparseable output."""
    kwargs = dict(
        model=model,
        max_tokens=8000,
        system=[
            {
                "type": "text",
                "text": SYSTEM_PROMPT,
                "cache_control": {"type": "ephemeral"},
            }
        ],
        messages=[{"role": "user", "content": user_content}],
        output_format=EmailClassification,
        output_config={"effort": "low"},  # short, well-specified classification task
    )
    if model in _FALLBACK_MODELS:
        response = _anthropic_client.beta.messages.parse(
            betas=["server-side-fallback-2026-07-01"],
            extra_body={"fallbacks": "default"},
            **kwargs,
        )
    else:
        response = _anthropic_client.messages.parse(**kwargs)

    if response.stop_reason == "refusal":
        return None
    return response.parsed_output


def _parse_json(text: str) -> dict | None:
    text = text.strip()
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if match:
            try:
                return json.loads(match.group())
            except json.JSONDecodeError:
                pass
    return None


def _classify_ollama(user_content: str) -> EmailClassification | None:
    """Local Ollama model in JSON mode, validated against the same schema."""
    schema = json.dumps(EmailClassification.model_json_schema())
    payload = {
        "model": OLLAMA_MODEL,
        "prompt": f"{SYSTEM_PROMPT}\nReturn JSON matching this schema:\n{schema}\n\n{user_content}",
        "format": "json",
        "stream": False,
        "options": {"temperature": 0},
    }
    resp = requests.post(f"{OLLAMA_BASE_URL}/api/generate", json=payload, timeout=60)
    resp.raise_for_status()
    data = _parse_json(resp.json().get("response", ""))
    if data is None:
        return None
    try:
        return EmailClassification.model_validate(data)
    except ValidationError:
        return None


class EmailClassifier:
    def __init__(self, model: str | None = None):
        self.model = model or CLASSIFIER_MODEL

    def classify_raw(self, email: dict) -> dict:
        """Full result for every email, including irrelevant ones -- used by
        the eval harness. Always returns a dict with `needs_review` set."""
        platform_hint = detect_platform_from_sender(email["sender"])
        platform_context = (
            f"Sender platform hint: {platform_hint}. " if platform_hint else ""
        )
        user_content = (
            f"{platform_context}"
            f"Subject: {email['subject']}\n"
            f"From: {email['sender']}\n"
            f"Date: {email['date']}\n\n"
            f"Body:\n{email['body']}"
        )

        if CLASSIFIER_BACKEND == "ollama":
            parsed = _classify_ollama(user_content)
        else:
            parsed = _classify_claude(user_content, self.model)

        if parsed is None:
            return {
                "event_type": "unknown",
                "confidence": 0.0,
                "needs_review": True,
                "reasoning": "refusal or unparseable model output",
                "notes": "",
            }

        result = parsed.model_dump()
        result["confidence"] = min(max(result["confidence"], 0.0), 1.0)
        if platform_hint:
            result["platform"] = platform_hint
        result["needs_review"] = result["confidence"] < CONFIDENCE_THRESHOLD
        return result

    def classify(self, email: dict) -> dict | None:
        """
        Poller entry point. Returns:
          None                       -- confidently irrelevant; skip it
          dict with needs_review=True -- a person should decide; don't touch status
          dict with needs_review=False -- apply event_type automatically

        Backend is controlled by CLASSIFIER_BACKEND ("claude" default, or
        "ollama"); the Claude model by CLASSIFIER_MODEL.
        """
        result = self.classify_raw(email)
        if result["event_type"] == "irrelevant" and not result["needs_review"]:
            return None
        return result
