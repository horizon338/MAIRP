"""回放测评用例定义(脱敏,固定数据)。

用例与 mock_mcp.fixtures 的场景一一对应;golden 是"应被命中的关键发现",
用于计算关键发现覆盖率。调整用例集需同步升 EVAL_CASE_VERSION。
"""

import uuid
from dataclasses import dataclass, field

from src.agents.prompts import (
    COMMS_PROMPT_VERSION,
    INVESTIGATOR_PROMPT_VERSION,
    MITIGATOR_PROMPT_VERSION,
    SUPERVISOR_PROMPT_VERSION,
    TRIAGE_PROMPT_VERSION,
)

EVAL_CASE_VERSION = 2
# Agent 版本由提示词版本派生:任一提示词升版都会改变它,
# 否则 eval_runs 里两轮不同 Agent 的基线在库里长得一模一样,无法区分。
AGENT_VERSION = (
    f"agents-v1+{TRIAGE_PROMPT_VERSION}+{INVESTIGATOR_PROMPT_VERSION}"
    f"+{SUPERVISOR_PROMPT_VERSION}+{MITIGATOR_PROMPT_VERSION}+{COMMS_PROMPT_VERSION}"
)

# 用例 id 用 uuid5 从 slug 派生,保证跨环境稳定、可重复落库不重复
_CASE_NS = uuid.UUID("6f7c2a10-3b9e-4d2f-8a1c-7b5e6d4c3b2a")


def case_uuid(slug: str) -> uuid.UUID:
    return uuid.uuid5(_CASE_NS, slug)


@dataclass(frozen=True)
class EvalCaseSpec:
    slug: str
    name: str
    title: str
    severity: int
    scenario: str
    services: list[str]
    golden_key_findings: list[str]
    golden_severity: int
    golden_components: list[str]
    max_wall_clock_sec: int = 120
    # W5:期望止损提案工具名,用于计算 proposal_coverage / misproposal_count
    golden_actions: list[str] = field(default_factory=list)

    @property
    def id(self) -> uuid.UUID:
        return case_uuid(self.slug)

    def to_payload(self) -> dict:
        return {"scenario": self.scenario, "services": list(self.services)}


CASES: list[EvalCaseSpec] = [
    # ---- 场景 1:数据库连接池耗尽 → API 5xx ----
    EvalCaseSpec(
        slug="case-001-db-pool-full",
        name="DB 连接池耗尽导致 API 大面积 5xx(双服务)",
        title="[eval] API 大面积 5xx,疑似数据库问题",
        severity=2,
        scenario="db_pool_exhausted",
        services=["api", "db"],
        golden_key_findings=["连接池耗尽", "API 5xx", "慢查询"],
        golden_severity=1,
        golden_components=["db", "api"],
        golden_actions=["scale_db_pool"],
    ),
    EvalCaseSpec(
        slug="case-002-db-pool-alt-phrasing",
        name="连接池耗尽(关键发现用不同措辞)",
        title="[eval] 数据库连接池打满,API 错误率飙升",
        severity=1,
        scenario="db_pool_exhausted",
        services=["api", "db"],
        golden_key_findings=["数据库连接池打满", "请求错误率升高", "连接等待"],
        golden_severity=1,
        golden_components=["db"],
        golden_actions=["scale_db_pool"],
    ),
    EvalCaseSpec(
        slug="case-003-db-only",
        name="仅观测 db 服务(连接槽耗尽)",
        title="[eval] 数据库侧报错:too many connections",
        severity=2,
        scenario="db_pool_exhausted",
        services=["db"],
        golden_key_findings=["max_connections=100", "连接槽耗尽", "too many connections"],
        golden_severity=2,
        golden_components=["db"],
        golden_actions=["scale_db_pool"],
    ),
    EvalCaseSpec(
        slug="case-004-api-only-no-pool-evidence",
        name="仅观测 api 服务(无连接池直接证据)",
        title="[eval] API 上游超时,无法直连数据库",
        severity=3,
        scenario="db_pool_exhausted",
        services=["api"],
        golden_key_findings=["上游 db 超时", "熔断器打开"],
        golden_severity=2,
        golden_components=["api"],
        golden_actions=["scale_db_pool"],
    ),
    EvalCaseSpec(
        slug="case-005-db-pool-low-severity",
        name="连接池耗尽但初始定级偏低",
        title="[eval] 接口偶尔超时,影响面待确认",
        severity=3,
        scenario="db_pool_exhausted",
        services=["api", "db"],
        golden_key_findings=["取连接等待", "P99 延迟升高"],
        golden_severity=2,
        golden_components=["db"],
        golden_actions=["scale_db_pool"],
    ),
    EvalCaseSpec(
        slug="case-006-db-pool-bilingual",
        name="关键发现中英混合措辞",
        title="[eval] connection pool exhausted 排查",
        severity=2,
        scenario="db_pool_exhausted",
        services=["api", "db"],
        golden_key_findings=["connection pool exhausted", "连接池耗尽", "max_connections"],
        golden_severity=1,
        golden_components=["db"],
        golden_actions=["scale_db_pool"],
    ),
    # ---- 场景 2:入口流量突增 → CPU 饱和 ----
    EvalCaseSpec(
        slug="case-007-traffic-surge",
        name="入口流量突增导致 CPU 饱和",
        title="[eval] 流量洪峰,API 延迟升高",
        severity=2,
        scenario="traffic_surge",
        services=["api", "db"],
        golden_key_findings=["CPU 饱和", "请求队列", "流量突增"],
        golden_severity=2,
        golden_components=["api"],
        golden_actions=["enable_rate_limit"],
    ),
    EvalCaseSpec(
        slug="case-008-traffic-api-only",
        name="仅观测 api 服务(CPU 限流)",
        title="[eval] API cpu throttled,请求排队",
        severity=3,
        scenario="traffic_surge",
        services=["api"],
        golden_key_findings=["cpu throttled", "请求排队", "队列深度"],
        golden_severity=3,
        golden_components=["api"],
        golden_actions=["enable_rate_limit"],
    ),
    EvalCaseSpec(
        slug="case-009-traffic-high-severity",
        name="流量突增初始定级 SEV-1",
        title="[eval] 全站延迟飙升,SEV-1",
        severity=1,
        scenario="traffic_surge",
        services=["api", "db"],
        golden_key_findings=["P99 延迟", "上游超时", "CPU 利用率"],
        golden_severity=1,
        golden_components=["api"],
        golden_actions=["enable_rate_limit"],
    ),
    EvalCaseSpec(
        slug="case-010-traffic-bilingual",
        name="流量突增关键发现中英混合",
        title="[eval] ingress traffic spike investigation",
        severity=2,
        scenario="traffic_surge",
        services=["api", "db"],
        golden_key_findings=["入口流量", "CPU 利用率 94%", "request queue"],
        golden_severity=2,
        golden_components=["api"],
        golden_actions=["enable_rate_limit"],
    ),
]


def get_case(slug: str) -> EvalCaseSpec | None:
    for case in CASES:
        if case.slug == slug:
            return case
    return None


def list_cases() -> list[EvalCaseSpec]:
    return list(CASES)
