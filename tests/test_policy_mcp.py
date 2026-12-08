"""W8 HTTP MCP:仅连接本机临时服务,覆盖握手、调用、错误与资源清理。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock

import pytest
import uvicorn
from mcp.server.mcpserver import MCPServer

from src.settings import get_settings
from src.tools.client import MockMCPClient
from src.tools.http_client import HttpMCPClient, get_mcp_client


@asynccontextmanager
async def _local_mcp_server() -> AsyncIterator[str]:
    """在 127.0.0.1 随机端口启动 MCP Server,不访问任何外部网络。"""
    server = MCPServer("w8-http-fixture")

    @server.tool()
    def query_metrics(service: str, window_minutes: int = 15) -> dict:
        return {
            "service": service,
            "window_minutes": window_minutes,
            "error_rate": 0.08,
        }

    @server.tool()
    def search_logs(service: str) -> dict:
        raise RuntimeError(f"fixture failure: {service}")

    app = server.streamable_http_app(stateless_http=True)
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="error")
    http_server = uvicorn.Server(config)
    serve_task = asyncio.create_task(http_server.serve())
    try:
        async with asyncio.timeout(5):
            while not http_server.started:
                if serve_task.done():
                    await serve_task
                await asyncio.sleep(0.01)
        socket = http_server.servers[0].sockets[0]
        port = socket.getsockname()[1]
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        http_server.should_exit = True
        await asyncio.wait_for(serve_task, timeout=5)


async def test_http_list_call_error_and_cleanup(monkeypatch: pytest.MonkeyPatch) -> None:
    async with _local_mcp_server() as url:
        client = HttpMCPClient(url, timeout_seconds=5)
        exit_spy = AsyncMock(wraps=client._client.__aexit__)
        monkeypatch.setattr(client._client, "__aexit__", exit_spy)

        async with client as connected:
            assert await connected.list_tools() == ["query_metrics", "search_logs"]
            result = await connected.call(
                "query_metrics", {"service": "checkout", "window_minutes": 10}
            )
            assert result.name == "query_metrics"
            assert result.args == {"service": "checkout", "window_minutes": 10}
            assert result.payload["error_rate"] == 0.08
            assert result.raw

            with pytest.raises(RuntimeError, match="MCP 工具调用失败"):
                await connected.call("search_logs", {"service": "checkout"})
            with pytest.raises(ValueError, match="禁止或未注册"):
                await connected.call("delete_data")
            with pytest.raises(ValueError, match="只读白名单"):
                await connected.call("scale_db_pool")

        assert exit_spy.await_count == 1


def test_factory_defaults_to_mock_and_switches_to_http(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "mcp_mode", "mock")
    assert isinstance(get_mcp_client(), MockMCPClient)

    monkeypatch.setattr(settings, "mcp_mode", "http")
    client = get_mcp_client(url="http://127.0.0.1:65535/mcp")
    assert isinstance(client, HttpMCPClient)
