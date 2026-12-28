"""Wires the nodes together: injection gate, carrier, approval, executor, case."""

from collections.abc import Mapping

from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from shipdesk_core.schemas import CarrierId
from shipdesk_core.settings import Settings
from shipdesk_core.specialists import SPECIALISTS, Specialist

from app.graph.approval import after_approval, human_approval_node
from app.graph.carrier_agents import ModelClient, carrier_agents
from app.graph.checkpointer import Persistence
from app.graph.executor import make_close_case, make_executor
from app.graph.state import TriageState
from app.security.pre_classify import after_pre_classify, pre_classify
from app.tools.gateway import ToolGateway

TriageGraph = CompiledStateGraph[TriageState, None, TriageState, TriageState]


def build_graph(
    client: ModelClient,
    persistence: Persistence,
    settings: Settings,
    tools: ToolGateway,
    specialists: Mapping[CarrierId, Specialist] = SPECIALISTS,
) -> TriageGraph:
    graph = StateGraph(TriageState)
    agents = carrier_agents(client, persistence.store, settings, tools, specialists)
    for name, agent in agents.items():
        graph.add_node(name, agent)
        graph.add_edge(name, "human_approval")
    graph.add_node("pre_classify", pre_classify)
    graph.add_node("human_approval", human_approval_node)
    graph.add_node("executor", make_executor(persistence.store, tools, settings.capture_tool_io))
    graph.add_node("close_case", make_close_case(persistence.store))

    graph.add_edge(START, "pre_classify")
    graph.add_conditional_edges("pre_classify", after_pre_classify, [*agents, "human_approval"])
    graph.add_conditional_edges("human_approval", after_approval, ["executor", "close_case"])
    graph.add_edge("executor", "close_case")
    graph.add_edge("close_case", END)
    return graph.compile(checkpointer=persistence.checkpointer)
