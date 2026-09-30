"""Unit tests for password/PIN hashing and TOTP secret encryption — no database needed."""

import pyotp

from app.auth import (
    decrypt_totp_secret,
    encrypt_totp_secret,
    hash_secret,
    verify_secret,
    verify_totp_code,
)


def test_hash_and_verify_roundtrip():
    stored = hash_secret("correct horse battery staple")
    assert verify_secret("correct horse battery staple", stored)
    assert not verify_secret("wrong guess", stored)


def test_hash_is_not_plaintext():
    stored = hash_secret("4134")
    assert stored != "4134"


def test_totp_secret_encrypt_decrypt_roundtrip():
    raw_secret = pyotp.random_base32()
    encrypted = encrypt_totp_secret(raw_secret)
    assert encrypted != raw_secret
    assert decrypt_totp_secret(encrypted) == raw_secret


def test_verify_totp_code_accepts_current_code():
    raw_secret = pyotp.random_base32()
    encrypted = encrypt_totp_secret(raw_secret)
    current_code = pyotp.TOTP(raw_secret).now()
    assert verify_totp_code(encrypted, current_code)


def test_verify_totp_code_rejects_wrong_code():
    raw_secret = pyotp.random_base32()
    encrypted = encrypt_totp_secret(raw_secret)
    assert not verify_totp_code(encrypted, "000000")
