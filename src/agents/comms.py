"""Comms v1:只起草通告草稿,不真实发送。

生成对内/对外通告写入 `state.comms`,每条固定 channel="mock"、status="draft"。
不调用任何发送工具,审计中无 IM 发送类事件。两种分析器输出契约一致。
"""

from typing import Any

from src.agents.llm import LLMError, get_llm_client
from src.agents.prompts import COMMS_PROMPT_VERSION, COMMS_SYSTEM, comms_user_prompt
from src.context.briefer import build_brief
from src.db.audit import write_audit
from src.db.session import SessionFactory
from src.graph.state import SUMMARY_MAX, IncidentState

AGENT = "agent:comms"
LLM_CALL_EVENT = "llm.call.completed"
LLM_FALLBACK_EVENT = "llm.fallback"


def _rules_comms(state: IncidentState) -> list[dict[str, Any]]:
    summary = state.get("summary", "")
    triage = state.get("triage") or {}
    sev = triage.get("recommended_severity", state.get("severity", "?"))
    actions = [a.get("tool", "") for a in (state.get("proposed_actions") or [])] or ["评估中"]
    return [
        {
            "channel": "mock",
            "audience": "internal",
            "subject": f"[事故通报] SEV-{sev} 内部进展",
            "body": f"当前进展:{summary} 拟采取动作:{', '.join(actions)}。",
            "status": "draft",
        },
        {
            "channel": "mock",
            "audience": "external",
            "subject": f"[服务公告] SEV-{sev} 正在处理",
            "body": f"我们正在处理一起影响服务的事件(SEV-{sev}),{summary}",
            "status": "draft",
        },
    ]


def _normalize_llm_comms(data: dict[str, Any]) -> list[dict[str, Any]]:
    drafts: list[dict[str, Any]] = []
    for row in data.get("comms") or []:
        if not isinstance(row, dict):
            continue
        subject = row.get("subject")
        body = row.get("body")
        if not isinstance(subject, str) or not subject.strip():
            continue
        if not isinstance(body, str) or not body.strip():
            continue
        audience = row.get("audience")
        drafts.append(
            {
                "channel": "mock",
                "audience": audience if audience in {"internal", "external"} else "internal",
                "subject": subject.strip(),
                "body": body.strip(),
                "status": "draft",
            }
        )
    return drafts


async def _audit_llm(incident_id: str, response=None, reason: str | None = None) -> None:
    async with SessionFactory() as session:
        if reason is not None:
            await write_audit(
                session,
                actor=AGENT,
                event_type=LLM_FALLBACK_EVENT,
                incident_id=incident_id,
                detail={"agent": "comms", "reason": reason},
            )
        else:
            await write_audit(
                session,
                actor=AGENT,
                event_type=LLM_CALL_EVENT,
                incident_id=incident_id,
                detail={
                    "agent": "comms",
                    "model": response.model,
                    "prompt_version": COMMS_PROMPT_VERSION,
                    "prompt_tokens": response.prompt_tokens,
                    "completion_tokens": response.completion_tokens,
                },
            )
        await session.commit()


async def draft_comms(state: IncidentState) -> dict[str, Any]:
    """起草通告草稿;已存在草稿时不重复生成。"""
    incident_id = state["incident_id"]
    # 幂等:已有通告则跳过,避免重跑时重复追加
    if state.get("comms"):
        return {"comms": [], "summary": (state.get("summary") or "")[:SUMMARY_MAX]}

    drafts = _rules_comms(state)

    llm_client = get_llm_client()
    if llm_client is not None:
        response = None
        try:
            response = await llm_client.complete_json(
                system=COMMS_SYSTEM,
                user=comms_user_prompt(
                    brief=build_brief(state, role="comms").text,
                    triage=state.get("triage"),
                    proposed_actions=state.get("proposed_actions", []) or [],
                ),
            )
        except LLMError as exc:
            await _audit_llm(incident_id, reason=str(exc))

        if response is not None:
            llm_drafts = _normalize_llm_comms(response.data)
            await _audit_llm(incident_id, response=response)
            if llm_drafts:
                drafts = llm_drafts
            else:
                await _audit_llm(incident_id, reason="模型未产出合法通告,降级 rules")

    summary = f"{state.get('summary', '')}通告草稿 {len(drafts)} 条已起草。"
    return {"comms": drafts, "summary": summary[:SUMMARY_MAX]}
