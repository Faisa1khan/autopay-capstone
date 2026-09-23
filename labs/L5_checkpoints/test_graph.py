import pytest
from labs.L5_checkpoints.graph import checkpoint_graph


def test_thread_isolation_and_state_persistence():
    # Thread A configuration (Notebook A)
    config_a = {"configurable": {"thread_id": "thread-notebook-A"}}
    # Thread B configuration (Notebook B)
    config_b = {"configurable": {"thread_id": "thread-notebook-B"}}

    # ===========================================================
    # RUN 1 on Thread A: First entry in Notebook A
    # ===========================================================
    checkpoint_graph.invoke(
        {"employee_id": "EMP-A", "steps": []},
        config=config_a,
    )
    state_a_run1 = checkpoint_graph.get_state(config_a)
    print(f"\n[Thread A - Run 1] Whiteboard: {state_a_run1.values}")
    assert state_a_run1.values["steps"] == ["step_1"]
    assert state_a_run1.values["employee_id"] == "EMP-A"
    # When a graph finishes at END, snapshot.next is an empty tuple ()
    assert state_a_run1.next == ()

    # ===========================================================
    # RUN 2 on Thread A: Second entry in Notebook A
    # The graph reuses prior state from the checkpointer!
    # ===========================================================
    checkpoint_graph.invoke({}, config=config_a)
    state_a_run2 = checkpoint_graph.get_state(config_a)
    print(f"[Thread A - Run 2] Whiteboard: {state_a_run2.values}")
    # Thread A now remembers step 1 AND step 2!
    assert state_a_run2.values["steps"] == ["step_1", "step_2"]
    assert state_a_run2.values["employee_id"] == "EMP-A"

    # ===========================================================
    # RUN 1 on Thread B: A completely brand new Notebook B!
    # ===========================================================
    checkpoint_graph.invoke(
        {"employee_id": "EMP-B", "steps": []},
        config=config_b,
    )
    state_b_run1 = checkpoint_graph.get_state(config_b)
    print(f"[Thread B - Run 1] Whiteboard: {state_b_run1.values}")
    # Thread B has NEVER heard of Thread A:
    assert state_b_run1.values["steps"] == ["step_1"]
    assert state_b_run1.values["employee_id"] == "EMP-B"

    # Re-verify Thread A was not affected by Thread B:
    state_a_current = checkpoint_graph.get_state(config_a)
    assert state_a_current.values["steps"] == ["step_1", "step_2"]
