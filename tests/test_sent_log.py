"""Re-runs of the same period never re-mail anyone. SES is always FakeSES."""
import json

import pytest

from digest import pipeline
from digest.sender import EmailSender
from digest.sentlog import InMemorySentLog, SentLogError

from conftest import FakeSES

SUBSCRIBERS = [{"email": f"user{i}@example.com", "name": f"User {i}"} for i in range(5)]
RUN = "digest:daily:2026-09-24"


def send(ses, log, run_id=RUN, subscribers=SUBSCRIBERS):
    return EmailSender(ses_client=ses).send_to_subscribers(
        subscribers, "Subject", "<p>Hi {{name}}</p>", "Hi {{name}}",
        run_id=run_id, sent_log=log)


def test_rerun_same_period_sends_zero_duplicates(sent_log):
    ses = FakeSES()
    first = send(ses, sent_log)
    second = send(ses, sent_log)
    third = send(ses, sent_log)

    assert first["emails_sent"] == 5 and first["success"]
    assert second["emails_sent"] == 0 and second["skipped_already_sent"] == 5
    assert second["success"], "an all-already-sent rerun is a success, not a retry trigger"
    assert third["emails_sent"] == 0
    assert sorted(ses.calls) == sorted(s["email"] for s in SUBSCRIBERS)


def test_partial_failure_resumes_only_failed_recipients(sent_log):
    flaky = FakeSES(fail_for={"user1@example.com", "user3@example.com"})
    first = send(flaky, sent_log)
    assert first["emails_sent"] == 3 and first["emails_failed"] == 2
    assert not first["success"]
    assert sent_log.status(RUN, "user1@example.com") == "failed"

    healthy = FakeSES()
    second = send(healthy, sent_log)
    assert sorted(healthy.calls) == ["user1@example.com", "user3@example.com"]
    assert second["emails_sent"] == 2 and second["skipped_already_sent"] == 3
    assert second["success"]

    again = FakeSES()
    assert send(again, sent_log)["emails_sent"] == 0 and again.calls == []

    delivered = flaky.delivered() + healthy.delivered()
    assert sorted(delivered) == sorted(s["email"] for s in SUBSCRIBERS), \
        "every recipient got exactly one email across all runs"


def test_crash_mid_send_resumes_without_resending(sent_log):
    """Process dies during the 3rd SES call (Lambda timeout). The retry sends
    the rest; the in-flight recipient stays 'sending' and is not re-sent."""
    dying = FakeSES(die_on_call=3)
    with pytest.raises(SystemExit):
        send(dying, sent_log)
    in_flight = dying.calls[-1]
    assert sent_log.status(RUN, in_flight) == "sending"

    retry = FakeSES()
    result = send(retry, sent_log)
    assert in_flight not in retry.calls
    assert sorted(dying.calls + retry.calls) == sorted(s["email"] for s in SUBSCRIBERS)
    assert result["skipped_already_sent"] == 3


def test_new_period_sends_again(sent_log):
    ses = FakeSES()
    send(ses, sent_log, run_id="digest:daily:2026-09-24")
    send(ses, sent_log, run_id="digest:daily:2026-09-25")
    assert len(ses.calls) == 10


def test_duplicate_addresses_in_list_sent_once(sent_log):
    ses = FakeSES()
    subs = [{"email": "a@example.com"}, {"email": " A@Example.com "}, {"email": "b@example.com"}]
    result = send(ses, sent_log, subscribers=subs)
    assert result["emails_sent"] == 2 and len(ses.calls) == 2


def test_overlapping_invocations_claim_once(sent_log):
    """EventBridge can deliver twice: the second claim on a row loses."""
    assert sent_log.claim(RUN, "x@example.com") is True
    assert sent_log.claim(RUN, "X@example.com") is False


def test_sent_log_failure_stops_the_run():
    class BrokenLog(InMemorySentLog):
        def claim(self, run_id, recipient):
            raise SentLogError("db down")
    ses = FakeSES()
    with pytest.raises(SentLogError):
        send(ses, BrokenLog())
    assert ses.calls == [], "no send without a claim"


def test_run_id_required_with_sent_log():
    with pytest.raises(ValueError):
        send(FakeSES(), InMemorySentLog(), run_id=None)


# --- lambda_handler end to end ------------------------------------------------

@pytest.fixture
def prod_lambda(monkeypatch, sent_log):
    monkeypatch.setenv("ENVIRONMENT", "prod")
    monkeypatch.setenv("DIGEST_NAME", "Test Digest")
    ses = FakeSES()
    monkeypatch.setattr(pipeline, "EmailSender", lambda: EmailSender(ses_client=ses))
    monkeypatch.setattr(pipeline, "get_sent_log", lambda: sent_log)
    monkeypatch.setattr(pipeline, "_load_subscribers", lambda: list(SUBSCRIBERS))
    return ses


def test_lambda_retry_of_same_event_sends_nothing(prod_lambda):
    event = {"source": "aws.events", "time": "2026-09-24T12:00:00Z"}
    first = json.loads(pipeline.lambda_handler(event, None)["body"])
    retry = pipeline.lambda_handler(event, None)
    body = json.loads(retry["body"])

    assert first["run_id"] == body["run_id"] == "test-digest:daily:2026-09-24"
    assert first["emails_sent"] == 5
    assert retry["statusCode"] == 200
    assert body["emails_sent"] == 0 and body["skipped_already_sent"] == 5
    assert len(prod_lambda.calls) == 5


def test_lambda_prod_refuses_without_sent_log(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "prod")
    monkeypatch.delenv("DIGEST_DATABASE_URL", raising=False)
    ses = FakeSES()
    monkeypatch.setattr(pipeline, "EmailSender", lambda: EmailSender(ses_client=ses))
    monkeypatch.setattr(pipeline, "_load_subscribers", lambda: list(SUBSCRIBERS))
    result = pipeline.lambda_handler({}, None)
    assert result["statusCode"] == 500
    assert "DIGEST_DATABASE_URL" in json.loads(result["body"])["error"]
    assert ses.calls == []


def test_lambda_dev_never_sends(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")

    def boom():
        raise AssertionError("dev must not build a sender")
    monkeypatch.setattr(pipeline, "EmailSender", boom)
    monkeypatch.setattr(pipeline, "get_sent_log", boom)
    body = json.loads(pipeline.lambda_handler({}, None)["body"])
    assert body["success"] and body["emails_sent"] == 0 and body["email_html"]
