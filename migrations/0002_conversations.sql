-- Conversation content — the actual sensitive data. Two-key RLS (cohort_id AND team_id),
-- not the single-key tenant-only pattern — see the internal cockpit review: one team must not be
-- able to read another team's rows even within the same cohort. cohort_id/team_id are
-- denormalized onto both tables (not just joined from conversations) because RLS policies
-- need the key columns on the row itself to evaluate cheaply and simply.
--
-- FORCE ROW LEVEL SECURITY, not just ENABLE — ENABLE alone silently no-ops for the table's
-- owning role. The owner role (used only by scripts/migrate.py) must never be the runtime
-- connection, which is exactly what the app_user/app_admin role split guarantees.

CREATE TABLE conversations (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cohort_id               uuid NOT NULL REFERENCES cohorts (id),
    team_id                 uuid NOT NULL REFERENCES teams (id),
    session_label           text NOT NULL,
    status                  text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'closed')),
    session_token_budget    integer NOT NULL,
    tokens_used             integer NOT NULL DEFAULT 0,
    started_at              timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX conversations_cohort_team_idx ON conversations (cohort_id, team_id);

ALTER TABLE conversations ENABLE ROW LEVEL SECURITY;
ALTER TABLE conversations FORCE ROW LEVEL SECURITY;

CREATE POLICY conversations_team_isolation ON conversations
    FOR ALL TO app_user
    USING (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    )
    WITH CHECK (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    );

-- Cross-team read for the instructor/coordinator review surface — SELECT only, admin
-- never writes into a team's conversation. Gated above by the app's own TOTP-authenticated
-- admin login, and every read of this policy's rows should be paired with an
-- instructor_access_log insert at the application layer (see 0003_audit.sql).
CREATE POLICY conversations_admin_read ON conversations
    FOR SELECT TO app_admin
    USING (true);

GRANT SELECT, INSERT, UPDATE ON conversations TO app_user;
GRANT SELECT ON conversations TO app_admin;

CREATE TABLE messages (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id     uuid NOT NULL REFERENCES conversations (id),
    cohort_id           uuid NOT NULL REFERENCES cohorts (id),
    team_id             uuid NOT NULL REFERENCES teams (id),
    role                text NOT NULL CHECK (role IN ('user', 'assistant', 'system')),
    content             text NOT NULL,
    input_tokens        integer,
    output_tokens       integer,
    moderation_flag     boolean NOT NULL DEFAULT false,
    moderation_category text,
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX messages_conversation_id_idx ON messages (conversation_id);
CREATE INDEX messages_cohort_team_idx ON messages (cohort_id, team_id);

ALTER TABLE messages ENABLE ROW LEVEL SECURITY;
ALTER TABLE messages FORCE ROW LEVEL SECURITY;

CREATE POLICY messages_team_isolation ON messages
    FOR ALL TO app_user
    USING (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    )
    WITH CHECK (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    );

CREATE POLICY messages_admin_read ON messages
    FOR SELECT TO app_admin
    USING (true);

GRANT SELECT, INSERT ON messages TO app_user;
GRANT SELECT ON messages TO app_admin;
