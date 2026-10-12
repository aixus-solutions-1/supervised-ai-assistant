-- conversations.session_token_budget was NOT NULL with no default from the original
-- one-conversation-per-day design, where every conversation *was* a budget period. Now
-- that budget lives on team_daily_budgets (0010) and this column is purely a legacy
-- per-thread display stat (see app/conversations.py, admin's transcript list), a brand
-- new chat thread has no natural value to put here. Caught by actually creating a new
-- conversation through the app, not by reading the schema.

ALTER TABLE conversations ALTER COLUMN session_token_budget DROP NOT NULL;
