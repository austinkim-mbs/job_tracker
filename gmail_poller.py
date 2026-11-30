import base64
import logging
import os

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build

from config import CREDENTIALS_PATH, GMAIL_QUERY, TOKEN_PATH

log = logging.getLogger(__name__)

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
]


def get_google_credentials() -> Credentials:
    creds = None
    if os.path.exists(TOKEN_PATH):
        creds = Credentials.from_authorized_user_file(TOKEN_PATH, SCOPES)

    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_PATH, SCOPES)
            creds = flow.run_local_server(port=0)
        with open(TOKEN_PATH, "w") as f:
            f.write(creds.to_json())

    return creds


class GmailPoller:
    def __init__(self):
        creds = get_google_credentials()
        self.service = build("gmail", "v1", credentials=creds)

    def fetch_new_emails(self, db) -> list[dict]:
        """Return unprocessed emails matching the job query."""
        results = (
            self.service.users()
            .messages()
            .list(userId="me", q=GMAIL_QUERY, maxResults=50)
            .execute()
        )

        messages = results.get("messages", [])
        new_emails = []

        for msg_ref in messages:
            if db.is_email_processed(msg_ref["id"]):
                continue

            msg = (
                self.service.users()
                .messages()
                .get(userId="me", id=msg_ref["id"], format="full")
                .execute()
            )

            parsed = self._parse_message(msg)
            if parsed:
                new_emails.append(parsed)

        return new_emails

    def _parse_message(self, msg: dict) -> dict | None:
        headers = {h["name"]: h["value"] for h in msg["payload"]["headers"]}
        subject = headers.get("Subject", "")
        sender = headers.get("From", "")
        date_str = headers.get("Date", "")
        thread_id = msg.get("threadId", "")

        # Layer 0: messages the user sent (replies inside recruiter threads,
        # "running late", "can we reschedule") never change an application's
        # state on their own -- the company's email does. Gmail tags them SENT.
        labels = set(msg.get("labelIds") or [])
        if labels & {"SENT", "DRAFT"}:
            log.info(f"Skipping own sent message: {subject[:70]!r}")
            return None

        # Layer 1 of calendar handling: a message carrying a calendar object
        # (Google/Outlook invites, updates, cancellations) is scheduling
        # logistics that never changes an application's state -- drop it here,
        # before it costs a classifier call. Scheduling emails WITHOUT an .ics
        # (reminders, availability confirmations) are layer 2: the prompt
        # labels them irrelevant.
        if self._has_calendar_part(msg["payload"]):
            log.info(f"Skipping calendar invite: {subject[:70]!r}")
            return None

        body = self._extract_body(msg["payload"])

        return {
            "id": msg["id"],
            "thread_id": thread_id,
            "subject": subject,
            "sender": sender,
            "date": date_str,
            "body": body[:8000],  # cap at 8k chars before sending to Claude
        }

    @staticmethod
    def _walk_parts(payload: dict):
        """Yield every MIME part, depth-first. Real mail nests: multipart/mixed
        -> multipart/alternative -> text/plain, so only looking at the top
        level misses the body."""
        yield payload
        for part in payload.get("parts", []) or []:
            yield from GmailPoller._walk_parts(part)

    @staticmethod
    def _has_calendar_part(payload: dict) -> bool:
        for part in GmailPoller._walk_parts(payload):
            mime = (part.get("mimeType") or "").lower()
            filename = (part.get("filename") or "").lower()
            if mime in ("text/calendar", "application/ics") or filename.endswith(
                ".ics"
            ):
                return True
        return False

    def _extract_body(self, payload: dict) -> str:
        """First text/plain part anywhere in the tree, else the first text/html
        (tags stripped), else ''. Attachments are skipped."""
        plain = html = None
        for part in self._walk_parts(payload):
            if part.get("filename"):
                continue
            data = (part.get("body") or {}).get("data")
            if not data:
                continue
            mime = part.get("mimeType", "")
            if mime == "text/plain" and plain is None:
                plain = base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
            elif mime == "text/html" and html is None:
                html = base64.urlsafe_b64decode(data).decode("utf-8", errors="ignore")
        if plain and plain.strip():
            return plain
        if html:
            return self._strip_html(html)
        return plain or ""

    def _strip_html(self, html: str) -> str:
        import re

        text = re.sub(r"<[^>]+>", " ", html)
        text = re.sub(r"\s+", " ", text)
        return text.strip()
