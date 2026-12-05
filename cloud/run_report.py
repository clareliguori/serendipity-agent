"""
Container entrypoint for running one serendipity report in AWS.

Downloads the report's parameters file from S3, runs the agent, and emails
the results (or a failure notice) through Amazon SES.

Configuration comes from environment variables, set by the CDK stack in infra/:

- REPORT_NAME: Report name used in the email subject and results filename (e.g. "BI")
- PARAMETERS_S3_URI: s3://bucket/key of the parameters markdown file
- EMAIL_TO, EMAIL_FROM: SES-verified recipient and sender addresses
- SCHEDULE_START_DATE: First run date (YYYY-MM-DD) for the every-N-weeks schedule
- SCHEDULE_EVERY_WEEKS: Run only every N weeks counted from SCHEDULE_START_DATE (default 1)
- SCHEDULE_TIMEZONE: Timezone for computing today's date (default America/Los_Angeles)
- FORCE_RUN: Set to "true" to skip the every-N-weeks check (for manual runs)
- MAX_RUN_MINUTES: Stop the run and send a failure email after this many minutes (default 90)
"""

import os
import sys
import threading
import traceback
from datetime import date, datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from html import escape
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import boto3
from botocore.exceptions import BotoCoreError, ClientError
from markdown_it import MarkdownIt

from cloud.website_coverage import add_missing_to_report, missing_websites

WORK_DIR = Path(os.getenv("WORK_DIRECTORY", "/tmp/serendipity"))


def require_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise ValueError(f"Missing required environment variable {name}")
    return value


def today_in(timezone: str) -> date:
    return datetime.now(ZoneInfo(timezone)).date()


