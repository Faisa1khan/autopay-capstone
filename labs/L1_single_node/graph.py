from typing import TypedDict
from langgraph.graph import StateGraph, START, END


# 1. THE STATE SCHEMA (The shared whiteboard)
# Defines what keys exist in our graph's memory.
class SingleNodeState(TypedDict):
    employee_id: str
    gross_pay: float
    note: str


# 2. THE NODE (The worker)
# A plain Python function that takes the current state as input
# and returns ONLY the keys it wants to change/add (a partial update).
def validate_statutory(state: SingleNodeState) -> dict:
    gross = state["gross_pay"]
    if gross <= 21000.0:
        note_text = "Gross pay is within ESI statutory ceiling (<= 21,000)."
    else:
        note_text = "Gross pay exceeds ESI statutory ceiling (> 21,000)."

    # We return ONLY what we updated, NOT the entire state!
    return {"note": note_text}


# 3. THE GRAPH BUILDER (Wiring the blueprint)
builder = StateGraph(SingleNodeState)

# Add our node to the blueprint
builder.add_node("validate_statutory", validate_statutory)

# Connect the edges: START -> validate_statutory -> END
builder.add_edge(START, "validate_statutory")
builder.add_edge("validate_statutory", END)

# 4. COMPILE (Bake the blueprint into a runnable graph)
graph = builder.compile()
