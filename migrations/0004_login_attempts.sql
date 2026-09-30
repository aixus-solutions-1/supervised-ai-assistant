-- Login attempt tracking for lockout, persisted rather than in-memory so a redeploy can't
-- reset an attacker's lockout window. No RLS: attempt metadata (identifier, scope,
-- timestamp) carries no conversation content, so there's nothing here that needs isolating
-- between roles — both app_user (team login) and app_admin (admin login) write to it.

CREATE TABLE login_attempts (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    scope       text NOT NULL CHECK (scope IN ('team', 'admin')),
    identifier  text NOT NULL,
    succeeded   boolean NOT NULL,
    attempted_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX login_attempts_scope_identifier_idx ON login_attempts (scope, identifier, attempted_at);

-- DELETE is needed too: a successful login clears that identifier's recent failed
-- attempts (see app/rate_limit.py record_attempt) so a legitimate user who mistyped a
-- few times isn't left one attempt away from lockout next time.
GRANT SELECT, INSERT, DELETE ON login_attempts TO app_user;
GRANT SELECT, INSERT, DELETE ON login_attempts TO app_admin;
