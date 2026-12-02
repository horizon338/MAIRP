"""W4 指标计算单测(纯函数,不访问 DB / 不出网)。"""

from datetime import UTC, datetime, timedelta

from src.eval.cases import get_case
from src.eval.metrics import aggregate, compute_metrics


class _FakeAudit:
    def __init__(self, event_type: str, detail: dict | None = None, ts: datetime | None = None):
        self.event_type = event_type
        self.detail = detail or {}
        self.ts = ts or datetime.now(UTC)


def _triage_ts(base: datetime) -> datetime:
    return base + timedelta(seconds=12)


def test_key_finding_coverage_full_and_partial() -> None:
    case = get_case("case-001-db-pool-full")
    assert case is not None
    base = datetime(2026, 12, 1, tzinfo=UTC)

    state_full = {
        "phase": "resolved",
        "summary": "事故排查完成",
        "facts": [
            {"claim": "数据库连接池耗尽,连接槽被占满", "evidence_ids": ["e1"]},
            {"claim": "API 5xx 错误率升至 38%", "evidence_ids": ["e2"]},
            {"claim": "db 慢查询 27 条/15min", "evidence_ids": ["e3"]},
        ],
        "hypotheses": [],
        "evidence": [{"evidence_id": "e1"}, {"evidence_id": "e2"}, {"evidence_id": "e3"}],
        "triage": {"analyzer": "rules"},
    }
    m = compute_metrics(state_full, case, base, [], elapsed_seconds=9.0)
    assert m["key_findings_total"] == 3
    assert m["key_findings_hit"] == 3
    assert m["key_finding_coverage"] == 1.0

    # 只命中一条
    state_partial = {
        **state_full,
        "facts": [{"claim": "API 5xx 错误率升高", "evidence_ids": ["e2"]}],
    }
    m2 = compute_metrics(state_partial, case, base, [], elapsed_seconds=9.0)
    assert m2["key_finding_coverage"] == round(1 / 3, 4)


def test_hallucination_rate_counts_invalid_refs_and_rejected() -> None:
    case = get_case("case-001-db-pool-full")
    assert case is not None
    base = datetime(2026, 12, 1, tzinfo=UTC)
    state = {
        "phase": "resolved",
        "facts": [
            {"claim": "有效事实", "evidence_ids": ["e1"]},
            {"claim": "引用了不存在的证据", "evidence_ids": ["e-missing"]},
        ],
        "evidence": [{"evidence_id": "e1"}],
        "hypotheses": [],
        "triage": {"analyzer": "rules"},
    }
    events = [_FakeAudit("evidence.claim.rejected", {"claim": "被拒的幻觉"})]
    m = compute_metrics(state, case, base, events, elapsed_seconds=1.0)
    # 2 保留 facts + 1 被拒 = 3 claims;越界 1 + 被拒 1 = 2
    assert m["hallucination_rate"] == round(2 / 3, 4)
    assert m["invalid_evidence_refs"] == 1
    assert m["rejected_claims"] == 1


def test_verdict_thresholds() -> None:
    case = get_case("case-001-db-pool-full")
    assert case is not None
    base = datetime(2026, 12, 1, tzinfo=UTC)

    good_state = {
        "phase": "resolved",
        "facts": [{"claim": "连接池耗尽,API 5xx,慢查询", "evidence_ids": ["e1"]}],
        "evidence": [{"evidence_id": "e1"}],
        "hypotheses": [],
        "triage": {"analyzer": "rules"},
    }
    assert compute_metrics(good_state, case, base, [], 1.0)["verdict"] == "pass"

    # 未结案 → fail
    assert (
        compute_metrics({**good_state, "phase": "investigating"}, case, base, [], 1.0)["verdict"]
        == "fail"
    )
    # 覆盖率不足 → fail
    low = {**good_state, "facts": [{"claim": "无关内容", "evidence_ids": ["e1"]}]}
    assert compute_metrics(low, case, base, [], 1.0)["verdict"] == "fail"


