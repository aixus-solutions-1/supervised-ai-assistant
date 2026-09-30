"""Create an admin (instructor/coordinator) account.

Deliberately a CLI script run against the owner role, not a web endpoint: app_admin only
has SELECT on the admins table (see migrations/0001_init.sql), so there is no code path in
the running app that can create an admin account. The only way in is someone with direct
database owner access running this script by hand — for two people total, that's the
right amount of ceremony, and it means a bug in the web app can never mint a new admin.

Usage: uv run python scripts/create_admin.py
Requires DATABASE_URL in the environment.
"""

from __future__ import annotations

import getpass
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import psycopg
import pyotp
import qrcode

from app.auth import encrypt_totp_secret, hash_secret


def main() -> None:
    username = input("Admin username: ").strip()
    if not username:
        print("Username cannot be empty.", file=sys.stderr)
        raise SystemExit(1)

    password = getpass.getpass("Admin password: ")
    confirm = getpass.getpass("Confirm password: ")
    if password != confirm:
        print("Passwords did not match.", file=sys.stderr)
        raise SystemExit(1)
    if len(password) < 12:
        print("Use at least 12 characters — this account can read children's conversations.", file=sys.stderr)
        raise SystemExit(1)

    totp_secret = pyotp.random_base32()
    provisioning_uri = pyotp.TOTP(totp_secret).provisioning_uri(
        name=username, issuer_name="AIXUS Youth Assistant"
    )

    password_hash = hash_secret(password)
    encrypted_totp_secret = encrypt_totp_secret(totp_secret)

    database_url = os.environ["DATABASE_URL"]
    with psycopg.connect(database_url, autocommit=True) as conn:
        existing = conn.execute(
            "SELECT 1 FROM admins WHERE username = %s", (username,)
        ).fetchone()
        if existing:
            confirm_reset = input(
                f"An admin named '{username}' already exists. Reset their password and "
                "TOTP secret? [y/N]: "
            ).strip().lower()
            if confirm_reset != "y":
                print("Aborted, nothing changed.")
                raise SystemExit(1)
            conn.execute(
                "UPDATE admins SET password_hash = %s, totp_secret = %s WHERE username = %s",
                (password_hash, encrypted_totp_secret, username),
            )
        else:
            conn.execute(
                "INSERT INTO admins (username, password_hash, totp_secret) VALUES (%s, %s, %s)",
                (username, password_hash, encrypted_totp_secret),
            )

    print(f"\nAdmin '{username}' saved.")
    print("\nScan this QR code with an authenticator app (or enter the secret manually):\n")
    qr = qrcode.QRCode(border=1)
    qr.add_data(provisioning_uri)
    qr.make()
    qr.print_ascii(invert=True)
    print(f"\nManual entry secret: {totp_secret}")
    print("This secret is shown once and not recoverable — if lost, re-run this script to reset it.\n")


if __name__ == "__main__":
    main()
