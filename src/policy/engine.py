"""W8 策略引擎:YAML 加载、版本绑定、统一求值。

求值顺序(不可跳过):
  ① 注册表查禁止 → ② kill switch → ③ 环境覆盖 →
  ④ severity 动态上调 → ⑤ 限额检查 → ⑥ 返回 verdict

所有 Agent(提案 / 审批 / 执行)统一调用 evaluate(),保证权限边界一致。
"""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from src.policy import registry

_POLICY_FILE = Path(__file__).parent / "policy.yaml"


@dataclass(frozen=True)
class PolicyVerdict:
    """策略求值结果。"""

    allowed: bool
    reason: str = ""
    effective_risk_level: int = 0  # 动态上调后的实际风险等级
    requires_approval: bool = False  # 是否需要 HITL 审批


@dataclass
class PolicyConfig:
    """从 policy.yaml 加载的策略配置。"""

    version: str = "policy-v1"
    environments: dict[str, dict[str, Any]] = field(default_factory=dict)
    severity_overrides: dict[int, dict[str, Any]] = field(default_factory=dict)
    rate_limits: dict[str, int] = field(default_factory=dict)

    @property
    def max_actions_per_incident_hour(self) -> int:
        return self.rate_limits.get("max_actions_per_incident_hour", 20)

    @property
    def max_actions_global_hour(self) -> int:
        return self.rate_limits.get("max_actions_global_hour", 100)


def load_policy(path: Path | None = None) -> PolicyConfig:
    """从 YAML 文件加载策略配置。"""
    file = path or _POLICY_FILE
    raw = yaml.safe_load(file.read_text(encoding="utf-8"))
    return PolicyConfig(
        version=str(raw.get("version", "policy-v1")),
        environments=raw.get("environments") or {},
        severity_overrides={
            int(k): v for k, v in (raw.get("severity_overrides") or {}).items()
        },
        rate_limits=raw.get("rate_limits") or {},
    )


# 模块级缓存:进程内只加载一次;测试可通过 load_policy(path) 加载自定义策略
_cached: PolicyConfig | None = None


def get_policy() -> PolicyConfig:
    """获取当前策略配置(带缓存)。"""
    global _cached
    if _cached is None:
        _cached = load_policy()
    return _cached


def reset_policy_cache() -> None:
    """清除缓存(测试用)。"""
    global _cached
    _cached = None


def evaluate(
    tool_name: str,
    *,
    severity: int = 2,
    environment: str = "production",
    killed: bool = False,
    rate_limit_exceeded: bool = False,
    policy: PolicyConfig | None = None,
) -> PolicyVerdict:
    """统一策略求值。

    Args:
        tool_name: 工具名称;
        severity: 事故等级(1=SEV-1, 2=SEV-2, 3=SEV-3);
        environment: 部署环境(production / staging / development);
        killed: kill switch 是否激活(由调用方查 DB 后传入,避免引擎直接依赖 DB);
        rate_limit_exceeded: 限额是否已超(由调用方查 DB 后传入);
        policy: 策略配置(None 则用全局缓存)。
    """
    cfg = policy or get_policy()

    # ① 注册表查禁止:禁止能力不可达,直接拒绝
    if registry.is_forbidden(tool_name):
        spec = registry.lookup(tool_name)
        reason = (
            f"工具 {tool_name} 在禁止列表中"
            if spec
            else f"工具 {tool_name} 未注册(视为禁止)"
        )
        return PolicyVerdict(allowed=False, reason=reason)

    spec = registry.lookup(tool_name)
    assert spec is not None  # is_forbidden 已排除 None

    # ② kill switch:激活后所有非 L0 动作拒绝
    if killed and spec.risk_level > 0:
        return PolicyVerdict(
            allowed=False,
            reason=f"kill switch 已激活,禁止非只读动作 {tool_name}",
            effective_risk_level=spec.risk_level,
        )

    # L0 只读工具:不受 kill switch / severity / 限额影响,直接放行
    if spec.risk_level == 0:
        return PolicyVerdict(allowed=True, effective_risk_level=0)

    # ③ 环境覆盖
    env_cfg = cfg.environments.get(environment, {})
    l1_requires = env_cfg.get("l1_requires_approval", False)

    # ④ severity 动态上调
    sev_cfg = cfg.severity_overrides.get(severity, {})
    force_from = sev_cfg.get("force_approval_from", 2)

    effective_risk = spec.risk_level
    # SEV-1 时 L1 也强制审批
    requires_approval = effective_risk >= force_from
    # 生产环境 L1 也需审批
    if effective_risk == 1 and l1_requires:
        requires_approval = True

    # ⑤ 限额检查
    if rate_limit_exceeded:
        return PolicyVerdict(
            allowed=False,
            reason=f"动作限额已超,拒绝 {tool_name}",
            effective_risk_level=effective_risk,
            requires_approval=requires_approval,
        )

    # ⑥ 放行
    return PolicyVerdict(
        allowed=True,
        effective_risk_level=effective_risk,
        requires_approval=requires_approval,
    )
