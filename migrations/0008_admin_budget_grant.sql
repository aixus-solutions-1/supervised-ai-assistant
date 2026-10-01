-- M6: granting a team extra session budget requires creating today's conversation if
-- none exists yet (app_admin only ever had a SELECT policy on conversations) and
-- updating its session_token_budget. A privilege GRANT alone is not sufficient here:
-- conversations has FORCE ROW LEVEL SECURITY, and with no RLS policy permitting the
-- command, Postgres doesn't raise a permission error — it silently matches zero rows,
-- which is exactly the bug this migration was first written without (caught by actually
-- exercising the add-budget flow end to end, not left latent).
--
-- RLS policy controls which ROWS are visible to the command; the column-scoped GRANT
-- below controls which COLUMN can be written. Both layers are needed, and together they
-- correctly express "any row, but only this one column" — an admin action can never
-- touch tokens_used, which must only ever reflect real student-side consumption tracked
-- by app_user.

CREATE POLICY conversations_admin_insert ON conversations
    FOR INSERT TO app_admin
    WITH CHECK (true);

CREATE POLICY conversations_admin_update ON conversations
    FOR UPDATE TO app_admin
    USING (true)
    WITH CHECK (true);

GRANT INSERT ON conversations TO app_admin;
GRANT UPDATE (session_token_budget) ON conversations TO app_admin;
