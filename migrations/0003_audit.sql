-- Audit and safety tables. Same two-key (cohort_id, team_id) pattern as 0002 for
-- consistency, even though team_id alone already uniquely determines a team's cohort —
-- the redundant check is intentional defense-in-depth: a bug that sets team_id correctly
-- but cohort_id incorrectly fails closed (access denied) rather than silently succeeding
-- on team_id alone.

CREATE TABLE usage_ledger (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cohort_id   uuid NOT NULL REFERENCES cohorts (id),
    team_id     uuid NOT NULL REFERENCES teams (id),
    message_id  uuid NOT NULL REFERENCES messages (id),
    cost_cents  integer NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX usage_ledger_cohort_team_idx ON usage_ledger (cohort_id, team_id);

ALTER TABLE usage_ledger ENABLE ROW LEVEL SECURITY;
ALTER TABLE usage_ledger FORCE ROW LEVEL SECURITY;

CREATE POLICY usage_ledger_team_isolation ON usage_ledger
    FOR ALL TO app_user
    USING (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    )
    WITH CHECK (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    );

CREATE POLICY usage_ledger_admin_read ON usage_ledger
    FOR SELECT TO app_admin
    USING (true);

GRANT SELECT, INSERT ON usage_ledger TO app_user;
GRANT SELECT ON usage_ledger TO app_admin;

-- Instructor access log — written and read only by app_admin. app_user gets no grant at
-- all here (not even via RLS), since students have no legitimate reason to touch this
-- table under any circumstance.
CREATE TABLE instructor_access_log (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    admin_id            uuid NOT NULL REFERENCES admins (id),
    conversation_id     uuid NOT NULL REFERENCES conversations (id),
    accessed_at         timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE instructor_access_log ENABLE ROW LEVEL SECURITY;
ALTER TABLE instructor_access_log FORCE ROW LEVEL SECURITY;

CREATE POLICY instructor_access_log_admin_only ON instructor_access_log
    FOR ALL TO app_admin
    USING (true)
    WITH CHECK (true);

GRANT SELECT, INSERT ON instructor_access_log TO app_admin;

-- Safety escalations — the real-time high-severity fast-path (self-harm, abuse
-- disclosure), distinct from the routine moderation_flag on messages so it can't get lost
-- in async review. app_user may only INSERT (create an escalation when its own message
-- trips a high-severity category) — never SELECT or UPDATE; the escalation is for the
-- instructor, not the student who triggered it.
CREATE TABLE safety_escalations (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cohort_id           uuid NOT NULL REFERENCES cohorts (id),
    team_id             uuid NOT NULL REFERENCES teams (id),
    message_id          uuid NOT NULL REFERENCES messages (id),
    category            text NOT NULL,
    notified_at         timestamptz,
    acknowledged_by     uuid REFERENCES admins (id),
    acknowledged_at     timestamptz,
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX safety_escalations_cohort_team_idx ON safety_escalations (cohort_id, team_id);

ALTER TABLE safety_escalations ENABLE ROW LEVEL SECURITY;
ALTER TABLE safety_escalations FORCE ROW LEVEL SECURITY;

CREATE POLICY safety_escalations_team_insert ON safety_escalations
    FOR INSERT TO app_user
    WITH CHECK (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    );

CREATE POLICY safety_escalations_admin_all ON safety_escalations
    FOR ALL TO app_admin
    USING (true)
    WITH CHECK (true);

GRANT INSERT ON safety_escalations TO app_user;
GRANT SELECT, UPDATE ON safety_escalations TO app_admin;

-- Budget overrides — only an admin can grant a team more session budget; the team can see
-- that it happened (SELECT, scoped to its own rows) but never write here itself.
CREATE TABLE budget_overrides (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cohort_id           uuid NOT NULL REFERENCES cohorts (id),
    team_id             uuid NOT NULL REFERENCES teams (id),
    conversation_id     uuid NOT NULL REFERENCES conversations (id),
    admin_id            uuid NOT NULL REFERENCES admins (id),
    tokens_added        integer NOT NULL,
    reason              text,
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX budget_overrides_cohort_team_idx ON budget_overrides (cohort_id, team_id);

ALTER TABLE budget_overrides ENABLE ROW LEVEL SECURITY;
ALTER TABLE budget_overrides FORCE ROW LEVEL SECURITY;

CREATE POLICY budget_overrides_team_read ON budget_overrides
    FOR SELECT TO app_user
    USING (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    );

CREATE POLICY budget_overrides_admin_all ON budget_overrides
    FOR ALL TO app_admin
    USING (true)
    WITH CHECK (true);

GRANT SELECT ON budget_overrides TO app_user;
GRANT SELECT, INSERT ON budget_overrides TO app_admin;
