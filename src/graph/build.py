"""图装配:W5 起为 Supervisor–Specialist 循环。

拓扑:
  START → triage → supervisor ⇄ {investigate | mitigator→approval_gate | comms}
                            └→ finalize → END
                            └→ escalate → END
supervisor 的条件边消费 state.supervisor_next;specialist 完成后回 supervisor。
"""

from langgraph.graph import END, START, StateGraph

from src.graph.checkpointer import AsyncPostgresSaver
from src.graph.nodes import (
    approval_gate,
    comms_node,
    escalate_node,
    finalize_node,
    investigate_node,
    mitigator_node,
    supervisor_node,
    triage_node,
)
from src.graph.state import IncidentState

NODE_NAMES = (
    "triage",
    "supervisor",
    "investigate",
    "mitigator",
    "approval_gate",
    "comms",
    "finalize",
    "escalate",
)

_NODES = {
    "triage": triage_node,
    "supervisor": supervisor_node,
    "investigate": investigate_node,
    "mitigator": mitigator_node,
    "approval_gate": approval_gate,
    "comms": comms_node,
    "finalize": finalize_node,
    "escalate": escalate_node,
}

# supervisor 路由目标 → 图节点名的映射
_ROUTE_MAP = {
    "investigate": "investigate",
    "mitigator": "mitigator",
    "comms": "comms",
    "finalize": "finalize",
    "escalate": "escalate",
}


def _supervisor_route(state: IncidentState) -> str:
    # next 非法(损坏/旧 checkpoint)时 fail-closed 转人工,而非静默提前结案
    return _ROUTE_MAP.get(state.get("supervisor_next"), "escalate")


# W7:审批驳回/终止不回到 Supervisor 继续空转,直接进入升级节点
_APPROVAL_ESCALATE_REASONS = {
    "approval_rejected",
    "approval_terminated",
    "approval_timeout",
}


def _approval_route(state: IncidentState) -> str:
    if state.get("escalation_reason") in _APPROVAL_ESCALATE_REASONS:
        return "escalate"
    return "supervisor"


def build_incident_graph(checkpointer: AsyncPostgresSaver):
    builder = StateGraph(IncidentState)
    for name in NODE_NAMES:
        builder.add_node(name, _NODES[name])

    builder.add_edge(START, "triage")
    builder.add_edge("triage", "supervisor")

    builder.add_conditional_edges("supervisor", _supervisor_route, _ROUTE_MAP)

    builder.add_edge("investigate", "supervisor")
    builder.add_edge("mitigator", "approval_gate")
    builder.add_conditional_edges(
        "approval_gate",
        _approval_route,
        {"supervisor": "supervisor", "escalate": "escalate"},
    )
    builder.add_edge("comms", "supervisor")
    builder.add_edge("finalize", END)
    builder.add_edge("escalate", END)

    return builder.compile(checkpointer=checkpointer)
