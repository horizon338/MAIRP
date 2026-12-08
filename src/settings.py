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

    # 远程模型(OpenAI 兼容):off 时全部走确定性规则,CI/单测不出网
    llm_mode: str = "off"  # off / remote
    llm_provider: str = "siliconflow"  # siliconflow / zhipu / 自定义(base_url)
    llm_base_url: str | None = None
    llm_api_key: str | None = None
    # 按 provider 分开保存密钥,切换服务商不用改密钥
    llm_siliconflow_api_key: str | None = None
    llm_deepseek_api_key: str | None = None
    llm_zhipu_api_key: str | None = None
    llm_model: str | None = None
    llm_temperature: float = 0.0
    llm_timeout_sec: float = 60.0
    llm_max_tokens: int = 2000

    # LangGraph checkpoint(psycopg 驱动,需与 SQLAlchemy 的 +asyncpg 串区分)
    checkpoint_database_url: str = "postgresql://mairp_app:mairp_app@localhost:5433/mairp"
    checkpoint_admin_database_url: str = "postgresql://mairp:mairp@localhost:5433/mairp"
    checkpoint_schema: str = "langgraph"

    sse_heartbeat_sec: float = 15.0

    # Supervisor 编排约束(W5):轮次超限 / 置信度不足即升级人工
    eval_max_rounds: int = 8
    supervisor_confidence_threshold: float = 0.6

    # W6 上下文治理:每 Agent 每轮预算 / 每事故全局预算(token)
    # 每轮超限由 briefer 压缩简报;全局超限由 Supervisor 强制 escalate 转人工
    llm_round_token_budget: int = 8000
    llm_incident_token_budget: int = 80000

    # W7 HITL:审批超时自动驳回、后台扫描间隔、值班人(mock IM 收件人)
    approval_timeout_sec: float = 900.0
    approval_sweep_interval_sec: float = 5.0
    oncall_recipient: str = "oncall"

    # W8 权限边界:kill switch / 动作限额 / MCP 传输模式
    policy_environment: str = "production"  # production / staging / development
    policy_max_actions_per_incident_hour: int = 20
    policy_max_actions_global_hour: int = 100
    mcp_mode: str = "mock"  # mock / http
    mcp_http_url: str | None = None


@lru_cache
def get_settings() -> Settings:
    return Settings()
