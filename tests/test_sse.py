"""SSE stub 端到端验证。

httpx 的 ASGITransport 会等应用跑完才返回响应,无法测无限事件流,
因此这里起一个真实 uvicorn 进程,按 HTTP 语义读取首帧后断开。
"""

import os
import socket
import subprocess
import sys
import time
from uuid import UUID

import httpx
import pytest
from sqlalchemy import delete

from src.db.models import Incident
from src.db.session import SessionFactory


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def live_server() -> str:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "src.api.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    try:
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                stderr = proc.stderr.read().decode(errors="ignore")
                raise RuntimeError(f"uvicorn 启动失败: {stderr}")
            try:
                if httpx.get(f"{base}/healthz", timeout=1).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            raise RuntimeError("uvicorn 30 秒内未就绪")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


async def test_sse_stream_end_to_end(live_server: str) -> None:
    async with httpx.AsyncClient(base_url=live_server, timeout=10) as client:
        created = await client.post("/api/v1/incidents", json={"title": "SSE 用例", "severity": 3})
        assert created.status_code == 201
        incident_id = created.json()["id"]

        async with client.stream("GET", f"/api/v1/incidents/{incident_id}/stream") as resp:
            assert resp.status_code == 200
            assert resp.headers["content-type"].startswith("text/event-stream")
            lines: list[str] = []
            async for line in resp.aiter_lines():
                lines.append(line)
                if len(lines) >= 2:
                    break

    assert lines[0] == "event: connected"
    assert lines[1].startswith("data: ")

    async with SessionFactory() as session:
        await session.execute(delete(Incident).where(Incident.id == UUID(incident_id)))
        await session.commit()
