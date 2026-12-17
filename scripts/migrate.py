"""Migration runner — Python port of the cockpit's scripts/migrate.mjs pattern
(see the internal cockpit review). Run as the owner role (DATABASE_URL).

Creates the two restricted runtime roles (app_user, app_admin) *before* applying schema
migrations — 0002/0003's `CREATE POLICY ... TO app_user/app_admin` statements require
those roles to already exist, which is why role creation happens first here rather than
after, as in the cockpit's original ordering (which only ever needed one runtime role).

Migrations are tracked in `_migrations` so re-runs are idempotent — same pattern as the
cockpit, no migration framework dependency.

Usage: uv run python scripts/migrate.py
Requires DATABASE_URL, APP_DB_PASSWORD, ADMIN_DB_PASSWORD in the environment.
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg
from psycopg import sql

MIGRATIONS_DIR = Path(__file__).resolve().parent.parent / "migrations"


def ensure_role(conn: psycopg.Connection, role: str, password: str, dbname: str) -> None:
    # CREATE/ALTER ROLE's PASSWORD clause is parsed at statement-parse time and cannot take
    # a bind parameter ($1) — sql.Literal() safely quotes the value inline instead.
    exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
    if exists:
        conn.execute(
            sql.SQL("ALTER ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        print(f"  role {role} already exists, password refreshed")
    else:
        conn.execute(
            sql.SQL("CREATE ROLE {} WITH LOGIN PASSWORD {}").format(
                sql.Identifier(role), sql.Literal(password)
            )
        )
        print(f"  created role {role}")

    conn.execute(
        sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(
            sql.Identifier(dbname), sql.Identifier(role)
        )
    )
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(sql.Identifier(role)))


def ensure_migrations_table(conn: psycopg.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS _migrations (
            filename    text PRIMARY KEY,
            applied_at  timestamptz NOT NULL DEFAULT now()
        )
        """
    )


def applied_migrations(conn: psycopg.Connection) -> set[str]:
    rows = conn.execute("SELECT filename FROM _migrations").fetchall()
    return {row[0] for row in rows}


def main() -> None:
    database_url = os.environ["DATABASE_URL"]
    app_password = os.environ["APP_DB_PASSWORD"]
    admin_password = os.environ["ADMIN_DB_PASSWORD"]

    with psycopg.connect(database_url, autocommit=True) as conn:
        dbname = conn.execute("SELECT current_database()").fetchone()[0]

        print("Ensuring runtime roles exist...")
        ensure_role(conn, "app_user", app_password, dbname)
        ensure_role(conn, "app_admin", admin_password, dbname)

        ensure_migrations_table(conn)
        already_applied = applied_migrations(conn)

        migration_files = sorted(MIGRATIONS_DIR.glob("*.sql"))
        if not migration_files:
            print(f"No migration files found in {MIGRATIONS_DIR}")
            return

        for path in migration_files:
            if path.name in already_applied:
                print(f"  skip {path.name} (already applied)")
                continue

            print(f"  applying {path.name}...")
            migration_sql = path.read_text()
            with conn.transaction():
                conn.execute(migration_sql)
                conn.execute("INSERT INTO _migrations (filename) VALUES (%s)", (path.name,))
            print(f"  applied {path.name}")

    print("Done.")


if __name__ == "__main__":
    main()
