from typing import TypedDict, Annotated
from operator import add
from langgraph.graph import StateGraph, START, END
from langgraph.checkpoint.memory import MemorySaver


# 1. State schema: uses a reducer so steps accumulate in the thread's "notebook"
class CheckpointState(TypedDict):
    employee_id: str
    steps: Annotated[list[str], add]


# 2. Node that records how many steps have occurred so far
def record_step(state: CheckpointState) -> dict:
    current_count = len(state.get("steps", []))
    return {"steps": [f"step_{current_count + 1}"]}


# 3. Wiring the graph
builder = StateGraph(CheckpointState)
builder.add_node("record_step", record_step)
builder.add_edge(START, "record_step")
builder.add_edge("record_step", END)

# 4. Checkpointer (The persistent memory camera)
# MemorySaver stores snapshots in RAM keyed by thread_id
checkpointer = MemorySaver()
checkpoint_graph = builder.compile(checkpointer=checkpointer)
