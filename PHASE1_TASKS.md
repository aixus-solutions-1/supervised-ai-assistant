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
- [x] Onboarding "safe and responsible use" explainer drafted and built (app-side: the
      one-time card shown before a team's first message, `templates/chat.html`, built in
      M5/M7) — still open on Nicole's side: whatever the instructor folds into the live
      curriculum itself
- [x] Fresh Anthropic API key issued, **Console-level spend cap set** (confirmed by Nicole)
- [x] **SMTP credentials configured** via Resend (`SMTP_HOST`/`SMTP_USERNAME`/
      `SMTP_PASSWORD`/`SMTP_FROM`/`ESCALATION_NOTIFY_EMAILS` all set in `.env`) and
      verified end-to-end — a real test email sent through `_send_escalation_email` was
      accepted by Resend and delivered. `ESCALATION_NOTIFY_EMAILS` currently has one
      address (Nicole); add the coordinator's once decided (comma-separated, no code
      change needed).
      **Incident during setup:** verifying the connection with smtplib's debug-level
      logging (`set_debuglevel(1)`) printed the AUTH PLAIN credential blob — a trivially
      reversible base64 encoding of the SMTP username/password — into the session
      transcript. The key was rotated in Resend immediately and `.env` updated; the new
      key was verified working without debug logging. Lesson: never enable SMTP/library
      debug-level logging when verifying real credentials — it defeats the "don't paste
      secrets into chat" discipline even though no one typed the secret directly.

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

## M5 — Core chat — built, one thing still needs a real API key to confirm
*Depends on: M2, M4. This is the actual product.*

- [x] Anthropic client (`app/claude_chat.py`), server-side only, Claude Sonnet 5 — lazily
      constructed, so a blank `ANTHROPIC_API_KEY` doesn't break anything until a message is
      actually sent
- [x] Conversation record per team per session — `session_label` is today's ISO date,
      found-or-created via `INSERT ... ON CONFLICT DO NOTHING` to resolve a create-race
      safely (unique index added in migration 0005)
- [x] Message send flow: kill-switch → budget check (session + cumulative safety cap) →
      persist user message → call Claude → persist assistant message + token usage → update
      `conversations.tokens_used` and `teams.spent_micros` → log to `usage_ledger`
- [x] Streaming response to the browser — plain chunked `text/plain` over `fetch()` +
      `ReadableStream`, read token-by-token on the client; no SSE library, no htmx, just the
      browser's built-in `fetch`/`TextDecoder`
- [x] System prompt (`app/system_prompt.py`): scoped to debugging + pitch-writing, states
      plainly that the AI isn't a person and the teacher can read the conversation, has an
      explicit redirect-to-a-trusted-adult instruction for crisis disclosures. Not yet
      layered under an Anthropic-provided child-safety system prompt — still waiting on the
      outreach email's answer
- [x] Chat screen rewritten with real message history, a token-budget display, and the
      persistent AI-disclosure banner (shipped with the first version of this screen, not
      bolted on after)
- [x] One-time "safe and responsible use" explainer, shown before a team's first-ever
      message — satisfies the Anthropic guideline item that wasn't in the original task list
      (see session-notes 2026-09-30 Anthropic-requirements correction)

**What's verified vs. what still needs a real key.** No Anthropic API key is available in
this environment, so the exact `client.messages.stream()` / `.text_stream` /
`.get_final_message()` call shape in `app/claude_chat.py` has **not** been exercised
against the real API — only against a fake client in tests. Everything *this app* controls
has been verified for real, including through a full HTTP integration test
(`tests/test_chat_flow.py`) against the live local database with the Claude call faked:
budget-exhausted and cumulative-safety-cap paths correctly block before any Claude call,
the kill switch returns 503 and blocks the send, and a successful exchange persists both
messages, updates `conversations.tokens_used` and `teams.spent_micros` by the exact
expected amounts, and writes a `usage_ledger` row. 18/18 automated tests pass. **Before
this touches a real student, run one real exchange against a real (throwaway) key** to
confirm the SDK call shape itself — a 5-minute check, not a rebuild, if something's off.

One real bug caught and fixed before commit: migration 0001 gave `app_user` only `SELECT`
on `teams` (by design, so it can't rewrite its own PIN or consent flag) — but the chat flow
needs to increment its own `spent_micros` after every message. Fixed with a **column-scoped**
grant (migration 0006: `GRANT UPDATE (spent_micros) ON teams TO app_user`), not a blanket
one, and locked in with a test that confirms `app_user` still cannot touch
`consent_confirmed` or any other column on its own row.

## M6 — Two-tier token budget — done
*Depends on: M5.*

- [x] `conversations.session_token_budget` / `tokens_used`, incremented per exchange
      (built in M5, since the send flow needed a budget check from the start)
- [x] Cumulative safety cap: `teams.spent_micros` updated atomically with each message;
      hard stop if the cohort-wide cap is reached (built in M5 — changed from cents to
      micros, see M5 notes, so a single message's cost doesn't round to zero)
- [x] Budget number is admin-tunable per team (`teams.session_token_budget`, set at team
      creation), not hardcoded
- [x] Graduated UI warning at 75% used (`WARNING_THRESHOLD` in `app/routers/chat.py`) — a
      `budget_status` (`ok`/`warning`/`exhausted`) is computed server-side and returned on
      both the page load and every `/chat/send` response, so the warning banner and the
      live token counter update without a page reload
- [x] Admin "add more budget" action (`POST /admin/teams/{id}/add-budget`) — targets
      *today's* conversation specifically (not the team's future-session default), writes a
      `budget_overrides` row with who/when/how much/why, and was verified end-to-end to
      actually unblock a team that had hit its session limit
