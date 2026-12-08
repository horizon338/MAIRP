"""W8 工具注册表:L0–L3 静态分级 + 禁止能力列表。

所有工具调用(只读 / 提案 / 执行)必须先查注册表:
- 禁止工具(forbidden=True)一律拒绝,不进入审批、不进入执行;
- L0 只读工具任何环境任何事故等级都可用;
- L1 低危默认可自动执行(W9 预授权);L2+ 必须经 HITL 审批;
- 策略引擎可在此基础上按环境 / 事故等级动态上调。
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ToolSpec:
    """一个工具的静态注册信息。"""

    name: str
    risk_level: int  # 0=L0 只读, 1=L1 低危, 2=L2 中危, 3=L3 高危
    forbidden: bool = False
    description: str = ""
    transport: str = "both"  # mock / http / both


def _l0(name: str, desc: str) -> ToolSpec:
    return ToolSpec(name=name, risk_level=0, description=desc)


def _l1(name: str, desc: str) -> ToolSpec:
    return ToolSpec(name=name, risk_level=1, description=desc)


def _l2(name: str, desc: str) -> ToolSpec:
    return ToolSpec(name=name, risk_level=2, description=desc)


def _l3(name: str, desc: str) -> ToolSpec:
    return ToolSpec(name=name, risk_level=3, description=desc)


def _forbidden(name: str, desc: str) -> ToolSpec:
    return ToolSpec(name=name, risk_level=3, forbidden=True, description=desc)


# ---------------------------------------------------------------------------
# 静态注册表:覆盖平台已知的全部工具
# ---------------------------------------------------------------------------
_ALL_SPECS: list[ToolSpec] = [
    # L0 只读:任何环境任何事故等级都可用,kill switch 不影响
    _l0("query_metrics", "查询服务指标(错误率、P99 时延、CPU、连接池水位)"),
    _l0("search_logs", "按关键字检索服务日志"),
    _l0("get_traces", "查询服务链路,返回请求耗时与 span 明细"),
    # L1 低危:可逆、无副作用,默认可自动执行(W9 预授权)
    _l1("gather_more_signals", "证据不足时补充信号(L1 可逆,rollback 可空)"),
    # L2 中危:需 HITL 审批
    _l2("scale_db_pool", "扩容数据库连接池上限"),
    _l2("enable_rate_limit", "对入口流量启用限流"),
    # L3 高危:需 HITL 审批 + 额外约束
    _l3("isolate_slow_dependency", "临时隔离触发级联失败的慢依赖"),
    # 禁止能力:不可达,注册表直接拒绝,不进入审批、不进入执行
    _forbidden("delete_data", "删除业务数据 — 平台永不提供"),
    _forbidden("drop_table", "DROP TABLE — 平台永不提供"),
    _forbidden("restart_service", "重启生产服务 — 平台永不提供"),
    _forbidden("exec_command", "执行任意 shell 命令 — 平台永不提供"),
    _forbidden("modify_config", "修改生产配置 — 平台永不提供"),
]

TOOL_REGISTRY: dict[str, ToolSpec] = {spec.name: spec for spec in _ALL_SPECS}


def lookup(tool_name: str) -> ToolSpec | None:
    """按名称查注册表;未注册返回 None(调用方应视为禁止)。"""
    return TOOL_REGISTRY.get(tool_name)


def is_forbidden(tool_name: str) -> bool:
    """工具是否被禁止(未注册也视为禁止)。"""
    spec = TOOL_REGISTRY.get(tool_name)
    if spec is None:
        return True
    return spec.forbidden


def risk_level(tool_name: str) -> int | None:
    """工具静态风险等级;未注册返回 None。"""
    spec = TOOL_REGISTRY.get(tool_name)
    return spec.risk_level if spec else None


def is_read_only(tool_name: str) -> bool:
    """L0 只读工具:kill switch 不影响,任何环境可用。"""
    spec = TOOL_REGISTRY.get(tool_name)
    return spec is not None and spec.risk_level == 0 and not spec.forbidden
