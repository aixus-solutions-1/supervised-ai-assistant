# Cockpit → Youth-Assistant Reuse Review

Read-only review of `aixus-cockpit` for what's worth carrying into the new gated,
supervised AI assistant for 11–13 year olds (separate repo, separate DB, separate
auth, separate domain — confirmed as the right call, see §3). Nothing in this repo
was modified to produce this document.

**One correction to your brief up front:** you asked about "Netlify config, functions,
environment variable handling." This repo has no Netlify anywhere — I grepped for it
and found nothing. It's Vercel: `vercel.json`, `.vercel/project.json`, `api/*.ts` as
Vercel serverless functions, secrets as Vercel env vars. §5 below is written against
what's actually here.

---

## 1. The module system — overhead at this size, be honest about it

`src/lib/moduleRegistry.ts` (39 lines) is genuinely simple:

```ts
const REGISTRY: ModuleDefinition[] = [nextAction, taskList, brainDump, ...]
getModule(id) / getAvailableModules(currentIds) / getAllModules()
```

A module must implement `ModuleDefinition` (`src/types/module.ts`):
`{ id, name, description, component: React.ComponentType<ModuleProps>, defaultConfig }`,
where `ModuleProps = { config: DashboardConfig }`. That's the whole contract — an
array lookup plus a typed props shape, so the dashboard can render "whichever modules
the user picked" generically.

**But this registry only covers the original 9 demo modules** (`next-action`,
`task-list`, `brain-dump`, `focus-timer`, `mindfulness-break`, `win-log`,
`staying-updated`, `ideation-space`, `sprint-planner` — all single-user, localStorage-backed
productivity widgets). Every real business module built since — Projects, Time
Tracking, Quotes, Clients, Deliverables, Tasks, Search, HubSpot, QuickBooks — is
**not** in the registry at all. They're hardwired `<Route>`s in
`src/components/CockpitShell.tsx` (lines 182–193), with a matching hardwired `<NavLink>`
per route (lines 38–157). COCKPIT_TASKS.md's own Wave P.1 confirms this: it records
"the module manifest contract" as still-undone, generalizing-from-real-usage work, not
something actually in production. Two competing patterns exist side by side in this
one repo; the registry is effectively a fossil from the original single-user demo.

**Verdict for your app:** skip it. You have three screens — login, chat, instructor
view. A module registry earns its keep when you have an open-ended, user-configurable
set of interchangeable widgets being added over time (this repo's own justification
was "generalize once you have 2+ real modules, not before the first one" —
see `COCKPIT_TASKS.md` deferred item D4). Three fixed screens is a `<Routes>` block,
the same pattern this repo's own real modules actually use. Building the registry
abstraction first would be premature generalization for a codebase this size, and you'd
be copying the *less-used* of the two patterns already in this repo.

---

## 2. What's genuinely portable

Ranked by how cleanly it lifts out. "Depends on" means: what you'd have to also bring
or rewrite for the file to work in a new repo.

### Clean lifts — copy near-verbatim

