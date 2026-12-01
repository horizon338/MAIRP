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
