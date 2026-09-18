"""The SEND stage: batched SES fan-out to verified subscribers.

Mechanics:
- Recipients fetched once, sent in batches of MAX_BATCH_SIZE (default 10)
- SEND_BATCH_SLEEP_SECONDS sleep between batches (SES rate protection)
- Per-subscriber {{placeholder}} substitution: the shared body is rendered
  once by the formatter; each recipient gets their own pass so {{name}},
  {{subscriber_id}} etc. resolve per person (used for unsubscribe links)
- Success/failure tallied per recipient; one bad address never kills the run
- Both HTML and text bodies on every message

boto3 is imported lazily so everything except the actual send runs without
AWS installed.
"""
import logging
import os
import re
import time
from typing import Any, Dict, List

logger = logging.getLogger(__name__)

_PLACEHOLDER = re.compile(r"\{\{([a-z_]+)\}\}")


class EmailSender:
    def __init__(self, region: str | None = None, ses_client=None):
        # boto3 imported lazily: only the prod send path needs AWS.
        import boto3
        self.region = region or os.environ.get("AWS_REGION", "us-east-1")
        self.sender = os.environ.get("SENDER_EMAIL", "digest@example.com")
        self.max_batch_size = int(os.environ.get("MAX_BATCH_SIZE", "10"))
        self.batch_sleep_seconds = float(
            os.environ.get("SEND_BATCH_SLEEP_SECONDS", "1"))
        self.ses = ses_client or boto3.client("ses", region_name=self.region)

    def personalize(self, body: str, subscriber: Dict[str, Any]) -> str:
        """Substitute {{placeholders}} from the subscriber dict."""
        def _sub(match: re.Match) -> str:
            return str(subscriber.get(match.group(1), match.group(0)))
        return _PLACEHOLDER.sub(_sub, body)

    def send_to_subscribers(self, subscribers: List[Dict[str, Any]],
                            subject: str, html_body: str,
                            text_body: str) -> Dict[str, Any]:
        if not subscribers:
            logger.warning("No subscribers")
            return {"success": True, "emails_sent": 0,
                    "message": "No subscribers to send to"}

        total_sent, total_failed = 0, 0
        total_batches = (len(subscribers) + self.max_batch_size - 1) // self.max_batch_size

        for i in range(0, len(subscribers), self.max_batch_size):
            batch = subscribers[i:i + self.max_batch_size]
            batch_num = i // self.max_batch_size + 1
            logger.info(f"Sending batch {batch_num}/{total_batches} "
                        f"({len(batch)} recipients)")

            for sub in batch:
                try:
                    self.ses.send_email(
                        Source=self.sender,
                        Destination={"ToAddresses": [sub["email"]]},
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
                    total_sent += 1
                except Exception as e:
                    total_failed += 1
                    logger.error(f"Send failed for {sub.get('email')}: {e}")

            if i + self.max_batch_size < len(subscribers):
                time.sleep(self.batch_sleep_seconds)  # SES rate protection

        success_rate = total_sent / len(subscribers)
        logger.info(f"Send complete: {total_sent}/{len(subscribers)} "
                    f"({success_rate:.1%} success)")
        return {"success": total_sent > 0, "emails_sent": total_sent,
                "emails_failed": total_failed,
                "total_subscribers": len(subscribers),
                "success_rate": success_rate}
