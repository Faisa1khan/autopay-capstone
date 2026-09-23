from typing import TypedDict
from langgraph.graph import StateGraph, START, END


# 1. State schema with a marker to track which branch ran
class RoutingState(TypedDict):
    employee_id: str
    gross_pay: float
    branch_executed: str


# 2. Ingest Node (Entry point)
def ingest_payroll(state: RoutingState) -> dict:
    # Passes through without changing anything
    return {}


# 3. Branch Destination Nodes
def handle_esi_applicable(state: RoutingState) -> dict:
    return {"branch_executed": "esi_applicable"}


def handle_esi_exempt(state: RoutingState) -> dict:
    return {"branch_executed": "esi_exempt"}


# 4. The Router (The Traffic Cop)
# Reads the whiteboard, returns the name of the next node!
def route_by_esi_eligibility(state: RoutingState) -> str:
    if state["gross_pay"] <= 21000.0:
        return "esi_applicable"
    else:
        return "esi_exempt"


# 5. Wiring the Graph
builder = StateGraph(RoutingState)

builder.add_node("ingest_payroll", ingest_payroll)
builder.add_node("esi_applicable", handle_esi_applicable)
builder.add_node("esi_exempt", handle_esi_exempt)

builder.add_edge(START, "ingest_payroll")

# CONDITIONAL EDGE: From ingest_payroll, let the router decide!
builder.add_conditional_edges(
    "ingest_payroll",
    route_by_esi_eligibility,
    {
        "esi_applicable": "esi_applicable",
        "esi_exempt": "esi_exempt",
    }
)

builder.add_edge("esi_applicable", END)
builder.add_edge("esi_exempt", END)

routing_graph = builder.compile()
