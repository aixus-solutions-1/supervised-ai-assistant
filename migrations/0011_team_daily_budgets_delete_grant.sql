-- 0010 gave team_daily_budgets a FOR ALL admin policy (covers DELETE) but only granted
-- SELECT/INSERT/UPDATE — the exact M6 lesson repeating itself: a RLS policy without the
-- matching GRANT means Postgres silently deletes zero rows with no error. Caught by
-- actually running the test suite's delete_team_data test against this new table.

GRANT DELETE ON team_daily_budgets TO app_admin;
