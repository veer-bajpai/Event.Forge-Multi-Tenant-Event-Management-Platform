from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str = "sqlite:///./eventforge.db"
    redis_url: str | None = None  # e.g. redis://localhost:6379/0 ; falls back to in-memory cache
    secret_key: str = "dev-secret-change-me-please-32-bytes-min"
    access_token_minutes: int = 15
    refresh_token_days: int = 14
    webhook_secret: str = "whsec_dev_secret"
    payment_mode: str = "demo"  # "demo" (simulated) | "razorpay" (real gateway, test or live keys)
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    # outgoing email: leave smtp_host empty to just log emails (any free SMTP works: Gmail app password, Brevo, Mailtrap)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    mail_from: str = "EventForge <no-reply@eventforge.local>"
    public_base_url: str = "http://localhost:8000"
    lookup_rate_limit: int = 30  # public ticket lookups per minute per IP
    cors_origins: str = "*"
    login_rate_limit: int = 10  # attempts per minute per (ip,email)
    public_cache_ttl: int = 30


@lru_cache
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
