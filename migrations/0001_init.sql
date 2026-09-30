-- Cohorts, teams, and admins. No row-level security here by design: the team login flow
-- has to search across all teams by team_code before it knows which team it is, so an
-- RLS policy scoped to "the current team" would make login itself impossible. These
-- tables hold no conversation content — pin_hash is an argon2 hash, not a usable secret
-- on its own — so column-level GRANTs are the right boundary here, not row policies.
-- Real sensitivity (conversation content) starts in 0002_conversations.sql, where RLS
-- earns its keep.

CREATE TABLE cohorts (
    id          uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    label       text NOT NULL,
    starts_on   date NOT NULL,
    ends_on     date NOT NULL,
    created_at  timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE teams (
    id                  uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    cohort_id           uuid NOT NULL REFERENCES cohorts (id),
    team_code           text NOT NULL UNIQUE,
    pin_hash            text NOT NULL,
    active              boolean NOT NULL DEFAULT true,
    consent_confirmed   boolean NOT NULL DEFAULT false,
    session_token_budget    integer NOT NULL DEFAULT 20000,
    budget_cap_cents        integer NOT NULL DEFAULT 5000,
    spent_cents             integer NOT NULL DEFAULT 0,
    created_at          timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX teams_cohort_id_idx ON teams (cohort_id);

CREATE TABLE admins (
    id              uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    username        text NOT NULL UNIQUE,
    password_hash   text NOT NULL,
    totp_secret     text NOT NULL,
    created_at      timestamptz NOT NULL DEFAULT now()
);

-- app_user: the team-facing chat surface. It can look itself up by team_code (login),
-- but only app_admin can create teams, reset PINs, or confirm consent.
GRANT SELECT ON teams TO app_user;
GRANT SELECT ON cohorts TO app_user;

-- app_admin: the instructor/coordinator surface, gated above by TOTP login in the app.
GRANT SELECT, INSERT, UPDATE ON teams TO app_admin;
GRANT SELECT, INSERT ON cohorts TO app_admin;
GRANT SELECT ON admins TO app_admin;
