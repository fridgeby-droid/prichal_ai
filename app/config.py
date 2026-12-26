from contextvars import ContextVar
active_member = ContextVar("active_member",default=None)
from functools import lru_cache
from pydantic import SecretStr, Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    telegram_bot_token: str
    telegram_allowed_user_ids: str = ""
    telegram_owner_id: int | None = Field(default=None, gt=0)
    telegram_mini_app_url: str = "https://prichal-ai.bothost.tech/miniapp"

    openai_api_key: str
    openai_default_model: str = "gpt-5.6-luna"
    voice_enabled: bool = True
    voice_transcription_model: str = "gpt-transcribe"
    voice_max_duration_seconds: int = Field(default=120, ge=1, le=120)

    saby_app_client_id: str
    saby_app_secret: str
    saby_secret_key: str
    saby_point_ids: str = ""
    saby_max_pages_per_point: int = 30

    database_url: str
    db_schema: str = "prichal_ai"
    database_ssl_mode: str = "require"
    database_ssl_ca_b64: str = ""
    database_ssl_ca_file: str = ""

    # Timeweb S3 / S3-compatible object storage.
    s3_enabled: bool = False
    s3_endpoint_url: str = "https://s3.twcstorage.ru"
    s3_region: str = "ru-1"
    s3_bucket: str = ""
    s3_access_key_id: str = ""
    s3_secret_access_key: str = ""
    s3_prefix: str = "prichal-ai/"

    auto_sync_enabled: bool = False
    auto_sync_on_start: bool = False
    sync_interval_minutes: int = 60
    sync_recent_days: int = 3
    auto_sources_enabled: bool = False
    auto_bonus_batch_size: int = 50
    auto_bonus_repair_enabled: bool = True
    auto_bonus_interval_minutes: int = 10
    auto_source_interval_hours: int = 24
    auto_prices_timeout_seconds: int = Field(default=900, ge=60, le=3600)
    ai_health_alerts: bool = False
    bonus_min_coverage_pct: float = Field(default=99, ge=0, le=100)
    max_manual_sync_days: int = 60
    sync_concurrency: int = 4
    backfill_chunk_days: int = 7

    # Причал business day: 08:00 текущего дня -> 08:00 следующего.
    business_day_start_hour: int = 8

    # DAY / NIGHT inside one business day.
    shift_day_start_hour: int = 8
    shift_night_start_hour: int = 20

    # Fallback for checks without native Saby shift.
    shift_session_gap_hours: float = 9.0
    shift_max_duration_hours: float = 16.0
    shift_auto_share: float = 0.80
    shift_ambiguous_share: float = 0.65

    # Several Saby cash shifts may belong to one paid employee work shift.
    work_shift_merge_gap_hours: float = 4.0

    core_metrics_api_key: SecretStr = SecretStr("")
    core_directory_api_key: SecretStr = SecretStr("")
    core_price_lists_api_key: SecretStr = SecretStr("")
    # Independent from retail sync: RC may publish supplier assortments.
    saby_price_list_point_ids: str = ""
    price_lists_max_pages: int = 2000
    price_lists_timeout_seconds: int = 240
    catalog_min_request_interval_seconds: float = 3.0
    catalog_sync_timeout_seconds: int = 7200

    core_schedule_sync_enabled: bool = False
    core_schedule_sync_interval_minutes: int = 30
    core_base_url: str = ""
    core_api_token: str = ""
    core_health_path: str = "/health"

    business_tz: str = "Asia/Yekaterinburg"
    port: int = 8080
    log_level: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @property
    def allowed_user_ids(self) -> set[int]:
        ids=self.configured_ids
        if active_member.get():
            ids.add(active_member.get())
        return ids

    @property
    def configured_ids(self) -> set[int]:
        result: set[int] = set()
        for item in self.telegram_allowed_user_ids.replace(";", ",").split(","):
            item = item.strip()
            if item:
                result.add(int(item))
        if self.telegram_owner_id: result.add(self.telegram_owner_id)
        return result

    @property
    def saby_points_filter(self) -> set[int]:
        result: set[int] = set()
        for item in self.saby_point_ids.replace(";", ",").split(","):
            item = item.strip()
            if item:
                result.add(int(item))
        return result


@lru_cache
def get_settings() -> Settings:
    return Settings()
