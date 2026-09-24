"""The SEND stage: batched SES fan-out to verified subscribers.

Mechanics:
- Recipients fetched once, sent in batches of MAX_BATCH_SIZE (default 10)
- SEND_BATCH_SLEEP_SECONDS sleep between batches (SES rate protection)
- Per-subscriber {{placeholder}} substitution: the shared body is rendered
  once by the formatter; each recipient gets their own pass so {{name}},
  {{subscriber_id}} etc. resolve per person (used for unsubscribe links)
- Success/failure tallied per recipient; one bad address never kills the run
- Both HTML and text bodies on every message
- Idempotent re-runs: pass a run_id and a SentLog and every recipient is
  claimed before its send and marked after it. A re-run of the same period
  sends only to recipients not yet sent (see sentlog.py). Duplicate
  addresses in one subscriber list are sent once.

boto3 is imported lazily so everything except the actual send runs without
AWS installed.
"""
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional

from .sentlog import SentLog, normalize_recipient

logger = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")


class EmailSender:
    def __init__(self, region: str | None = None, ses_client=None):
        self.region = region or os.environ.get("AWS_REGION", "us-east-1")
        self.sender = os.environ.get("SENDER_EMAIL", "digest@example.com")
        self.max_batch_size = int(os.environ.get("MAX_BATCH_SIZE", "10"))
        self.batch_sleep_seconds = float(
            os.environ.get("SEND_BATCH_SLEEP_SECONDS", "1"))
        if ses_client is None:
            import boto3  # lazy: only the real prod send path needs AWS
            ses_client = boto3.client("ses", region_name=self.region)
        self.ses = ses_client

    def personalize(self, body: str, subscriber: Dict[str, Any]) -> str:
        """Substitute {{placeholders}} from the subscriber dict."""
        def _sub(match: re.Match) -> str:
            return str(subscriber.get(match.group(1), match.group(0)))
        return _PLACEHOLDER.sub(_sub, body)

    def send_to_subscribers(self, subscribers: List[Dict[str, Any]],
                            subject: str, html_body: str, text_body: str,
                            run_id: Optional[str] = None,
                            sent_log: Optional[SentLog] = None) -> Dict[str, Any]:
        """Send to every subscriber not already sent for this run.

        With `sent_log`, `run_id` is required. A SentLogError (log
        unreachable) stops the run: sending on without the log would break
        the no-duplicates guarantee for the next retry.
        """
        if sent_log is not None and not run_id:
            raise ValueError("run_id is required when a sent_log is given")

        # One send per address, even if the list repeats it.
        unique: List[Dict[str, Any]] = []
        seen = set()
        for sub in subscribers:
            key = normalize_recipient(sub["email"])
            if key not in seen:
                seen.add(key)
                unique.append(sub)

        result = {"run_id": run_id, "emails_sent": 0, "emails_failed": 0,
                  "skipped_already_sent": 0, "total_subscribers": len(unique)}
        if not unique:
            logger.warning("No subscribers")
            return {**result, "success": True,
                    "message": "No subscribers to send to"}

        total_batches = (len(unique) + self.max_batch_size - 1) // self.max_batch_size
        for i in range(0, len(unique), self.max_batch_size):
            batch = unique[i:i + self.max_batch_size]
            batch_num = i // self.max_batch_size + 1
            logger.info(f"Sending batch {batch_num}/{total_batches} "
                        f"({len(batch)} recipients)")
            calls_in_batch = 0

            for sub in batch:
                email = sub["email"]
                if sent_log is not None and not sent_log.claim(run_id, email):
                    result["skipped_already_sent"] += 1
                    continue
                calls_in_batch += 1
                try:
                    response = self.ses.send_email(
                        Source=self.sender,
                        Destination={"ToAddresses": [email]},
                        Message={
                            "Subject": {"Data": subject, "Charset": "UTF-8"},
                            "Body": {
                                "Html": {"Data": self.personalize(html_body, sub),
                                         "Charset": "UTF-8"},
                                "Text": {"Data": self.personalize(text_body, sub),
                                         "Charset": "UTF-8"},
                            },
                        },
                    )
                except Exception as e:
                    result["emails_failed"] += 1
                    logger.error(f"Send failed for {email}: {e}")
                    if sent_log is not None:
                        sent_log.mark_failed(run_id, email, str(e))
                    continue
                result["emails_sent"] += 1
                if sent_log is not None:
                    message_id = (response or {}).get("MessageId")
                    sent_log.mark_sent(run_id, email, message_id)

            more = i + self.max_batch_size < len(unique)
            if more and calls_in_batch:
                time.sleep(self.batch_sleep_seconds)  # SES rate protection

        attempted = result["emails_sent"] + result["emails_failed"]
        logger.info(f"Send complete for run {run_id}: "
                    f"{result['emails_sent']} sent, {result['emails_failed']} failed, "
                    f"{result['skipped_already_sent']} already sent")
        # A partial failure is not success: re-run the same period to retry
        # only the failed recipients.
        return {**result, "success": result["emails_failed"] == 0,
                "success_rate": (result["emails_sent"] / attempted) if attempted else 1.0}
