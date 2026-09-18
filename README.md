# kita-digest

Scheduled email digest / notification pipeline for micro-SaaS. Part of the
[kita](https://github.com/cunicopia-dev) framework (Keith's Information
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

## Layout

```
digest/
  pipeline.py    DigestGenerator + lambda_handler; get_selectors() is the
                 override point for wiring your sections
  sections.py    SectionSelector contract + ExampleSection
  formatter.py   EmailFormatter: HTML + text templates, shared-body render
  sender.py      EmailSender: batched SES fan-out, per-recipient placeholders
templates/
  digest_email.html   Generic styled email template
example/
  hello_digest.py     Minimal end-to-end run — no AWS needed
requirements.txt      boto3 only (lazily imported; dev runs without it)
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
6. **Schedule** — point an EventBridge cron rule at `lambda_handler`.
   Emails only send when `ENVIRONMENT=prod`; in dev the response carries
   `email_html` for inspection.

## Environment

| Variable                 | Default             | Purpose                                  |
|--------------------------|---------------------|------------------------------------------|
| `ENVIRONMENT`            | `dev`               | `prod` enables the SES send              |
| `DIGEST_NAME`            | `Digest`            | title in the email header                |
| `DIGEST_SUBJECT_PREFIX`  | _(empty)_           | prepended to the email subject           |
| `SENDER_EMAIL`           | `digest@example.com`| verified SES `From:` address             |
| `AWS_REGION`             | `us-east-1`         | SES region                               |
| `MAX_BATCH_SIZE`         | `10`                | SES recipients per batch                 |
| `SEND_BATCH_SLEEP_SECONDS` | `1`               | pause between batches (rate protection)  |

Secrets: `SENDER_EMAIL` and AWS credentials are the only sensitive inputs.
They come from the environment (Lambda env / secrets manager) — never from
files in this repo. No credentials are stored here.

## Lambda packaging

```bash
pip install -r requirements.txt -t package/
cp -r digest templates package/
cd package && zip -r ../digest-lambda.zip .
```

Handler: `digest.pipeline.lambda_handler`. Or containerize and run on your
own scheduler — `DigestGenerator` works fine outside Lambda.

## What this is not

This is the send mechanics and the stage layout, not content. Your selectors,
your subscriber query, and your template copy are the actual work — this
framework just makes sure the plumbing (batching, personalization, gating,
both bodies) is already solved.
