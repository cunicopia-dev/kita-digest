-- kita-digest migration: 001_digest_sent_log.sql
-- Idempotent: safe to re-run (IF NOT EXISTS everywhere).
--
-- One row per (run, recipient). A run is one digest period (see
-- digest/runid.py): a retry of the same period reuses the run_id, so
-- recipients with a row in 'sent' or 'sending' are skipped.
--
--   sending  claimed; the SES call is in flight or the process died mid-call.
--            Never re-sent automatically (at-most-once). To force a resend:
--            UPDATE ... SET status = 'failed' WHERE run_id = ... AND recipient = ...
--   sent     SES accepted the message; ses_message_id holds its id.
--   failed   SES raised; the next run of the same period retries it.
--
-- Lives in the kita-db `app` schema with a kita_ prefix. Self-contained: it
-- does not depend on any kita-db table.

CREATE SCHEMA IF NOT EXISTS app;

CREATE TABLE IF NOT EXISTS app.kita_digest_sent_log (
    run_id          text        NOT NULL,
    recipient       text        NOT NULL,  -- lower(trim(email))
    status          text        NOT NULL
                    CHECK (status IN ('sending', 'sent', 'failed')),
    attempts        integer     NOT NULL DEFAULT 1,
    ses_message_id  text,
    last_error      text,
    claimed_at      timestamptz NOT NULL DEFAULT now(),
    sent_at         timestamptz,
    updated_at      timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, recipient)
);

-- Operator queries: "what is still open for this run?"
CREATE INDEX IF NOT EXISTS kita_digest_sent_log_open_idx
    ON app.kita_digest_sent_log (run_id, status)
    WHERE status <> 'sent';
