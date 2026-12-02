"""W5 Supervisor 单测:路由、三条升级规则硬覆盖、滚动摘要有界(conftest 强制 LLM off)。"""

from src.agents.supervisor import (
    SUMMARY_MAX,
    SupervisorDecision,
    _inconsistent_route,
    _rolling_summary,
    _rules_decide,
    apply_escalation_overrides,
    decide_supervisor,
    has_duplicate_proposal,
)

INCIDENT_ID = "00000000-0000-0000-0000-000000000001"


def _state(**overrides) -> dict:
    base: dict = {
        "incident_id": INCIDENT_ID,
        "phase": "investigating",
        "summary": "",
        "rounds": 0,
        "facts": [],
        "hypotheses": [],
        "proposed_actions": [],
        "comms": [],
        "triage": None,
    }
    base.update(overrides)
    return base


def test_rules_routing_state_machine() -> None:
    """无假设→调查;无提案→止损;无通告→通告;齐备→收敛。"""
    assert _rules_decide(_state()).next == "investigate"
    assert _rules_decide(_state(hypotheses=[{"text": "根因假设"}])).next == "mitigator"
    assert (
        _rules_decide(
            _state(
                hypotheses=[{"text": "根因假设"}],
                proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
            )
        ).next
        == "comms"
    )
    assert (
        _rules_decide(
            _state(
                hypotheses=[{"text": "根因假设"}],
                proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
                comms=[{"channel": "mock", "status": "draft"}],
            )
        ).next
        == "finalize"
    )


def test_escalation_rounds_exceeded_overrides_model() -> None:
    decision = SupervisorDecision("finalize", 0.95, "收敛", "s", "llm")
    out = apply_escalation_overrides(
        decision, rounds=8, max_rounds=8, has_duplicate=False, threshold=0.6
    )
    assert out.next == "escalate"
    assert out.escalation_reason == "rounds_exceeded"


def test_escalation_duplicate_proposal_overrides_model() -> None:
    decision = SupervisorDecision("comms", 0.9, "起草通告", "s", "llm")
    out = apply_escalation_overrides(
        decision, rounds=3, max_rounds=8, has_duplicate=True, threshold=0.6
    )
    assert out.next == "escalate"
    assert out.escalation_reason == "duplicate_proposal"


def test_escalation_low_confidence_only_after_round_two() -> None:
    decision = SupervisorDecision("mitigator", 0.3, "低置信路由", "s", "llm")
    # 轮次 2 + 低置信 → 升级
    out = apply_escalation_overrides(
        decision, rounds=2, max_rounds=8, has_duplicate=False, threshold=0.6
    )
    assert out.next == "escalate"
    assert out.escalation_reason == "low_confidence"
    # 轮次 1 即便低置信也不升级(给首轮留空间)
    early = apply_escalation_overrides(
        decision, rounds=1, max_rounds=8, has_duplicate=False, threshold=0.6
    )
    assert early.next == "mitigator"
    assert early.escalation_reason is None


def test_has_duplicate_proposal_signature() -> None:
    assert has_duplicate_proposal(
        [
            {"tool": "scale_db_pool", "args": {"increase": 20}},
            {"tool": "scale_db_pool", "args": {"increase": 20}},
        ]
    )
    assert not has_duplicate_proposal(
        [
            {"tool": "scale_db_pool", "args": {"increase": 20}},
            {"tool": "scale_db_pool", "args": {"increase": 50}},
        ]
    )
    assert not has_duplicate_proposal([])


def test_rolling_summary_bounded_and_informative() -> None:
    decision = SupervisorDecision("investigate", 0.9, "先调查", "", "rules-v1")
    state = _state(facts=[{"claim": "f1"}], hypotheses=[{"text": "h1"}])
    summary = _rolling_summary(state, decision, rounds=1)
    assert 0 < len(summary) <= SUMMARY_MAX
    assert "阶段" in summary
    assert "事实 1" in summary
    assert "假设 1" in summary


def test_inconsistent_route_detects_completed_stage() -> None:
    """LLM 重复选择已完成阶段必须被识别,否则会在上限前空转。"""
    done = _state(
        hypotheses=[{"text": "根因假设"}],
        proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
        comms=[{"channel": "mock", "status": "draft"}],
    )
    assert _inconsistent_route("investigate", done)
    assert _inconsistent_route("mitigator", done)
    assert _inconsistent_route("comms", done)
    # finalize / escalate 任何时候都不算不一致
    assert _inconsistent_route("finalize", done) is None
    assert _inconsistent_route("escalate", done) is None
    # 未完成的阶段属于正常路由
    empty = _state()
    assert _inconsistent_route("investigate", empty) is None
    assert _inconsistent_route("mitigator", _state(hypotheses=[{"text": "h"}])) is None
    # 收敛条件未满足时选 finalize 属于提前结案,必须拦下
    assert _inconsistent_route("finalize", _state(hypotheses=[{"text": "h"}]))


async def test_duplicate_flag_escalates_before_finalize() -> None:
    """Mitigator 标记重复提案后,即使三者齐备也必须升级人工(AC3)。"""
    state = _state(
        hypotheses=[{"text": "根因假设"}],
        proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
        comms=[{"channel": "mock", "status": "draft"}],
        duplicate_proposal=True,
    )
    decision = await decide_supervisor(state, rounds=3)
    assert decision.next == "escalate"
    assert decision.escalation_reason == "duplicate_proposal"


async def test_decide_supervisor_converges_when_complete() -> None:
    """齐备状态下 decisionsupervisor 路由 finalize 且不触发升级。"""
    state = _state(
        hypotheses=[{"text": "根因假设"}],
        proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
        comms=[{"channel": "mock", "status": "draft"}],
    )
    decision = await decide_supervisor(state, rounds=4)
    assert decision.next == "finalize"
    assert decision.escalation_reason is None
    assert decision.analyzer == "rules-v1"
    assert 0 < len(decision.summary) <= SUMMARY_MAX