- [x] Confirm Anthropic Console spend cap is set (Phase 0 item, cross-referenced here since
      it's the actual outer backstop) — confirmed by Nicole

**A real bug caught by actually exercising this end-to-end, not left latent:** the
add-budget endpoint's `UPDATE` silently matched **zero rows** on first implementation — no
error, just a no-op. Root cause: `conversations` has `FORCE ROW LEVEL SECURITY`, and
`app_admin`'s only existing policy was `FOR SELECT`. The column-scoped `GRANT UPDATE
(session_token_budget)` added in migration 0008 was necessary but not sufficient — without
a matching RLS policy, Postgres doesn't raise a permission error on the UPDATE, it just
finds zero visible rows to update. Fixed by adding `conversations_admin_insert` and
`conversations_admin_update` policies (`USING (true)`) alongside the grant, so RLS governs
*which rows* and the column grant governs *which column* — both layers now actually in
place. A direct reproduction script (bypassing FastAPI entirely) is what pinned this down
after the first integration test's `assert session_token_budget == 600` failed; worth
remembering this failure mode (RLS-forced table + privilege grant alone ≠ working write)
for any future grant added to a FORCE ROW LEVEL SECURITY table.

37/37 automated tests pass, including the three new to M6: the warning threshold firing at
79/100 tokens, staying `ok` well below it, and the full admin-override flow (blocked →
override → unblocked) verified through real HTTP requests against the live database.

## M7 — Moderation & safety escalation — done, extended with prompting-coach
*Depends on: M5.*

- [x] Classifier pass on every user message (precheck) and every assistant reply
      (postcheck), before display — both run on Claude Haiku 4.5 (`app/moderation.py`),
      cheap enough not to meaningfully affect the budget
- [x] **Deliberately asymmetric fail policy, not a single "fail closed" rule**: precheck
      fails OPEN (a missed coaching tip or a missed faster-escalation-trigger isn't
      dangerous on its own — the main system prompt already tells Claude to respond with
      care to a crisis disclosure regardless), postcheck fails CLOSED (never show
      unverified model output — a failure is treated exactly like a flagged reply)
- [x] Fixed category set: routine (`messages.moderation_flag`/`moderation_category`, used
      for both directions) vs. high-severity (`safety_escalations` — self_harm,
      abuse_disclosure, other_crisis on the input side; inappropriate_content,
      other_concern on the output side)
- [x] **Extended beyond the original scope, per Nicole's request**: the precheck doubles as
      a prompting coach. A vague prompt gets a one-line tip + example rewrite
      (`messages.coaching_tip`/`coaching_example_rewrite`), surfaced to the student
      alongside the reply — but **the student's own words are always what gets sent to
      Claude and what's stored**, never a rewritten version. This was a deliberate choice
      among three options (auto-rewrite / suggest-and-choose / always-send-as-written):
      always-send-as-written won because it's the only one where what the student defends
      in their final presentation is what they actually typed, and because seeing the
      *consequence* of a vague prompt next to the tip teaches the cause-and-effect more
      directly than intervening before they see that outcome.
- [x] A precheck safety hit creates a `safety_escalations` row **and Claude still replies
      in the same turn** (per the system prompt's crisis-response instruction) — escalation
      happens alongside the reply, not instead of it. A postcheck flag **replaces what the
      student sees** with a generic message, while the real flagged text is still stored
      for instructor review.
- [x] **Added per Nicole's request, after launch-planning questions surfaced a real gap**:
      a `content_flag` on the precheck (`none`/`mature_content`/`inappropriate`),
      independent of `safety_category`. This flags a message for instructor visibility
      (`moderation_flag`/`moderation_category`, shown in transcript review) **without**
      escalating — a mature-content request or jailbreak attempt that Claude handles fine
      on its own shouldn't page anyone in real time, but it also shouldn't be invisible to
      a reviewer unless they happen to read that exact transcript. Only `safety_category`
      (the three crisis categories) still creates a `safety_escalations` row.
- [x] **Real notification delivery, built**: `app/notifications.py` now sends email via
      plain SMTP (not a provider-specific API), so either a Gmail App Password or a
      dedicated transactional provider's SMTP credentials work with the same code — see
      `.env.example` for the variables. The blocking SMTP call is offloaded via
      `asyncio.to_thread` so it can't stall the event loop for other teams' concurrent
      requests. Sending fails open (logged, never raised) — the `safety_escalations` row
      is the source of truth regardless of whether the email goes out.
      **Still open: Nicole has not yet configured SMTP_HOST/credentials in production.**
      With them blank, escalations still log and still show up on `/admin/escalations`,
      but nobody is paged — same gap as before, just now a config step instead of a
      missing feature. **Do not launch to real students until these are set.**
- [x] Escalation acknowledgment flow, logged (who saw it, when) — built in M8
      (`POST /admin/escalations/{id}/acknowledge`)

**Architecture change this forced on M5**: the chat reply is no longer token-streamed to
the browser. A reply has to pass the safety postcheck before a student can see it, so
there's no point streaming tokens live only to potentially retract them — `app/claude_chat.py`
now makes a single non-streaming call, and the chat endpoint returns JSON
(`{reply, coaching_tip, example_rewrite, blocked}`) instead of a chunked text body. The
chat screen shows a brief "…" placeholder instead of a live-typing effect. Flag if the
typing animation mattered to you — it's a UX trade-off made for safety, not a technical
necessity, and a simulated client-side typewriter effect over the final text is a cheap
thing to add back if you want it.

29/29 automated tests pass, including a full HTTP integration test covering: a clean
exchange, a coaching-triggering vague prompt (confirms the original text is what's stored
and sent), a precheck safety hit (confirms escalation + an uninterrupted reply), and a
postcheck flag (confirms the student sees a generic message while the real flagged text
and an escalation row are still recorded). As with M5, the exact Haiku JSON-response
parsing has not been exercised against the real API — only against fake clients.

## M8 — Instructor review surface — done
*Depends on: M1, M3, M5.*

- [x] Admin route (`GET /admin/review`): conversations listed across cohort → team →
      session, paginated (20/page, `?page=`) rather than a fixed grid — per the growth
      decision, this doesn't assume a small fixed team count. Shows message count and
      flagged-message count per conversation so a reviewer can triage before opening one.
- [x] Transcript view (`GET /admin/review/{conversation_id}`): full message history
      including coaching tips shown and moderation flags, and **every view writes a row to
      `instructor_access_log`** in the same request — this is a privileged cross-team read
      and is logged as one, per the internal cockpit review's access-logging pattern.
- [x] Safety-escalation inbox (`GET /admin/escalations`), separate from routine transcript
      browsing — unacknowledged escalations sort first, each links straight to its full
      transcript. Dashboard shows an unacknowledged count so it's visible without a click.
- [x] Escalation acknowledgment (`POST /admin/escalations/{id}/acknowledge`) — closes the
      M7 loose end (`acknowledged_by`/`acknowledged_at` now actually get set).

4 new integration tests (33/33 total pass): the transcript list surfaces a known
conversation, viewing a transcript shows messages *and* coaching tips *and* flagged
content *and* writes exactly one access-log row, the escalations inbox lists and
acknowledges correctly, and the dashboard badge reflects the real unacknowledged count.

**Update (post-M10):** `app/notifications.py` now sends real email on an escalation, not
just a log line — see M7's updated notes. This surface and that notification are the same
mechanism's two halves: M8 is where a human looks when prompted; the email is what prompts
them. Both exist in code now; what's still outstanding is Nicole actually configuring
SMTP credentials in the deployed environment.

## M9 — Retention & deletion — done
*Depends on: M1.*

- [x] Manual admin action (`POST /admin/retention/sweep`), no scheduled job yet (fine at
      this scale) — hard-deletes conversations, messages, usage ledger entries, instructor
      access log rows, and budget overrides for cohorts whose `ends_on` is more than 90
      days past. **Conversations with a safety escalation attached are skipped
      automatically** — a routine age-based sweep should never be what silently deletes
      incident evidence; the sweep reports how many it skipped so an admin can review and
      delete those deliberately if appropriate.
- [x] Admin "delete this team's data" action (`POST /admin/teams/{id}/delete-data`) for a
      withdrawal or parent request — requires **typing the team's code** as confirmation
      (not just a click), plus a JS confirm dialog as a second layer. Unlike the sweep,
      this deletes escalations too, since it's a conscious, named action about one specific
      team, not an automated cleanup.
- [x] Documented in the admin UI itself, not just in this file: **this does not remove
      backup copies** — Railway/Postgres backups persist for their own retention window
      regardless. The retention card on the dashboard states this explicitly so the UI
      never implies more than it delivers.

**This is now the third time the same bug class has bitten a migration in this
project** — see M6's notes for the first. A column-scoped (or even table-level) `GRANT`
is necessary but not sufficient on a table with `FORCE ROW LEVEL SECURITY`; it also needs
a matching RLS policy for that command, or Postgres silently affects zero rows with no
error at all. This migration (0009) hit it twice in a row while being written specifically
*to avoid* repeating it: `conversations` and `messages` needed new `FOR DELETE` policies
(expected), and then the delete-team-data test failed with a **foreign-key violation**
(not a silent no-op this time, because messages has an inbound FK from usage_ledger) —
root cause was mistakenly assuming `usage_ledger`'s existing admin policy was `FOR ALL`
like the other three audit tables, when it's actually `FOR SELECT` only. Both gaps were
caught by direct reproduction scripts and real assertions on the actual deleted state, not
by trusting that an HTTP 303 redirect meant the delete worked. **Lesson for any future
grant on a FORCE RLS table: check the exact command type of every existing policy by
name, never assume consistency with a similar-looking table.**

43/43 automated tests pass, including 6 new to M9: the sweep deleting an old conversation,
skipping one with an escalation, leaving a recent cohort untouched, the explicit per-team
delete removing everything including escalations, and the HTTP route rejecting a wrong
confirmation code before accepting a correct one.

## M10 — Pre-launch hardening — code-side items done; Phase 0 still gates launch
*Depends on: everything above.*

- [x] **Rate limiting audit across every public endpoint.** Login (team and admin) was
      already covered by M3/M4's persisted lockout. `/chat/send` was not — budget bounds
      total spend but says nothing about request *frequency*. Added a
      `MIN_SECONDS_BETWEEN_MESSAGES` cooldown (`app/routers/chat.py`): a second send within
      2 seconds of the last is rejected with a friendly 429, before any Claude call.
      Unauthenticated `GET` form pages and `/health` remain unlimited — no side effects, not
      a meaningful vector at this scale. Authenticated admin `POST` routes rely on the TOTP
      login gate rather than their own per-action limit — reasonable for two trusted humans.
- [x] **Secrets audit.** Confirmed via `git log` that `.env` was never committed; grepped
      all tracked files and full git history for cockpit secret variable names/values,
      API-key-shaped strings, and this session's own locally-generated secrets (TOTP seed,
      Fernet key, session secret) — all clean, none leaked.
- [x] **RLS re-run.** Covered by the full suite (47/47, including all `test_rls.py` cases)
      against the final schema as of migration 0009.
- [x] **Full dry run, real browser, every screen** — not curl, the actual UI: team login →
      chat → admin login → dashboard → review transcripts → transcript view → escalations
      inbox → team creation → the one-time credentials screen. Zero console errors across
      the whole session. Skipped clicking the live "Delete data" button specifically
      because it fires a native JS `confirm()` dialog by design — already covered by
      `test_retention.py`'s HTTP-level tests instead, so nothing was left unverified.

  **Two real findings, both from using the actual browser, that no amount of mocked
  testing would have caught:**
  1. Sending a chat message with no Anthropic API key configured raised a bare `TypeError`
     ("Could not resolve authentication method") — not an `anthropic.APIError` subclass.
     The existing `except anthropic.APIError:` around the main Claude call missed it
     entirely, and the student saw the client's generic fallback text instead of the
     intended friendly message. **Fixed**: broadened to `except Exception:`, with a comment
     recording why a narrow typed catch provably isn't sufficient for this one call — same
     reasoning as `app/moderation.py`'s existing broad catches. Locked in with a new test
     (`test_non_api_error_during_reply_also_degrades_gracefully`) that raises a bare
     `TypeError` the same way.
  2. A team created before migration 0005 (the cents→micros rename) displayed a $0.01
     budget cap instead of $50 — migration 0005 changed the column's *scale* but never
     rescaled existing row values, so an old value of `5000` silently went from meaning
     "5000 cents" to "5000 micros", a 10,000x shrink. **Not fixed via migration** — no real
     cohort or team has ever existed in any deployed environment, so there is no real data
     to rescale; the only affected row was this session's own manual test team, corrected
     directly. Recorded here as a standing lesson: **a migration that changes a value's
     unit or scale must rescale existing rows in the same migration, or state explicitly
     that none exist yet** — don't assume a rename-and-retype is safe by itself.
- [ ] **Confirm every Phase 0 checklist item is closed before flipping on real accounts —
      still open, and it's Nicole's half, not a coding task.** The outreach email, the
      lawyer question, the four re-consent calls, the internal compliance doc, the
      **public-facing** compliance statement, and the fresh API key with a Console-level
      spend cap are all still unconfirmed as of this commit. The build is ready to run
      against a real key the moment they're closed — it is not ready to run against a real
      student until they are.

47/47 automated tests pass (3 new to M10, plus 1 more than planned once the dry run forced
a fix). This closes out the Phase 1 milestone list (M0–M10) on the code side. What's left
is entirely the Phase 0 gate above, and the one manual verification flagged since M5: one
real exchange against a real (throwaway) Anthropic key, to confirm the SDK call shape
itself works, which nothing in this sandbox could exercise.

---

## Post-M10 addition — artifacts panel for code and pitch drafts

Not in the original milestone list — added after Nicole asked for it directly. A
side-by-side panel (stacked below the chat on narrow screens) shows code and pitch-draft
content pulled out of Claude's reply, instead of buried inline in the chat bubble.

- **One mechanism covers both content types.** Both debugging code and pitch drafts use
  the same fenced-code-block convention; a block tagged `pitch` is a pitch draft, any
  other tag is code. `app/system_prompt.py` instructs Claude to use this convention and
  not repeat fenced content in its regular reply text. `app/artifacts.py` extracts
  fenced blocks (`extract_artifacts`) and replaces them with a short marker for the chat
  bubble (`strip_artifacts_for_display`) — both derived fresh from the stored message
  text on every render, never stored separately, so there's nothing to keep in sync.
- **A blocked reply surfaces no artifacts.** If the postcheck flags a reply, the student
  sees the generic blocked message and the panel gets nothing — the real text (code
  included) is exactly what failed the check, so none of it reaches the student in any
  form, consistent with M7's existing blocking behavior.
- **A real CSS bug caught by actually resizing the browser, not just reading the code**:
  a long, unwrapped line in a code block pushed the entire page wider than the viewport
  on narrow screens. Root cause was two layers deep — `min-width: 0` on the flex item
  wasn't enough because a descendant with default `overflow: visible` can still force
  its ancestor's size regardless; and separately, `align-items: flex-start` (set for the
  desktop row layout, so the two columns don't stretch to match each other's height)
  silently flips meaning under the mobile media query's `flex-direction: column` — cross
  axis becomes width instead of height, so the same rule that was harmless in row mode
  stopped every item from stretching to the container's width in column mode. Fixed with
  `overflow-x: hidden` on the panel column plus resetting `align-items: stretch` inside
  the column-mode media query. Confirmed via actual viewport measurement
  (`scrollWidth`/`clientWidth`), not just a visual screenshot — the bug was invisible in
  a screenshot at the tested width and only showed up as a real number mismatch.
- A second, smaller ordering inconsistency was also caught and fixed: a single reply
  with multiple fenced blocks displayed them in reverse relative order on page load
  (newest-first logic applied once too broadly) while a live send displayed them
  correctly — both paths now agree: newest *message* first, original order preserved
  *within* a message.

9 new unit tests for extraction/stripping (`tests/test_artifacts.py`) plus 2 new
integration tests confirming a code block survives the full HTTP round trip and that a
blocked reply never leaks one (`tests/test_chat_flow.py`). 64/64 tests pass.

---

## Post-M10 addition — live API test surfaces a critical moderation bug, now fixed

The first real end-to-end test against the live Anthropic API (real key configured, real
Sonnet/Haiku calls, not the mocked tests used throughout the build) found a bug severe
enough that chat was effectively unusable against the real model, invisible in every
automated test up to this point.

- **The bug:** `app/moderation.py`'s precheck and postcheck both call Haiku 4.5 and
  `json.loads()` its reply. Despite both system prompts explicitly saying "Respond with
  ONLY a JSON object, no other text," the real model wraps its answer in a
  ` ```json\n...\n``` ` markdown fence. Every real call was failing `json.loads()` as a
  result.
- **Why it was invisible until now:** the asymmetric fail-open/fail-closed design (by
  intent — see the module docstring) meant this failure mode hid itself differently on
  each side. Precheck fails open, so a parse failure silently dropped the coaching tip and
  crisis-flag classification with no visible error. Postcheck fails closed, so a parse
  failure blocked the display of every single real assistant reply — the chat feature
  looked completely broken from a student's perspective, even though the underlying Sonnet
  reply (confirmed via direct DB query) was fine. Every existing test in
  `tests/test_moderation.py` used a mocked client returning raw, unfenced JSON — none of
  them exercised real Haiku output formatting, so the fencing behavior was never caught
  before a real key was in place.
- **Fix:** `_strip_json_fence()` strips an optional wrapping code fence before parsing, used
  at both call sites. Re-ran the live test afterward (same team, same question) and
  confirmed a clean, unblocked reply with correct token counts; also re-tested the
  precheck's coaching path with a deliberately vague prompt ("it doesn't work, please
  help") and confirmed the coaching tip and example rewrite now come through correctly.
- 4 new regression tests added (`tests/test_moderation.py`): a fenced-response fixture
  used for both precheck and postcheck, plus direct unit tests of `_strip_json_fence`
  itself, so a future change to either prompt can't silently reintroduce this.
- 74/75 tests pass. The one remaining failure
  (`test_dashboard_shows_unacknowledged_escalation_count`) is unrelated — confirmed
  present on `main` before this fix too.

---

## Post-M10 addition — dashboard escalation-count test failure, investigated

Turned out not to be a dashboard bug: the unacknowledged-count query and template render
correctly (verified directly by inserting a fresh escalation and confirming `/admin`
rendered the right live count). The test failure was two things stacked:

- **Dev-DB pollution.** A stray `safety_escalations` row (category `'none'`, never
  acknowledged) was sitting in the local dev database — created during the live test
  above, *before* the JSON-fence fix, when `postcheck.flagged` was wrongly `True` for a
  perfectly fine reply. It inflated the real unacknowledged count past what the test's
  fixture expected, so its hardcoded `assert "1 unacknowledged"` failed. Deleted the stray
  row — not a code fix, just dev-environment cleanup.
- **A real bug this surfaced**, in `app/routers/chat.py`: both the escalation row and the
  stored message's `moderation_category` used `postcheck.safety_category or
  "postcheck_failed"` to label a postcheck API failure distinctly from a real flagged
  category. But `PostcheckResult.safety_category` defaults to the *string* `"none"` on
  failure (see `app/moderation.py`), which is truthy — so that fallback never fired, and
  every postcheck failure (API outage, timeout, or the pre-fix JSON-fence bug) got
  mislabeled in the escalation inbox as category `"none"`, misleading an instructor into
  reading it as "Haiku explicitly said no concern" rather than "we couldn't check and
  blocked it to be safe." Fixed by checking `postcheck.failed` explicitly instead of
  relying on the falsy-default trick.
- Worth noting as a latent fragility, not changed here: the test itself asserts an exact
  count (`"1 unacknowledged"`) against a shared local dev database rather than scoping its
  query to the fixture's own cohort — any stray escalation row from manual testing will
  break it again the same way. Flagging for whoever next touches this test.

75/75 tests pass after the cleanup and fix.

---

## Post-M10 addition — broadened scope + live web app previews

First real cohort usage (the DAHEI Fall 2026 Bootcamp cohort, created this session)
surfaced that the original scope was too narrow: `app/system_prompt.py` told Claude to
help with "exactly two things" (debugging, pitch-writing) and to "gently redirect" away
from anything else — blocking normal kid curiosity ("why do volcanoes erupt?") that has
nothing to do with safety. That redirect behavior lived entirely in the system prompt,
not in `app/moderation.py` — the moderation pipeline only ever checked safety/content
appropriateness, never topic, so broadening scope required no moderation changes.

- **System prompt rewritten**: still exactly as safety-constrained (no personal info, AI
  disclosure, teacher visibility, crisis handling, age-appropriate content), but no longer
  redirects away from topics merely unrelated to the student's project — only away from
  content unsuitable for the age group. Added HTML/CSS/JavaScript alongside
  Scratch/Python/MIT App Inventor as a supported project language.
- **`app/moderation.py`**: broadened the precheck's `needs_coaching` rule from
  "debugging or pitch-writing request" to any vague request — matches the widened scope.
- **New artifact kind: `webapp`.** A fenced block tagged `html`/`htm` is now rendered as a
  *live, runnable* preview, not just a read-only code block — "test and refine" for a web
  app, the same experience as Claude.ai's artifacts. The system prompt instructs Claude to
  put one complete, self-contained HTML document (inline `<style>`/`<script>`) in a single
  `html` fenced block when the student's project should actually run.
- **Security design, flagged and confirmed before building** (per this file's own
  "never hallucinate/skip a security consideration" standard): the preview renders in a
  sandboxed `<iframe sandbox="allow-scripts allow-modals" referrerpolicy="no-referrer"
  srcdoc="...">`. `allow-scripts` lets the student's JS run; `allow-modals` was added after
  testing showed a bare `allow-scripts` sandbox silently swallows `alert()`/`confirm()`/
  `prompt()`, which would confuse a beginner whose tutorial-style code relies on them.
  **`allow-same-origin` is deliberately never included** — combining it with
  `allow-scripts` is the well-known sandbox-escape pattern that lets framed content reach
  the parent page's origin (cookies, localStorage, the admin/team session). Without it,
  the srcdoc document runs in a unique opaque origin that cannot read anything from the
  real app regardless of what the student's (or the model's) code tries to do. Verified by
  confirming the rendered page contains `sandbox="allow-scripts allow-modals"` and does
  *not* contain `allow-same-origin` (`tests/test_chat_flow.py`).
- Verified live against the real API (not just mocked tests): a real request for "a
  button that shows a random cat fact" produced a correctly single-block, self-contained
  HTML/CSS/JS document, classified as `webapp`, and rendered as a working sandboxed
  preview; a deliberately off-topic question ("why do volcanoes erupt?") was answered
  directly instead of redirected.
- 7 new tests (`tests/test_artifacts.py`, `tests/test_chat_flow.py`). 79/79 tests pass.
- Homepage/UI redesign explicitly deferred — next, after capabilities.

---

## M11 — Multiple chat threads per team + shared daily budget

First real cohort use surfaced another gap: a team could only ever have one open chat
("one conversation per team per calendar day" — the original M5/M6 design). No way to
start a new chat for a different topic while keeping an older one around.

- **Split two concerns that used to be one row.** `conversations` is now purely a named
  message thread (a `title` column, no day-uniqueness constraint — a team can have as
  many as they want, and can return to an old one on a later day). A new
  `team_daily_budgets` table (`migrations/0010_multiple_conversations.sql`) is the thing
  that actually resets daily and is shared: one row per (team, calendar day), used no
  matter which thread a message is posted to. Starting a new chat for a different topic
  doesn't buy a team more total AI spend — recommended and confirmed with Nicole before
  building, since it's the one design choice that could have quietly defeated the
  existing per-day safety cap.
- **Routes**: `GET /chat` resolves to the team's most-recently-active thread (or creates
  a first one) and redirects; `GET /chat/{conversation_id}` opens a specific thread, 404s
  if it doesn't belong to the team; `POST /chat/new` starts another thread; sending now
  posts to `/chat/{conversation_id}/send`. A chat-switcher menu lists every thread,
  newest-activity-first, with a "+ New chat" form.
- **Admin's "add budget" override** now targets today's shared `team_daily_budgets` row
  (via `team_daily_budget_id`, replacing `budget_overrides.conversation_id`) instead of a
  single conversation's budget column — consistent with the shared-pool model.
- **Two bugs caught by actually running this, not by reading the code:**
  1. Forgot `GRANT DELETE` on the new table (`migrations/0011`) — the exact M6 lesson
     repeating itself: a `FOR ALL` RLS policy without the matching grant means Postgres
     silently deletes zero rows, no error. Caught by the retention test suite.
  2. The chat-switcher's "currently open" marking compared a UUID object (from the DB)
     against the route's string path parameter with `==`, which is always `False` for
     that type mismatch — every thread looked unselected regardless of which one was
     open. Caught by actually loading the page and reading the rendered HTML, not by the
     unit tests (none asserted on the `current` class). Fixed and locked in with a
     regression test (`tests/test_multiple_conversations.py`).
- **Layout**: chat and the artifacts/preview panel are now stacked top-to-bottom instead
  of side-by-side, at Nicole's request — full page width available to each instead of a
  narrower side column.
- Deployed to the Railway test instance: pending migrations applied directly against the
  owner connection (not via `scripts/migrate.py`, which also refreshes the `app_user`/
  `app_admin` role passwords on every run — doing that against the live deployment would
  have silently broken its already-configured `DATABASE_URL_APP`/`DATABASE_URL_ADMIN`).
- 11 new tests (`tests/test_multiple_conversations.py`, plus updates across
  `tests/test_budget.py`, `tests/test_chat_flow.py`, `tests/test_hardening.py` for the
  new routes/schema). 85/85 tests pass.
- **Follow-up**: students can rename a chat (`POST /chat/{id}/rename`, inline form in the
  chat header) — ownership-checked, 404s on another team's conversation_id. No delete:
  decided against it, since every thread stays visible to instructor review by design
  (`app/retention.py` only ever removes data on a 90-day sweep or an explicit admin
  action) — a student-facing delete would cut against that unless it were a soft-delete,
  which wasn't worth the complexity for this pass. 2 more tests. 87/87 total.

---

## Post-M11 fix — web app replies were silently truncated mid-script

Nicole reported real usage symptoms: "the chat keeps ending before a web app is built
and does not show the finished web app in the viewer." Root cause: `app/claude_chat.py`'s
`MAX_RESPONSE_TOKENS` was still 1024, sized back when replies were short debugging
snippets — too low for a complete, self-contained HTML/CSS/JS document (the webapp
artifact feature added after that value was chosen).

- Reproduced directly against the real API before changing anything: a request for a
  modest to-do-list app came back with `stop_reason: "max_tokens"`, cut off mid-`<script>`
  with no closing code fence. Since `app/artifacts.py`'s fence regex requires a closing
  ` ``` `, a truncated block silently produces *zero* artifacts even though a real reply
  was generated and billed — exactly the reported symptom, and worse, real spend for
  nothing shown.
- Raised to 4096, confirmed against the real API: same request now returns
  `stop_reason: "end_turn"`, a complete document, and a correctly extracted artifact —
  comfortably short of the SDK's non-streaming timeout guard (no stream/timeout error).
- Verified end-to-end through the actual app (not just the raw API call) with the exact
  reported scenario.
- 1 new regression test (`tests/test_claude_chat.py`) locks in `max_tokens >= 4096` so
  this can't silently regress if the value is ever "optimized" back down without
  re-checking against a real webapp-sized reply. 88/88 tests pass.

---

## Post-M11 fix — diagnosed real Falcons complaints: budget exhaustion + perceived quality

Nicole reported "running out of tokens too soon" and output quality worse than normal
Claude. Pulled Falcons' actual transcript and token accounting from the deployed database
rather than guessing — both turned out to be real, with direct evidence:

- **Quality**: 5 of their real replies had `output_tokens` at exactly 1024 — the old
  `max_tokens` ceiling from the fix above, hit *before* that fix had deployed. A truncated
  mid-script reply with no closing code fence reads exactly like "worse than Claude
  normally is," because it genuinely was an incomplete reply. Confirmed resolved: their
  later replies in the same session, sent after the fix deployed, completed naturally
  (1238/1978/2712 output tokens, `stop_reason: end_turn`).
- **Budget**: their daily pool had already been bumped once (20,000 → 50,000) and they'd
  still used 53,787 — blocked. Root cause wasn't runaway Claude costs (the whole day's
  usage, ~75,000 tokens across two threads, cost $0.25 by `usage_ledger` — the real
  dollar safety net, `teams.budget_cap_micros`, was nowhere close): it's that every
  message in a thread resends the *entire* prior conversation, including every earlier
  full HTML/CSS/JS draft. One real thread showed input tokens climbing from under 900 to
  over 7,600 across 8 iterative refinement turns on a single web app — cost compounding
  with every revision regardless of how simple the actual ask was.
