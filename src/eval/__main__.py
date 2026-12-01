"""测评 CLI:

uv run python -m src.eval --all                 # 跑全部 10 个用例并打印基线报告
uv run python -m src.eval --case case-001-db-pool-full --case case-007-traffic-surge
uv run python -m src.eval --all --json           # 输出 JSON 报告
uv run python -m src.eval --report-only          # 只读取 DB 中最新一轮结果,不重跑
"""

import argparse
import asyncio
import sys

# Windows:psycopg 异步驱动不支持 ProactorEventLoop,必须先切换策略
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())


async def _main() -> int:
    parser = argparse.ArgumentParser(description="MAIRP 回放测评引擎")
    parser.add_argument("--all", action="store_true", help="执行全部用例(默认行为)")
    parser.add_argument(
        "--case",
        action="append",
        default=[],
        help="只执行指定 slug(可重复);省略时等于 --all",
    )
    parser.add_argument("--json", action="store_true", help="以 JSON 输出报告")
    parser.add_argument(
        "--report-only",
        action="store_true",
        help="不执行,只从 DB 读取每个用例最新一条 run 生成报告",
    )
    args = parser.parse_args()

    from src.eval.report import render_json, render_text
    from src.eval.runner import load_latest_results, run_all
    from src.graph.runtime import dispose_graph, get_graph

    if args.report_only:
        results = await load_latest_results()
    else:
        graph = await get_graph()
        slugs = args.case or None
        results = await run_all(graph, slugs=slugs)
        await dispose_graph()

    if args.json:
        print(render_json(results))
    else:
        print(render_text(results))
    return 0


def main() -> None:
    sys.exit(asyncio.run(_main()))


if __name__ == "__main__":
    main()
