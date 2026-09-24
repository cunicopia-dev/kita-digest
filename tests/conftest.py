"""Shared fixtures. No test ever talks to SES: FakeSES stands in for boto3.

Postgres tests run only when KITA_DIGEST_TEST_DSN points at a scratch
database (they apply the migration and truncate the table):

    docker run -d --rm --name digest-pg -e POSTGRES_PASSWORD=pg -p 55432:5432 postgres:16-alpine
    KITA_DIGEST_TEST_DSN=postgresql://postgres:pg@localhost:55432/postgres pytest
"""
import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from digest.sentlog import InMemorySentLog, PostgresSentLog  # noqa: E402

MIGRATION = ROOT / "sql" / "001_digest_sent_log.sql"
PG_DSN = os.environ.get("KITA_DIGEST_TEST_DSN")


class FakeSES:
    """Records send_email calls. `fail_for` addresses raise; `die_on_call`
    raises BaseException on that call number, like a Lambda timeout."""

    def __init__(self, fail_for=(), die_on_call=None):
        self.fail_for = {a.lower() for a in fail_for}
        self.die_on_call = die_on_call
        self.calls = []

    def send_email(self, Source, Destination, Message):
        to = Destination["ToAddresses"][0]
        if self.die_on_call is not None and len(self.calls) + 1 == self.die_on_call:
            self.calls.append(to)
            raise SystemExit("simulated Lambda timeout mid-send")
        self.calls.append(to)
        if to.lower() in self.fail_for:
            raise RuntimeError(f"MessageRejected: {to}")
        return {"MessageId": f"msg-{len(self.calls)}"}

    def delivered(self):
        return [a for a in self.calls if a.lower() not in self.fail_for]


def _pg_log():
    if not PG_DSN:
        pytest.skip("KITA_DIGEST_TEST_DSN not set")
    import psycopg
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute(MIGRATION.read_text())
        conn.execute("TRUNCATE app.kita_digest_sent_log")
    return PostgresSentLog.connect(PG_DSN)


@pytest.fixture(params=["memory", "postgres"])
def sent_log(request):
    if request.param == "memory":
        yield InMemorySentLog()
    else:
        log = _pg_log()
        yield log
        log.conn.close()


@pytest.fixture
def pg_dsn():
    if not PG_DSN:
        pytest.skip("KITA_DIGEST_TEST_DSN not set")
    return PG_DSN


@pytest.fixture(autouse=True)
def fast_sends(monkeypatch):
    monkeypatch.setenv("SEND_BATCH_SLEEP_SECONDS", "0")
    monkeypatch.setenv("MAX_BATCH_SIZE", "2")
