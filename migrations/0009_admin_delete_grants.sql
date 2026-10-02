-- M9: retention/deletion needs app_admin to actually DELETE rows. Per the M6 lesson, a
-- GRANT alone is not sufficient on a FORCE ROW LEVEL SECURITY table — it also needs a
-- matching RLS policy, or Postgres silently deletes zero rows with no error.
-- instructor_access_log, safety_escalations, and budget_overrides already have a FOR ALL
-- admin policy (so only the GRANT is needed there); conversations, messages, and
-- usage_ledger only ever had narrower policies (SELECT/INSERT/UPDATE), so those three get
-- a new FOR DELETE policy too. (usage_ledger's existing admin policy is FOR SELECT only,
-- not FOR ALL like the other audit tables — conflating the two was caught by actually
-- running the delete, which raised a foreign-key violation trying to delete the message
-- the un-deleted ledger row still referenced.)

CREATE POLICY conversations_admin_delete ON conversations
    FOR DELETE TO app_admin
    USING (true);

CREATE POLICY messages_admin_delete ON messages
    FOR DELETE TO app_admin
    USING (true);

CREATE POLICY usage_ledger_admin_delete ON usage_ledger
    FOR DELETE TO app_admin
    USING (true);

GRANT DELETE ON conversations TO app_admin;
GRANT DELETE ON messages TO app_admin;
GRANT DELETE ON usage_ledger TO app_admin;
GRANT DELETE ON instructor_access_log TO app_admin;
GRANT DELETE ON safety_escalations TO app_admin;
GRANT DELETE ON budget_overrides TO app_admin;
