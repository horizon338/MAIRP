"""SSE stub 端到端验证。

httpx 的 ASGITransport 会等应用跑完才返回响应,无法测无限事件流,
因此这里起一个真实 uvicorn 进程,按 HTTP 语义读取首帧后断开。
"""

import os
import socket
import subprocess
import sys
import tempfile
import time
from uuid import UUID

import httpx
import pytest
from sqlalchemy import delete, text

from src.db.models import Artifact, Incident
from src.db.session import SessionFactory


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="module")
def live_server() -> str:
    port = _free_port()
    base = f"http://127.0.0.1:{port}"
    # stderr 落临时文件而非 PIPE:避免子进程输出填满管道缓冲区导致启动死锁
    err_file = tempfile.NamedTemporaryFile(prefix="mairp_sse_", suffix=".log", delete=False)
    err_path = err_file.name
    err_file.close()
    err_handle = open(err_path, "w")
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "src.server",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
        env={**os.environ, "PYTHONUNBUFFERED": "1"},
        stdout=subprocess.DEVNULL,
        stderr=err_handle,
    )
    err_handle.close()
    try:
        # 慢环境下子进程冷启动可能接近 30s,放宽到 60s 避免抖动
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                with open(err_path, errors="ignore") as f:
                    stderr = f.read()
                raise RuntimeError(f"uvicorn 启动失败: {stderr}")
            try:
                if httpx.get(f"{base}/healthz", timeout=2).status_code == 200:
                    break
            except httpx.HTTPError:
                time.sleep(0.2)
        else:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except Exception:
                proc.kill()
            with open(err_path, errors="ignore") as f:
                stderr = f.read()
            raise RuntimeError(f"uvicorn 60 秒内未就绪\nstderr:\n{stderr}")
        yield base
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
        try:
            os.unlink(err_path)
        except OSError:
            pass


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


async def test_sse_pushes_approval_request_event(live_server: str) -> None:
    """W7:分析挂起在审批闸门时,SSE 必须把 approval.requested 推给客户端。"""
    async with httpx.AsyncClient(base_url=live_server, timeout=30) as client:
        created = await client.post(
            "/api/v1/incidents", json={"title": "SSE 审批用例", "severity": 2}
        )
        assert created.status_code == 201
        incident_id = created.json()["id"]

        async with client.stream("GET", f"/api/v1/incidents/{incident_id}/stream") as resp:
            assert resp.status_code == 200
            lines = resp.aiter_lines()
            assert await anext(lines) == "event: connected"
            assert (await anext(lines)).startswith("data: ")

            run = await client.post(f"/api/v1/incidents/{incident_id}/analyze")
            assert run.status_code == 200
            assert run.json()["interrupted"] is True

            events: list[str] = []
            async for line in lines:
                if line.startswith("event: "):
                    events.append(line.removeprefix("event: "))
                if "approval.requested" in events:
                    break
            assert "approval.requested" in events

    async with SessionFactory() as session:
        await session.execute(
            text("DELETE FROM langgraph.checkpoint_writes WHERE thread_id = :tid"),
            {"tid": incident_id},
        )
        await session.execute(
            text("DELETE FROM langgraph.checkpoint_blobs WHERE thread_id = :tid"),
            {"tid": incident_id},
        )
        await session.execute(
            text("DELETE FROM langgraph.checkpoints WHERE thread_id = :tid"),
            {"tid": incident_id},
        )
        await session.execute(delete(Artifact).where(Artifact.incident_id == UUID(incident_id)))
        await session.execute(delete(Incident).where(Incident.id == UUID(incident_id)))
        await session.commit()
