-- Raised after reviewing real Falcons usage (first live cohort day): a single team
-- doing two iterative web-app-building sessions used ~75,000 tokens for about $0.25 in
-- real cost (usage_ledger) — the token-based daily budget was blocking teams well before
-- the real dollar safety net (teams.budget_cap_micros, $50 default) was anywhere close to
-- relevant. 20,000 was sized for short debugging Q&A, not a whole afternoon of building
-- and refining a web app.
--
-- Applies to both new teams (column default) and existing teams (one-time update) — no
-- per-team customization existed yet to preserve (every real team was still at the
-- original 20,000 default).

ALTER TABLE teams ALTER COLUMN session_token_budget SET DEFAULT 100000;
UPDATE teams SET session_token_budget = 100000 WHERE session_token_budget = 20000;
