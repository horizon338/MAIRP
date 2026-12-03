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
    """调查未收敛→调查;无提案→止损;无通告→通告;齐备且收敛→结案。"""
    supported = {"text": "根因假设", "status": "supported", "confidence": 0.8}
    assert _rules_decide(_state()).next == "investigate"
    assert _rules_decide(_state(hypotheses=[supported])).next == "mitigator"
    assert (
        _rules_decide(
            _state(
                hypotheses=[supported],
                proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
            )
        ).next
        == "comms"
    )
    assert (
        _rules_decide(
            _state(
                hypotheses=[supported],
                proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
                comms=[{"channel": "mock", "status": "draft"}],
            )
        ).next
        == "finalize"
    )


def test_open_hypothesis_does_not_converge() -> None:
    """仅有 open 假设且未标记穷尽时,调查未收敛:不能直接止损或结案(spec §3)。"""
    open_hyp = {"text": "未证实", "status": "open", "confidence": 0.2}
    state = _state(
        hypotheses=[open_hyp],
        proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
        comms=[{"channel": "mock", "status": "draft"}],
    )
    assert _rules_decide(state).next == "investigate"
    assert _inconsistent_route("finalize", state) is not None
    # 显式穷尽后视为调查收敛,才允许推进
    exhausted = {**state, "investigation_exhausted": True}
    assert _rules_decide(exhausted).next == "finalize"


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
    supported = {"text": "根因假设", "status": "supported", "confidence": 0.8}
    done = _state(
        hypotheses=[supported],
        proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
        comms=[{"channel": "mock", "status": "draft"}],
    )
    assert _inconsistent_route("investigate", done)
    assert _inconsistent_route("mitigator", done)
    assert _inconsistent_route("comms", done)
    # 收敛条件齐备时 finalize 一致;escalate 任何时候都不算不一致
    assert _inconsistent_route("finalize", done) is None
    assert _inconsistent_route("escalate", done) is None
    # 未完成的阶段属于正常路由
    empty = _state()
    assert _inconsistent_route("investigate", empty) is None
    assert _inconsistent_route("mitigator", _state(hypotheses=[supported])) is None
    # 收敛条件未满足时选 finalize 属于提前结案,必须拦下
    assert _inconsistent_route("finalize", _state(hypotheses=[supported]))


async def test_duplicate_flag_escalates_before_finalize() -> None:
    """Mitigator 标记重复提案后,即使三者齐备也必须升级人工(AC3)。"""
    state = _state(
        hypotheses=[{"text": "根因假设", "status": "supported", "confidence": 0.8}],
        proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
        comms=[{"channel": "mock", "status": "draft"}],
        duplicate_proposal=True,
    )
    decision = await decide_supervisor(state, rounds=3)
    assert decision.next == "escalate"
    assert decision.escalation_reason == "duplicate_proposal"


async def test_decide_supervisor_converges_when_complete() -> None:
    """齐备且调查收敛时,supervisor 路由 finalize 且不触发升级。"""
    state = _state(
        hypotheses=[{"text": "根因假设", "status": "supported", "confidence": 0.8}],
        proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
        comms=[{"channel": "mock", "status": "draft"}],
    )
    decision = await decide_supervisor(state, rounds=4)
    assert decision.next == "finalize"
    assert decision.escalation_reason is None
    assert decision.analyzer == "rules-v1"
    assert 0 < len(decision.summary) <= SUMMARY_MAX


class _FakeResponse:
    def __init__(self, data: dict) -> None:
        self.data = data
        self.model = "fake-llm"
        self.prompt_tokens = 1
        self.completion_tokens = 1


class _FakeLLM:
    """返回固定结构化输出的假 LLM,用于驱动 decide_supervisor 的 LLM 分支。"""

    def __init__(self, data: dict) -> None:
        self._data = data

    async def complete_json(self, *, system: str, user: str) -> _FakeResponse:
        return _FakeResponse(self._data)


def _patch_llm(monkeypatch, data: dict) -> None:
    from src.agents import supervisor as sup

    monkeypatch.setattr(sup, "get_llm_client", lambda: _FakeLLM(data))

    async def _noop_audit(*args, **kwargs) -> None:
        return None

    monkeypatch.setattr(sup, "_audit_llm_call", _noop_audit)


def _complete_state() -> dict:
    return _state(
        hypotheses=[{"text": "根因", "status": "supported", "confidence": 0.8}],
        proposed_actions=[{"tool": "scale_db_pool", "args": {}}],
        comms=[{"channel": "mock", "status": "draft"}],
    )


async def test_route_guard_preserves_low_confidence_escalation(monkeypatch) -> None:
    """守卫拦截路由时不得掩盖模型低置信:低置信仍须硬升级(AC3 回归)。

    复现审查探针:第 3 轮模型选 mitigator(已有提案,被守卫拦截)且 confidence=0.1,
    若守卫直接换成 rules 的 0.9,低置信升级会被绕过。
    """
    _patch_llm(
        monkeypatch, {"next": "mitigator", "confidence": 0.1, "reasoning": "x", "summary": "s"}
    )
    decision = await decide_supervisor(_complete_state(), rounds=3)
    assert decision.next == "escalate"
    assert decision.escalation_reason == "low_confidence"


async def test_route_guard_high_confidence_keeps_rules_route(monkeypatch) -> None:
    """守卫拦截但模型高置信时,走 rules 路由且不升级。"""
    _patch_llm(
        monkeypatch, {"next": "mitigator", "confidence": 0.9, "reasoning": "x", "summary": "s"}
    )
    decision = await decide_supervisor(_complete_state(), rounds=3)
    assert decision.next == "finalize"  # rules:三者齐备且已收敛
    assert decision.escalation_reason is None
    assert decision.analyzer == "llm"  # 保留 LLM 参与标记,便于归因