| File | What it does | Depends on |
|---|---|---|
| `api/_lib/killSwitch.ts` (39 lines) | `assertActionAllowed(moduleId?)` — reads `PAUSE_ALL` / `DISABLED_MODULES` env vars, throws `KillSwitchError`. | Nothing — pure env var read. Call after auth, before any side effect. |
| `api/_lib/db.ts` (68 lines) | Neon `Pool` + `withTenantContext(tenantId, userId, fn)` — sets Postgres session-local `app.current_tenant`/`app.current_user` via `set_config`, wraps in a transaction. This is the mechanism RLS policies read via `current_setting()`. | `@neondatabase/serverless`, `DATABASE_URL_APP` env var pointing at the **restricted** `app_user` role (never the migration/owner role — see §4). |
| `scripts/migrate.mjs` | Applies `migrations/*.sql` in order, tracked in a `_migrations` table; then creates/grants the restricted `app_user` role. | `DATABASE_URL` (owner conn string) + `APP_DB_PASSWORD` env vars. The `APP_TABLES` array (line 19) is a hardcoded list you'll edit per-project. |
| `scripts/test-rls.mjs` | Connects **as `app_user`, never the owner role** — proves tenant B genuinely cannot read tenant A's row, even asking by ID directly. | Mirrors `db.ts`'s `withTenantContext` logic inline (by design, so the test doesn't trust the thing it's testing) — keep both in sync if you copy this. |
| `src/lib/storage.ts` (127 lines) | `read<T>/write<T>/remove` localStorage wrapper, try/catch on both read and write, degrades silently on quota errors. No auth, no tenant awareness — it's genuinely just typed localStorage. | Nothing. |
| `src/lib/useOnlineStatus.ts` | Tiny hook, `online`/`offline` browser events → boolean. | Nothing. |
| `vite.config.ts`'s Tailwind v4 + `@vitejs/plugin-react` + path alias (`@` → `src`) setup | Standard Vite/React/Tailwind v4 boilerplate. | Nothing project-specific. |

### Portable as a *pattern*, not as literal code

| File | What's reusable | Why it's not a drop-in |
|---|---|---|
| `api/ai.ts` + `api/_lib/actions.ts` | The shape — server-side system prompts (never sent to the client), Zod-validated payload in, Zod-validatable JSON out, "never render unvalidated AI output" — is exactly right for a supervised child-facing assistant, arguably *more* important there than here. | This is a **one-shot action → single JSON response** proxy (`ACTIONS` keyed by action id, one request, one reply), not a multi-turn conversation. A chat surface needs message history persisted per turn, and probably streaming — neither exists here. Rebuild the request/response contract; keep the "validate before render, prompts server-side only" discipline. |
| `api/_lib/agentRuns.ts` | The start→complete ledger pattern (`logAgentRun`) — one row per action, `status`/`latencyMs`/token counts, **fails open** (a logging outage doesn't block the actual action) — is a good audit-trail shape for "every message a child sends and every reply they receive got logged." | This file hard-codes a schema from a *different* Neon database (`aixus-brain`'s `agent_runs` table) that doesn't exist in your new repo. You'd build your own ledger table and a much simpler version of this wrapper — the pattern (start row, complete row, fail-open on the audit write itself, fail-closed on the actual guarded action) is the thing worth keeping, not the code. |
| `src/lib/branding.ts` + `vite-plugin-pwa` config in `vite.config.ts` | Centralizing brand name/colors/icons as data so the PWA manifest, `index.html`, and theme-color all read from one source, instead of scattered literals. | The *values* (`#0B1228` navy, AIXUS wordmark) are this company's B2B consulting brand — see §6, don't carry the palette. |
| `src/index.css`'s CSS custom-property token approach (`--color-bg`, `--color-accent`, etc., `brand/CLAUDE.md`'s documented rules) | The mechanism — design tokens as `:root` custom properties, consumed via Tailwind's `var(--x)`, one file as source of truth — is sound and framework-idiomatic. | The actual token values encode "dark, deliberate, geometric — a secure command-center" (`brand/CLAUDE.md` line 10) for adult B2B consulting clients. Wrong tone for an 11–13 audience by design, not by accident — don't inherit the hex values, just the pattern of centralizing them. |
| `src/pages/ClientPortal.tsx` + `api/portal.ts` + `api/_lib/magicLinks.ts` | **This is your closest real analog for child login**, not the Clerk flow — see §3. Pattern: opaque high-entropy token in the URL, hashed (never the raw token) at rest, resolved server-side with zero client-side auth state, a deliberately generic "link no longer valid" response that never distinguishes not-found/revoked/expired (so a bad guess can't be used to learn which). | The token is currently long-lived (180 days) and delivered as a URL a human clicks once; your case is teacher-provisioned, reset-by-adult, likely shorter-lived and simpler (e.g. name + PIN) rather than a bare link. Same cryptographic hygiene (hash at rest, generic failure response, single-purpose token), different issuance/delivery mechanics. |
| `package.json`'s build script chaining (`tsc && npm run typecheck:api && vite build`) and the `api/tsconfig.json` split from the root one | Reasonable way to typecheck frontend and serverless functions separately before bundling. | Nothing blocking — just note you'll only have this split if you also end up on Vercel functions with a separate `api/` tree. |

### Explicitly not worth extracting

- `src/lib/aiClient.ts`, `src/types/ai.ts`, all 9 files under `src/modules/{next-action,task-list,brain-dump,...}` — single-user productivity widgets, not chat, not multi-tenant, not what you're building.
- `src/components/{Landing,FocusSelection,InsightSession,Questionnaire,Reflection,Dashboard}.tsx` — the original demo's onboarding wizard. `InsightSession.tsx` is the closest thing to a "conversation" in this codebase (a fixed 3-question flow with fade transitions and a progress bar), but it is **not a chat log** — no message list, no streaming, no arbitrary-length back-and-forth, fixed at exactly 3 turns by contract (`TOTAL_QUESTIONS = 3`, `api/_lib/actions.ts`'s `generate-question`/`generate-reflection` schemas hard-require exactly 3 history turns). At most, borrow the Cmd+Enter-to-submit convention and the fade-in transition timing; the architecture doesn't transfer to an open-ended chat surface.