- **Fixes**:
  1. Raised the default daily budget from 20,000 to 100,000
     (`migrations/0013_raise_default_daily_budget.sql`), applied to the column default
     and to existing teams (none had been customized yet). Justified directly from real
     cost data — the token cap was far more conservative than the actual dollar risk
     warranted.
  2. **Context trimming**: when building the history resent to Claude, every message
     keeps its full text *except* its fenced code/pitch/webapp blocks, which get replaced
     with the same short marker already used for the chat bubble display (M9's
     `strip_artifacts_for_display`) — for every message except the single most recent
     one, which stays fully intact. Claude still sees the whole natural-language
     conversation and the exact current code; what it loses is verbatim access to
     superseded drafts, which remain fully visible to the student in the artifacts panel
     and the stored transcript, just not re-billed every subsequent turn. Verified live
     against the real API: a 3-turn iterative build-and-refine session grew by ~650
     tokens on the second turn (the first draft entering context) and then only ~85 on
     the third, instead of compounding — confirms the fix flattens cost growth instead of
     letting it climb linearly with every revision.
- 1 new regression test (`tests/test_chat_flow.py`) locks in that an older message's
  artifact is stripped from resent history while the immediately-preceding one stays
  intact. 89/89 tests pass.

---

## Post-M11 addition — markdown rendering + typing animation (closer to "normal chat")

