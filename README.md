# Supervised AI assistant for young builders

A web app that lets children aged 11 to 13 build with AI under adult supervision. It was
built for the Caribbean Youth AI Innovation Bootcamp, run by AIXUS Solutions with DAHEI,
because consumer AI tools don't allow accounts for children this age.

> **Status:** built and tested, including against the live Anthropic API. It has **not yet
> been used by students.** It stays closed to students until every item in the launch gate
> ("Phase 0") in [PHASE1_TASKS.md](PHASE1_TASKS.md) is done: a legal review of parental
> consent, family re-consent, and a public compliance statement.

## How it keeps children safe

| Safeguard | What it does |
| --- | --- |
| No student accounts | Students log in as a team, with a code and a PIN that an adult creates. No names, emails or phone numbers are collected. |
| Consent gate | A team can't log in until an adult confirms parental consent for that team. |
| AI disclosure | A banner on every chat screen says the assistant is an AI and that the teacher can read the conversation. |
| Safety checks on both sides | Every student message and every AI reply is checked by a second model before it is shown. A flagged reply is replaced with a neutral message. |
| Crisis escalation | Messages that suggest a child may be in danger raise an alert to an adult by email and in the instructor inbox. |
| Prompting coach | Vague prompts get a tip and an example rewrite. The student's own words are always what is sent and stored. |
| Spending limits | Each team has a daily budget, plus a cumulative cap and a kill switch for the whole app. |
| Instructor review | Adults can read any transcript. Every view is logged. |
| Data isolation | PostgreSQL row-level security keeps each team's data separate, with tests that prove one team can't read another's. |
| Retention and deletion | An adult can delete a cohort's data once it is more than 90 days past its end date (conversations with a safety alert are kept for review), and can delete one team's data on request. Backups follow the host's own retention. |
| Adult login | Instructors sign in with a password and an authenticator app (TOTP), with lockout after repeated failures. |

## Stack

Python 3.12, FastAPI, Jinja templates, PostgreSQL with row-level security, the Anthropic API
(Claude Sonnet for replies, Claude Haiku for safety checks), and SMTP for alerts. It includes a `Procfile` for
deployment on Railway.

## Run it locally

You need Python 3.12+, [uv](https://docs.astral.sh/uv/) and a PostgreSQL database.

```sh
cp .env.example .env              # fill in your own values; never commit .env
uv sync
uv run python scripts/migrate.py  # creates tables, roles and access rules
uv run python scripts/create_admin.py   # asks for a username, then sets up the authenticator app
uv run uvicorn app.main:app --reload
```

Run the tests with `uv run pytest`. The isolation tests need a real PostgreSQL database.

## Documentation

- [PHASE1_TASKS.md](PHASE1_TASKS.md): what was built, how each part was tested, and the
  launch gate.
- [docs/session-notes](docs/session-notes): design decisions.
- [SECURITY.md](SECURITY.md): how to report a security or child-safety problem.

## Licence

Apache License 2.0. See [LICENSE](LICENSE).

Copyright 2026 AIXUS Solutions.
