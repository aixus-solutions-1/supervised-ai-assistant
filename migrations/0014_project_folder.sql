-- Project folder: a per-team store of uploaded images and documents. The actual file
-- bytes live in Railway object storage (see app/storage.py) — this table is metadata
-- only (filename, content type, size, and the opaque storage key used to fetch it back).
--
-- storage_key is a fresh uuid, never the student's original filename, so a predictable
-- key can never be guessed to reach another team's file — real access control is the app
-- layer's ownership check against this table before ever touching the bucket, same
-- pattern as every other team-scoped resource in this schema.

CREATE TABLE team_files (
    id                      uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cohort_id               uuid NOT NULL REFERENCES cohorts (id),
    team_id                 uuid NOT NULL REFERENCES teams (id),
    uploaded_in_conversation_id uuid REFERENCES conversations (id),
    filename                text NOT NULL,
    content_type            text NOT NULL,
    size_bytes              integer NOT NULL,
    storage_key             text NOT NULL UNIQUE,
    kind                    text NOT NULL CHECK (kind IN ('image', 'document')),
    moderation_flag         boolean NOT NULL DEFAULT false,
    moderation_category     text,
    created_at              timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX team_files_cohort_team_idx ON team_files (cohort_id, team_id);

ALTER TABLE team_files ENABLE ROW LEVEL SECURITY;
ALTER TABLE team_files FORCE ROW LEVEL SECURITY;

CREATE POLICY team_files_team_isolation ON team_files
    FOR ALL TO app_user
    USING (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    )
    WITH CHECK (
        cohort_id = current_setting('app.current_cohort', true)::uuid
        AND team_id = current_setting('app.current_team', true)::uuid
    );

-- Admin gets full access (not just read) — unlike other audit tables, retention needs to
-- delete team_files rows directly (see app/retention.py), and this is the one place an
-- admin-initiated deletion of a specific upload might eventually be wanted.
CREATE POLICY team_files_admin_all ON team_files
    FOR ALL TO app_admin
    USING (true)
    WITH CHECK (true);

-- Students never delete their own uploads in this version — only SELECT/INSERT.
GRANT SELECT, INSERT ON team_files TO app_user;
GRANT SELECT, INSERT, UPDATE, DELETE ON team_files TO app_admin;

-- A message can reference the one file (an image, for vision) attached when it was sent.
ALTER TABLE messages ADD COLUMN attachment_file_id uuid REFERENCES team_files (id);
