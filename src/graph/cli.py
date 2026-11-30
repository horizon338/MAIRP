"""W2 手动验收 CLI:启动 / 恢复 / 查看图状态。

用法:
    uv run python -m src.graph.cli run --incident-id <id> --delay-ms 3000
    uv run python -m src.graph.cli resume --incident-id <id> --decision approve
    uv run python -m src.graph.cli state --incident-id <id>
"""

import argparse
import asyncio
import json
import sys
from uuid import UUID

if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())

from src.db.models import Incident  # noqa: E402
from src.db.session import SessionFactory  # noqa: E402
from src.graph.runner import (  # noqa: E402
    advance,
    state_summary,
    submit_resume,
    thread_config,
)
from src.graph.runtime import dispose_graph, get_graph  # noqa: E402


async def _load_incident(incident_id: str) -> Incident:
    async with SessionFactory() as session:
        incident = await session.get(Incident, UUID(incident_id))
    if incident is None:
        raise SystemExit(f"事故不存在: {incident_id}")
    return incident


async def _run(args: argparse.Namespace) -> None:
    incident = await _load_incident(args.incident_id)
    graph = await get_graph()
    try:
        if args.command == "run":
            snapshot = await advance(
                graph,
                incident,
                require_approval=args.gate,
                node_delay_ms=args.delay_ms,
            )
        elif args.command == "resume":
            snapshot = await submit_resume(
                graph,
                incident.id,
                {"decision": args.decision, "approver": args.approver},
                node_delay_ms=args.delay_ms,
            )
        else:
            snapshot = await graph.aget_state(thread_config(incident.id))
        print(json.dumps(state_summary(incident.id, snapshot), ensure_ascii=False, indent=2))
    finally:
        await dispose_graph()


def main() -> None:
    parser = argparse.ArgumentParser(description="MAIRP 编排图 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="启动或续跑")
    run.add_argument("--incident-id", required=True)
    run.add_argument("--delay-ms", type=int, default=0, help="每个节点的人为延迟")
    run.add_argument("--gate", action="store_true", help="在审批闸门 interrupt")

    resume = sub.add_parser("resume", help="注入审批结果")
    resume.add_argument("--incident-id", required=True)
    resume.add_argument("--decision", default="approve")
    resume.add_argument("--approver", default="cli")
    resume.add_argument("--delay-ms", type=int, default=0)

    state = sub.add_parser("state", help="查看状态")
    state.add_argument("--incident-id", required=True)

    asyncio.run(_run(parser.parse_args()))


if __name__ == "__main__":
    main()
