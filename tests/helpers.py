"""测试辅助:W7 起 L2 提案会真实挂起,需要显式审批才能跑完图。"""

from httpx import AsyncClient


async def analyze_and_approve(
    client: AsyncClient,
    incident_id: str,
    *,
    approver: str = "pytest",
    require_approval: bool = False,
) -> dict:
    """启动分析;若在审批闸门挂起,则以 approve 走完。返回最终状态。"""
    params = {"require_approval": True} if require_approval else None
    body = (await client.post(f"/api/v1/incidents/{incident_id}/analyze", params=params)).json()
    if body.get("interrupted"):
        body = (
            await client.post(
                f"/api/v1/incidents/{incident_id}/resume",
                json={"decision": "approve", "approver": approver},
            )
        ).json()
    return body