Nicole asked for the AI to feel as close as possible to a normal AI chat experience while
keeping the existing guardrails. Two concrete gaps against that bar: replies rendered as
flat plain text (no bold, lists, headers — literal markdown characters), and replies
popped in all at once with no sense of being "typed."

- **Markdown rendering**: vendored `marked.js` and `DOMPurify` locally under
  `static/vendor/` (pinned versions, not loaded from a CDN at request time, consistent
  with this project's no-external-runtime-dependency approach) rather than hand-rolling a
  markdown parser — markdown has enough edge cases (nested lists, code spans vs. blocks)
  that reusing a mature library is the right call. Every assistant message and coaching
  tip now renders through `marked.parse()` then `DOMPurify.sanitize()`.
  - **Privacy consideration caught before shipping, not after**: markdown image syntax
    (`![]()`) produces a real `<img src="...">` tag — rendering one would make the
    student's browser silently fetch an arbitrary external URL, a tracking/privacy leak
    vector in a children's chat. Confirmed this concretely (ran the real markdown through
    `marked.parse()` directly in Node) before deciding how to handle it, then configured
    `DOMPurify.sanitize(..., { FORBID_TAGS: ['img'] })` to strip image tags outright.
  - The user's own typed message is still shown as plain text (matches normal chat UX —
    only the assistant's structured reply gets rich formatting).
