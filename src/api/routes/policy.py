"""W8 策略 API:kill switch 控制、注册表查询、策略状态。"""

from typing import Any

from fastapi import APIRouter
from pydantic import BaseModel

from src.api.deps import SessionDep
from src.policy import registry
from src.policy.controls import is_killed, kill, unkill
from src.policy.engine import get_policy

router = APIRouter(prefix="/policy", tags=["policy"])


class KillRequest(BaseModel):
    reason: str = "手动激活"
    killed_by: str = "operator"


class UnkillRequest(BaseModel):
    unkill_by: str = "operator"


@router.get("/status")
async def get_status(session: SessionDep) -> dict[str, Any]:
    """返回当前 kill switch 状态 + 策略版本 + 限额配置。"""
    killed = await is_killed(session)
    policy = get_policy()
    return {
        "kill_switch": killed,
        "policy_version": policy.version,
        "rate_limits": {
            "max_actions_per_incident_hour": policy.max_actions_per_incident_hour,
            "max_actions_global_hour": policy.max_actions_global_hour,
        },
    }


@router.post("/kill")
async def activate_kill(body: KillRequest, session: SessionDep) -> dict[str, Any]:
    """激活 kill switch:停止所有非只读动作。"""
    await kill(session, reason=body.reason, killed_by=body.killed_by)
    await session.commit()
    return {"kill_switch": True, "reason": body.reason}


@router.post("/unkill")
async def deactivate_kill(body: UnkillRequest, session: SessionDep) -> dict[str, Any]:
    """解除 kill switch。"""
    await unkill(session, unkill_by=body.unkill_by)
    await session.commit()
    return {"kill_switch": False}


@router.get("/registry")
async def get_registry() -> dict[str, Any]:
    """返回工具注册表(名称 / 分级 / 禁止)。"""
    tools = []
    for _name, spec in sorted(registry.TOOL_REGISTRY.items()):
        tools.append(
            {
                "name": spec.name,
                "risk_level": spec.risk_level,
                "risk_label": f"L{spec.risk_level}",
                "forbidden": spec.forbidden,
                "description": spec.description,
            }
        )
    return {"tools": tools, "total": len(tools)}
