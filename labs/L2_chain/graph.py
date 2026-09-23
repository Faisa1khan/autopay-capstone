from typing import TypedDict, Annotated
from operator import add
from langgraph.graph import StateGraph, START, END


# ==========================================
# 1. FIXED VERSION: Uses Reducer (operator.add)
# Just like (accumulator, current) in JavaScript!
# ==========================================
class FixedChainState(TypedDict):
    employee_id: str
    gross_pay: float
    audit_trail: Annotated[list[str], add]


def check_esi_fixed(state: FixedChainState) -> dict:
    return {"audit_trail": ["Checked ESI: gross within 21k"]}


def check_epf_fixed(state: FixedChainState) -> dict:
    return {"audit_trail": ["Checked EPF: basic within 25k"]}


# Wiring: START -> check_esi -> check_epf -> END
fixed_builder = StateGraph(FixedChainState)
fixed_builder.add_node("check_esi", check_esi_fixed)
fixed_builder.add_node("check_epf", check_epf_fixed)

fixed_builder.add_edge(START, "check_esi")
fixed_builder.add_edge("check_esi", "check_epf")
fixed_builder.add_edge("check_epf", END)

fixed_graph = fixed_builder.compile()


# ==========================================
# 2. BROKEN VERSION: No Reducer (demonstrates overwriting)
# ==========================================
class BrokenChainState(TypedDict):
    employee_id: str
    gross_pay: float
    audit_trail: list[str]


def check_esi_broken(state: BrokenChainState) -> dict:
    return {"audit_trail": ["Checked ESI: gross within 21k"]}


def check_epf_broken(state: BrokenChainState) -> dict:
    return {"audit_trail": ["Checked EPF: basic within 25k"]}


broken_builder = StateGraph(BrokenChainState)
broken_builder.add_node("check_esi", check_esi_broken)
broken_builder.add_node("check_epf", check_epf_broken)

broken_builder.add_edge(START, "check_esi")
broken_builder.add_edge("check_esi", "check_epf")
broken_builder.add_edge("check_epf", END)

broken_graph = broken_builder.compile()