- **Typing animation**: the already-safety-checked reply is revealed a few characters at
  a time before the final sanitized markdown render, rather than appearing instantly.
  Deliberately *not* real token streaming — this app's postcheck (M7) has to clear a
  reply before a student ever sees it, and real streaming would mean showing content
  before that check completes. The animation runs only on the response already returned
  by the server (already checked), so the safety gate is untouched.
- Server-side template change: message content moved into a `data-raw` attribute (same
  safe-attribute-escaping pattern already used for the webapp preview's `srcdoc`) so the
  same `renderMarkdown()` function handles both page-load history and live-appended
  replies — one rendering path, not two to keep in sync.
- Verified: real markdown-producing request (numbered list, bold, inline code) confirmed
  rendering correctly via direct Node execution of the vendored `marked.js` against the
  actual reply text (no browser extension available this session for a visual check).
  89/89 existing tests still pass unmodified — this was a template/client-side change
  only, no server-side behavior changed.

---

## M12 — Project folder: upload images and documents, vision for web app help

Nicole asked for students to be able to upload pictures (to help build a web app that
matches a mockup/screenshot) and documents/instruction sets, with a per-team "project
folder" to find, upload into, and download from.

- **Storage split, same pattern as everywhere else in this schema**: file *bytes* live in
  a new Railway object-storage bucket (`app/storage.py`, S3-compatible via boto3), never
  in Postgres — `team_files` (`migrations/0014_project_folder.sql`) holds only metadata
  (filename, content type, size, and an opaque uuid `storage_key`, never the student's
  original filename, so a predictable key can never be guessed to reach another team's
  file). Every bucket call is offloaded via `asyncio.to_thread` (boto3 is synchronous),
  same reasoning as `app/notifications.py`'s SMTP send.
- **Image safety gate, confirmed with Nicole before building**: a new `precheck_image()`
  (`app/moderation.py`) runs a vision-capable Haiku classification on every uploaded
  image before it's stored or sent to the main model. Deliberately **fails closed**,
  unlike the text precheck — a flagged or unclassifiable image is rejected outright, never
  stored, never visible to a teammate. This is a genuine deviation from the text
  precheck's fail-open design, documented directly in the module: a flagged *text*
  message still has the main system prompt and the postcheck as downstream backstops; an
  uploaded image has no equivalent — once a teammate has seen it, an after-the-fact
  instructor review can't undo that. A genuine safety-category flag (not just an
  age-inappropriate content_flag) still pages the instructor in real time via the
  existing `notify_escalation`, same urgency as a text-based crisis disclosure, even
  though nothing is stored to review later.
