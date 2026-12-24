"""Application configuration loaded from environment variables."""

from functools import lru_cache

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DEV_JWT_SECRET_KEY = "dev-only-insecure-secret-key-change-in-production-32chars"


class Settings(BaseSettings):
    """Runtime settings for the scholarly journal backend."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Scholarly Journal Publishing Backend"
    app_version: str = "0.1.0"
    environment: str = "development"

    database_url: str = "sqlite:///./journal.db"

    jwt_secret_key: str = DEFAULT_DEV_JWT_SECRET_KEY
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 30
    refresh_token_expire_days: int = 7
    password_reset_token_expire_minutes: int = 30
    email_verification_token_expire_hours: int = 24
    require_email_verification: bool = False

    rate_limit_enabled: bool = True
    rate_limit_window_seconds: int = 60
    rate_limit_login_max_requests: int = 30
    rate_limit_register_max_requests: int = 30
    rate_limit_password_reset_max_requests: int = 5
    rate_limit_password_reset_confirm_max_requests: int = 30
    rate_limit_email_verification_resend_max_requests: int = 5
    rate_limit_email_verification_confirm_max_requests: int = 30
    rate_limit_trusted_proxies: str = ""

    cors_origins: str = (
        "http://localhost:3000,"
        "http://localhost:5173,"
        "http://127.0.0.1:3000,"
        "http://127.0.0.1:5173"
    )

    storage_dir: str = "./storage"
    max_upload_size_bytes: int = 20 * 1024 * 1024

    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    smtp_from_email: str = "noreply@journal-platform.org"
    smtp_use_tls: bool = True
    smtp_timeout_seconds: float = 10.0

    orcid_lookup_enabled: bool = False
    orcid_api_base_url: str = "https://pub.orcid.org/v3.0"
    orcid_timeout_seconds: float = 10.0

    crossref_lookup_enabled: bool = False
    crossref_api_base_url: str = "https://api.crossref.org/works"
    crossref_timeout_seconds: float = 5.0

    automation_sweep_interval_seconds: int = 300

    def validate_runtime_security(self) -> None:
        """Fail fast if production starts with an empty or default development JWT secret."""
        if self.environment.strip().lower() != "production":
            return
        secret = self.jwt_secret_key.strip()
        if not secret or secret == DEFAULT_DEV_JWT_SECRET_KEY:
            raise ValueError(
                "Refusing to start in production without a custom non-default JWT_SECRET_KEY. "
                "Set JWT_SECRET_KEY to a strong, unique secret."
            )

    @model_validator(mode="after")
    def _check_runtime_security(self) -> "Settings":
        self.validate_runtime_security()
        return self

    @property
    def cors_origin_list(self) -> list[str]:
        """Return parsed, non-empty CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def rate_limit_trusted_proxy_set(self) -> frozenset[str]:
        """Return parsed, non-empty trusted reverse-proxy host IPs for X-Forwarded-For."""
        return frozenset(
            proxy.strip()
            for proxy in self.rate_limit_trusted_proxies.split(",")
            if proxy.strip()
        )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()