"""FastAPI 控制面入口。"""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from sqlalchemy import text

from src.api.routes import eval as eval_routes
from src.api.routes import incidents, runs, webhooks
from src.db.session import engine
from src.graph.runtime import dispose_graph, get_graph


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    await get_graph()  # 启动即校验 checkpoint 连接,避免首个请求才发现配置问题
    yield
    await dispose_graph()
    await engine.dispose()


app = FastAPI(title="MAIRP 控制面", version="0.2.0", lifespan=lifespan)
app.include_router(incidents.router, prefix="/api/v1")
app.include_router(runs.router, prefix="/api/v1")
app.include_router(webhooks.router, prefix="/api/v1")
app.include_router(eval_routes.router, prefix="/api/v1")


@app.get("/healthz", tags=["ops"])
async def healthz() -> dict[str, str]:
    async with engine.connect() as conn:
        await conn.execute(text("SELECT 1"))
    return {"status": "ok"}
