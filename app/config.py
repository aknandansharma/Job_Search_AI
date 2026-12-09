"""Typed settings loaded from .env (pydantic-settings)."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT_DIR / "data"
LOGS_DIR = ROOT_DIR / "logs"
PROMPTS_DIR = ROOT_DIR / "prompts"

# Public career boards checked on 2026-12-08/09 to have jobs in India. Format: ats:board[=Display Name].
DEFAULT_COMPANY_BOARDS = (
    "lever:paytm,lever:meesho,lever:zeta,lever:cred=CRED,"
    "greenhouse:databricks,greenhouse:stripe,greenhouse:rubrik=Rubrik,greenhouse:gitlab=GitLab,"
    "greenhouse:hackerrank=HackerRank,greenhouse:groww,greenhouse:airbnb,greenhouse:coinbase,"
    "greenhouse:druva,ashby:atlan,ashby:notion,"
    "greenhouse:okta,greenhouse:mongodb=MongoDB,greenhouse:sigmoid,greenhouse:highradius=HighRadius,"
    "lever:hevodata=Hevo Data,greenhouse:inmobi=InMobi,ashby:supabase,greenhouse:zenoti,greenhouse:fivetran,"
    "greenhouse:elastic,ashby:snowflake,lever:mindtickle=MindTickle,ashby:airwallex,greenhouse:twilio,"
    "greenhouse:agoda,lever:nium,greenhouse:glance,ashby:clickhouse=ClickHouse,lever:fampay=FamPay,"
    "greenhouse:newrelic=New Relic,greenhouse:datadog,greenhouse:singlestore=SingleStore,"
    "greenhouse:observeai=Observe.AI,greenhouse:mixpanel,greenhouse:yugabyte=YugabyteDB,"
    "greenhouse:zscaler=Zscaler,ashby:sarvam=Sarvam AI,greenhouse:sumologic=Sumo Logic,ashby:openai=OpenAI,"
    "smartrecruiters:boschgroup=Bosch,smartrecruiters:freshworks=Freshworks,smartrecruiters:experian=Experian,"
    "smartrecruiters:westerndigital=Western Digital,smartrecruiters:swiggy=Swiggy"
)
JSEARCH_DATE_WINDOWS = {"today": 24, "3days": 72, "week": 168}  # JSearch date_posted -> max job age in hours


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ROOT_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Telegram
    telegram_bot_token: SecretStr
    allowed_chat_id: int

    # AI (OpenAI by default; any OpenAI-compatible endpoint works)
    ai_base_url: str = "https://api.openai.com/v1"
    ai_api_key: SecretStr
    ai_model: str
    ai_timeout_seconds: float = 60.0
    ai_daily_limit: int = 1000

    # Database
    mongo_uri: SecretStr
    mongo_db: str = "job_search_ai"

    # Job sources (Phase 2+)
    adzuna_app_id: str = ""
    adzuna_app_key: SecretStr = SecretStr("")
    adzuna_country: str = "in"
    # JSearch (Google for Jobs: LinkedIn, Naukri, Indeed, Glassdoor...). Needs a free RAPIDAPI_KEY.
    # The free plan has 200 requests a month; the limits below keep the bot inside it.
    jsearch_enabled: bool = True
    rapidapi_key: SecretStr = SecretStr("")
    jsearch_monthly_limit: int = 190
    jsearch_daily_limit: int = 6
    jsearch_queries_per_run: int = 1
    jsearch_date_posted: str = "3days"  # today | 3days | week
    # LinkedIn "we're hiring" posts via Tavily web search (free plan: 1,000 searches a month)
    linkedin_posts_enabled: bool = True
    tavily_api_key: SecretStr = SecretStr("")
    linkedin_posts_monthly_limit: int = 900
    linkedin_posts_daily_limit: int = 28
    job_search_interval_hours: float = 0.5  # free sources are cheap to ask; paid ones pace themselves
    job_alert_mails: bool = True  # read LinkedIn / Naukri / Hirist... job-alert emails in Gmail
    min_score: int = 40
    company_boards: str = DEFAULT_COMPANY_BOARDS
    company_boards_max_age_days: int = 7

    # Scheduled job alerts (Phase 3): nothing is sent from QUIET_HOURS_START to QUIET_HOURS_END
    quiet_hours_start: int = 23
    quiet_hours_end: int = 7

    # Gmail (Phase 4+)
    gmail_address: str = ""
    gmail_app_password: SecretStr = SecretStr("")
    mail_check_minutes: float = 15
    # Apply by email: at most this many application emails a day (protects your Gmail reputation).
    apply_daily_limit: int = 15

    # App
    log_level: str = "INFO"
    log_format: str = "text"  # text | json
    log_console: bool = True  # the macOS background service turns this off: logs/app.log is enough
    timezone: str = "Asia/Kolkata"
    # Health check (Phase 6). HEALTH_PORT=0 turns it off; Docker sets HEALTH_HOST=0.0.0.0.
    health_host: str = "127.0.0.1"
    health_port: int = 8765

    @field_validator("ai_model")
    @classmethod
    def _model_is_set(cls, value: str) -> str:
        value = value.strip()
        if not value or "<" in value:
            raise ValueError("AI_MODEL still has the placeholder; set it to a model ID your API key can use, e.g. gpt-6.2-sol")
        return value

    @field_validator("gmail_app_password", mode="before")
    @classmethod
    def _strip_app_password_spaces(cls, value: object) -> object:
        # Google shows app passwords as "abcd efgh ijkl mnop"; the real password has no spaces.
        return value.replace(" ", "") if isinstance(value, str) else value

    @field_validator("timezone")
    @classmethod
    def _valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Unknown TIMEZONE {value!r}") from exc
        return value

    @field_validator("company_boards")
    @classmethod
    def _valid_boards(cls, value: str) -> str:
        from app.sources.company_boards import parse_boards

        parse_boards(value)  # raises a clear error for a bad entry
        return value

    @field_validator("log_level")
    @classmethod
    def _upper_log_level(cls, value: str) -> str:
        return value.upper()

    @field_validator("log_format")
    @classmethod
    def _valid_log_format(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in ("text", "json"):
            raise ValueError("LOG_FORMAT must be text or json")
        return value

    @field_validator("quiet_hours_start", "quiet_hours_end")
    @classmethod
    def _valid_hour(cls, value: int) -> int:
        if not 0 <= value <= 23:
            raise ValueError("quiet hours must be whole hours from 0 to 23")
        return value

    @field_validator("job_search_interval_hours", "mail_check_minutes")
    @classmethod
    def _positive_interval(cls, value: float) -> float:
        if value <= 0:
            raise ValueError("intervals must be greater than 0")
        return value

    @field_validator("jsearch_date_posted")
    @classmethod
    def _valid_date_posted(cls, value: str) -> str:
        value = value.strip().lower()
        if value not in JSEARCH_DATE_WINDOWS:
            raise ValueError("JSEARCH_DATE_POSTED must be today, 3days or week")
        return value

    @field_validator("jsearch_monthly_limit", "jsearch_daily_limit", "jsearch_queries_per_run", "apply_daily_limit",
                     "linkedin_posts_monthly_limit", "linkedin_posts_daily_limit")
    @classmethod
    def _not_negative(cls, value: int) -> int:
        if value < 0:
            raise ValueError("limits can't be negative")
        return value

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)


    @property
    def gmail_configured(self) -> bool:
        """True once real Gmail values replace the .env.example placeholders."""
        address = self.gmail_address.strip().lower()
        password = self.gmail_app_password.get_secret_value()
        placeholder = not password or set(password) == {"x"}
        return "@" in address and address != "you@gmail.com" and not placeholder

    def secret_values(self) -> list[str]:
        """Every secret string that must never appear in logs."""
        secrets = [
            self.telegram_bot_token.get_secret_value(),
            self.ai_api_key.get_secret_value(),
            self.mongo_uri.get_secret_value(),
            self.adzuna_app_key.get_secret_value(),
            self.rapidapi_key.get_secret_value(),
            self.tavily_api_key.get_secret_value(),
            self.gmail_app_password.get_secret_value(),
        ]
        mongo_password = urlsplit(self.mongo_uri.get_secret_value()).password
        if mongo_password:
            secrets.append(mongo_password)
        return [s for s in secrets if s]


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
