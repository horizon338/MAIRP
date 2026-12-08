"""MCP 客户端封装:Agent 只能通过这里调用只读工具。

Mock 阶段使用 MCP 官方 SDK 的公共 `Client`,直接连接进程内 Server;
Windows 下 psycopg 要求 Selector 事件循环,而 asyncio 子进程需要 Proactor,
因此不走 stdio 传输。W8 接入真实只读 MCP Server 时只替换连接参数即可。
"""

import json
from dataclasses import dataclass
from typing import Any

from mcp import Client

from src.policy import registry
from src.tools.mock_mcp.server import mock_server

# W8:只读白名单由注册表统一管理;保留此集合做向后兼容断言
READ_ONLY_TOOLS = frozenset(
    name for name, spec in registry.TOOL_REGISTRY.items()
    if spec.risk_level == 0 and not spec.forbidden
)


@dataclass(frozen=True)
class ToolResult:
    """一次工具调用的可溯源结果:raw 用于落 artifacts 与计算 sha256。"""

    name: str
    args: dict[str, Any]
    payload: dict[str, Any]
    raw: str


class MockMCPClient:
    """连接进程内 Mock MCP Server 的短生命周期客户端。"""

    def __init__(self, server=mock_server, *, timeout_seconds: float = 30.0) -> None:
        self._client = Client(server, read_timeout_seconds=timeout_seconds)

    async def __aenter__(self) -> "MockMCPClient":
        await self._client.__aenter__()
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        await self._client.__aexit__(exc_type, exc, tb)

    async def list_tools(self) -> list[str]:
        result = await self._client.list_tools()
        return sorted(tool.name for tool in result.tools)

    async def call(self, name: str, args: dict[str, Any] | None = None) -> ToolResult:
        # W8:统一走注册表校验,禁止能力与未注册工具一律拒绝
        if registry.is_forbidden(name):
            raise ValueError(f"工具被禁止或未注册:{name}")
        if not registry.is_read_only(name):
            raise ValueError(f"工具不在只读白名单内:{name}")
        arguments = dict(args or {})
        result = await self._client.call_tool(name, arguments)
        text = next((item.text for item in result.content if getattr(item, "text", None)), "")
        if result.is_error:
            raise RuntimeError(f"MCP 工具调用失败:{name} -> {text}")
        return ToolResult(
            name=name,
            args=arguments,
            payload=json.loads(text),
            raw=text,
        )
