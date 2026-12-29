from pathlib import Path
from typing import Literal
from pydantic import AliasChoices, Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_CORE_DIR = Path(__file__).resolve().parent
_BACKEND_DIR = _CORE_DIR.parent.parent
_ROOT_DIR = _BACKEND_DIR.parent


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        # docker-compose passes unset variables as "", which must not shadow aliases.
        env_ignore_empty=True,
        env_file=(
            str(_BACKEND_DIR / ".env"),
            str(_ROOT_DIR / ".env"),
            str(_ROOT_DIR / "frontend" / ".env.local"),
            ".env",
            ".env.local",
        ),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = "postgresql://yatra:yatra_secret@localhost:5432/yatra_db"
    mongo_url: str = "mongodb://localhost:27017"
    mongo_db: str = "yatra_nosql"
    jwt_secret: str = "yatra-dev-jwt-secret-change-in-production"
    jwt_exp_hours: int = 24
    dev_auth_bypass: bool = False
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"
    render_external_url: str = ""
    pg_pool_timeout_secs: float = 10.0

    # OpenAI Integration (accepts OPEN_AI_API, OPENAI_API_KEY, openai_api_key)
    openai_api_key: str = Field(
        default="",
        validation_alias=AliasChoices("OPEN_AI_API", "OPENAI_API_KEY", "openai_api_key"),
    )
    openai_model: str = Field(
        default="gpt-4o-mini",
        validation_alias=AliasChoices("OPENAI_MODEL", "openai_model"),
    )

    gemini_api_key: str = ""
    gemini_model: str = "gemini-2.5-flash"
    duffel_api_key: str = ""
    liteapi_key: str = ""
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    razorpay_webhook_secret: str = ""
    serpapi_api_key: str = ""
    clerk_secret_key: str = ""
    allow_sandbox_fallback: bool = True
    # How many days ahead demo ticket slots are published; 0 turns them off.
    demo_slot_days: int = 90
    chat_invite_base_url: str = "http://localhost:5173"
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_from: str = ""
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_security: Literal["starttls", "ssl", "none"] = "starttls"

    @field_validator("openai_api_key", "gemini_api_key", "clerk_secret_key", mode="before")
    @classmethod
    def _strip_placeholder_keys(cls, v: str) -> str:
        val = str(v or "").strip()
        return "" if "placeholder" in val.lower() else val

    def get_allowed_origins(self) -> list[str]:
        origins = [o.strip().rstrip("/") for o in self.cors_origins.split(",") if o.strip()]
        ext = self.render_external_url.strip().rstrip("/")
        if ext and ext not in origins:
            origins.append(ext)
        return origins

    def get_chat_invite_base_url(self) -> str:
        base = self.chat_invite_base_url.strip().rstrip("/")
        if base == "http://localhost:5173" and self.render_external_url.strip():
            return self.render_external_url.strip().rstrip("/")
        return base


settings = Settings()