def test_mtta_from_first_triage_audit_and_token_aggregation() -> None:
    case = get_case("case-001-db-pool-full")
    assert case is not None
    base = datetime(2026, 12, 1, 0, 0, 0, tzinfo=UTC)
    events = [
        _FakeAudit("graph.node.completed", {"node": "triage"}, base + timedelta(seconds=8)),
        _FakeAudit(
            "llm.call.completed",
            {"model": "deepseek-flash", "prompt_tokens": 1200, "completion_tokens": 300},
        ),
        _FakeAudit(
            "llm.call.completed",
            {"model": "deepseek-flash", "prompt_tokens": 800, "completion_tokens": 200},
        ),
    ]
    state = {
        "phase": "resolved",
        "facts": [{"claim": "连接池耗尽", "evidence_ids": ["e1"]}],
        "evidence": [{"evidence_id": "e1"}],
        "hypotheses": [],
        "triage": {"analyzer": "llm", "model": "deepseek-flash", "prompt_version": "triage-v1"},
    }
    m = compute_metrics(state, case, base, events, elapsed_seconds=20.0)
    assert m["mtta_seconds"] == 8.0
    assert m["token_prompt"] == 2000
    assert m["token_completion"] == 500
    assert m["token_total"] == 2500
    assert m["model"] == "deepseek-flash"
    assert m["prompt_version"] == "triage-v1"


def test_within_budget_compares_wall_clock_not_mtta() -> None:
    """max_wall_clock_sec 是整条链路的墙钟预算,不能用 MTTA 代替。"""
    case = get_case("case-001-db-pool-full")
    assert case is not None
    base = datetime(2026, 12, 1, tzinfo=UTC)
    events = [_FakeAudit("graph.node.completed", {"node": "triage"}, base + timedelta(seconds=3))]
    state = {
        "phase": "resolved",
        "facts": [{"claim": "连接池耗尽", "evidence_ids": ["e1"]}],
        "evidence": [{"evidence_id": "e1"}],
        "hypotheses": [],
        "triage": {"analyzer": "rules"},
    }
    # 用例预算 120s:MTTA 只有 3s,但整条链路跑了 300s,应判超预算
    m = compute_metrics(state, case, base, events, elapsed_seconds=300.0)
    assert m["mtta_seconds"] == 3.0
    assert m["within_budget"] is False

    m_ok = compute_metrics(state, case, base, events, elapsed_seconds=60.0)
    assert m_ok["within_budget"] is True


def test_severity_and_component_accuracy() -> None:
    """golden 的等级与组件必须参与打分,否则用例里这两个字段是死数据。"""
    case = get_case("case-001-db-pool-full")
    assert case is not None
    assert case.golden_severity == 1
    assert case.golden_components == ["db", "api"]
    base = datetime(2026, 12, 1, tzinfo=UTC)

    hit_state = {
        "phase": "resolved",
        "facts": [{"claim": "连接池耗尽", "evidence_ids": ["e1"]}],
        "evidence": [{"evidence_id": "e1"}],
        "hypotheses": [],
        "triage": {
            "analyzer": "rules",
            "recommended_severity": 1,
            "suspected_components": ["db", "api"],
        },
    }
    m = compute_metrics(hit_state, case, base, [], 1.0)
    assert m["severity_hit"] is True
    assert m["severity_delta"] == 0
    assert m["component_hit"] == 2
    assert m["component_coverage"] == 1.0

    # 等级差 1 级 + 只命中一半组件
    miss_state = {
        **hit_state,
        "triage": {"analyzer": "rules", "recommended_severity": 2, "suspected_components": ["db"]},
    }
    m2 = compute_metrics(miss_state, case, base, [], 1.0)
    assert m2["severity_hit"] is False
    assert m2["severity_delta"] == 1
    assert m2["component_hit"] == 1
    assert m2["component_coverage"] == 0.5


