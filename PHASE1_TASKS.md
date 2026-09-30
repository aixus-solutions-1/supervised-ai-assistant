# Phase 1 Task List — Youth Assistant (DAHEI Bootcamp)

Ordered, dependency-aware breakdown of Phase 1 from the architecture plan in
`docs/session-notes/2026-09-30.md`. This is the pilot for week 4/5 of the autumn 2026
cohort — nothing here is Phase 2 scope-creep. Each milestone lists what it depends on.
Two small open decisions are flagged inline with a proposed default rather than left
blank — redirect either if you want something else.

**Gate before any real student touches this:** every item in "Phase 0 — must close first"
below is closed. This task list assumes Phase 0 (Anthropic contact, lawyer question,
re-consent calls, written compliance doc) is running in parallel, separately, per Nicole.

---

## Phase 0 — must close first (not a coding task, tracked here as a gate)

- [x] Anthropic's actual minors-serving requirements obtained — confirmed self-serve
      (implement safeguards, publish a compliance statement, disclose AI-vs-human; Anthropic
      audits after the fact, no advance approval step to wait on)
- [ ] Anthropic outreach email sent (safeguards confirmation + age-verification question +
      child-safety system prompt request) — answer pending
- [ ] Lawyer question sent and answered (COPPA consent sufficiency)
- [ ] Re-consent calls completed with all 4 families, second-channel confirmation on file
- [ ] Internal written compliance policy doc exists (retention, consent process, compliance
      owner)
- [ ] **Public-facing compliance statement published** (Anthropic's guidelines require this be
      "clearly stated on the organization's website or similar public-facing documentation" —
      distinct from the internal doc above, this one is public)
- [ ] Onboarding "safe and responsible use" explainer drafted (app-side short screen + whatever
      the instructor folds into the live curriculum) — required by Anthropic's guidelines,
      not previously in the plan
- [ ] Fresh Anthropic API key issued, **Console-level spend cap set**

None of Milestone 5 onward (real model calls, real student accounts) should go live before
this list is checked off, even if the code is ready earlier.

---

## M0 — Repo & environment scaffolding
*Depends on: nothing. Do first.*

- [ ] Initialize new git repo (confirmed separate from `aixus-cockpit`)
- [ ] `.gitignore`: carry over cockpit's hygiene (`client_secret.json`, `secrets.toml`,
      `.env*`, `.railway`) from day one
- [ ] Railway project created, Postgres plugin provisioned
- [ ] FastAPI app skeleton: `app/`, `migrations/`, `templates/`, `static/`, `tests/`
- [ ] Env vars defined: `DATABASE_URL` (owner), `DATABASE_URL_APP` (restricted role),
      `ANTHROPIC_API_KEY`, `PAUSE_ALL`, `DISABLED_MODULES`, `SESSION_SECRET`
