"""W8 真实只读 MCP Server HTTP 客户端。

用 MCP SDK 的公共 `Client` 直接连接远程只读 MCP Server(监控 / 日志)。
配置 `MAIRP_MCP_MODE=http` + `MAIRP_MCP_HTTP_URL` 启用;
默认 `MAIRP_MCP_MODE=mock` 使用进程内 Mock Server。
"""

import json
from typing import Any

from mcp import Client

from src.policy import registry
from src.settings import get_settings
from src.tools.client import ToolResult


class HttpMCPClient:
    """连接远程只读 MCP Server 的 HTTP 客户端。

    MCP SDK 2.x 的 `Client` 直接接受 URL 字符串作为 server 参数,
    自动选择 streamable HTTP 传输,无需手动管理 transport。
    """

    def __init__(self, url: str | None = None, *, timeout_seconds: float = 30.0) -> None:
        settings = get_settings()
        self._url = url or settings.mcp_http_url
        if not self._url:
            raise ValueError("MAIRP_MCP_HTTP_URL 未配置,无法使用 HTTP MCP 客户端")
        self._client = Client(self._url, read_timeout_seconds=timeout_seconds)

    async def __aenter__(self) -> "HttpMCPClient":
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


def get_mcp_client(**kwargs: Any) -> Any:
    """工厂:按配置返回 Mock 或 HTTP MCP 客户端。

    默认 mock;配置 MAIRP_MCP_MODE=http 时返回 HTTP 客户端。
    """
    settings = get_settings()
    if settings.mcp_mode == "http":
        return HttpMCPClient(**kwargs)
    from src.tools.client import MockMCPClient

    return MockMCPClient(**kwargs)
