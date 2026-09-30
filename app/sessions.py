"""Signed session cookies for two independent identity domains: admin (instructor/
coordinator) and team (students). Two separate cookies with different salts on the same
underlying secret — not one shared session — so a team cookie can never be replayed as an
admin cookie even though they're signed with the same SESSION_SECRET.

Signed, not encrypted: the payload (an id, not conversation content) doesn't need
confidentiality, only tamper-evidence — a student must not be able to forge "I am admin"
by hand-editing a cookie.
"""

from __future__ import annotations

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

from app.config import get_settings

ADMIN_COOKIE_NAME = "admin_session"
ADMIN_COOKIE_MAX_AGE = 60 * 60 * 4  # 4 hours

TEAM_COOKIE_NAME = "team_session"
TEAM_COOKIE_MAX_AGE = 60 * 60 * 3  # long enough for one 2-hour Saturday session


def _serializer(salt: str) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(get_settings().session_secret, salt=salt)


def create_admin_cookie(admin_id: str) -> str:
    return _serializer("admin").dumps({"admin_id": admin_id})


def read_admin_cookie(value: str) -> dict | None:
    try:
        return _serializer("admin").loads(value, max_age=ADMIN_COOKIE_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None


def create_team_cookie(cohort_id: str, team_id: str) -> str:
    return _serializer("team").dumps({"cohort_id": cohort_id, "team_id": team_id})


def read_team_cookie(value: str) -> dict | None:
    try:
        return _serializer("team").loads(value, max_age=TEAM_COOKIE_MAX_AGE)
    except (BadSignature, SignatureExpired):
        return None
