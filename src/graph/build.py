"""图装配:W3 仍为线性骨架(Triage → Investigator → 审批闸门 → 结案),
Supervisor 路由在 W5 引入。"""

from langgraph.graph import END, START, StateGraph

from src.graph.checkpointer import AsyncPostgresSaver
from src.graph.nodes import approval_gate, finalize_node, investigate_node, triage_node
from src.graph.state import IncidentState

NODE_NAMES = ("triage", "investigate", "approval_gate", "finalize")


def build_incident_graph(checkpointer: AsyncPostgresSaver):
    builder = StateGraph(IncidentState)
    builder.add_node("triage", triage_node)
    builder.add_node("investigate", investigate_node)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("finalize", finalize_node)

    builder.add_edge(START, "triage")
    builder.add_edge("triage", "investigate")
    builder.add_edge("investigate", "approval_gate")
    builder.add_edge("approval_gate", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)
