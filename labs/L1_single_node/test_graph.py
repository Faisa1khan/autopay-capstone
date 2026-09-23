import pytest
from labs.L1_single_node.graph import graph, validate_statutory


def test_single_node_graph_end_to_end():
    # Input payload provided to the graph
    initial_input = {
        "employee_id": "EMP-001",
        "gross_pay": 18000.0,
    }

    # Running the compiled graph
    final_state = graph.invoke(initial_input)

    # 1. Assert the returned state contains the original input
    assert final_state["employee_id"] == "EMP-001"
    assert final_state["gross_pay"] == 18000.0

    # 2. Assert the returned state contains the node's update
    assert "note" in final_state
    assert "within ESI statutory ceiling" in final_state["note"]

    # 3. CRUCIAL CONCEPT: Assert the node's raw return value is NOT what invoke gives back!
    # The node returned only {"note": ...}, but graph.invoke returned the FULL merged state dictionary.
    raw_node_return = validate_statutory(initial_input)
    assert raw_node_return == {"note": "Gross pay is within ESI statutory ceiling (<= 21,000)."}
    assert raw_node_return != final_state
    assert set(final_state.keys()) == {"employee_id", "gross_pay", "note"}
