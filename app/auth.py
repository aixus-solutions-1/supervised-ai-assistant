"""Password hashing, TOTP verification, and TOTP-secret encryption.

TOTP secrets are encrypted at rest (Fernet, TOTP_ENCRYPTION_KEY) even though they live in
a table only app_admin can reach. Reasoning: a password hash is safe to leak because it's
one-way, but a TOTP secret is a reversible shared secret by design — if the database is
ever exfiltrated, a plaintext secret lets an attacker generate valid 2FA codes forever,
defeating the entire reason 2FA exists on the one login that can read children's
conversations. Argon2 hashes for team PINs and admin passwords need no such extra layer;
they're one-way already.
"""

from __future__ import annotations

import pyotp
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from cryptography.fernet import Fernet, InvalidToken

from app.config import get_settings

_hasher = PasswordHasher()


def hash_secret(secret: str) -> str:
    """Hash a password or team PIN. Argon2id, one-way — used for both, since both are
    just "a thing someone types to prove who they are," not different in kind.
    """
    return _hasher.hash(secret)


def verify_secret(secret: str, stored_hash: str) -> bool:
    try:
        _hasher.verify(stored_hash, secret)
        return True
    except VerifyMismatchError:
        return False


def _fernet() -> Fernet:
    return Fernet(get_settings().totp_encryption_key.encode("utf-8"))


def encrypt_totp_secret(raw_secret: str) -> str:
    return _fernet().encrypt(raw_secret.encode("utf-8")).decode("utf-8")


def decrypt_totp_secret(encrypted_secret: str) -> str | None:
    try:
        return _fernet().decrypt(encrypted_secret.encode("utf-8")).decode("utf-8")
    except InvalidToken:
        return None


def verify_totp_code(encrypted_secret: str, code: str) -> bool:
    raw_secret = decrypt_totp_secret(encrypted_secret)
    if raw_secret is None:
        return False
    return pyotp.TOTP(raw_secret).verify(code, valid_window=1)
