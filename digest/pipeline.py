"""Email digest framework — pipeline pattern.

Stages, in order, each independently testable:

    1. COLLECT   — section selectors pull data (DB queries, API calls)
    2. GENERATE  — DigestGenerator assembles the digest dict (sections +
                   metadata: title, date, counts)
    3. RENDER    — EmailFormatter fills HTML + text templates
    4. SEND      — EmailSender fans out to verified subscribers in batches

To adopt: subclass SectionSelector (sections.py), return your selectors from
get_selectors() below, set your env vars, and schedule lambda_handler on
EventBridge (cron).

Retries are safe. Each run gets a deterministic run id from its schedule
period (runid.py), and the prod send records every recipient in a sent-log
(sentlog.py). Re-running the same period sends only to recipients not yet
sent.
"""
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

from .formatter import EmailFormatter
from .runid import make_run_id, scheduled_time, slugify
from .sections import SectionSelector
from .sender import EmailSender
from .sentlog import PostgresSentLog, SentLog

logger = logging.getLogger(__name__)


class DigestGenerator:
    """Orchestrates collect -> render. Compose with your sections."""

    def __init__(self, selectors: List[SectionSelector],
                 formatter: EmailFormatter | None = None,
                 digest_name: str = "Digest"):
        self.selectors = selectors
        self.formatter = formatter or EmailFormatter()
        self.digest_name = digest_name

    def generate(self, as_of: Optional[datetime] = None) -> Dict[str, Any]:
        """Collect and render. `as_of` dates the digest (default now); pass
        the scheduled time so a retry renders the same title."""
        sections: Dict[str, Any] = {}
        total_items = 0
        for selector in self.selectors:
            try:
                items = selector.select()
                sections[selector.section_id] = {
                    "title": selector.section_title,
                    "items": items,
                }
                total_items += len(items)
                logger.info(f"Section '{selector.section_id}': {len(items)} items")
            except Exception as e:
                logger.error(f"Section '{selector.section_id}' failed: {e}")
                sections[selector.section_id] = {
                    "title": selector.section_title,
                    "items": [],
                    "error": str(e),
                }

        now = as_of or datetime.now(timezone.utc)
        title = f"{self.digest_name} — {now.strftime('%B %d, %Y')}"
        email = self.formatter.format(title=title, sections=sections, date=now)

        return {
            "success": True,
            "digest_title": title,
            "date": now.isoformat(),
            "sections": sections,
            "metadata": {"section_count": len(sections), "total_items": total_items},
            "email": email,  # {"html": ..., "text": ...}
        }


def get_selectors() -> List[SectionSelector]:
    """Override point: return your section selectors in render order.

    The default ships ExampleSection so `python example/hello_digest.py`
    works out of the box. Replace this body with your own selectors.
    """
    from .sections import ExampleSection
    return [ExampleSection()]


def get_sent_log() -> SentLog:
    """Override point: the sent-log for prod sends.

    Default: Postgres at DIGEST_DATABASE_URL (apply
    sql/001_digest_sent_log.sql first). Prod refuses to send without it.
    """
    dsn = os.environ.get("DIGEST_DATABASE_URL")
    if not dsn:
        raise RuntimeError(
            "DIGEST_DATABASE_URL is not set: prod sends need the sent-log, "
            "or a retried run would re-mail every recipient")
    return PostgresSentLog.connect(dsn)


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Lambda entry point.

    Event: an EventBridge scheduled event; its `time` names the period. For
    a manual re-run of a past period, pass {"time": "<ISO time in it>"}.

    Env:
        ENVIRONMENT          dev|prod — emails only send in prod
        DIGEST_NAME          digest title (default "Digest")
        DIGEST_KEY           stable id in the run id (default: DIGEST_NAME slug)
        DIGEST_SCHEDULE      hourly|daily|weekly|monthly (default daily)
        DIGEST_TIMEZONE      IANA zone for period boundaries (default UTC)
        DIGEST_DATABASE_URL  Postgres DSN for the sent-log (required in prod)
        DIGEST_SUBJECT_PREFIX prepended to the email subject (default "")
        SENDER_EMAIL         From: address (default digest@example.com)
        MAX_BATCH_SIZE       SES recipients per batch (default 10)
        SEND_BATCH_SLEEP_SECONDS sleep between batches (default 1)
        AWS_REGION           SES region (default us-east-1)
    """
    start = datetime.now(timezone.utc)
    environment = os.environ.get("ENVIRONMENT", "dev")
    send_emails = environment == "prod"
    digest_name = os.environ.get("DIGEST_NAME", "Digest")
    digest_key = os.environ.get("DIGEST_KEY") or slugify(digest_name)
    schedule = os.environ.get("DIGEST_SCHEDULE", "daily")
    tz = os.environ.get("DIGEST_TIMEZONE", "UTC")
    subject_prefix = os.environ.get("DIGEST_SUBJECT_PREFIX", "")

    try:
        when = scheduled_time(event, now=start)
        run_id = make_run_id(digest_key, schedule, when, tz)
        logger.info(f"Digest run {run_id}")

        generator = DigestGenerator(
            selectors=get_selectors(),
            digest_name=digest_name,
        )
        digest = generator.generate(as_of=when.astimezone(ZoneInfo(tz)))
        if not digest.get("success"):
            raise RuntimeError(digest.get("error", "generation failed"))

        send_result: Dict[str, Any] = {}
        if send_emails:
            sent_log = get_sent_log()
            sender = EmailSender()
            subject = f"{subject_prefix}{digest['digest_title']}".strip()
            send_result = sender.send_to_subscribers(
                subscribers=_load_subscribers(),
                subject=subject,
                html_body=digest["email"]["html"],
                text_body=digest["email"]["text"],
                run_id=run_id,
                sent_log=sent_log,
            )
            if not send_result.get("success"):
                # Partial failure: re-running the same period retries only
                # the failed recipients.
                return {"statusCode": 500,
                        "body": json.dumps({"success": False, **send_result})}
        else:
            logger.info("Skipping email send (not in prod)")

        elapsed_ms = (datetime.now(timezone.utc) - start).total_seconds() * 1000
        return {"statusCode": 200, "body": json.dumps({
            "success": True,
            "run_id": run_id,
            "digest_title": digest["digest_title"],
            "emails_sent": send_result.get("emails_sent", 0),
            "skipped_already_sent": send_result.get("skipped_already_sent", 0),
            "items": digest["metadata"]["total_items"],
            "processing_time_ms": elapsed_ms,
            # Full email only outside prod — eyeball it in dev.
            "email_html": digest["email"]["html"] if not send_emails else None,
        })}

    except Exception as e:
        import traceback
        logger.error(f"Digest lambda failed: {e}\n{traceback.format_exc()}")
        return {"statusCode": 500,
                "body": json.dumps({"success": False, "error": str(e)})}


def _load_subscribers() -> List[Dict[str, Any]]:
    """Verified subscriber list. Replace with your DB query.

    Each subscriber is a dict with at least `email`; any other keys are
    available to the {{placeholder}} substitution in the templates.
    """
    return []  # SELECT email, name, subscriber_id FROM subscribers WHERE verified