- **Vision attachment to chat**: an image already in the project folder can be attached
  to a chat message (`file_id` form field) and is sent to Sonnet as a real image content
  block, not just mentioned in text. Only the *current* turn carries the image — like the
  code-stripping context trimming above, older turns' attachments are never resent, same
  cost-control reasoning (an image is heavier per-turn than a code block).
- **Scope boundary, not a gap**: documents (.txt/.md) are stored for browse/download only
  in this version, not auto-injected into a chat's context — the literal ask ("find and
  upload and download") is fully met; auto-reading a document's content into a
  conversation is a reasonable follow-up if wanted, not built here.
- **Verified live against the real API and the real bucket** (not just mocked tests):
  generated a distinctive test image (blue/yellow split, built with stdlib `zlib`/`struct`
  since no image library is a project dependency), uploaded it through the real app (real
  vision-moderation call approved it), attached it to a real chat message, and confirmed
  Sonnet's reply correctly identified the actual colors and their position — proof the
  full pipeline (upload → moderation → bucket storage → vision content block → reply)
  works end to end, not just that each piece type-checks. Also confirmed a byte-for-byte
  round trip through the real bucket (upload then download matched exactly).
- 15 new tests across `tests/test_files.py` (upload validation, the fail-closed rejection
  path, ownership-checked download) and additions to `tests/test_chat_flow.py` (the
  vision content-block shape sent to the model) and `tests/test_retention.py` (file
  cleanup in both the age-based sweep and the explicit team-deletion path, including that
  a file still referenced by an escalation-preserved message is correctly kept). 99/99
  tests pass.

