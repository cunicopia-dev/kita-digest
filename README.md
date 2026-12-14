# kita-digest

Scheduled email digest / notification pipeline for micro-SaaS. Part of the
[kita](https://github.com/cunicopia-dev/kita) framework (Keith's Information
Technology Architecture).

Four stages, each independently testable:

```
COLLECT   section selectors pull data (SQL, API calls, file reads)
GENERATE  DigestGenerator assembles sections + metadata (title, date, counts)
RENDER    EmailFormatter fills the HTML + text templates (render once)
SEND      EmailSender fans out via SES in batches, personalized per recipient
```

Design rules baked in:

- **Render once, personalize per recipient.** The shared body renders once;
  the sender does a per-recipient `{{placeholder}}` pass (names, unsubscribe
  links) — one render for N recipients.
- **Batched send with rate protection.** `MAX_BATCH_SIZE` per batch, a short
  sleep between batches, per-recipient try/except so one bad address never
  kills the run.
- **Dev/prod gating.** Non-prod never sends — the Lambda response carries the
  full HTML so you can eyeball it in dev.
- **Both bodies, always.** HTML + text on every message.
- **Retries never re-mail.** Every run has a deterministic run id taken from
  its schedule period, and a per-(run, recipient) sent-log records each send.
  A retry of the same period sends only to recipients not yet sent. See
  [Idempotent re-runs](#idempotent-re-runs).

## Layout

```
digest/
  pipeline.py    DigestGenerator + lambda_handler; get_selectors() is the
                 override point for wiring your sections
  sections.py    SectionSelector contract + ExampleSection
  formatter.py   EmailFormatter: HTML + text templates, shared-body render
  sender.py      EmailSender: batched SES fan-out, per-recipient placeholders
  runid.py       deterministic run id per schedule period
  sentlog.py     per-(run, recipient) sent-log: Postgres + in-memory
sql/
  001_digest_sent_log.sql  sent-log table (idempotent migration)
tests/            pytest suite; SES is always mocked
templates/
  digest_email.html   Generic styled email template
example/
  hello_digest.py     Minimal end-to-end run — no AWS needed
requirements.txt      boto3 + psycopg (both lazily imported; dev runs without them)
.env.example          Every env var the framework reads
```

## Quick start (60 seconds, no AWS)

```bash
python3 example/hello_digest.py
```

Renders a full digest: JSON summary to stdout, text body printed, HTML saved
to `/tmp/digest_preview.html`. Open the HTML in a browser to see the email.

## Adopt it for your digest

1. **Write selectors** — subclass `SectionSelector` (one per email section).
   `select()` returns a list of flat dicts (`headline`, `summary`, `link` are
   rendered by the default template; add keys and use them in the template).
2. **Register them** — return them from `get_selectors()` in
   `digest/pipeline.py`.
3. **Style it** — edit `templates/digest_email.html` (and the text renderer
   in `digest/formatter.py` if your items carry new keys).
4. **Wire subscribers** — replace `_load_subscribers()` in
   `digest/pipeline.py` with your DB query. Each subscriber is a dict with at
   least `email`; every other key is available to `{{placeholder}}`
   substitution (e.g. `{{name}}`, `{{unsubscribe_url}}`).
5. **Configure** — copy `.env.example` to `.env` (or set Lambda env vars).
6. **Create the sent-log** — apply `sql/001_digest_sent_log.sql` to your
   Postgres (idempotent) and set `DIGEST_DATABASE_URL`. Prod refuses to send
   without it.
7. **Schedule** — point an EventBridge cron rule at `lambda_handler` and set
   `DIGEST_SCHEDULE` to match it. Emails only send when `ENVIRONMENT=prod`;
   in dev the response carries `email_html` for inspection.

## Environment

| Variable                 | Default             | Purpose                                  |
|--------------------------|---------------------|------------------------------------------|
| `ENVIRONMENT`            | `dev`               | `prod` enables the SES send              |
| `DIGEST_NAME`            | `Digest`            | title in the email header                |
| `DIGEST_KEY`             | slug of `DIGEST_NAME` | stable digest id inside the run id; set it so renaming the title does not reset the log |
| `DIGEST_SCHEDULE`        | `daily`             | `hourly`, `daily`, `weekly` (ISO week), `monthly`; names the period |
| `DIGEST_TIMEZONE`        | `UTC`               | IANA zone for period boundaries          |
| `DIGEST_DATABASE_URL`    | _(none)_            | Postgres DSN for the sent-log; required in prod |
| `DIGEST_SUBJECT_PREFIX`  | _(empty)_           | prepended to the email subject           |
| `SENDER_EMAIL`           | `digest@example.com`| verified SES `From:` address             |
| `AWS_REGION`             | `us-east-1`         | SES region                               |
| `MAX_BATCH_SIZE`         | `10`                | SES recipients per batch                 |
| `SEND_BATCH_SLEEP_SECONDS` | `1`               | pause between batches (rate protection)  |

Secrets: `SENDER_EMAIL`, `DIGEST_DATABASE_URL` and AWS credentials are the
only sensitive inputs.
They come from the environment (Lambda env / secrets manager) — never from
files in this repo. No credentials are stored here.

## Idempotent re-runs

A digest run can fail halfway (SES throttling, a Lambda timeout) and
EventBridge delivers at least once. Without a record of who was sent, a
retry re-mails everyone. Two pieces prevent that:

**Run id.** `digest/runid.py` builds `<DIGEST_KEY>:<DIGEST_SCHEDULE>:<period>`,
e.g. `weekly-ledger:daily:2026-09-24`. The period comes from the event's
`time` (the scheduled time; a redelivered event carries the same one), or
from the current time if the event has none. Every retry inside the period
gets the same run id. To re-run a past period by hand, invoke with
`{"time": "2026-09-23T12:00:00Z"}`.

**Sent-log.** `app.kita_digest_sent_log` holds one row per (run, recipient):

| Status    | Meaning                                  | Next run of the same period |
|-----------|------------------------------------------|------------------------------|
| `sent`    | SES accepted it (`ses_message_id` set)   | skipped                      |
| `failed`  | SES raised                               | retried                      |
| `sending` | claimed; the process died mid-send       | skipped (see below)          |

The sender claims a row with one atomic `INSERT ... ON CONFLICT` before each
SES call, so two overlapping invocations never both send to one recipient.
It marks the row after the call. If the process dies between the two, the
row stays `sending` and is not re-sent: one possibly-missed email beats one
possible duplicate. To force a resend, set that row to `failed` and re-run.

A run with any `failed` recipient returns `statusCode` 500 with the counts;
re-running the same period retries only those recipients. If the sent-log
itself is unreachable, the run stops before the next send.

**Convergence note.** kita-email (transactional email) is being built in
parallel with its own sent-log and suppression table. This sent-log is
deliberately self-contained for now. The two should converge on one shared
send layer later: one sent-log, one suppression list (bounces, complaints,
unsubscribes) that digest sends also honour, one SES client.

## Tests

```bash
pip install -r requirements-dev.txt
pytest                                   # SES mocked; Postgres tests skip
# With a scratch Postgres, the same suite also runs against the real table:
docker run -d --rm --name digest-pg -e POSTGRES_PASSWORD=pg -p 55432:5432 postgres:16-alpine
KITA_DIGEST_TEST_DSN=postgresql://postgres:pg@localhost:55432/postgres pytest
```

No test sends real email. `tests/test_sent_log.py` covers re-runs (zero
duplicates), partial failure resume, a crash mid-send, overlapping claims,
and the prod refusal without a sent-log.

## Lambda packaging

```bash
pip install -r requirements.txt -t package/ \
    --platform manylinux2014_x86_64 --only-binary=:all:   # Linux wheels for psycopg
cp -r digest templates package/
cd package && zip -r ../digest-lambda.zip .
```

Apply `sql/001_digest_sent_log.sql` once per database before the first
prod run; re-applying it is harmless.

Handler: `digest.pipeline.lambda_handler`. Or containerize and run on your
own scheduler — `DigestGenerator` works fine outside Lambda.

## What this is not

This is the send mechanics and the stage layout, not content. Your selectors,
your subscriber query, and your template copy are the actual work — this
framework just makes sure the plumbing (batching, personalization, gating,
both bodies) is already solved.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
If you build on kita-digest, keep the NOTICE with your copy.

kita-digest is part of [kita](https://github.com/cunicopia-dev/kita), a kit of small parts for building micro-SaaS.
