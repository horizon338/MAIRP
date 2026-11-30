"""图运行时单例:进程内复用一个 checkpointer 连接池。"""

import asyncio

from src.graph.build import build_incident_graph
from src.graph.checkpointer import AsyncPostgresSaver, close_checkpointer, open_checkpointer
from src.graph.runner import clear_thread_locks

_saver: AsyncPostgresSaver | None = None
_graph = None
_lock: asyncio.Lock | None = None


async def get_graph():
    global _saver, _graph, _lock
    if _graph is not None:
        return _graph
    if _lock is None:
        _lock = asyncio.Lock()
    async with _lock:
        if _graph is None:
            _saver = await open_checkpointer()
            _graph = build_incident_graph(_saver)
    return _graph


async def dispose_graph() -> None:
    global _saver, _graph, _lock
    if _saver is not None:
        await close_checkpointer(_saver)
    _saver = None
    _graph = None
    _lock = None
    clear_thread_locks()
