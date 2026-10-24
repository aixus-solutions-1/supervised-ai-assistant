from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime configuration, sourced from environment variables (or .env locally).

    database_url is the owner/migration role — used only by scripts/migrate.py, never by
    the running app. database_url_app and database_url_admin are the two restricted
    runtime roles: app_user (team-facing chat surface, RLS-scoped to one team at a time)
    and app_admin (instructor/coordinator surface, cross-team reads for review, gated
    above by the app's own TOTP-authenticated admin login). See app/db.py for why two
    roles instead of one, and migrations/0002_conversations.sql for the RLS policies that
    give each role a different view of the same tables.
    """

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    database_url: str
    database_url_app: str
    database_url_admin: str
    anthropic_api_key: str = ""
    session_secret: str
    totp_encryption_key: str
    pause_all: bool = False
    disabled_actions: str = ""

    # Safety-escalation email (app/notifications.py). Plain SMTP, not a provider-specific
    # API, so either a Gmail App Password or a dedicated transactional provider's SMTP
    # credentials work with the same code — only these values change.
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    escalation_notify_emails: str = ""

    # Project folder — Railway's S3-compatible object storage holds the actual file
    # bytes; Postgres (team_files, migrations/0014) holds only metadata. See app/storage.py.
    aws_endpoint_url: str = ""
    aws_access_key_id: str = ""
    aws_secret_access_key: str = ""
    aws_s3_bucket_name: str = ""
    aws_default_region: str = ""

    @property
    def disabled_actions_set(self) -> set[str]:
        return {action.strip() for action in self.disabled_actions.split(",") if action.strip()}

    @property
    def escalation_notify_emails_list(self) -> list[str]:
        return [email.strip() for email in self.escalation_notify_emails.split(",") if email.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
