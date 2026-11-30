"""
Email the SWE market dashboard (swe_market_dashboard.html, zipped) with a short
summary of the pipeline run that produced it. Called as the last step of
scheduled_pull_new_jobs.ps1, after the dashboard regenerates successfully.

Uses its own send-only Gmail token (credentials/token_send.json), separate from
gmail_poller.py's read-only token.json, so neither scope change touches the
other. The OAuth approval needs a browser, so it can't happen in an unattended
run -- authorize once by hand:

    python email_dashboard.py --auth      # one-time browser approval
    python email_dashboard.py --dry-run   # build the email, print it, don't send
    python email_dashboard.py             # send

Recipient: DASHBOARD_EMAIL_TO in .env. Exits non-zero (and sends nothing) if
the token is missing/revoked or the recipient isn't set, so the pipeline log
shows why no email arrived.
"""

import argparse
import io
import os
import re
import sys
import zipfile
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path

from google.auth.exceptions import RefreshError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseUpload

from config import BASE_DIR, CREDENTIALS_PATH

SCOPES = ["https://www.googleapis.com/auth/gmail.send"]
SEND_TOKEN_PATH = os.path.join(BASE_DIR, "credentials", "token_send.json")
DASHBOARD_PATH = Path(BASE_DIR) / "swe_market_dashboard.html"
LOG_DIR = Path(BASE_DIR) / "logs"
# A dashboard older than this is stale -- the regen step must have failed or
# not run -- so don't email it as if it were today's.
MAX_AGE_HOURS = 3


def get_send_credentials(interactive: bool) -> Credentials:
    creds = None
    if os.path.exists(SEND_TOKEN_PATH):
        creds = Credentials.from_authorized_user_file(SEND_TOKEN_PATH, SCOPES)
    if creds and creds.valid:
        return creds
    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
        except RefreshError:
            creds = None  # revoked or expired for good; needs --auth again
    if not (creds and creds.valid):
        if not interactive:
            sys.exit(
                f"no valid send-only Gmail token at {SEND_TOKEN_PATH} -- "
                "run `python email_dashboard.py --auth` once (needs a browser)"
            )
        flow = InstalledAppFlow.from_client_secrets_file(CREDENTIALS_PATH, SCOPES)
        creds = flow.run_local_server(port=0)
    with open(SEND_TOKEN_PATH, "w") as f:
        f.write(creds.to_json())
    return creds


def latest_run_summary() -> list[str]:
    """Key lines from the newest pull_new_jobs log. Python subprocess output
    in those logs is UTF-16 (PowerShell's *>> redirect), so NULs are dropped."""
    logs = sorted(
        LOG_DIR.glob("pull_new_jobs_*.log"),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    if not logs:
        return []
    text = logs[0].read_bytes().replace(b"\x00", b"").decode("utf-8", errors="replace")
    wanted = re.compile(
        r"^done: \d[\d,]* postings upserted|^stage 1:|^score distribution:|"
        r"^wrote \d+ postings across|^disclosed comp:|exited [1-9]"
    )
    lines = [ln.strip() for ln in text.splitlines() if wanted.search(ln.strip())]
    return [f"Run log: {logs[0].name}"] + lines


def build_message(to_addr: str) -> EmailMessage:
    if not DASHBOARD_PATH.exists():
        sys.exit(f"dashboard not found: {DASHBOARD_PATH}")
    built = datetime.fromtimestamp(DASHBOARD_PATH.stat().st_mtime)
    age_h = (datetime.now() - built).total_seconds() / 3600
    if age_h > MAX_AGE_HOURS:
        sys.exit(
            f"dashboard is {age_h:.1f}h old (built {built:%Y-%m-%d %H:%M}) -- not emailing a stale copy"
        )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        zf.write(
            DASHBOARD_PATH, arcname=f"swe_market_dashboard_{built:%Y%m%d_%H%M}.html"
        )
    zipped = buf.getvalue()

    msg = EmailMessage()
    msg["To"] = to_addr
    msg["Subject"] = f"SWE market dashboard - {built:%a %b %d, %I:%M %p}".replace(
        " 0", " "
    )
    body = [
        f"SWE market dashboard built {built:%Y-%m-%d %H:%M}.",
        "",
        *latest_run_summary(),
        "",
        "Attached: the dashboard, zipped. Unzip and open the .html in a browser "
        "(Gmail can't preview it). Seen-checkmarks only save when the dashboard is "
        "opened from the local job_tracker server, not from this copy.",
    ]
    msg.set_content("\n".join(body))
    msg.add_attachment(
        zipped,
        maintype="application",
        subtype="zip",
        filename=f"swe_market_dashboard_{built:%Y%m%d_%H%M}.zip",
    )
    return msg


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument(
        "--auth",
        action="store_true",
        help="one-time browser approval of the send-only token",
    )
    ap.add_argument(
        "--dry-run",
        action="store_true",
        help="build and describe the email without sending",
    )
    args = ap.parse_args()

    if args.auth:
        get_send_credentials(interactive=True)
        print(f"send-only token saved to {SEND_TOKEN_PATH}")
        return

    to_addr = os.environ.get("DASHBOARD_EMAIL_TO", "").strip()
    if not to_addr:
        sys.exit("DASHBOARD_EMAIL_TO is not set in .env")

    msg = build_message(to_addr)
    raw = msg.as_bytes()
    if args.dry_run:
        print(
            f"Subject: {msg['Subject']}\nTo: (DASHBOARD_EMAIL_TO)\nSize: {len(raw) / 1e6:.1f} MB\n"
        )
        print(msg.get_body(preferencelist=("plain",)).get_content())
        return

    service = build(
        "gmail",
        "v1",
        credentials=get_send_credentials(interactive=False),
        cache_discovery=False,
    )
    # Media upload (message/rfc822) instead of a base64 "raw" body: the
    # zipped dashboard can be several MB, past the simple-request size limit.
    media = MediaIoBaseUpload(
        io.BytesIO(raw), mimetype="message/rfc822", resumable=True
    )
    sent = (
        service.users()
        .messages()
        .send(userId="me", body={}, media_body=media)
        .execute()
    )
    print(f"sent dashboard email ({len(raw) / 1e6:.1f} MB), Gmail id {sent.get('id')}")


if __name__ == "__main__":
    main()