---

## 3. What NOT to copy — the auth model, and why it's a different design, not a reshape

**Straight answer: this is not the same tool bent into a new shape. It's a different
auth design**, and the difference is load-bearing, not cosmetic.

### How auth actually works here

`api/_lib/auth.ts`'s `requireAuth()` calls `@clerk/backend`'s `verifyToken()` on a
bearer JWT, and — critically — **treats "no active organization" as a 403, not a
degraded pass-through** (line 79-81: `if (!orgId) throw new AuthError('No active
organization selected', 403)`). `src/App.tsx`'s `RequireOrganization` component
enforces the same thing client-side: a signed-in user with no org sees Clerk's
`<OrganizationList>` picker, not your app. Every table's RLS policy
(`migrations/0001_init.sql`) keys off `tenant_id = current_setting('app.current_tenant')`,
and `tenant_id` **is** the Clerk `orgId` — there's no local mirror table, Clerk itself
is the source of tenant identity (the migration's own comment says this explicitly).

So the whole stack — JWT verification, the 403-on-no-org gate, the RLS tenant key,
the client-side org picker, `OrganizationSwitcher`/`UserButton` in
`CockpitShell.tsx` — is built around **adults who each have an email address, who
each belong to one or more Clerk Organizations, who can self-serve password reset
through Clerk's hosted flows, and where "tenant" means "a company."**

### Why your case doesn't fit that shape

You said it precisely: teacher-provisioned pseudonymous logins, no email, no recovery
address, an adult resetting a forgotten credential for a child. None of that is "the
same primitive, configured differently" — it's the opposite of several of Clerk
Organizations' actual design assumptions:

- **No email** breaks Clerk's identity model at the root — email/username-based
  accounts, invite flows, and self-service recovery all assume a channel you can send
  a message to. A pseudonymous child identity has none.
- **Adult-resets-child's-forgotten-credential** is an administrative override
  operation on someone else's identity. Clerk Organizations' admin/member roles govern
  what an org member can do *inside a shared tenant*, not "teacher resets student's
  login" — that's closer to what you'd build with a service-role-backed admin
  endpoint than anything Clerk's org primitive gives you for free.
- **"Tenant" here presumably means "this youth program" or "this classroom," not
  "one adult-run company."** That's a much simpler, mostly-single-tenant shape (maybe
  one tenant per program/cohort) — you likely don't need multi-org-membership,
  org-switching UI, or Clerk's Organizations product surface at all.

### What actually maps

