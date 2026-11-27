"""平台配置:全部可由环境变量 / .env 覆盖。"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="MAIRP_", extra="ignore")

    # 应用角色连库(权限受限:audit_log 只可读、可 insert)
    database_url: str = "postgresql+asyncpg://mairp_app:mairp_app@localhost:5433/mairp"
    # owner 角色,仅用于迁移与角色初始化
    admin_database_url: str = "postgresql+asyncpg://mairp:mairp@localhost:5433/mairp"

    app_db_user: str = "mairp_app"
    app_db_password: str = "mairp_app"

    sse_heartbeat_sec: float = 15.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
