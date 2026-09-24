"""Per-(run, recipient) sent-log: makes a re-run of the same period safe.

Protocol, per recipient:

    claim(run_id, recipient)  -> True only if this process may send now.
                                 New rows and rows in 'failed' are claimable;
                                 'sent' and 'sending' rows are not.
    mark_sent(...)            -> after SES accepts the message.
    mark_failed(...)          -> after SES raises; the next run retries it.

The claim is a single atomic statement, so two overlapping invocations of the
same period (EventBridge delivers at least once) cannot both send to one
recipient. A process that dies between claim and mark leaves the row in
'sending'; it is never re-sent automatically. That is the trade: a rare
missed email over a duplicate one.

Two backends: PostgresSentLog (production; schema in
sql/001_digest_sent_log.sql) and InMemorySentLog (tests, local runs).
"""
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

DEFAULT_TABLE = "app.kita_digest_sent_log"


def normalize_recipient(email: str) -> str:
    return email.strip().lower()


class SentLogError(RuntimeError):
    """The sent-log is unreachable or inconsistent; stop sending."""


class SentLog:
    def claim(self, run_id: str, recipient: str) -> bool:
        raise NotImplementedError

    def mark_sent(self, run_id: str, recipient: str,
                  message_id: Optional[str] = None) -> None:
        raise NotImplementedError

    def mark_failed(self, run_id: str, recipient: str, error: str) -> None:
        raise NotImplementedError

    def status(self, run_id: str, recipient: str) -> Optional[str]:
        raise NotImplementedError


class InMemorySentLog(SentLog):
    """Same semantics as PostgresSentLog, held in a dict."""

    def __init__(self) -> None:
        self.rows: Dict[Tuple[str, str], Dict[str, Any]] = {}

    def claim(self, run_id: str, recipient: str) -> bool:
        key = (run_id, normalize_recipient(recipient))
        row = self.rows.get(key)
        if row is None:
            self.rows[key] = {"status": "sending", "attempts": 1,
                              "message_id": None, "last_error": None}
            return True
        if row["status"] == "failed":
            row.update(status="sending", attempts=row["attempts"] + 1,
                       last_error=None)
            return True
        return False

    def mark_sent(self, run_id, recipient, message_id=None):
        row = self.rows[(run_id, normalize_recipient(recipient))]
        row.update(status="sent", message_id=message_id,
                   sent_at=datetime.now(timezone.utc))

    def mark_failed(self, run_id, recipient, error):
        row = self.rows[(run_id, normalize_recipient(recipient))]
        row.update(status="failed", last_error=error)

    def status(self, run_id, recipient):
        row = self.rows.get((run_id, normalize_recipient(recipient)))
        return row["status"] if row else None


class PostgresSentLog(SentLog):
    """Sent-log on Postgres via any DB-API connection (psycopg 3 or 2).

    Every call commits, so a crash never loses a recorded send. Apply
    sql/001_digest_sent_log.sql first.
    """

    def __init__(self, conn, table: str = DEFAULT_TABLE) -> None:
        self.conn = conn
        self.table = table

    @classmethod
    def connect(cls, dsn: str, table: str = DEFAULT_TABLE) -> "PostgresSentLog":
        import psycopg  # lazy: only the prod send path needs it
        return cls(psycopg.connect(dsn, autocommit=True), table)

    def _exec(self, sql: str, params: tuple, fetch: bool = False):
        try:
            with self.conn.cursor() as cur:
                cur.execute(sql, params)
                result = cur.fetchone() if fetch else None
            if not getattr(self.conn, "autocommit", False):
                self.conn.commit()
            return result
        except Exception as e:
            try:
                self.conn.rollback()
            except Exception:
                pass
            raise SentLogError(f"sent-log query failed: {e}") from e

    def claim(self, run_id, recipient):
        row = self._exec(
            f"INSERT INTO {self.table} AS t (run_id, recipient, status) "
            f"VALUES (%s, %s, 'sending') "
            f"ON CONFLICT (run_id, recipient) DO UPDATE "
            f"SET status = 'sending', attempts = t.attempts + 1, "
            f"    last_error = NULL, claimed_at = now(), updated_at = now() "
            f"WHERE t.status = 'failed' "
            f"RETURNING attempts",
            (run_id, normalize_recipient(recipient)), fetch=True)
        return row is not None

    def mark_sent(self, run_id, recipient, message_id=None):
        self._exec(
            f"UPDATE {self.table} SET status = 'sent', ses_message_id = %s, "
            f"sent_at = now(), updated_at = now() "
            f"WHERE run_id = %s AND recipient = %s",
            (message_id, run_id, normalize_recipient(recipient)))

    def mark_failed(self, run_id, recipient, error):
        self._exec(
            f"UPDATE {self.table} SET status = 'failed', last_error = %s, "
            f"updated_at = now() WHERE run_id = %s AND recipient = %s",
            (error[:2000], run_id, normalize_recipient(recipient)))

    def status(self, run_id, recipient):
        row = self._exec(
            f"SELECT status FROM {self.table} "
            f"WHERE run_id = %s AND recipient = %s",
            (run_id, normalize_recipient(recipient)), fetch=True)
        return row[0] if row else None