- [ ] `/health` endpoint, confirm Railway auto-deploy works end to end
- [ ] `_migrations` tracking table + migration runner script (Python port of the
      cockpit's `scripts/migrate.mjs` pattern — owner-role migrations, idempotent re-run)

## M1 — Database schema & isolation
*Depends on: M0.*

- [ ] Migration 0001: `cohorts`, `teams`, `admins`
- [ ] Migration 0002: `conversations`, `messages` — RLS on `cohort_id AND team_id`
      (two-key, not single-key), `FORCE ROW LEVEL SECURITY` on every table
- [ ] Migration 0003: `usage_ledger`, `instructor_access_log`, `safety_escalations`,
      `budget_overrides`
- [ ] Migration script creates restricted `app_user` role + grants (never the owner role
      at runtime)
- [ ] Port `scripts/test-rls.mjs`'s isolation test to Python: connect **as `app_user`**,
      prove team A cannot read team B's rows even by direct ID
- [ ] Run the isolation test and confirm it fails loudly if RLS is misconfigured, before
      writing any application code that touches these tables

## M2 — Kill switch
*Depends on: M0.*

- [ ] `assert_action_allowed()` reading `PAUSE_ALL` / `DISABLED_MODULES`
- [ ] Enumerate every side-effecting call site up front (message send, team creation,
      PIN reset, budget override) — call it explicitly at each one, not just "somewhere
      in the middleware"

## M3 — Adult auth (instructor + coordinator) — done
*Depends on: M1.*

- [x] Shared login: username + argon2 password hash (`app/auth.py`) — argon2id instead of
      bcrypt, a stronger modern default, not a functional difference for this use case
- [x] TOTP enrollment via a CLI script (`scripts/create_admin.py`), not a web endpoint —
      app_admin only has SELECT on `admins` (migration 0001), so no code path in the running
      app can create or reset an admin account; deliberately more ceremony for two people
      total. TOTP secret encrypted at rest (Fernet, `TOTP_ENCRYPTION_KEY`) since it's a
      reversible shared secret, not a hash — see `app/auth.py` module docstring
- [x] Signed session cookie (`app/sessions.py`, itsdangerous), 4-hour expiry, separate salt
      from the team cookie so one can never be replayed as the other
- [x] Login rate limiting + lockout, persisted in `login_attempts` (not in-memory — survives
      a Railway redeploy). Verified: 5 failed attempts → 401, 6th → 429
- [x] Admin-route protection via `require_admin` FastAPI dependency (`app/dependencies.py`),
      re-checks the admin still exists on every request, not just at cookie-issue time

## M4 — Team identity (child-facing login) — done
*Depends on: M1, M3 (admin panel needed to create teams).*

- [x] Admin action: create team — `app/team_codes.py` generates WORD+2-digit codes
      (e.g. `EMBER51`) with a DB collision check, not a fixed list of 4 names, per the
      growth decision. 4-digit PIN, argon2-hashed, shown to the admin exactly once
      (`templates/team_created.html`) — not recoverable after that, only resettable
- [x] Team login: code + PIN, one generic failure message regardless of which part was
      wrong or whether the code exists at all — includes a timing-attack guard (a dummy
      hash comparison always runs, so a nonexistent code takes the same time to reject as
      a wrong PIN on a real one)
- [x] Team session cookie, separate name/salt from the admin cookie
- [x] Admin action: reset a team's PIN (`POST /admin/teams/{id}/reset-pin`)
- [x] `teams.consent_confirmed` boolean, admin-only to set (`POST
      /admin/teams/{id}/confirm-consent`) — **verified team login is refused with the same
      generic error until this is true**, even with the correct code and PIN

Full flow verified end-to-end against a live local Postgres: admin login (TOTP) → create
cohort → create team → login blocked pre-consent → confirm consent → team login succeeds →
`/chat` renders with the disclosure banner → unauthenticated `/chat` and `/admin` both
redirect to their login screens. 10/10 automated tests pass (5 RLS, 5 auth-primitive unit
tests, `tests/test_auth.py` added alongside this work).

One real bug caught and fixed before commit: migration 0004 originally granted only
`SELECT, INSERT` on `login_attempts`, but the "clear failures on a successful login"
cleanup needs `DELETE` — surfaced immediately as a permission error when actually
exercising the login flow, not left latent.

## M5 — Core chat
*Depends on: M2, M4. This is the actual product.*

- [ ] Anthropic client, server-side only, Claude Sonnet 5
- [ ] Conversation record per team per session (`session_label` = which Saturday)
- [ ] Message send flow: persist user message → kill-switch + budget check → call Claude
      → persist assistant message → return
- [ ] Streaming response to the browser (SSE / htmx-compatible incremental render)
- [ ] System prompt: scoped to pitch-writing/debugging help, age-appropriate, explicit
      refusal boundaries for the classroom context. If Anthropic provides a child-safety
      system prompt (asked about in the outreach email), layer this on top of it, not instead
      of it
- [ ] Chat screen (Jinja2 + minimal JS): message history, input box, and the **persistent
      on-screen disclosure banner** ("This is Claude, an AI, not a person. Your teacher can
      read this.") — non-negotiable per the compliance map, ships with the first version of
      this screen, not bolted on after
- [ ] One-time "safe and responsible use" explainer shown before a team's first message —
      satisfies Anthropic's "educational resources and guidance for minors" requirement
      alongside whatever the instructor covers live

## M6 — Two-tier token budget
*Depends on: M5.*

- [ ] `conversations.session_token_budget` / `tokens_used`, decremented per exchange
- [ ] Graduated UI: warning ~75–80% used, hard pause at 100% with a plain explanation
- [ ] Admin "add more budget" action → `budget_overrides` row (team, session, admin, amount,
      reason, timestamp)
- [ ] Budget number itself is admin-tunable (a settings value), not hardcoded — start tight,
      loosen after observing week 4
- [ ] Cumulative safety cap: `teams.spent_cents` updated atomically with each message insert;
      hard stop (kill-switch-style) if the cohort-wide cap is ever approached
- [ ] Confirm Anthropic Console spend cap is set (Phase 0 item, cross-referenced here since
      it's the actual outer backstop)

## M7 — Moderation & safety escalation
*Depends on: M5.*

- [ ] Classifier pass (cheap model call) on every user message and every assistant reply,
      before display
- [ ] **Fail closed**: classifier error/timeout blocks display with a generic retry message,
      never falls through to showing unfiltered content
- [ ] Fixed category set: routine (`messages.moderation_flag`) vs. high-severity
      (`safety_escalations` — self-harm, abuse disclosure)
- [ ] Real-time notification on a `safety_escalations` row — **proposed default: email to
      instructor + coordinator**, since it's two people and doesn't need a new vendor
      account. Upgrade to SMS/push later if email proves too slow to notice. Redirect if you
      want SMS from the start.
- [ ] Escalation acknowledgment flow, logged (who saw it, when)

## M8 — Instructor review surface
*Depends on: M1, M3, M5.*

- [ ] Admin route: conversations listed by cohort → team → session (paginated, not a fixed
      grid — per the growth decision, this can't assume a small fixed team count)
- [ ] Transcript view page; every view writes a row to `instructor_access_log`
- [ ] Safety-escalation inbox, separate from routine transcript browsing

## M9 — Retention & deletion
*Depends on: M1.*

- [ ] Manual admin action for v1 (scheduled job can wait) to hard-delete conversations/
      messages past the retention window (90 days post-cohort-end, per the compliance map)
- [ ] Admin "delete this team's data" action for a withdrawal or parent request, with
      confirmation step
- [ ] Confirm and document what this does *not* remove (Railway/Postgres backup window) —
      already flagged in the compliance map, make sure the deletion UI doesn't imply more
      than it delivers

## M10 — Pre-launch hardening
*Depends on: everything above.*

- [ ] Rate limiting audit across every public endpoint (login, chat send) — fail-closed
- [ ] Secrets audit — confirm nothing from `aixus-cockpit`'s env leaked in via copy-paste
- [ ] Re-run the RLS isolation test one more time against the final schema
- [ ] Full dry run with fake team accounts (no real student data) through every screen
- [ ] Confirm every Phase 0 checklist item is closed before flipping on real accounts

---

## Two defaults proposed above, not yet confirmed by Nicole
1. Safety-escalation notifications go by **email** to instructor + coordinator (M7).
2. Consent-gate lives as a plain **boolean on `teams`**, set by admin after the external
   roster process confirms consent (M4) — no PII stored in-app.