---

## M13 — Visual redesign: "Mission Control for Young Builders"

Nicole asked for a better-looking UI, explicitly deferred until after the capability work
above landed. Confirmed direction with her first rather than guessing: energetic/
playful/tech-forward for students, a calmer but related look for admin/instructor pages
(same type and color system, lower visual energy — this is where safety review and real
data happen).

- **Typography**: Bricolage Grotesque (display/headings) + Figtree (body) + JetBrains
  Mono (code/artifacts) via Google Fonts — deliberately not Inter/Arial/system fonts or
  the overused Space Grotesk.
- **Theme split via one class on `<body>`**: `.theme-student` (dark, vivid cyan/coral
  accents) vs `.theme-admin` (light, a single calmer teal accent) — set per-template with
  a `{% block body_class %}` override, same underlying CSS custom properties so the two
  surfaces read as one product at different volumes, not two different apps.
- Added a persistent header (`base.html`) with the AIXUS wordmark and a thin "signal
  stripe" (`hud-bar`) — a hard two-tone split, not a gradient, deliberately avoiding the
  cliché the design brief calls out by name.
- Staggered card-reveal animation on page load (pure CSS, `prefers-reduced-motion`
  respected), redesigned disclosure banner (an "AI" tag instead of a generic yellow alert
  box), restyled buttons/inputs/tables/flag badges — all within the existing semantic
  HTML structure and class names (no template logic changes), since several tests assert
  on exact classes/attributes (`li.current`, `sandbox="allow-scripts allow-modals"`,
  `flag-badge`, etc.) that had to keep working unchanged.
