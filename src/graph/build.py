"""图装配:W2 为线性骨架,后续周次替换为 Supervisor 路由。"""

from langgraph.graph import END, START, StateGraph

from src.graph.checkpointer import AsyncPostgresSaver
from src.graph.nodes import approval_gate, finalize_stub, investigate_stub, triage_stub
from src.graph.state import IncidentState

NODE_NAMES = ("triage", "investigate", "approval_gate", "finalize")


def build_incident_graph(checkpointer: AsyncPostgresSaver):
    builder = StateGraph(IncidentState)
    builder.add_node("triage", triage_stub)
    builder.add_node("investigate", investigate_stub)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("finalize", finalize_stub)

    builder.add_edge(START, "triage")
    builder.add_edge("triage", "investigate")
    builder.add_edge("investigate", "approval_gate")
    builder.add_edge("approval_gate", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)