def is_scheduled_week(today: date, start: date, every_weeks: int) -> bool:
    """EventBridge cron can't express "every N weeks", so the schedule fires
    weekly and this check skips the off weeks."""
    days = (today - start).days
    return days >= 0 and (days // 7) % every_weeks == 0


def download_parameters(s3_uri: str, dest_dir: Path) -> Path:
    parsed = urlparse(s3_uri)
    if parsed.scheme != "s3" or not parsed.netloc or not parsed.path:
        raise ValueError(f"PARAMETERS_S3_URI must look like s3://bucket/key, got {s3_uri}")
    key = parsed.path.lstrip("/")
    dest = dest_dir / Path(key).name
    dest_dir.mkdir(parents=True, exist_ok=True)
    boto3.client("s3").download_file(parsed.netloc, key, str(dest))
    return dest


def markdown_to_html(markdown_text: str) -> str:
    # The report contains text the agent scraped from arbitrary websites, so
    # raw HTML in the markdown is escaped rather than passed through, and
    # unsafe link schemes (javascript:, etc.) are rejected by markdown-it.
    # Gmail ignores styles on <body>, so the styles go on a wrapper <div>.
    body = MarkdownIt("js-default").render(markdown_text)
    return (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\"></head><body>"
        "<div style=\"font-family: -apple-system, Segoe UI, Helvetica, Arial, sans-serif;"
        " font-size: 16px; line-height: 1.5; max-width: 800px;\">"
        f"{body}</div></body></html>"
    )


def send_email(subject: str, text: str, html: str) -> None:
    # No attachments: they make the emails look like spam
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = require_env("EMAIL_FROM")
    msg["To"] = require_env("EMAIL_TO")

    msg.attach(MIMEText(text, "plain", "utf-8"))
    msg.attach(MIMEText(html, "html", "utf-8"))

    boto3.client("sesv2").send_email(
        FromEmailAddress=msg["From"],
        Destination={"ToAddresses": [msg["To"]]},
        Content={"Raw": {"Data": msg.as_bytes()}},
    )
    print(f"Sent email: {subject}")


def send_failure_email(report_name: str, subject_date: str, details: str, queue_file: Path) -> None:
    try:
        text = f"The {report_name} report failed.\n\n{details}"
        if queue_file.exists():
            # Shows which URL the run was processing when it failed
            text += f"\n\nURL queue at the time of failure:\n\n{queue_file.read_text(encoding='utf-8')}"
        send_email(
            subject=f"Serendipity {report_name} report FAILED for {subject_date}",
            text=text,
            html=f"<pre>{escape(text)}</pre>",
        )
    except (BotoCoreError, ClientError, OSError, ValueError):
        print("Failed to send failure email", file=sys.stderr)
        traceback.print_exc()


def start_watchdog(minutes: int, on_timeout) -> threading.Timer:
    """Force the process to exit after `minutes`. A tool call stuck in a worker
    thread can't be interrupted, so this exits the process instead of raising."""

    def fire():
        print(f"Report exceeded MAX_RUN_MINUTES={minutes}, exiting", file=sys.stderr)
        on_timeout()
        sys.stdout.flush()
        sys.stderr.flush()
        os._exit(1)

    timer = threading.Timer(minutes * 60, fire)
    timer.daemon = True
    timer.start()
    return timer


def main() -> int:
    report_name = require_env("REPORT_NAME")
    timezone = os.getenv("SCHEDULE_TIMEZONE", "America/Los_Angeles")
    today = today_in(timezone)

    force = os.getenv("FORCE_RUN", "").lower() == "true"
    start = date.fromisoformat(require_env("SCHEDULE_START_DATE"))
    every_weeks = int(os.getenv("SCHEDULE_EVERY_WEEKS", "1"))
    if not force and not is_scheduled_week(today, start, every_weeks):
        print(f"{today} is not a scheduled week for {report_name} "
              f"(every {every_weeks} weeks from {start}), skipping")
        return 0

    output_dir = WORK_DIR / "work"
    results_dir = WORK_DIR / "results"
    output_dir.mkdir(parents=True, exist_ok=True)
    results_dir.mkdir(parents=True, exist_ok=True)
    results_file = results_dir / f"{report_name} {today.isoformat()}.md"
    queue_file = output_dir / "url-queue.md"

    # The agent modules read these at import/call time
    os.environ["OUTPUT_DIRECTORY"] = str(output_dir)
    os.environ.setdefault("SERENDIPITY_AWS_PROFILE", "")

    subject_date = today.strftime("%A, %B %-d, %Y")
    max_minutes = int(os.getenv("MAX_RUN_MINUTES", "90"))
    watchdog = start_watchdog(
        max_minutes,
        lambda: send_failure_email(
            report_name,
            subject_date,
            f"The run exceeded MAX_RUN_MINUTES={max_minutes} and was stopped.",
            queue_file,
        ),
    )
    try:
        parameters_file = download_parameters(require_env("PARAMETERS_S3_URI"), WORK_DIR / "params")

        from src.orchestrator_agent import main as run_agent

        run_agent(str(parameters_file), str(results_file))
        watchdog.cancel()

        if not results_file.exists():
            raise RuntimeError(f"Agent finished without writing the results file {results_file.name}")

        report = results_file.read_text(encoding="utf-8")
        missing = missing_websites(
            parameters_file.read_text(encoding="utf-8"),
            queue_file.read_text(encoding="utf-8") if queue_file.exists() else None,
        )
        if missing:
            print(f"Configured websites with no result in the URL queue: {missing}")
        report = add_missing_to_report(report, missing)
        send_email(
            subject=f"Serendipity {report_name} report for {subject_date}",
            text=report,
            html=markdown_to_html(report),
        )
        return 0
    except BaseException as e:
        watchdog.cancel()
        details = traceback.format_exc()
        print(details, file=sys.stderr)
        send_failure_email(report_name, subject_date, details, queue_file)
        if isinstance(e, KeyboardInterrupt):
            raise
        return 1


if __name__ == "__main__":
    exit_code = main()
    sys.stdout.flush()
    sys.stderr.flush()
    # Exit without joining leftover worker threads (e.g. a stuck tool call), so a
    # finished run never keeps the Fargate task running
    os._exit(exit_code)
