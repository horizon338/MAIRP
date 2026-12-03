"""内置知识库(runbook / 历史事故 / 已知故障模式),供 pgvector 检索。

内容固定、可回放;`sync_knowledge` 按内容 sha256 幂等写入,重复执行不会产生副本。
真实场景接入时,这里换成从文档系统/历史事故库抓取并更新 provenance。
"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from src.context.evidence_store import sha256_text
from src.context.retriever import embed_text
from src.db.models import KnowledgeChunk

KNOWLEDGE_CHUNKS: list[dict[str, Any]] = [
    {
        "kind": "runbook",
        "title": "数据库连接池耗尽处置手册",
        "summary": "连接池 used/max 达到 100%,日志出现 connection slots / too many connections 时,"
        "先扩容连接池上限并排查慢查询与连接泄漏。",
        "content": "症状:连接池 used/max 打满、取连接等待 P99 升高、API 出现 upstream db timeout。"
        "处置:1) 临时扩容连接池上限(scale_db_pool,increase=20);"
        "2) 检查慢查询与长事务;3) 确认应用侧连接是否正确释放;"
        "4) 回滚方式为把连接池上限恢复为扩容前原值。",
        "source": "runbook/db-pool",
        "provenance": {"source": "runbook/db-pool", "fetched_at": "2026-11-25"},
    },
    {
        "kind": "runbook",
        "title": "入口流量突增与 CPU 饱和处置手册",
        "summary": "请求速率远超实例处理能力、CPU 利用率持续 85% 以上时,优先入口限流保护实例,"
        "再评估扩容。",
        "content": "症状:请求速率突增、CPU 利用率高、P99 时延与排队深度上升。"
        "处置:1) 入口限流(enable_rate_limit,limit=1000);2) 确认慢依赖;"
        "3) 评估水平扩容;回滚方式为关闭限流、恢复原流量策略。",
        "source": "runbook/traffic-surge",
        "provenance": {"source": "runbook/traffic-surge", "fetched_at": "2026-11-25"},
    },
    {
        "kind": "runbook",
        "title": "慢依赖超时与级联失败处置手册",
        "summary": (
            "单一下游 span 占据请求时延 50% 以上、出现 timeout 级联时,临时隔离慢依赖并设置超时。"
        ),
        "content": "症状:链路中某依赖耗时占比高、上游超时、错误率扩散。"
        "处置:1) 临时隔离慢依赖(isolate_slow_dependency,timeout_ms=500);"
        "2) 与依赖方确认容量;3) 回滚方式为移除隔离、恢复对慢依赖的调用。",
        "source": "runbook/slow-dependency",
        "provenance": {"source": "runbook/slow-dependency", "fetched_at": "2026-11-25"},
    },
    {
        "kind": "incident",
        "title": "历史事故:API 5xx 与数据库连接池打满",
        "summary": (
            "2026-10 同类事故:db 连接池 100/100、日志报 too many connections,"
            "扩容连接池后 5 分钟恢复。"
        ),
        "content": "现象与本次高度相似:API 错误率约 38%、P99 超过 4 秒、db 连接池打满并伴随慢查询。"
        "根因是发布后新增查询未走索引导致连接占用时间变长。处置为扩容连接池并回滚慢查询。",
        "source": "incident/2026-10-18-db-pool",
        "provenance": {
            "source": "incident/2026-10-18-db-pool",
            "fetched_at": "2026-11-25",
            "incident_id": "hist-2026-10-18",
        },
    },
    {
        "kind": "incident",
        "title": "历史事故:促销流量洪峰导致入口 CPU 饱和",
        "summary": "2026-09 促销活动流量翻倍,api CPU 饱和、排队,入口限流后恢复。",
        "content": "现象:请求速率约为日常两倍、CPU 利用率超过 90%、P99 时延上升。"
        "处置为入口限流并临时扩容,事后补充容量评估。",
        "source": "incident/2026-09-05-traffic-surge",
        "provenance": {
            "source": "incident/2026-09-05-traffic-surge",
            "fetched_at": "2026-11-25",
            "incident_id": "hist-2026-09-05",
        },
    },
    {
        "kind": "failure_mode",
        "title": "已知故障模式:应用连接泄漏",
        "summary": "连接池长期高位且不随流量下降而释放,通常是连接未关闭导致的泄漏。",
        "content": "识别:连接池 used 单调上升、重启实例后恢复、慢查询不是主因。"
        "处置:定位未释放连接的代码路径并修复,临时可扩容连接池缓解。",
        "source": "failure-mode/connection-leak",
        "provenance": {"source": "failure-mode/connection-leak", "fetched_at": "2026-11-25"},
    },
]


async def sync_knowledge(session: AsyncSession) -> int:
    """幂等写入内置知识块;返回本次新增条数。"""
    inserted = 0
    for entry in KNOWLEDGE_CHUNKS:
        digest = sha256_text(entry["content"])
        exists = await session.scalar(
            select(KnowledgeChunk.id).where(KnowledgeChunk.sha256 == digest).limit(1)
        )
        if exists is not None:
            continue
        session.add(
            KnowledgeChunk(
                kind=entry["kind"],
                title=entry["title"],
                summary=entry["summary"],
                content=entry["content"],
                source=entry["source"],
                provenance=entry["provenance"],
                embedding=embed_text(f"{entry['title']} {entry['summary']} {entry['content']}"),
                sha256=digest,
            )
        )
        inserted += 1
    await session.flush()
    return inserted
