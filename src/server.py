"""开发/部署入口。

Windows 上 psycopg 的异步驱动不支持默认的 ProactorEventLoop,
必须在创建事件循环之前切换到 SelectorEventLoop,因此不用 `uvicorn` CLI 直接起服务。
"""

import argparse
import asyncio
import sys

import uvicorn


def _prepare_event_loop() -> None:
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


def selector_loop_factory() -> asyncio.AbstractEventLoop:
    """uvicorn 0.36+ 用自定义 loop 工厂,Windows 下必须显式返回 Selector。"""
    return asyncio.SelectorEventLoop()


def main() -> None:
    parser = argparse.ArgumentParser(description="MAIRP 控制面")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument(
        "--reload",
        action="store_true",
        help="仅 Linux/macOS 生效;Windows 下热重载子进程会丢失事件循环设置",
    )
    parser.add_argument("--log-level", default="info")
    args = parser.parse_args()

    _prepare_event_loop()
    reload = args.reload and sys.platform != "win32"
    if args.reload and not reload:
        print("Windows 下不支持热重载,已忽略 --reload", file=sys.stderr)

    uvicorn.run(
        "src.api.main:app",
        host=args.host,
        port=args.port,
        reload=reload,
        log_level=args.log_level,
        loop="src.server:selector_loop_factory" if sys.platform == "win32" else "auto",
    )


if __name__ == "__main__":
    main()