def test_prompt_version_merges_both_agents() -> None:
    """只记 triage 版本会让 investigator 的改动无法归因。"""
    case = get_case("case-001-db-pool-full")
    assert case is not None
    base = datetime(2026, 12, 1, tzinfo=UTC)
    events = [
        _FakeAudit("llm.call.completed", {"prompt_version": "triage-v1", "model": "m"}),
        _FakeAudit("llm.call.completed", {"prompt_version": "investigator-v1", "model": "m"}),
    ]
    state = {
        "phase": "resolved",
        "facts": [{"claim": "连接池耗尽", "evidence_ids": ["e1"]}],
        "evidence": [{"evidence_id": "e1"}],
        "hypotheses": [],
        "triage": {"analyzer": "llm", "prompt_version": "triage-v1"},
    }
    m = compute_metrics(state, case, base, events, 1.0)
    assert m["prompt_version"] == "investigator-v1+triage-v1"


def test_aggregate_summary() -> None:
    metrics = [
        {
            "success": True,
            "verdict": "pass",
            "key_finding_coverage": 1.0,
            "hallucination_rate": 0.0,
            "mtta_seconds": 5.0,
            "token_total": 100,
            "within_budget": True,
        },
        {
            "success": True,
            "verdict": "pass",
            "key_finding_coverage": 0.5,
            "hallucination_rate": 0.0,
            "mtta_seconds": 10.0,
            "token_total": 50,
            "within_budget": True,
        },
        {
            "success": False,
            "verdict": "fail",
            "key_finding_coverage": 0.0,
            "hallucination_rate": 0.5,
            "mtta_seconds": 2.0,
            "token_total": 0,
            "within_budget": True,
        },
    ]
    agg = aggregate(metrics)
    assert agg["runs"] == 3
    assert agg["passes"] == 2
    assert agg["pass_rate"] == round(2 / 3, 4)
    assert agg["max_hallucination_rate"] == 0.5
    assert agg["total_tokens"] == 150
    # 旧数据没有等级/组件字段时按未命中 0 计,不抛异常
    assert agg["severity_accuracy"] == 0.0
    assert agg["avg_component_coverage"] == 0.0


def test_proposal_coverage_and_misproposal_count() -> None:
    """W5 误提率:提案工具对 golden_actions 的覆盖率 + 不在 golden 内的条数。"""
    case = get_case("case-001-db-pool-full")
    assert case is not None
    assert case.golden_actions == ["scale_db_pool"]
    base = datetime(2026, 12, 1, tzinfo=UTC)
    base_state = {
        "phase": "resolved",
        "facts": [{"claim": "连接池耗尽", "evidence_ids": ["e1"]}],
        "evidence": [{"evidence_id": "e1"}],
        "hypotheses": [],
        "triage": {"analyzer": "rules"},
    }

    hit = {**base_state, "proposed_actions": [{"tool": "scale_db_pool", "args": {"increase": 20}}]}
    m = compute_metrics(hit, case, base, [], 1.0)
    assert m["proposal_coverage"] == 1.0
    assert m["misproposal_count"] == 0
    assert m["proposed_count"] == 1

    miss = {**base_state, "proposed_actions": [{"tool": "reboot_server", "args": {}}]}
    m2 = compute_metrics(miss, case, base, [], 1.0)
    assert m2["proposal_coverage"] == 0.0
    assert m2["misproposal_count"] == 1


def test_aggregate_includes_proposal_metrics() -> None:
    metrics = [
        {"proposal_coverage": 1.0, "misproposal_count": 0, "success": True, "verdict": "pass"},
        {"proposal_coverage": 0.0, "misproposal_count": 2, "success": True, "verdict": "pass"},
    ]
    agg = aggregate(metrics)
    assert agg["avg_proposal_coverage"] == 0.5
    assert agg["total_misproposal_count"] == 2
