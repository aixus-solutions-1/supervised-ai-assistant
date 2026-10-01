-- Switch cost tracking from integer cents to integer micro-dollars (1 USD = 1,000,000
-- micros). At Sonnet 5 pricing ($2/$10 per 1M input/output tokens), a single chat
-- message often costs a fraction of a cent — storing in whole cents would round nearly
-- every message's cost to zero, silently defeating the cumulative safety cap this column
-- exists for. Micros give exact integer math at the per-token rate (2 micros/input
-- token, 10 micros/output token for Sonnet 5 — see app/pricing.py) with no rounding
-- error at all. No real cohort data exists yet, so this is a clean rename+retype, not a
-- backfill.

ALTER TABLE teams RENAME COLUMN budget_cap_cents TO budget_cap_micros;
ALTER TABLE teams ALTER COLUMN budget_cap_micros TYPE bigint;
ALTER TABLE teams ALTER COLUMN budget_cap_micros SET DEFAULT 50000000; -- $50.00 cumulative safety cap

ALTER TABLE teams RENAME COLUMN spent_cents TO spent_micros;
ALTER TABLE teams ALTER COLUMN spent_micros TYPE bigint;

ALTER TABLE usage_ledger RENAME COLUMN cost_cents TO cost_micros;
ALTER TABLE usage_ledger ALTER COLUMN cost_micros TYPE bigint;

-- One conversation per team per calendar day (session_label), not an arbitrary number —
-- the chat flow finds-or-creates by this key, and this constraint makes a race between
-- two concurrent requests (e.g. a double-submitted first message) resolve safely via
-- INSERT ... ON CONFLICT DO NOTHING rather than creating a duplicate conversation.
CREATE UNIQUE INDEX conversations_cohort_team_session_idx
    ON conversations (cohort_id, team_id, session_label);
