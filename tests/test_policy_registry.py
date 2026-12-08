"""W8 工具注册表:L0–L3 分级 + 禁止能力列表。"""

from src.policy import registry


class TestRegistry:
    def test_all_known_tools_registered(self) -> None:
        """现有全部工具必须在注册表中。"""
        expected = {
            "query_metrics", "search_logs", "get_traces",
            "gather_more_signals", "scale_db_pool", "enable_rate_limit",
            "isolate_slow_dependency",
        }
        for name in expected:
            assert name in registry.TOOL_REGISTRY, f"{name} 未注册"

    def test_l0_read_only_tools(self) -> None:
        """L0 只读工具:risk_level=0,不禁止。"""
        for name in ("query_metrics", "search_logs", "get_traces"):
            spec = registry.lookup(name)
            assert spec is not None
            assert spec.risk_level == 0
            assert not spec.forbidden
            assert registry.is_read_only(name)

    def test_l1_low_risk(self) -> None:
        spec = registry.lookup("gather_more_signals")
        assert spec is not None
        assert spec.risk_level == 1
        assert not spec.forbidden

    def test_l2_medium_risk(self) -> None:
        for name in ("scale_db_pool", "enable_rate_limit"):
            spec = registry.lookup(name)
            assert spec is not None
            assert spec.risk_level == 2

    def test_l3_high_risk(self) -> None:
        spec = registry.lookup("isolate_slow_dependency")
        assert spec is not None
        assert spec.risk_level == 3

    def test_forbidden_tools(self) -> None:
        """禁止能力:forbidden=True,不可达。"""
        forbidden = ["delete_data", "drop_table", "restart_service", "exec_command", "modify_config"]
        for name in forbidden:
            spec = registry.lookup(name)
            assert spec is not None, f"{name} 应在注册表中标记为禁止"
            assert spec.forbidden
            assert registry.is_forbidden(name)
            assert not registry.is_read_only(name)

    def test_unregistered_tool_is_forbidden(self) -> None:
        """未注册工具视为禁止。"""
        assert registry.is_forbidden("nonexistent_tool")
        assert registry.lookup("nonexistent_tool") is None
        assert registry.risk_level("nonexistent_tool") is None

    def test_risk_level_query(self) -> None:
        assert registry.risk_level("query_metrics") == 0
        assert registry.risk_level("gather_more_signals") == 1
        assert registry.risk_level("scale_db_pool") == 2
        assert registry.risk_level("isolate_slow_dependency") == 3
