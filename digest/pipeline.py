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
"""
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any, Dict, List

from .formatter import EmailFormatter
from .sections import SectionSelector
from .sender import EmailSender

logger = logging.getLogger(__name__)


class DigestGenerator:
    """Orchestrates collect -> render. Compose with your sections."""

    def __init__(self, selectors: List[SectionSelector],
                 formatter: EmailFormatter | None = None,
                 digest_name: str = "Digest"):
        self.selectors = selectors
        self.formatter = formatter or EmailFormatter()
        self.digest_name = digest_name

    def generate(self) -> Dict[str, Any]:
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

        now = datetime.now(timezone.utc)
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


def lambda_handler(event: Dict[str, Any], context: Any) -> Dict[str, Any]:
    """Lambda entry point.

    Env:
        ENVIRONMENT          dev|prod — emails only send in prod
        DIGEST_NAME          digest title (default "Digest")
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
    subject_prefix = os.environ.get("DIGEST_SUBJECT_PREFIX", "")

    try:
        generator = DigestGenerator(
            selectors=get_selectors(),
            digest_name=digest_name,
        )
        digest = generator.generate()
        if not digest.get("success"):
            raise RuntimeError(digest.get("error", "generation failed"))

        emails_sent = 0
        if send_emails:
            sender = EmailSender()
            subject = f"{subject_prefix}{digest['digest_title']}".strip()
            result = sender.send_to_subscribers(
                subscribers=_load_subscribers(),
                subject=subject,
                html_body=digest["email"]["html"],
                text_body=digest["email"]["text"],
            )
            emails_sent = result.get("emails_sent", 0)
            if not result.get("success"):
                return {"statusCode": 500,
                        "body": json.dumps({"success": False, **result})}
        else:
            logger.info("Skipping email send (not in prod)")

        elapsed_ms = (datetime.now(timezone.utc) - start).total_seconds() * 1000
        return {"statusCode": 200, "body": json.dumps({
            "success": True,
            "digest_title": digest["digest_title"],
            "emails_sent": emails_sent,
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