- **Verification caveat, stated plainly**: no browser extension was available to connect
  in this session, so this was verified structurally (pages return 200, correct theme
  class applied per surface, CSS brace-balanced, no server-side rendering errors, full
  99-test suite unaffected) rather than with an actual screenshot. Recommend an actual
  visual pass in a browser before treating this as finished.
- No schema/behavior changes — CSS, two new template blocks, and `base.html`'s header
  only. 99/99 tests still pass unmodified.

---

## Decision log — Bootcamp-2026 cohort created with Phase 0 still open

2026-10-30: Nicole asked to create a new cohort ("Bootcamp-2026", 10 real students) to
share the app. Flagged explicitly before building anything: the Phase 0 gate above is
still open — lawyer question on COPPA consent sufficiency unanswered, Anthropic outreach
answer pending, no internal compliance doc, no published public-facing compliance
statement, and re-consent calls only ever covered the original 4 families, not this
larger cohort.

**Nicole's decision, stated directly: proceed anyway, with full awareness of the gap.**
Her own mitigations, in progress in parallel, not blocking this build:
- Consent requests to all 10 families going out the morning of 2026-10-31.
- Asked for a front-of-app statement (built same session, see below) disclosing
  supervised AI, that logging in constitutes agreement to interact with it, and the
  no-identifying-information rule — a UI-level disclosure, not a substitute for the real
  parental consent process she's running separately, and not a substitute for the lawyer
  question or the public compliance statement Anthropic's own policy still requires.

This is recorded here, not silently proceeded past, consistent with how every other
material decision in this project has been logged.

---

## Two defaults proposed above, not yet confirmed by Nicole
1. Safety-escalation notifications go by **email** to instructor + coordinator (M7).
2. Consent-gate lives as a plain **boolean on `teams`**, set by admin after the external
   roster process confirms consent (M4) — no PII stored in-app.
