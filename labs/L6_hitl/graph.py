from typing import TypedDict, Optional
from langgraph.graph import StateGraph, START, END
from langgraph.types import interrupt, Command
from langgraph.checkpoint.memory import MemorySaver


# 1. State schema with fields for human decision and reviewer notes
class HITLState(TypedDict):
    employee_id: str
    gross_pay: float
    decision: Optional[str]
    reviewer: Optional[str]
    notes: Optional[str]


# 2. The Human Approval Gate Node
def human_approval_gate(state: HITLState) -> dict:
    # Notice this print: it executes on initial run, AND when resumed!
    print(f"\n>>> [human_approval_gate] Running node from top for {state['employee_id']}...")

    # PAUSE BUTTON: interrupt() surfaces payload and halts execution
    human_verdict = interrupt({
        "reason": "Statutory compliance anomaly detected. Human sign-off required.",
        "employee_id": state["employee_id"],
        "gross_pay": state["gross_pay"],
    })

    # RESUME: This line only runs when Command(resume=...) is passed!
    print(f">>> [human_approval_gate] Resumed! Human verdict received: {human_verdict}")
    return {
        "decision": human_verdict.get("action", "unknown"),
        "reviewer": human_verdict.get("reviewer", "anonymous"),
        "notes": human_verdict.get("notes", ""),
    }


# 3. Wiring the graph
builder = StateGraph(HITLState)
builder.add_node("human_approval_gate", human_approval_gate)
builder.add_edge(START, "human_approval_gate")
builder.add_edge("human_approval_gate", END)

# Checkpointer is MANDATORY for interrupt()!
checkpointer = MemorySaver()
hitl_graph = builder.compile(checkpointer=checkpointer)
