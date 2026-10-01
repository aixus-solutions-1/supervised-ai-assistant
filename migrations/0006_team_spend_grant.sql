-- Discovered building the chat flow (M5): after every message, the app needs to
-- increment the team's own cumulative spend counter — but migration 0001 deliberately
-- gave app_user only SELECT on teams, so it can't tamper with its own PIN hash,
-- consent flag, or budget cap via a compromised request. A blanket UPDATE grant would
-- reopen exactly that hole. Postgres column-level privileges let both things be true at
-- once: app_user can increment spent_micros and nothing else on this table.
GRANT UPDATE (spent_micros) ON teams TO app_user;
