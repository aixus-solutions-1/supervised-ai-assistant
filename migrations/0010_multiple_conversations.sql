-- Multiple named chat threads per team, instead of exactly one conversation per team
-- per calendar day. The previous design conflated two separate concerns in a single
-- `conversations` row: a message thread, and the per-day token budget. Splitting them:
--
-- - `conversations` is now purely a message thread (a "chat"), identified by `title`,
--   that can receive new messages on any day, not just the day it was created.
-- - `team_daily_budgets` is the new, separate home for the thing that actually resets
--   daily and must be shared: one row per (team, calendar day), holding that day's
--   token budget and how much of it has been used *across every chat thread the team
--   touches that day* — starting a new chat for a different topic doesn't buy a team
--   more total AI spend, it just organizes their work. App code (app/conversations.py,
--   app/routers/chat.py) reads/writes this table for every budget check and increment,
--   regardless of which conversation_id a message is posted to.
--
-- No real cohort has used this system yet (DAHEI Fall 2026 Bootcamp's teams all still
-- have consent_confirmed = false), so this is a clean schema change, not a backfill —
-- same reasoning as 0005_cost_tracking_micros.sql's cents-to-micros rename.

ALTER TABLE conversations ADD COLUMN title text;

-- The "one conversation per team per calendar day" constraint no longer holds — a team
-- can now have several chat threads started on the same day.
DROP INDEX conversations_cohort_team_session_idx;

CREATE TABLE team_daily_budgets (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cohort_id               uuid NOT NULL REFERENCES cohorts (id),
    team_id                 uuid NOT NULL REFERENCES teams (id),
    usage_date              date NOT NULL,
    session_token_budget    integer NOT NULL,
    tokens_used             integer NOT NULL DEFAULT 0,
    created_at              timestamptz NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX team_daily_budgets_team_date_idx
    ON team_daily_budgets (cohort_id, team_id, usage_date);

ALTER TABLE team_daily_budgets ENABLE ROW LEVEL SECURITY;
ALTER TABLE team_daily_budgets FORCE ROW LEVEL SECURITY;

CREATE POLICY team_daily_budgets_team_isolation ON team_daily_budgets
    FOR ALL TO app_user
    USING (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    )
    WITH CHECK (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    );

-- Admin needs to both read (dashboard) and write (the "add budget" override action) this
-- table, same FOR ALL pattern as the other admin-managed audit tables.
CREATE POLICY team_daily_budgets_admin_all ON team_daily_budgets
    FOR ALL TO app_admin
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT, UPDATE ON team_daily_budgets TO app_user;
GRANT SELECT, INSERT, UPDATE ON team_daily_budgets TO app_admin;

-- budget_overrides now targets the shared daily budget row it actually bumps, not a
-- single conversation's budget column (that column still exists on `conversations` for
-- historical/display purposes only — see app/conversations.py — but is no longer the
-- gating value). Zero rows exist yet in either environment, so this is a clean
-- column swap, not a backfill.
ALTER TABLE budget_overrides DROP COLUMN conversation_id;
ALTER TABLE budget_overrides ADD COLUMN team_daily_budget_id uuid NOT NULL
    REFERENCES team_daily_budgets (id);