Ironically, **`api/_lib/magicLinks.ts` + `api/portal.ts` + `ClientPortal.tsx` — the
part of this repo that has *nothing* to do with Clerk — is the closer relative** to
what a pseudonymous, teacher-issued login needs: an opaque token (or, in your case,
probably a short code/PIN a teacher hands out), hashed at rest, resolved server-side
against a simple lookup table, no email round-trip anywhere in the loop, one
uniform "not valid" failure mode so you're not leaking which credential-guessing
paths are closer to correct. You'd still want *some* authenticated surface for the
instructor view (real login, presumably an adult with an email, so Clerk-or-similar
is fine there) — but the child side of this is closer to "extend the magic-link
pattern into a teacher-administered credential" than "use Clerk Organizations
differently."

**Recommendation:** treat the adult/instructor side and the child side as two
genuinely different auth problems, not one mechanism. Clerk (or any adult-oriented
auth provider) for the instructor login is a reasonable, boring choice. For the
child side, design a purpose-built pseudonymous-identity + teacher-administered-reset
flow from scratch — don't try to make Clerk Organizations do something it wasn't
built for. Flag this explicitly to whoever signs off on your data-handling design
(COPPA is the obvious US analog to this repo's HIPAA/GDPR flagging habit) before
building it, since "how a child's identity is created, authenticated, and reset"
is exactly the kind of decision this repo's own CLAUDE.md would call a
security-consideration-before-code moment.

---

## 4. The data layer

### What to copy

- **The role split**: migrations run as an owner/migration role; the app connects at
  request time as a separate, more restricted `app_user` role (`scripts/migrate.mjs`
  creates it; `api/_lib/db.ts`'s top comment explains why: `FORCE ROW LEVEL SECURITY`
  only blocks a table's *owner* from bypassing policies if the runtime connection
  genuinely isn't that owner). This is real defense-in-depth, not decoration — copy it.
- **`FORCE ROW LEVEL SECURITY`, not just `ENABLE`** (every `CREATE TABLE` block in
  `migrations/0001_init.sql` does both) — the comment there is correct that `ENABLE`
  alone silently no-ops for the owning role.
- **Session-scoped tenant context via `set_config(..., is_local=true)`**
  (`withTenantContext` in `db.ts`) rather than passing `tenant_id` as a query
  parameter on every call site — it means a policy can't be bypassed by a call site
  that forgot to filter, because the filter lives in the policy, not the query.
- **A migrations-tracking table** (`_migrations`, idempotent re-run via `IF NOT
  EXISTS` checks) instead of a migration framework dependency — genuinely simple and
  sufficient at this scale.
- **The RLS isolation test itself** (`scripts/test-rls.mjs`) as a pattern: connect as
  the restricted role the app actually uses, prove cross-tenant reads fail, run it
  after every schema change that touches isolation.

### What to do differently, given this holds children's conversation data

- **This repo's isolation boundary is one dimension (tenant)**. Yours likely needs
  at least two: tenant (the program/school) **and** individual child, with a child
  probably unable to read another child's conversation even within the same tenant —
  check `migrations/0001_init.sql`'s `dashboard_configs` policy, which already does
  exactly this two-key pattern (`tenant_id = ... AND user_id = ...`, lines 58-63) —
  that's the shape to copy for conversation rows, not the single-key `tenant_id`-only
  policy on `hats` (lines 68-73).
- **Retention and deletion need to be real features, not an afterthought.** Nothing
  in this repo models "delete this person's data on request" — it's a B2B tool where
  that isn't a live requirement yet (the CISO doc, `docs/governance/CISO_Review_and_Signoff.md`,
  flags Neon's 6-hour PITR backup window as an *accepted* risk specifically because
  "no real client data yet," per `COCKPIT_TASKS.md` task 0.7 — that reasoning will
  not hold for you on day one, since you're storing real children's conversations
  immediately). Decide your retention window and deletion path before you write the
  schema, not after.
- **Supervision/instructor-view access is itself a privileged cross-child read** —
  structurally similar to how `api/_lib/clientAccess.ts` and the deliverables
  portal model "an outside party gets scoped, logged, revocable access to specific
  records" (see `migrations/0007_client_access.sql`, `0011_portal_access_log.sql`).
  That's a much closer model for "instructor can view a specific set of children's
  chats" than anything in the Clerk/org-role code — study `portalAccessLog.ts`'s
  access-logging pattern (every read of portal data gets its own log row) and apply
  it to instructor reads of chat transcripts, given how sensitive that access is.
- **Don't reuse the `agent_runs` ledger schema or its cross-repo pointer.**
  `api/_lib/agentRuns.ts` writes to a *different app's* database
  (`AGENT_RUNS_DATABASE_URL`, explicitly "owned by the separate aixus-brain repo,"
  per that file's own header comment) — wrong trust boundary for a repo that's
  supposed to be fully separate. Build your own audit table in your own database.

---

## 5. Deployment — it's Vercel, and here's every secret location

Corrected from your brief: no Netlify config exists in this repo (confirmed via
grep across `*.ts`/`*.tsx`/`*.json`/`*.toml`, nothing found). What's actually here:

- **`vercel.json`** (3 lines) — a single SPA rewrite rule
  (`/((?!api/).*) → /index.html`), so client-side routing doesn't 404 on refresh.
  Nothing secret, nothing to change.
- **`api/*.ts` as Vercel serverless functions** — each file under `api/` (e.g.
  `api/ai.ts`, `api/projects.ts`, `api/quotes/generate.ts`) is its own function.
  `api/_lib/*` is shared code, not itself routable. `api/tsconfig.json` typechecks
  this tree separately from the frontend's `tsconfig.json`.
- **`.vercel/project.json` + `.vercel/README.txt`** — Vercel CLI's local link to
  *this specific* Vercel project/org. Already gitignored (`.gitignore` line 6:
  `.vercel`). **Don't copy this directory** — running `vercel link` fresh in your new
  repo is correct and fast; a copied `project.json` would point your new app's local
  CLI at AIXUS's Vercel project.

### Every place a secret lives — start your new repo with none of these carried over

From `.env.example` (the template) cross-checked against the actual (gitignored)
`.env.local` key names present locally:

| Variable | What it's for | Carry over? |
|---|---|---|
| `ANTHROPIC_API_KEY` | Claude API, server-side only | **No** — get a fresh key for the new app; this one is billed to AIXUS and has no reason to be shared across a consulting tool and a children's product. |
| `CLERK_SECRET_KEY`, `VITE_CLERK_PUBLISHABLE_KEY`, `CLERK_AUTHORIZED_PARTIES` | Clerk instance for *this* cockpit's adult users | **No** — and per §3, you likely want a differently-shaped auth setup for the child side regardless. |
| `DATABASE_URL`, `APP_DB_PASSWORD`, `DATABASE_URL_APP` | This cockpit's Neon database (owner + restricted-role connection) | **No** — new database, full stop; this is the one you were explicit about wanting fresh. |
| `AGENT_RUNS_DATABASE_URL` | A *third* repo's (`aixus-brain`) database connection string | **No** — this shouldn't exist in your new repo even as a concept; see §4. |
| `KV_REST_API_URL`/`TOKEN` or `UPSTASH_REDIS_REST_URL`/`TOKEN` | Upstash Redis, used for rate limiting + (legacy) share links | **No** — if you want rate limiting (you should, on a child-facing chat endpoint), provision your own Redis/KV instance. |
| `AGENTIC_OS_BASE_URL`, `AGENTIC_OS_SERVICE_TOKEN` | Shared secret to a Railway-hosted service in a fourth codebase (`aixus-agentic-os`) | **No** — has no relevance to your app at all. |
| `HUBSPOT_ACCESS_TOKEN`, `QUICKBOOKS_CLIENT_ID`/`SECRET` | AIXUS's own CRM/accounting connectors | **No** — not applicable to your app's domain. |

That's the complete list — every secret-shaped env var referenced anywhere in
`.env.example`, `api/_lib/*.ts`, and `scripts/*.mjs`. None of it should cross into
the new repo. The only things worth carrying are the *patterns* already covered in
§2/§4 (the owner-vs-app_user role split, the fail-open-vs-fail-closed distinction,
the kill switch), which are code shapes, not credentials.

One more flag: `.gitignore` here explicitly lists `client_secret.json` and
`secrets.toml` by name (added after a CISO review cycle — see `COCKPIT_TASKS.md`
task 0.7, cycle 1, risk #6) — worth carrying that specific gitignore hygiene into
the new repo's `.gitignore` from day one rather than rediscovering the same gap.

---

## 6. Things you'd regret repeating

- **Two sources of truth for "what modules/screens exist."** `moduleRegistry.ts`
  lists 9 modules nobody adds to anymore; the real app is hardwired routes in
  `CockpitShell.tsx`. If your 3-screen app ever grows a 4th, decide once whether
  you're doing manifest-driven or hardwired routes, and don't let a second pattern
  grow alongside the first "for now."
- **Rate limiting fails open on Redis errors**, by explicit design
  (`api/_lib/rateLimit.ts`'s comment: "token entropy already makes
  credential-guessing infeasible regardless of throttling"). That reasoning was
  written for a magic-link token; it does not transparently carry over to a
  chat-cost/abuse control for a child-facing AI endpoint, where a Redis outage
  silently removing your only per-user throttle is a worse failure mode (unbounded
  API spend, unbounded messages) than it is here. If you copy this file, revisit
  the fail-open decision explicitly rather than inheriting it by default.
- **A stale, uncommitted asset reference that silently degrades the UI.**
  `src/index.css` declares `@font-face` rules pointing at
  `src/assets/fonts/Jost-VariableFont_wght.ttf`, but that file was never actually
  added to the repo (confirmed via `find` — the directory doesn't exist). The brand
  font has been silently falling back to the next stack font in production, and
  `vite build` warns about it every single build without anyone treating that as a
  blocking signal (documented as a known, accepted gap in `COCKPIT_TASKS.md`'s X1
  row). Don't let a build warning like this sit "flagged but not fixed" for weeks —
  it's cheap to fix immediately and easy to forget once it's normalized as background
  noise.
- **PWA offline caching covers reads but not writes**, and that gap is *invisible
  by default* — `vite.config.ts`'s Workbox config caches five specific GET routes;
  mutations aren't matched by that cache at all, so they fail loudly offline rather
  than queuing (documented, deliberately, in X1). That's a defensible trade-off for
  "create a time entry" but think hard before accepting the equivalent trade-off for
  "send a chat message" — a silently-dropped or loudly-failed message from a
  distressed or confused 11-year-old is a worse failure mode than an adult
  re-submitting a quote.
- **A serialization footgun in Workbox config that cost real debugging time**: a
  `runtimeCaching` matcher function is serialized via `.toString()` into the
  generated service worker, so it **cannot close over a module-level constant** —
  the constant doesn't exist in the SW's runtime scope, and nothing throws, it just
  silently caches nothing. `vite.config.ts` now inlines the path array as a literal
  inside the function body specifically because of this, with a comment recording
  why. If you touch PWA caching, read that comment before you "clean up" the inline
  array back into a shared constant.
- **A single global third-party credential where multi-tenancy was assumed later.**
  `api/_lib/hubspot.ts` uses one global `HUBSPOT_ACCESS_TOKEN` for all tenants —
  fine for AIXUS's single-deployment use today, flagged in `COCKPIT_TASKS.md` task
  2.1 as needing per-tenant credentials "before the white-label product." You're
  starting as a single deployment too, so this isn't wrong to start with — just
  don't let an assumption like "one credential, one tenant" silently ride along
  into a schema decision that's expensive to unwind later, the way it was here.
- **The one-shot action→JSON AI proxy shape (`api/ai.ts`) is not a chat transcript
  model**, and recognizing that early will save you a rewrite. Nothing here
  persists conversation turns server-side, streams tokens, or resumes a session —
  every action is stateless and complete in one request/response. Your actual chat
  surface needs message history as first-class data (almost certainly a database
  table, given supervision/instructor-view requirements), not a bigger version of
  this proxy.
