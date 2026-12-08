"""W8 策略引擎:YAML 加载、求值顺序、severity 动态上调、限额。"""

from pathlib import Path

import pytest

from src.policy.engine import PolicyConfig, evaluate, load_policy


@pytest.fixture(autouse=True)
def _reset_cache() -> None:
    from src.policy.engine import reset_policy_cache

    reset_policy_cache()


class TestLoadPolicy:
    def test_load_default_yaml(self) -> None:
        cfg = load_policy()
        assert cfg.version == "policy-v1"
        assert "production" in cfg.environments
        assert 1 in cfg.severity_overrides
        assert cfg.max_actions_per_incident_hour == 20
        assert cfg.max_actions_global_hour == 100

    def test_load_custom_yaml(self, tmp_path: Path) -> None:
        custom = tmp_path / "test_policy.yaml"
        custom.write_text(
            'version: "test-v2"\n'
            "environments:\n  staging:\n    l1_requires_approval: false\n"
            "severity_overrides:\n  1:\n    force_approval_from: 1\n"
            "rate_limits:\n  max_actions_per_incident_hour: 5\n",
            encoding="utf-8",
        )
        cfg = load_policy(custom)
        assert cfg.version == "test-v2"
        assert cfg.max_actions_per_incident_hour == 5


class TestEvaluateForbidden:
    def test_forbidden_tool_rejected(self) -> None:
        verdict = evaluate("delete_data")
        assert not verdict.allowed
        assert "禁止" in verdict.reason

    def test_unregistered_tool_rejected(self) -> None:
        verdict = evaluate("nonexistent_tool")
        assert not verdict.allowed
        assert "未注册" in verdict.reason


class TestEvaluateReadOnly:
    def test_l0_always_allowed(self) -> None:
        for name in ("query_metrics", "search_logs", "get_traces"):
            verdict = evaluate(name)
            assert verdict.allowed
            assert verdict.effective_risk_level == 0

    def test_l0_not_affected_by_kill_switch(self) -> None:
        verdict = evaluate("query_metrics", killed=True)
        assert verdict.allowed

    def test_l0_not_affected_by_severity(self) -> None:
        verdict = evaluate("query_metrics", severity=1)
        assert verdict.allowed

    def test_l0_not_affected_by_rate_limit(self) -> None:
        verdict = evaluate("query_metrics", rate_limit_exceeded=True)
        assert verdict.allowed


class TestEvaluateKillSwitch:
    def test_kill_switch_blocks_l1(self) -> None:
        verdict = evaluate("gather_more_signals", killed=True)
        assert not verdict.allowed
        assert "kill switch" in verdict.reason

    def test_kill_switch_blocks_l2(self) -> None:
        verdict = evaluate("scale_db_pool", killed=True)
        assert not verdict.allowed

    def test_kill_switch_blocks_l3(self) -> None:
        verdict = evaluate("isolate_slow_dependency", killed=True)
        assert not verdict.allowed


class TestEvaluateSeverity:
    def test_sev1_forces_l1_approval(self) -> None:
        """SEV-1 时 L1 也需审批。"""
        verdict = evaluate("gather_more_signals", severity=1)
        assert verdict.allowed
        assert verdict.requires_approval

    def test_sev2_l1_no_approval(self) -> None:
        """SEV-2 时 L1 不需审批(非生产环境)。"""
        verdict = evaluate("gather_more_signals", severity=2, environment="staging")
        assert verdict.allowed
        assert not verdict.requires_approval

    def test_sev2_l2_needs_approval(self) -> None:
        verdict = evaluate("scale_db_pool", severity=2)
        assert verdict.allowed
        assert verdict.requires_approval

    def test_sev3_l2_needs_approval(self) -> None:
        verdict = evaluate("scale_db_pool", severity=3)
        assert verdict.allowed
        assert verdict.requires_approval


class TestEvaluateEnvironment:
    def test_production_l1_requires_approval(self) -> None:
        """生产环境 L1 也需审批。"""
        verdict = evaluate("gather_more_signals", environment="production")
        assert verdict.allowed
        assert verdict.requires_approval

    def test_staging_l1_no_approval(self) -> None:
        """staging 环境 L1 不需审批。"""
        verdict = evaluate("gather_more_signals", environment="staging")
        assert verdict.allowed
        assert not verdict.requires_approval


class TestEvaluateRateLimit:
    def test_rate_limit_blocks_l2(self) -> None:
        verdict = evaluate("scale_db_pool", rate_limit_exceeded=True)
        assert not verdict.allowed
        assert "限额" in verdict.reason

    def test_rate_limit_blocks_l1(self) -> None:
        verdict = evaluate("gather_more_signals", rate_limit_exceeded=True)
        assert not verdict.allowed


class TestPolicyConfig:
    def test_default_limits(self) -> None:
        cfg = PolicyConfig()
        assert cfg.max_actions_per_incident_hour == 20
        assert cfg.max_actions_global_hour == 100
