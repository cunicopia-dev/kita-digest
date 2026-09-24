"""The migration is idempotent and the Postgres claim is atomic."""
import threading

import pytest

psycopg = pytest.importorskip("psycopg")

from conftest import MIGRATION
from digest.sentlog import PostgresSentLog


def test_migration_is_idempotent(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        for _ in range(3):
            conn.execute(MIGRATION.read_text())
        row = conn.execute(
            "SELECT count(*) FROM information_schema.tables "
            "WHERE table_schema = 'app' AND table_name = 'kita_digest_sent_log'").fetchone()
        assert row[0] == 1


def test_concurrent_claims_have_one_winner(pg_dsn):
    with psycopg.connect(pg_dsn, autocommit=True) as conn:
        conn.execute(MIGRATION.read_text())
        conn.execute("TRUNCATE app.kita_digest_sent_log")
    logs = [PostgresSentLog.connect(pg_dsn) for _ in range(8)]
    results, barrier = [], threading.Barrier(len(logs))

    def worker(log):
        barrier.wait()
        results.append(log.claim("race:daily:2026-09-24", "r@example.com"))

    threads = [threading.Thread(target=worker, args=(log,)) for log in logs]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    for log in logs:
        log.conn.close()
    assert results.count(True) == 1
